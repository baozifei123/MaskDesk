# MaskDesk（净文脱敏工坊）

面向 AI 协作场景的 Windows 本地离线隐私防火墙。

当你希望用 DeepSeek、ChatGPT、Claude、Kimi 等云端大模型处理合同、审计底稿、尽调资料或业务表格，又不希望把客户名称、人名、证件号、银行账号、联系方式或公章直接发往云端时，MaskDesk 在本机完成敏感信息替换与后续还原：

- **批量文档与图片脱敏**：支持 Word、Excel、PPT、PDF（含扫描件 OCR）、图片及手动框选公章/签名，保留原排版并自动清理元数据。
- **托盘常驻 + 全局剪贴板秒脱敏 / 秒还原**：在任意软件中 `Ctrl+C` 后按 `Ctrl+Shift+M` 呼出独立轻量悬浮窗（不打断当前窗口），按 `Enter` 即刻脱敏写回剪贴板并自动归还焦点；复制 AI 回复后按 `Ctrl+Shift+R` 静默还原并弹出无焦点提示条。
- **本机透明隐私代理（`127.0.0.1:18765`）**：兼容 OpenAI（`/v1/chat/completions`、`/v1/responses`）与 Anthropic（`/v1/messages`）双协议，出站自动按项目词典替换、SSE 流式返回时实时拼回原名，API Key 仅透传不落盘。
- **安全读写代理型 MCP Server**：为 Claude Code、Cursor、Cherry Studio 等 Agent 提供 `mask_read_file` 与 `restore_write_file`，原文留在本地磁盘不进云端上下文，写回磁盘时自动还原为真名成品。

所有识别、OCR、词库加密与映射均在本地完成，不向外部服务器上传文档内容或映射表。

---

## 下载与安装

前往 [Releases](https://github.com/baozifei123/MaskDesk/releases/latest) 下载最新版本（当前为 **`v0.8.0`**）：

- **标准安装包**：`MaskDesk_0.8.0_x64-setup.exe`（双击安装，开箱即用，无需配置 Python 环境）
- **免安装绿色便携版**：`MaskDesk_0.8.0_x64-portable.zip`（解压后直接运行 `MaskDesk.exe`）
- 每个版本均附带 `SHA256SUMS.txt` 校验值，且由本仓库 [GitHub Actions](.github/workflows/release.yml) 公开构建。

> Windows 首次运行未签名开源安装包时，SmartScreen 可能会弹出「Windows 已保护你的电脑」提示，点击「更多信息 → 仍要运行」即可。

---

## 核心用法

### 1. 高频剪贴板脱敏与还原（托盘常驻）

关闭主窗口默认最小化到系统托盘（随时可在「引擎与隐私」页改回关窗即退出，或通过托盘菜单彻底退出）；闲置 3 分钟后自动释放重型 OCR 与本地大模型内存。

- **脱敏发送**：在 Word / Excel / 微信 / 浏览器中复制文本 → 按 **`Ctrl+Shift+M`** → 顶部按 `Tab` 切换「⚡ 临时会话（用完即焚）」或具体客户项目 → 按 `Enter` 脱敏写回剪贴板并自动回到原软件，直接 `Ctrl+V` 粘贴给 AI。
- **一键还原**：复制 AI 回复 → 按 **`Ctrl+Shift+R`** → 右下角弹出 2 秒无焦点提示条显示 `[项目名] 已还原 N 处` → 直接 `Ctrl+V` 粘贴。
- **双档风控与防误杀**：支持「智能平衡（词库 + 强规则 + NER + 公共实体白名单，默认保留省市宏观语境）」与「精准词库（仅替换已确认词库与强规则，零误伤）」一键切换；在浮窗内点击词条右侧 `⊘` 可永久放行该词。
- **Excel 选区兼容**：从 Excel 复制区域时保留制表符结构，并可在浮窗按需勾选「缩放金额」进行单向趋势分析。

### 2. 文档与扫描件批量脱敏

| 类型 | 支持格式 | 导出方式 |
| --- | --- | --- |
| 文档与演示 | `.docx`、`.pptx`、`.txt`、`.md` | 保持原排版与表格，自动清理作者、修订记录等文档属性 |
| 表格 | `.xlsx`、`.csv` | 保留公式，支持按指定金额列等比例缩放、对日期整体平移 |
| PDF | 文本型 `.pdf`、扫描件 `.pdf` | 默认输出原排版 `.pdf`（物理销毁底层文字或覆盖扫描图像），也可转为 `.md` / `.txt` |
| 图片 | `.png`、`.jpg`、`.jpeg`、`.bmp`、`.webp` | 离线 OCR 定位文字脱敏；支持切换到「原图 / 红章框选」直接拉框销毁公章、签名与二维码 |

在左侧按客户建好独立项目后，拖入文件或整个文件夹即可走完「扫描 → 人工/本地 AI 复核 → 导出与残留自检 → 一键还原」闭环。同一项目下所有文件、剪贴板与代理共享同一套加密映射表。

### 3. 本机透明隐私代理（Cherry Studio / Cursor / Claude Code）

打开左侧 **「隐私代理 & MCP」** 页签，点击 **「一键启动本地隐私网关」**（默认关闭，仅监听 `127.0.0.1:18765`）：

1. 选择上游供应商预设（DeepSeek / OpenAI / Anthropic / OpenRouter / 硅基流动 / Kimi / 自定义中转站），客户端照常填写自己的 API Key。
2. 将客户端 Base URL 指向本地网关：
   - **OpenAI 协议客户端（Cherry Studio / Chatbox / Cursor）**：`http://127.0.0.1:18765/v1`（自动跟默认项目），或 `http://127.0.0.1:18765/p/<项目名>/v1` 固定绑定某个客户项目。
   - **Anthropic 协议客户端（Claude Code）**：将 `ANTHROPIC_BASE_URL` 设为 `http://127.0.0.1:18765/u/anthropic`。
3. 所有拦截替换与流式还原记录都会在 **「实时隐私拦截流水」** 中即时显示，发现误脱可直接点 `⊘` 永久放行。
4. 为防止未脱敏截图/PDF 直传泄露，代理**默认阻断图片与文件附件**，需先经 MaskDesk 脱敏，或按需在设置中显式放行。

### 4. 安全读写代理型 MCP Server

开启本地隐私网关后，先在「隐私代理 & MCP」页添加**授权工作目录白名单**，再复制页面提供的 MCP JSON 接入 Claude Code / Cursor / Cherry Studio：

```json
{
  "mcpServers": {
    "maskdesk": {
      "type": "http",
      "url": "http://127.0.0.1:18765/mcp"
    }
  }
}
```

仅支持 `stdio` 的宿主可使用 `maskdesk-engine.exe --mcp-stdio`（源码环境为 `uv run --project engine python -m maskdesk.mcp_stdio`）桥接至同一本机网关。

内置 5 个工具：`mask_read_file`、`restore_write_file`、`mask_text`、`restore_text`、`list_projects`。未授权目录默认全部拒绝，且硬编码禁止读取 `.ssh`、`.env`、密钥库与浏览器凭据，禁止写入 `.exe/.bat/.ps1/.py` 等可执行后缀。

---

## 本地模型说明（选配）

不配置任何大模型即可完整使用规则识别、内置中文 NER、离线 OCR、公章框选、剪贴板浮窗、本地代理与 MCP。如需在文档复核阶段启用「AI 智能复判」进一步剔除误报与纠偏边界，可在「本地模型」中复用本机 Ollama / LM Studio（支持直读 Ollama 磁盘 GGUF 权重），或使用内置 Vulkan GPU 加速的 `llama.cpp` 运行时下载/导入 `.gguf` 模型。

---

## 隐私与安全边界

- 映射表使用本机随机密钥 + AES-256-GCM 加密后写入 SQLite（`%APPDATA%\com.maskdesk.desktop\maskdesk_vault.db`），密钥默认受当前 Windows 账户 DPAPI 保护；「临时会话」仅存内存，退出或点击焚毁即清除。
- 本地代理端口与内部管理 API 完全隔离，校验回环 `Host` 并拒绝跨站浏览器 `Origin`；上游 API Key 仅内存透传，不落盘、不写入审计流水。
- 若系统或第三方输入法开启了云剪贴板同步，建议关闭后再使用高频剪贴板快捷键。
- 扫描件和图片中的特殊花体字、严重模糊或倾斜文字仍可能存在 OCR 漏检，重要文件对外发送前请结合原图预览抽查。

---

## 从源码构建（开发者）

环境要求：Windows 10/11 x64、Python 3.12（`uv`）、Node.js 20+（`pnpm`）、Rust 工具链（Tauri 2）。

```bash
# 1. 安装依赖
uv sync --project engine --python 3.12 --extra dev --extra build
pnpm --dir app install

# 2. 下载并量化离线中文 NER 模型（~98 MB）与 Windows Vulkan llama-server（可选）
uv run --project engine python engine/scripts/download_ner_model.py
uv run --project engine python engine/scripts/fetch_llama_server.py

# 3. 运行全量测试与红队评测
uv run --project engine pytest engine/tests -v
uv run --project engine python engine/eval/run_eval.py

# 4. 开发模式启动
pnpm --dir app tauri dev

# 5. 打包 Windows 安装包
uv run --project engine python engine/scripts/build_sidecar.py
pnpm --dir app tauri build
```

架构说明见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，贡献说明见 [CONTRIBUTING.md](CONTRIBUTING.md)。

---

## 开源协议

本项目基于 [GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE) 开源。核心依赖包括 PyMuPDF（AGPL-3.0）、RapidOCR（Apache-2.0）、llama.cpp（MIT）、ONNXRuntime（MIT）与 Tauri（MIT / Apache-2.0）。
