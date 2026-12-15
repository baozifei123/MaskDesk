# AGENTS.md

> **演进优先原则**：极简根宪章，**不是开发禁令**。用户要求扩展检测策略、界面或重构架构时直接推进；定位代码优先用 `codegraph_explore`（`.codegraph/` 已索引），详尽契约与排障按需查阅下方参考页。

## 项目定位

**MaskDesk（净文脱敏工坊）**：面向 AI 协作场景的 Windows 本地离线隐私防火墙（Python 3.12 FastAPI sidecar + Tauri 2 + React 19/TS + SQLite 加密库），提供可逆脱敏还原、文档/图片批量脱敏、剪贴板悬浮窗、本地隐私代理与沙箱化 MCP Server。

## 常用验证命令（uv + pnpm）

```bash
uv run --project engine pytest engine/tests -v           # Python 引擎单测（评测：engine/eval/run_eval.py）
pnpm --dir app exec tsc --noEmit && pnpm --dir app build # 前端类型检查与构建
cargo check --manifest-path app/src-tauri/Cargo.toml     # Rust 壳检查（需 resources 占位目录）
pnpm --dir app tauri dev                                 # 桌面开发（debug 自动跑实时 Python 源码）
uv run --project engine python engine/scripts/build_sidecar.py && pnpm --dir app tauri build
```

## 核心底线

1. **默认 100% 离线与零真实样本**：运行期不外联、文档与映射表永不上传；测试/注释/提交只使用虚构样例，不提交模型二进制或运行库。
2. **可逆脱敏与导出安全**：保持最长优先单趟替换与精确还原，L3 审计员只报风险不改原文；导出绝不覆写原文件、默认清元数据并执行残留自检。
3. **代理与 MCP 安全边界**：本地网关仅监听回环、未知 POST 默认 403、不挂载管理/明文端点；MCP 保持目录白名单与敏感路径/脚本后缀硬拦截。
4. **加密库与契约兼容**：不可解密的机器密钥库先隔离备份而非静默清空；前后端 Pydantic 与 `app/src/types/maskdesk.ts` 保持同步。

## 按需查阅

- Sidecar 启动链路、Tauri 事件、三层检测、加密存储、代理/MCP 细节与排障：[`docs/AGENT_REFERENCE.md`](docs/AGENT_REFERENCE.md)
- 架构说明与贡献条款：`docs/ARCHITECTURE.md`、`CONTRIBUTING.md`
