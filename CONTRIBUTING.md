# Contributing to MaskDesk

感谢关注并支持 **MaskDesk（净文脱敏工坊）**！为了保障所有用户的隐私安全与项目的长期可持续发展，提交 Issue 或 Pull Request 前请先阅读以下说明。

## 本地开发与验证

1. 环境要求：Windows 10/11 x64、Python 3.12（`uv`）、Node.js 20+（`pnpm`）、Rust 工具链（Tauri 2）。
2. 提交 PR 前请确保本地通过全量测试与类型检查：
   ```bash
   uv run --project engine pytest engine/tests -v
   pnpm --dir app build
   cargo check --manifest-path app/src-tauri/Cargo.toml
   ```
3. **隐私红线**：严禁在测试样例、注释、截图或提交记录中夹带任何真实客户名称、真实个人证件/账号、真实业务合同或本机绝对路径；所有测试数据必须使用完全虚构的样本。

## 安全漏洞反馈

如果您发现了可能导致敏感数据外泄、本地提权或越权访问的安全缺陷，请勿直接在公开 Issue 中披露利用细节，请通过 GitHub Security Advisories 私密上报，我们会优先响应修复。

## 开源协议与贡献者授权说明（License & CLA Boundary）

- 本仓库核心桌面端代码基于 **GNU Affero General Public License v3.0（AGPL-3.0）** 开源发布。
- 项目采用 **Open Core** 路线：个人单机核心能力持续开源免费；未来可能面向团队/企业场景提供独立商业授权或扩展模块。
- 在向本仓库提交非微小的代码 Pull Request 前，维护者可能会要求贡献者确认 **Contributor License Agreement（CLA）**，以便项目维护方在保留开源版本的同时，合法提供商业授权与多协议分发。如您暂不希望签署 CLA，欢迎通过 Issue 反馈需求、缺陷复现与设计建议。
