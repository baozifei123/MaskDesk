use serde::{Deserialize, Serialize};
use std::fs::File;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicIsize, AtomicU64, Ordering};
use std::sync::Mutex;
use std::thread;
use std::time::Duration;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{
    Emitter, LogicalPosition, Manager, RunEvent, State, WebviewUrl, WebviewWindowBuilder,
    WindowEvent,
};
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

#[cfg(target_os = "windows")]
mod win_focus {
    use std::ffi::c_void;

    #[link(name = "user32")]
    extern "system" {
        fn GetForegroundWindow() -> *mut c_void;
        fn SetForegroundWindow(hwnd: *mut c_void) -> i32;
        fn IsWindow(hwnd: *mut c_void) -> i32;
    }

    pub fn capture_foreground() -> isize {
        unsafe { GetForegroundWindow() as isize }
    }

    pub fn restore_foreground(hwnd_raw: isize) {
        if hwnd_raw != 0 {
            unsafe {
                let hwnd = hwnd_raw as *mut c_void;
                if IsWindow(hwnd) != 0 {
                    let _ = SetForegroundWindow(hwnd);
                }
            }
        }
    }
}

#[cfg(not(target_os = "windows"))]
mod win_focus {
    pub fn capture_foreground() -> isize {
        0
    }
    pub fn restore_foreground(_hwnd_raw: isize) {}
}

#[derive(Clone, Serialize)]
pub struct EngineInfo {
    pub host: String,
    pub port: u16,
    pub token: String,
    pub error: Option<String>,
}

#[derive(Clone, Serialize, Deserialize)]
pub struct FirewallRuntimeState {
    pub active_project_id: String,
    pub active_project_name: String,
    pub firewall_mode: String,
    pub silent_mode: bool,
    pub preserve_macro_location: bool,
}

impl Default for FirewallRuntimeState {
    fn default() -> Self {
        Self {
            active_project_id: "__ephemeral__".to_string(),
            active_project_name: "临时会话（用完即焚）".to_string(),
            firewall_mode: "smart".to_string(),
            silent_mode: false,
            preserve_macro_location: true,
        }
    }
}

#[derive(Clone, Serialize, Deserialize)]
pub struct ToastPayload {
    pub project_label: String,
    pub message: String,
    pub kind: String,
}

struct EngineProcess(Mutex<Option<Child>>);
struct InitialOpenFiles(Mutex<Vec<String>>);
struct QuittingFlag(AtomicBool);
struct QuitOnCloseFlag(AtomicBool);
struct PreviousFocusHwnd(AtomicIsize);
struct FirewallStateHolder(Mutex<FirewallRuntimeState>);
struct LatestToastHolder(Mutex<Option<ToastPayload>>);
struct ToastGen(AtomicU64);

#[tauri::command]
fn set_quit_on_close(state: State<'_, QuitOnCloseFlag>, quit_on_close: bool) {
    state.0.store(quit_on_close, Ordering::SeqCst);
}

#[tauri::command]
fn get_firewall_state(state: State<'_, FirewallStateHolder>) -> FirewallRuntimeState {
    state
        .0
        .lock()
        .map(|g| g.clone())
        .unwrap_or_default()
}

#[tauri::command]
fn update_firewall_state(
    app: tauri::AppHandle,
    state: State<'_, FirewallStateHolder>,
    next: FirewallRuntimeState,
) {
    if let Ok(mut guard) = state.0.lock() {
        *guard = next.clone();
    }
    if let Some(tray) = app.tray_by_id("main-tray") {
        let mode_label = if next.firewall_mode == "strict" {
            "精准词库"
        } else {
            "智能平衡"
        };
        let tip = format!(
            "MaskDesk 隐私防火墙 · {}（{}）",
            next.active_project_name, mode_label
        );
        let _ = tray.set_tooltip(Some(tip));
    }
    let _ = app.emit("maskdesk://firewall-state-changed", next);
}

#[tauri::command]
fn hide_hud_and_restore_focus(app: tauri::AppHandle, prev: State<'_, PreviousFocusHwnd>) {
    if let Some(win) = app.get_webview_window("hud") {
        let _ = win.hide();
    }
    let hwnd = prev.0.swap(0, Ordering::SeqCst);
    if hwnd != 0 {
        win_focus::restore_foreground(hwnd);
    }
}

#[tauri::command]
fn open_main_window_cmd(app: tauri::AppHandle) {
    show_main_window(&app);
}

#[tauri::command]
fn get_latest_toast(state: State<'_, LatestToastHolder>) -> Option<ToastPayload> {
    state.0.lock().ok().and_then(|g| g.clone())
}

#[tauri::command]
fn show_native_toast(
    app: tauri::AppHandle,
    toast_state: State<'_, LatestToastHolder>,
    toast_gen: State<'_, ToastGen>,
    project_label: String,
    message: String,
    kind: Option<String>,
) {
    let payload = ToastPayload {
        project_label,
        message,
        kind: kind.unwrap_or_else(|| "success".to_string()),
    };
    if let Ok(mut guard) = toast_state.0.lock() {
        *guard = Some(payload.clone());
    }

    let win = if let Some(existing) = app.get_webview_window("toast") {
        existing
    } else {
        match WebviewWindowBuilder::new(&app, "toast", WebviewUrl::App("index.html?view=toast".into()))
            .title("MaskDesk Toast")
            .inner_size(420.0, 80.0)
            .resizable(false)
            .decorations(false)
            .transparent(true)
            .shadow(false)
            .always_on_top(true)
            .skip_taskbar(true)
            .focused(false)
            .focusable(false)
            .visible(false)
            .build()
        {
            Ok(w) => {
                let _ = w.set_ignore_cursor_events(true);
                w
            }
            Err(_) => return,
        }
    };

    // Position at bottom-right above Windows taskbar without ever stealing focus
    if let Ok(Some(monitor)) = win.primary_monitor() {
        let scale = monitor.scale_factor();
        let size = monitor.size();
        let pos = monitor.position();
        let logical_w = (size.width as f64) / scale;
        let logical_h = (size.height as f64) / scale;
        let origin_x = (pos.x as f64) / scale;
        let origin_y = (pos.y as f64) / scale;
        let x = origin_x + (logical_w - 440.0).max(16.0);
        let y = origin_y + (logical_h - 132.0).max(16.0);
        let _ = win.set_position(LogicalPosition::new(x, y));
    }

    let _ = win.set_ignore_cursor_events(true);
    let _ = win.show();
    let _ = app.emit_to("toast", "maskdesk://toast-show", payload);

    let gen = toast_gen.0.fetch_add(1, Ordering::SeqCst) + 1;
    let app_clone = app.clone();
    thread::spawn(move || {
        thread::sleep(Duration::from_millis(2600));
        if let Some(tg) = app_clone.try_state::<ToastGen>() {
            if tg.0.load(Ordering::SeqCst) == gen {
                if let Some(w) = app_clone.get_webview_window("toast") {
                    let _ = w.hide();
                }
            }
        }
    });
}

#[tauri::command]
fn open_in_explorer(path: String) -> Result<(), String> {
    let p = PathBuf::from(&path);
    #[cfg(target_os = "windows")]
    {
        let mut cmd = Command::new("explorer");
        if p.is_file() {
            cmd.arg(format!("/select,{}", p.display()));
        } else {
            cmd.arg(&p);
        }
        cmd.spawn().map_err(|e| format!("无法打开资源管理器: {e}"))?;
    }
    Ok(())
}

#[tauri::command]
fn get_engine_info(state: State<'_, EngineInfo>) -> EngineInfo {
    state.inner().clone()
}

#[tauri::command]
fn take_initial_open_files(state: State<'_, InitialOpenFiles>) -> Vec<String> {
    if let Ok(mut guard) = state.0.lock() {
        std::mem::take(&mut *guard)
    } else {
        Vec::new()
    }
}

/// Fully quit MaskDesk (kills the Python engine, releasing 100% of its RAM back to Windows).
#[tauri::command]
fn quit_app(app: tauri::AppHandle) {
    if let Some(q) = app.try_state::<QuittingFlag>() {
        q.0.store(true, Ordering::SeqCst);
    }
    app.exit(0);
}

/// Strip Windows extended-length UNC prefix (`\\?\`) returned by Tauri `resource_dir()`.
fn strip_unc_prefix(path: &Path) -> PathBuf {
    let s = path.to_string_lossy();
    if let Some(stripped) = s.strip_prefix(r"\\?\") {
        PathBuf::from(stripped)
    } else {
        path.to_path_buf()
    }
}

fn find_dev_engine_dir() -> Option<PathBuf> {
    let mut cur = std::env::current_dir().ok()?;
    for _ in 0..4 {
        let candidate = cur.join("engine");
        if candidate.join("pyproject.toml").exists() {
            return Some(candidate);
        }
        if !cur.pop() {
            break;
        }
    }
    None
}

fn read_log_tail(log_path: &Path) -> String {
    let content = std::fs::read_to_string(log_path).unwrap_or_default();
    let lines: Vec<&str> = content.lines().collect();
    let start = lines.len().saturating_sub(10);
    lines[start..].join("\n")
}

fn collect_cli_open_files() -> Vec<String> {
    let mut files = Vec::new();
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        if arg == "--open-file" {
            if let Some(p) = args.next() {
                if !p.trim().is_empty() {
                    files.push(p);
                }
            }
        } else if !arg.starts_with('-') && Path::new(&arg).exists() {
            files.push(arg);
        }
    }
    files
}

fn show_main_window(app: &tauri::AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
    }
}

fn show_hud_window(app: &tauri::AppHandle) {
    // Capture the active external window HWND right before showing the HUD so we can return focus cleanly
    if let Some(prev) = app.try_state::<PreviousFocusHwnd>() {
        let already_visible = app
            .get_webview_window("hud")
            .and_then(|w| w.is_visible().ok())
            .unwrap_or(false);
        if !already_visible {
            let hwnd = win_focus::capture_foreground();
            prev.0.store(hwnd, Ordering::SeqCst);
        }
    }

    let (win, reused) = if let Some(existing) = app.get_webview_window("hud") {
        (existing, true)
    } else {
        match WebviewWindowBuilder::new(app, "hud", WebviewUrl::App("index.html?view=hud".into()))
            .title("MaskDesk 快捷脱敏")
            .inner_size(600.0, 440.0)
            .resizable(false)
            .decorations(false)
            .transparent(true)
            .shadow(true)
            .always_on_top(true)
            .skip_taskbar(true)
            .center()
            .visible(false)
            .build()
        {
            Ok(w) => {
                // Hide HUD instead of destroying if user somehow closes it
                let app_for_close = app.clone();
                w.on_window_event(move |ev| {
                    if let WindowEvent::CloseRequested { api, .. } = ev {
                        api.prevent_close();
                        if let Some(hw) = app_for_close.get_webview_window("hud") {
                            let _ = hw.hide();
                        }
                    }
                });
                (w, false)
            }
            Err(err) => {
                eprintln!("[MaskDesk] Failed to create HUD window: {err}");
                show_main_window(app);
                let _ = app.emit("maskdesk://quick-mask", ());
                return;
            }
        }
    };

    let _ = win.center();
    let _ = win.show();
    let _ = win.set_focus();
    // Only emit hud-open when reusing an already-mounted HUD window (new mount scans once automatically)
    if reused {
        let _ = app.emit_to("hud", "maskdesk://hud-open", ());
    }
}

fn trigger_quick_mask(app: &tauri::AppHandle) {
    let silent = app
        .try_state::<FirewallStateHolder>()
        .and_then(|s| s.0.lock().ok().map(|g| g.silent_mode))
        .unwrap_or(false);
    if silent {
        // Silent instant mode: never wake main window or steal focus!
        let _ = app.emit_to("main", "maskdesk://silent-mask", ());
    } else {
        // Independent lightweight HUD: never wakes the full main window!
        show_hud_window(app);
    }
}

fn spawn_python_sidecar(
    app_data_dir: &Path,
    resource_dir: Option<&Path>,
) -> Result<(Child, EngineInfo), String> {
    let clean_data_dir = strip_unc_prefix(app_data_dir);
    std::fs::create_dir_all(&clean_data_dir)
        .map_err(|e| format!("无法创建本地数据目录: {e}"))?;
    let db_path = clean_data_dir.join("maskdesk_vault.db");
    let log_path = clean_data_dir.join("engine.log");

    let clean_res_dir = resource_dir.map(strip_unc_prefix);

    let resource_exe = clean_res_dir
        .as_ref()
        .map(|r| r.join("sidecar").join("maskdesk-engine.exe"));
    let resource_model = clean_res_dir
        .as_ref()
        .map(|r| r.join("models").join("ner_onnx"));

    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(strip_unc_prefix));
    let sibling_exe = exe_dir
        .as_ref()
        .map(|d| d.join("sidecar").join("maskdesk-engine.exe"));
    let sibling_model = exe_dir
        .as_ref()
        .map(|d| d.join("models").join("ner_onnx"));

    let bundled_exe = resource_exe
        .filter(|p| p.exists())
        .or_else(|| sibling_exe.filter(|p| p.exists()));
    let bundled_model = resource_model
        .filter(|m| m.join("model.onnx").exists())
        .or_else(|| sibling_model.filter(|m| m.join("model.onnx").exists()));

    // In debug builds (`tauri dev`), ALWAYS prefer live Python source via `uv run` so backend edits
    // take effect immediately instead of accidentally running an older frozen sidecar binary!
    let prefer_dev = cfg!(debug_assertions);
    let dev_engine_dir = if prefer_dev {
        find_dev_engine_dir()
    } else {
        None
    };

    let mut cmd = if let Some(engine_dir) = dev_engine_dir {
        let mut c = Command::new("uv");
        c.args(["run", "--project"])
            .arg(&engine_dir)
            .args([
                "python",
                "-m",
                "maskdesk.api.server",
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--token",
                "auto",
                "--db",
            ])
            .arg(&db_path);
        let model_dir = engine_dir.join("models").join("ner_onnx");
        if model_dir.join("model.onnx").exists() {
            c.arg("--model-dir").arg(model_dir);
        }
        c
    } else if let Some(exe) = bundled_exe {
        let mut c = Command::new(&exe);
        if let Some(parent) = exe.parent() {
            c.current_dir(parent);
        }
        c.args(["--host", "127.0.0.1", "--port", "0", "--token", "auto", "--db"])
            .arg(&db_path);
        if let Some(model_dir) = bundled_model {
            c.arg("--model-dir").arg(model_dir);
        }
        c
    } else if let Some(engine_dir) = find_dev_engine_dir() {
        let mut c = Command::new("uv");
        c.args(["run", "--project"])
            .arg(&engine_dir)
            .args([
                "python",
                "-m",
                "maskdesk.api.server",
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--token",
                "auto",
                "--db",
            ])
            .arg(&db_path);
        let model_dir = engine_dir.join("models").join("ner_onnx");
        if model_dir.join("model.onnx").exists() {
            c.arg("--model-dir").arg(model_dir);
        }
        c
    } else {
        return Err(format!(
            "未找到内置引擎 sidecar/maskdesk-engine.exe（resource_dir={:?}）",
            clean_res_dir
        ));
    };

    let stderr_stdio = File::create(&log_path)
        .map(Stdio::from)
        .unwrap_or_else(|_| Stdio::null());

    cmd.stdout(Stdio::piped()).stderr(stderr_stdio);
    #[cfg(target_os = "windows")]
    {
        const CREATE_NO_WINDOW: u32 = 0x08000000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("无法启动本地引擎进程: {e}"))?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "无法读取本地引擎输出流".to_string())?;

    let mut reader = BufReader::new(stdout);
    let mut line = String::new();
    let mut info: Option<EngineInfo> = None;

    for _ in 0..80 {
        line.clear();
        let n = reader.read_line(&mut line).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        let trimmed = line.trim();
        if let Some(rest) = trimmed.strip_prefix("MASKDESK_READY ") {
            let mut host = "127.0.0.1".to_string();
            let mut port: u16 = 8765;
            let mut token = String::new();
            for part in rest.split_whitespace() {
                if let Some(v) = part.strip_prefix("host=") {
                    host = v.to_string();
                } else if let Some(v) = part.strip_prefix("port=") {
                    port = v.parse().unwrap_or(8765);
                } else if let Some(v) = part.strip_prefix("token=") {
                    token = v.to_string();
                }
            }
            info = Some(EngineInfo {
                host,
                port,
                token,
                error: None,
            });
            break;
        }
    }

    let resolved = match info {
        Some(v) => v,
        None => {
            let _ = child.kill();
            let _ = child.wait();
            let tail = read_log_tail(&log_path);
            return Err(format!(
                "本地引擎启动异常（日志见 {}）：\n{}",
                log_path.display(),
                if tail.is_empty() {
                    "未收到引擎就绪信号"
                } else {
                    &tail
                }
            ));
        }
    };

    thread::spawn(move || {
        let mut sink = String::new();
        while reader.read_line(&mut sink).unwrap_or(0) > 0 {
            sink.clear();
        }
    });

    Ok((child, resolved))
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let initial_files = collect_cli_open_files();

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .setup(move |app| {
            let data_dir = app
                .path()
                .app_data_dir()
                .unwrap_or_else(|_| PathBuf::from(".maskdesk"));
            let resource_dir = app.path().resource_dir().ok();

            let (child_opt, info) =
                match spawn_python_sidecar(&data_dir, resource_dir.as_deref()) {
                    Ok((child, info)) => (Some(child), info),
                    Err(err) => {
                        eprintln!("[MaskDesk] Sidecar spawn failed: {err}");
                        (
                            None,
                            EngineInfo {
                                host: "127.0.0.1".into(),
                                port: 8765,
                                token: String::new(),
                                error: Some(err),
                            },
                        )
                    }
                };

            app.manage(EngineProcess(Mutex::new(child_opt)));
            app.manage(info);
            app.manage(InitialOpenFiles(Mutex::new(initial_files)));
            app.manage(QuittingFlag(AtomicBool::new(false)));
            // v0.7.0 default: stay resident in system tray so Ctrl+Shift+M / R work all day
            app.manage(QuitOnCloseFlag(AtomicBool::new(false)));
            app.manage(PreviousFocusHwnd(AtomicIsize::new(0)));
            app.manage(FirewallStateHolder(Mutex::new(FirewallRuntimeState::default())));
            app.manage(LatestToastHolder(Mutex::new(None)));
            app.manage(ToastGen(AtomicU64::new(0)));

            // System Tray icon + menu for high-frequency clipboard privacy firewall
            let open_item =
                MenuItem::with_id(app, "open", "打开 MaskDesk 主窗口", true, None::<&str>)?;
            let gateway_item =
                MenuItem::with_id(app, "open_gateway", "隐私代理 & MCP 控制台", true, None::<&str>)?;
            let mask_item = MenuItem::with_id(
                app,
                "quick_mask",
                "快捷脱敏剪贴板 (Ctrl+Shift+M)",
                true,
                None::<&str>,
            )?;
            let restore_item = MenuItem::with_id(
                app,
                "quick_restore",
                "快捷还原剪贴板 (Ctrl+Shift+R)",
                true,
                None::<&str>,
            )?;
            let silent_toggle_item = MenuItem::with_id(
                app,
                "toggle_silent",
                "切换极速静默档 / 悬浮窗确认",
                true,
                None::<&str>,
            )?;
            let quit_item =
                MenuItem::with_id(app, "quit", "彻底退出 MaskDesk", true, None::<&str>)?;
            let menu = Menu::with_items(
                app,
                &[
                    &open_item,
                    &gateway_item,
                    &mask_item,
                    &restore_item,
                    &silent_toggle_item,
                    &quit_item,
                ],
            )?;

            if let Some(icon) = app.default_window_icon().cloned() {
                let _ = TrayIconBuilder::with_id("main-tray")
                    .icon(icon)
                    .tooltip("MaskDesk 隐私防火墙（托盘常驻中）")
                    .menu(&menu)
                    .on_menu_event(|app_handle, event| match event.id.as_ref() {
                        "open" => show_main_window(app_handle),
                        "open_gateway" => {
                            show_main_window(app_handle);
                            let _ = app_handle.emit_to("main", "maskdesk://open-tab", "gateway");
                        }
                        "quick_mask" => trigger_quick_mask(app_handle),
                        "quick_restore" => {
                            let _ = app_handle.emit_to("main", "maskdesk://silent-restore", ());
                        }
                        "toggle_silent" => {
                            if let Some(holder) = app_handle.try_state::<FirewallStateHolder>() {
                                let updated = if let Ok(mut guard) = holder.0.lock() {
                                    guard.silent_mode = !guard.silent_mode;
                                    Some(guard.clone())
                                } else {
                                    None
                                };
                                if let Some(next) = updated {
                                    let _ = app_handle.emit("maskdesk://firewall-state-changed", next.clone());
                                    if let (Some(ts), Some(tg)) = (
                                        app_handle.try_state::<LatestToastHolder>(),
                                        app_handle.try_state::<ToastGen>(),
                                    ) {
                                        let msg = if next.silent_mode {
                                            "已切换为「极速静默档」：Ctrl+Shift+M 直接脱敏回写"
                                        } else {
                                            "已切换为「悬浮窗确认」：Ctrl+Shift+M 弹出轻量浮窗"
                                        };
                                        show_native_toast(
                                            app_handle.clone(),
                                            ts,
                                            tg,
                                            next.active_project_name,
                                            msg.to_string(),
                                            Some("info".to_string()),
                                        );
                                    }
                                }
                            }
                        }
                        "quit" => {
                            if let Some(q) = app_handle.try_state::<QuittingFlag>() {
                                q.0.store(true, Ordering::SeqCst);
                            }
                            app_handle.exit(0);
                        }
                        _ => {}
                    })
                    .on_tray_icon_event(|tray, event| {
                        if let TrayIconEvent::Click {
                            button: MouseButton::Left,
                            button_state: MouseButtonState::Up,
                            ..
                        } = event
                        {
                            show_main_window(tray.app_handle());
                        }
                    })
                    .build(app);
            }

            // Global shortcuts: Ctrl+Shift+M (Quick Mask HUD / Silent) & Ctrl+Shift+R (Silent Restore + Toast)
            let sc_mask = Shortcut::new(Some(Modifiers::CONTROL | Modifiers::SHIFT), Code::KeyM);
            let sc_restore =
                Shortcut::new(Some(Modifiers::CONTROL | Modifiers::SHIFT), Code::KeyR);

            let _ = app.global_shortcut().on_shortcut(sc_mask, |app_handle, _sc, ev| {
                if ev.state() == ShortcutState::Pressed {
                    trigger_quick_mask(app_handle);
                }
            });
            let _ = app
                .global_shortcut()
                .on_shortcut(sc_restore, |app_handle, _sc, ev| {
                    if ev.state() == ShortcutState::Pressed {
                        let _ = app_handle.emit_to("main", "maskdesk://silent-restore", ());
                    }
                });

            Ok(())
        })
        .on_window_event(|window, event| {
            // Only apply close-to-tray policy on the main window
            if window.label() != "main" {
                return;
            }
            if let WindowEvent::CloseRequested { api, .. } = event {
                let quit_on_close = window
                    .app_handle()
                    .try_state::<QuitOnCloseFlag>()
                    .map(|q| q.0.load(Ordering::SeqCst))
                    .unwrap_or(false);
                if !quit_on_close {
                    api.prevent_close();
                    let _ = window.hide();
                } else {
                    if let Some(q) = window.app_handle().try_state::<QuittingFlag>() {
                        q.0.store(true, Ordering::SeqCst);
                    }
                    window.app_handle().exit(0);
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            get_engine_info,
            take_initial_open_files,
            quit_app,
            set_quit_on_close,
            open_in_explorer,
            get_firewall_state,
            update_firewall_state,
            hide_hud_and_restore_focus,
            open_main_window_cmd,
            show_native_toast,
            get_latest_toast
        ])
        .build(tauri::generate_context!())
        .expect("error while building MaskDesk tauri application");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            if let Some(proc_state) = app_handle.try_state::<EngineProcess>() {
                if let Ok(mut guard) = proc_state.0.lock() {
                    if let Some(mut child) = guard.take() {
                        #[cfg(target_os = "windows")]
                        {
                            let mut tk = Command::new("taskkill");
                            tk.args(["/F", "/T", "/PID", &child.id().to_string()])
                                .stdout(Stdio::null())
                                .stderr(Stdio::null())
                                .creation_flags(0x08000000);
                            let _ = tk.status();
                        }
                        let _ = child.kill();
                        let _ = child.wait();
                    }
                }
            }
        }
    });
}
