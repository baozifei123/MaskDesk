# AGENT_REFERENCE.md — MaskDesk 深度架构、安全红线与排障参考

> 按需查阅：本页保留完整的 Sidecar/Tauri 契约、三层检测、加密存储、代理与 MCP 沙箱细节；仅在修改对应模块时查阅。

> **演进优先原则**：本文件是 MaskDesk（净文脱敏工坊）仓库的单一事实源，记录当前架构与防踩坑指引，**不是冻结开发的禁令**。当用户明确要求功能扩展、检测策略演进或架构重构时，以用户当前需求为准直接推进并按需同步本文件；仅文末安全、离线与隐私【硬红线】不可擅自突破。

项目是面向 AI 协作场景的 Windows 本地离线隐私防火墙：可逆脱敏与还原、文档/图片批量脱敏、剪贴板悬浮窗、本机透明隐私代理与沙箱化 MCP Server（版本号以 `engine/pyproject.toml` / `app/package.json` 为准，许可证 AGPL-3.0，见 `CONTRIBUTING.md`）。

## 技术栈与仓库布局

- `engine/` — Python 3.12 本地引擎（`uv` 管理，`engine/pyproject.toml`），FastAPI + Uvicorn，PyInstaller 打包为 `maskdesk-engine.exe`，包名 `maskdesk`。
- `app/` — Tauri 2 桌面前端：React 19 + TypeScript（`strict`）+ Tailwind CSS v4 + Vite 6（`pnpm`）。`app/src-tauri/src/lib.rs` 为 Rust 壳层（系统托盘、全局快捷键 `Ctrl+Shift+M` / `Ctrl+Shift+R`、三窗口 `main`/`hud`/`toast`、sidecar 生命周期）。
- `docs/ARCHITECTURE.md` — 分层架构、三层识别职责边界与里程碑；`engine/eval/run_eval.py` — 50 条红队评测用例；`engine/tests/` — 11 个 pytest 测试文件（当前 61 条）。
- `engine/scripts/` — `download_ner_model.py`（下载 CLUENER ONNX 并 INT8 量化至 `engine/models/ner_onnx`）、`fetch_llama_server.py`（提取 Vulkan `llama-server.exe` 至 `engine/bin/llama`）、`build_sidecar.py`（PyInstaller 冻结并暂存 Tauri 资源）。
- 仓库已建 `.codegraph/` 索引：定位/理解代码前优先 `codegraph_explore`（传 `projectPath: "E:\\code\\脱敏项目开发"`）或 `codegraph explore`，不要先 grep/Read 猜测。

## 核心架构与数据流

- **启动链路**：Rust `lib.rs` 以 `--host 127.0.0.1 --port 0 --token auto --db <app_data%/maskdesk_vault.db>` 启动 Python sidecar，从 stdout 读取 `MASKDESK_READY host=... port=... token=...`。Debug 构建（`tauri dev`）始终优先 `uv run --project engine python -m maskdesk.api.server` 跑实时源码；Release 用随包 `sidecar/maskdesk-engine.exe`。退出时 `taskkill /F /T` 终止 sidecar。
- **本地 API**（`engine/maskdesk/api/server.py`）：`create_app()` 注册 `/api/projects/*`、`/api/projects/{id}/scan|mask|restore/*`、`/api/firewall/*`、`/api/gateway/*`、`/api/llm/*`、`/api/jobs/*` 等。除 `/api/health` 外均依赖 `X-MaskDesk-Token`；CORS 仅允许 `localhost`/`127.0.0.1`/`tauri.localhost`。前端 `app/src/api/client.ts` 通过 Tauri `get_engine_info` 获取连接（浏览器回退 `VITE_ENGINE_URL` / `VITE_ENGINE_TOKEN`）。
- **Tauri 契约**：前端 `app/src/api/client.ts` 调用 `get_engine_info`、`take_initial_open_files`、`set_quit_on_close`、`quit_app`、`update_firewall_state`、`hide_hud_and_restore_focus`、`open_in_explorer`、`show_native_toast` 等命令；Rust 向 `main`/`hud`/`toast` 发送 `maskdesk://quick-mask`、`maskdesk://silent-mask`、`maskdesk://silent-restore`、`maskdesk://hud-open`、`maskdesk://toast-show`、`maskdesk://firewall-state-changed`、`maskdesk://open-tab` 事件；托盘支持一键切换极速静默档与直达「隐私代理 & MCP」。
- **三层检测**（`engine/maskdesk/detectors/`）：L1 正则/校验码/商业实体/白名单/词库（`l1_rules.py`，始终开启）；L2 ONNX INT8 中文 NER（`l2_onnx_ner.py`，懒加载，`release_memory()` 可释放）；L3 审计员（`l3_llm_audit.py`、`l3_judge.py`、`llama_runtime.py`，支持 Ollama / OpenAI 兼容 / llama.cpp）。**L3 只报风险、绝不改写原文**。
- **防火墙内核**（`detectors/firewall_policy.py`）：剪贴板 HUD、隐私代理、MCP 共用 `FirewallEngine`。`smart` = 词库 + L1 + 高置信 L2；`strict` = 仅词库/确定性规则。项目级加密库走 `WorkspaceStore`，`__ephemeral__` 临时会话走内存 `EphemeralSessionStore`（退出/焚毁即清）。
- **管线编排**（`engine/maskdesk/pipeline.py`）：`MaskDeskPipeline` 负责文本/文件/批量 scan、apply、restore；`documents/` 覆盖 `docx`/`xlsx`/`pptx`/`pdf`/`ocr`/`text`，保留排版/公式并默认清理元数据；导出后由 `self_check.py` 做残留自检（原始 OOXML ZIP 全 XML/rels 穿透扫描、图片 OCR、PDF 元数据/链接/批注），输出 `_AI.md` 伴随文件与 `_脱敏体检单.md`。
- **映射与数值变换**：`models.py` 的 `EntityMapping` 维护 canonical + aliases 共享代号（`[类别_NN]`，可选 `_简称N` 后缀）；`transforms/masking.py` 最长优先单趟替换/还原；`transforms/numeric.py` 金额缩放与日期平移只作用于原始值、不动公式单元格；`firewall.restore` 故意不自动反算自由文本金额。
- **加密存储**（`security/crypto.py`、`storage/workspace.py`）：SQLite WAL；项目载荷与实体映射用 AES-256-GCM（带 AAD），密钥为本机随机密钥经 Windows DPAPI 保护或主密码派生；项目名在明文列仅存不透明占位符；不可解密的机器密钥库绝不被静默清空（隔离备份后重建）；支持加密词库导出/导入与 `VACUUM` 彻底擦除。
- **本地隐私网关与 MCP**（`engine/maskdesk/proxy/`）：`gateway.py` 仅监听回环（默认 `127.0.0.1:18765`），透传 OpenAI `/v1/chat/completions`、`/v1/responses`（含 `function_call` 与 `response.output_text.done`/`response.completed` 全量还原）、`/v1/embeddings` 与 Anthropic `/v1/messages`，GET 仅放行 `/v1/models*` 并拦截路径穿越，支持 `/p/<项目>/v1/*`（未找到显式 400）、`/u/<上游>/v1/*` 路由，SSE 流式返回实时还原；管理接口提供显式按需 `POST /api/gateway/test-upstream` 探针；**网关端口永远不挂载管理或明文还原接口**。`mcp_server.py` 提供沙箱化 `mask_read_file`（25 MB 上限）/`restore_write_file`/`mask_text`/`restore_text`（默认禁）/`list_projects`（默认匿名化）；`mcp_stdio.py` / `maskdesk-engine.exe --mcp-stdio` 为 stdio 宿主桥接同一网关。
- **前端结构**（`app/src/`）：`App.tsx` 为五页签主工作台（脱敏/还原/词库/隐私代理与 MCP/设置）；`components/` 含 `MaskWorkbench`、`QuickHudApp`、`ToastOverlayApp`、`PrivacyGatewayPanel`、`VaultGlossary`、`RestoreStudio`、`SettingsPanel`、`LocalModelManagerModal`、`VisualRedactionCanvas`；`main.tsx` 按 `?view=hud|toast` 切换窗口；`types/maskdesk.ts` 镜像后端 Pydantic 模型。

## 常用命令（均在仓库根目录执行）

环境要求：Windows 10/11 x64、Python 3.12（`uv`）、Node.js 20+（`pnpm`）、Rust（Tauri 2）。

```bash
# 依赖安装
uv sync --project engine --python 3.12 --extra dev --extra build
pnpm --dir app install

# 可选模型/运行时准备（NER 为 L2 所需；llama-server 可选；均写入 gitignore 目录）
uv run --project engine python engine/scripts/download_ner_model.py
uv run --project engine python engine/scripts/fetch_llama_server.py

# 测试与评测
uv run --project engine pytest engine/tests -v
uv run --project engine pytest engine/tests/test_v8_proxy_and_mcp.py -v   # 单文件
uv run --project engine pytest engine/tests -k firewall -v                # 按名称
uv run --project engine python engine/eval/run_eval.py

# 前端类型检查/构建/开发
pnpm --dir app exec tsc --noEmit
pnpm --dir app build
pnpm --dir app dev                    # Vite 127.0.0.1:1420，strictPort

# 桌面开发与打包
pnpm --dir app tauri dev
uv run --project engine python engine/scripts/build_sidecar.py
pnpm --dir app tauri build           # 目标 NSIS；先构建 sidecar 并将资源落盘到 app/src-tauri/resources/
cargo check --manifest-path app/src-tauri/Cargo.toml
```

- `cargo check` 需确保 `app/src-tauri/resources/{sidecar,models/ner_onnx,llama}` 目录存在（CI 会先创建）。
- `build_sidecar.py` 校验 Windows `DmlExecutionProvider`，用 PyInstaller 生成 `engine/dist/maskdesk-engine`，裁剪后复制到 `app/src-tauri/resources/{sidecar,models/ner_onnx,llama}`。
- 无 ESLint/Prettier 脚本，也无前端单测配置；`tsc --noEmit` / `pnpm --dir app build`、`pytest`、`cargo check` 是主要验证门禁。
- CI（`.github/workflows/release.yml`）在 `windows-latest` 执行 Python 测试、前端构建、Cargo check，并在 `v*` 标签产出 NSIS 安装包、便携 zip 与 `SHA256SUMS.txt`；NSIS 安装钩子注册 `.docx/.xlsx/.pptx/.pdf/.png/.jpg` 右键菜单（`--open-file "%1"`）。

## 调试与排障

- sidecar 启动失败：查看 `%APPDATA%\com.maskdesk.desktop\engine.log` 与 `get_engine_info` 返回的 `error`；确认 `uv` 在 PATH 中或已打包 `resources/sidecar/maskdesk-engine.exe`。
- 仅调试引擎：`uv run --project engine python -m maskdesk.api.server --host 127.0.0.1 --port 8765 --db <路径> --token <token>`（可选 `--model-dir`）；前端用 `VITE_ENGINE_URL` / `VITE_ENGINE_TOKEN` 连接。
- 托盘常驻模式下，后端空闲看门狗在 180 秒无重型任务后释放 OCR/PDF 缓存与工作集；改内存相关逻辑时勿破坏该机制。
- 运行时数据库为 `%APPDATA%\com.maskdesk.desktop\maskdesk_vault.db`（含 WAL/SHM），不要提交或将其暴露给 MCP 沙箱。

## 修改时必须遵守的安全与业务约束

- **默认 100% 离线**：产品运行期不得引入外联；仅模型下载/获取脚本按需联网。文档内容与映射表永不上传。
- **可逆脱敏不可破坏**：保持最长优先单趟替换、canonical/aliases 映射语义与 `restore_text` 精确还原；改动识别/替换后必须补测试并跑红队评测。
- **人机协同**：机器高召回预扫，人类终审；高置信项默认勾选但绝不锁死选择（保留全选/反选/加白/手动补漏）。
- **代理安全红线**：回环 `Host` 校验与跨站 `Origin` 拒绝；未知 POST 端点默认拒绝（403），禁止明文绕过脱敏；默认阻断未脱敏图片/文件多模态载荷；上游 API Key 仅内存转发且绝不写入审计/日志；网关不得引入管理或明文端点。
- **MCP 沙箱红线**：未配置授权目录一律拒绝；硬编码拒绝 `.ssh`/`.aws`/浏览器凭据/`.env`/私钥/密钥库与 MaskDesk 自身数据目录；拒绝控制字符与 NTFS 备用数据流（冒号路径）；禁止写可执行/脚本后缀（`.exe`/`.bat`/`.ps1`/`.py` 等）；`mcp_allow_restore_text` 与 `mcp_expose_project_names` 默认关闭。
- **导出安全**：绝不覆盖输入原文件（管线显式拒绝同路径）；默认剥离文档元数据；每次导出必须执行残留自检并暴露报告。
- **隐私红线（测试/注释/提交）**：严禁真实客户名称、真实证件号/账号、真实合同内容或本机绝对路径；样例必须完全虚构（校验码也须为构造值）。
- **数据兼容**：修改 `WorkspaceStore` 或 JSON 结构需保持已有用户库可读；不得在主密码/DPAPI 解密失败时静默重置或删除。
- **前后端契约**：后端 Pydantic 字段与 `app/src/types/maskdesk.ts` 保持同步；新增引擎接口须挂 `_verify_token`，新增网关路由须沿用协议白名单与脱敏/还原路径。路径处理需兼容 Windows 非 ASCII 与 `\\?\` 前缀；子进程避免弹出控制台窗口。
- **性能与内存**：保持 L2 懒加载与空闲释放（OCR/PDF 缓存/工作集 180 秒回收），避免冷启动常驻大内存；批量/异步任务须可取消。
- **生成物不入库**：`engine/.venv`、`engine/build`、`engine/dist`、`engine/models/ner_onnx`、`engine/bin/llama`、`app/node_modules`、`app/dist`、`app/src-tauri/target`、`app/src-tauri/resources/{sidecar,models,llama}` 已被 `.gitignore` 忽略，勿提交或手工覆盖模型/二进制。
