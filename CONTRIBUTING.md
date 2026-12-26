# 贡献指南（Contributing）

欢迎为 English Shadow 提交问题反馈、文档改进与代码贡献。

## 开发环境

请先阅读 `README.md` 第 5、6 节，准备好 Node.js 20+、Rust MSVC、Python 3.13、FFmpeg/FFprobe 与官方 LGPL `libmpv-2.dll`。

## 提交前检查

1. 前端：`npm run build` 与 `npm run test:unit` 全部通过。
2. Rust：`scripts\cargo-test-msvc.bat` 全部通过。
3. Python：在 `ai/venv` 中运行 `ai/` 下的 `test_*.py` 单元测试。
4. 主题资源：如修改 `themes-builtin/`，运行 `npm run themes:check`。
5. 不要在提交中包含：个人用户名或绝对路径、API Key / 令牌、用户视频/录音/字幕资料、模型权重、虚拟环境、构建产物、临时日志与截图证据。

## 提交与 PR 规范

- 分支命名建议使用 `feat/`、`fix/`、`docs/`、`refactor/`、`test/` 前缀。
- 提交信息简明描述变更内容与原因，例如 `fix: 校验模型下载源仅允许 HTTPS 主机`。
- Pull Request 请说明：变更目的、复现/验证步骤、测试结果、是否影响用户资料库格式或版本标识。
- 若修改行为涉及版本号，请同步更新 `package.json`、`src-tauri/Cargo.toml`、`src-tauri/tauri.conf.json`、`scripts/build_installer.py`、`scripts/installer/EnglishShadow.nsi`、`README.md` 与 `CHANGELOG.md`。

## 许可与第三方组件

提交代码即视为同意本项目源码按 MIT 许可发布；引入新的第三方依赖或二进制资源时，须在 `THIRD_PARTY_NOTICES.md` 补充名称、版本、许可与来源，并确认与本项目 LGPL/GPL 分发边界兼容。
