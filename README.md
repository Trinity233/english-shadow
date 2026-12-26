# English Shadow（影子跟读软件）

## 1. 项目名称与版本

| 项目 | 内容 |
|---|---|
| 项目名称 | English Shadow（影子跟读软件） |
| 当前版本 | **1.1.1** |
| 目标平台 | Windows 10 / 11 x64 |
| 应用标识 | `com.englishshadow.app` |
| 技术栈 | Tauri 2（Rust）+ React 19 + TypeScript + Zustand + Python AI sidecar + libmpv 0.42.0 |
| 一句话描述 | 本地优先的英语影子跟读桌面软件，基于 Tauri 2 + React 19 + libmpv，支持逐词高亮字幕、人声分离、跟读录音与视频导出 |
| 主题标签 | `english-learning` `shadowing` `language-learning` `esl` `desktop-app` `tauri` `rust` `react` `typescript` `libmpv` `ffmpeg` `whisper` `faster-whisper` `speech-separation` `subtitles` `audio-processing` `windows` `local-first` |
| 源码许可 | MIT（详见 `LICENSE`；第三方组件与模型许可详见 `THIRD_PARTY_NOTICES.md` 与 `licenses/`） |

版本标识在 `package.json`、`src-tauri/Cargo.toml`、`src-tauri/tauri.conf.json`、`scripts/build_installer.py`、`scripts/installer/EnglishShadow.nsi`、本文件及 `CHANGELOG.md` 中保持统一为 `1.1.1`。

## 2. 简介

English Shadow 是一款**本地优先**的英语影子跟读桌面软件，面向需要逐句听辨、跟读录音、字幕精修与视频导出练习的学习者。视频、字幕、录音与项目数据均保存在本机资料库，不上传用户音视频内容；仅在用户主动使用 AI 主题生成或下载模型时访问网络。

播放内核采用官方 LGPL 构建的 `libmpv-2.dll`（v0.42.0），通过 Win32 子窗口嵌入三栏工作区，直接解码原片（含 HEVC Main10、MKV），默认不触发全片转码；AI 能力由本地 Python sidecar 进程以 stdio NDJSON 协议提供，不监听网络端口。

## 3. 核心功能

- **三栏工作区与主题引擎**：左侧资料库 / 学习片段、中央 libmpv 播放器与多轨时间轴、右侧独立字幕区；分隔条可拖拽收起，布局自动保存；6 套 Design Token 内置主题，支持跟随系统与自定义主题。
- **字幕识别与编辑**：本地 faster-whisper 识别字幕与真实逐词时间戳；支持虚拟滚动、编辑文字与时间码、增删、搜索、撤销/重做、逐词高亮、SRT/VTT/JSON 导入导出；重新识别前二次确认并自动非破坏备份。
- **MKV 与外挂字幕管理**：MKV 原片直放；只读解析内嵌字幕流（文本字幕提取为 SRT/VTT/ASS 并登记独立轨道；PGS/VobSub/DVBSUB 图像字幕提取原始素材并可经 libmpv `sid` 原生显示）；同名外挂字幕白名单发现；轨道删除非破坏可撤销。
- **人声分离与音源管理**：BandIt v2 ONNX 分离原始人声与背景声，按区间生成独立版本目录、原子发布不覆盖；独立 worker 子进程隔离原生初始化，支持取消与历史版本切换；背景轨锁定保护。
- **学习片段与跟读录音**：`C` 键建立片段，点击片段音轨进入跟读模式（背景 + 原始人声或个人录音，严格互斥）；`V` 键带倒计时与提示音录音，生成多版本 48 kHz WAV，支持延迟校准、重命名、试听、软删恢复与导出。
- **视频导出（`Ctrl+M`）**：按片段组合混音，可选烧录字幕；不烧录时 `-c:v copy` 原画直拷；真实进度/ETA、取消、`.part.mp4` 校验后原子发布，绝不覆盖源视频。
- **项目管理与设置中心**：项目重命名、资料库统计与安全清理临时缓存、资料库位置非破坏切换；快捷键改键、外观、麦克风与系统静音检测、AI 模型下载与释放、存储管理。
- **AI Theme Studio**：OpenAI 兼容接口 BYOK 生成主题，API Key 仅存 Windows 凭据管理器（`EnglishShadow/ThemeStudio/APIKey`），不写入设置或日志；双层 JSON Schema 校验、真实组件预览、主题历史与 4 款离线本地预设。

## 4. 目录结构

```
english-shadow/
├── README.md                  项目说明（本文件）
├── CHANGELOG.md               版本更新记录
├── CONTRIBUTING.md            贡献指南
├── LICENSE                    源码许可（MIT）
├── THIRD_PARTY_NOTICES.md     第三方组件与模型许可声明
├── .gitignore                 忽略规则
├── index.html                 Vite 入口
├── package.json / package-lock.json
├── tsconfig.json / vite.config.ts
├── src/                       前端（React 19 + TypeScript + Zustand）
│   ├── components/            界面组件
│   ├── modules/               业务模块（播放、字幕、时间轴、分离、导出等）
│   ├── styles/                样式与令牌
│   ├── theme/                 主题引擎
│   ├── utils/                 通用工具
│   └── main.tsx / App.tsx 等
├── src-tauri/                 宿主后端（Rust / Tauri 2）
│   ├── src/                   Rust 命令、播放内核、音频与凭据管理
│   ├── capabilities/          Tauri 权限配置
│   ├── icons/                 应用图标
│   └── build.rs / Cargo.toml / Cargo.lock / tauri.conf.json
├── ai/                        Python AI sidecar、分离 worker 与单元测试
│   ├── requirements.txt       Python 运行依赖
│   ├── sidecar.py / asr_*.py / separation*.py / subtitle_parse.py / theme_llm_client.py / wav_io.py
│   ├── test_*.py              Python 测试
│   └── vendor/pysubs2/        内置字幕解析库（MIT）
├── design/                    设计令牌与默认快捷键表
├── schemas/                   主题与项目 JSON Schema
├── themes-builtin/            内置主题（.esh-theme.json）
├── scripts/                   构建、打包、安装程序与验收脚本
│   ├── build-msvc.bat / build-release-msvc.bat / cargo-test-msvc.bat / test-rust.bat
│   ├── build_installer.py / build_portable_package.py / verify_installer.py
│   ├── installer/EnglishShadow.nsi
│   ├── gen-builtin-themes.mjs / validate-themes.mjs
│   └── *.py / *.ps1           单元测试辅助与端到端验收脚本
├── prototypes/                两个 libmpv Win32 嵌入技术验证原型（仅源码与配置）
├── docs/                      产品任务书、架构与阶段研发报告（Markdown）
│   ├── libmpv-integration/    libmpv 使用说明、技术架构与迁移报告
│   ├── libmpv-research/       libmpv 嵌入、音频与部署研究
│   ├── mp4-compat-research/   MP4 编码兼容与打包研究
│   └── handover/              交接文档
└── licenses/                  第三方许可证与 libmpv / FFmpeg 来源说明
```

> 未纳入版本库：依赖目录、编译产物、Python 虚拟环境、AI 模型权重、音视频测试素材、验收截图/录音证据、个人备份与本地配置。

## 5. 运行环境与依赖

| 类别 | 要求 |
|---|---|
| 操作系统 | Windows 10 / 11 x64（WebView2 运行时） |
| Node.js | 20 LTS 及以上（含 npm） |
| Rust | 稳定版工具链 + MSVC（`x86_64-pc-windows-msvc`） |
| Windows SDK | 与 MSVC Build Tools 匹配；构建脚本默认 `10.0.26100.0`，可按本机修改 `SDKVER` |
| Python | 3.13 x64（AI sidecar 运行时，建议独立 venv） |
| FFmpeg / FFprobe | 需支持 libx264、`subtitles` 滤镜；路径可通过 `ES_FFMPEG_DIR` 指定 |
| libmpv | 官方 LGPL 构建 `libmpv-2.dll` v0.42.0（`-Dgpl=false`），固定 SHA-256 `94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4`；**不随仓库分发**，见 `licenses/LIBMPV-SOURCE-AND-LICENSE.txt` |

前端 npm 依赖见 `package.json`（React 19、@tauri-apps/api 2、zustand、ajv、lucide-react、vite、vitest、typescript）；Python 依赖见 `ai/requirements.txt`（faster-whisper 1.2.1、ctranslate2、av、onnxruntime-directml 1.24.4、numpy、huggingface-hub）。Rust 依赖与锁定版本见 `src-tauri/Cargo.toml` 与 `src-tauri/Cargo.lock`。

> 注意：`onnxruntime-directml` 与 `onnxruntime` 共用包目录，禁止同时安装。

## 6. 安装启动方式

### 6.1 准备依赖

```bash
# 1) 前端依赖
npm install

# 2) Python AI 运行时（Windows PowerShell / CMD）
python -m venv ai\venv
ai\venv\Scripts\python.exe -m pip install -r ai\requirements.txt -i https://mirrors.aliyun.com/pypi/simple/

# 3) 将官方 LGPL libmpv-2.dll 放在 EnglishShadow.exe 同级，
#    或开发期放入 .libmpv-runtime/official-lgpl-v0.42.0/（校验上述 SHA-256）
```

### 6.2 开发运行

```bash
npm run dev          # 启动 Vite 开发服务器（127.0.0.1:5173）
npm run tauri dev    # 启动 Tauri 桌面窗口
```

### 6.3 构建桌面程序

```bash
npm run build                       # TypeScript 检查 + 前端构建到 dist/
scripts\build-msvc.bat              # MSVC 环境下构建 debug exe
scripts\build-release-msvc.bat      # 构建 release exe（启用 tauri/custom-protocol）
```

产物为 `src-tauri/target/debug/english-shadow.exe` 或 `src-tauri/target/release/english-shadow.exe`。在无 GPU 加速初始化的受限环境可附加启动参数 `--webview-safe-mode`。

### 6.4 打包与安装程序

```bash
python scripts/build_portable_package.py --package --reuse-runtime
python scripts/build_installer.py --version 1.1.1
python scripts/verify_installer.py
```

NSIS 安装程序单用户安装至 `%LOCALAPPDATA%\Programs\EnglishShadow`，含桌面/开始菜单快捷方式与卸载入口；卸载仅删程序目录，保留资料库、模型与设置。**安装包与便携 zip 二进制不在本仓库中**，需按上述命令自行构建。

## 7. 配置方法

### 7.1 环境变量

| 变量 | 作用 |
|---|---|
| `ES_FFMPEG_DIR` | 指定 ffmpeg / ffprobe 所在目录 |
| `ES_AI_DIR` | 指定开发期 `ai/` 脚本与 venv 所在目录 |
| `ES_LIBMPV_DLL` | 可选：指定自定义 `libmpv-2.dll` 绝对路径（默认读取 exe 同级） |
| `ES_MODELS_DIR` | 模型缓存目录（默认 `%LOCALAPPDATA%\EnglishShadow\models`） |
| `HF_ENDPOINT` | 模型下载镜像；外部已设置时优先于应用默认镜像 |

### 7.2 应用内配置

- **资料库与设置**：默认资料库 `%LOCALAPPDATA%\EnglishShadow\Library`，模型缓存 `%LOCALAPPDATA%\EnglishShadow\models\`；可在「设置 → 文件与存储」非破坏切换资料库位置。
- **模型下载**：首次使用字幕识别或人声分离时通过应用内下载（Whisper 走镜像，BandIt 权重按 CC BY-SA 4.0 不随包分发，需下载或导入本地 `.onnx` 并校验 SHA-256）；设置页可切换模型下载源（hf-mirror / huggingface / 自定义 HTTPS 主机）。
- **快捷键与主题**：「设置 → 快捷键」点击改键并持久化；「设置 → 外观」切换内置主题、自定义主题或打开 AI Theme Studio。
- **麦克风**：「设置 → 麦克风」查看所选设备电平、系统静音与输入音量，执行测试录音与回放；跟读录音默认关闭 AEC（可手动开启）。
- **AI 主题服务密钥**：仅在 AI Theme Studio 配置，写入 Windows 凭据管理器，不落盘到配置文件。

### 7.3 测试脚本中的占位符

历史端到端验收脚本中的 `<USERPROFILE>` 与 `<WORKSPACE>` 是为去除个人路径而设置的占位符；如需在本机复跑，请按实际路径替换，并自备测试视频素材。

## 8. 验证方式

```bash
# 前端类型检查与单元测试
npm run build            # tsc --noEmit && vite build
npm run test:unit        # vitest run（78 项）

# Rust 单元测试（MSVC 环境封装脚本，离线）
scripts\cargo-test-msvc.bat          # 42 项
scripts\cargo-filter-test-msvc.bat

# Python 单元测试（AI 目录）
ai\venv\Scripts\python.exe -m unittest -v test_separation
ai\venv\Scripts\python.exe -m unittest -v test_model_download
ai\venv\Scripts\python.exe -m unittest -v test_subtitle_parse
ai\venv\Scripts\python.exe -m unittest -v test_task_lifecycle
ai\venv\Scripts\python.exe -m unittest -v test_theme_llm_client
ai\venv\Scripts\python.exe -m unittest -v test_sidecar
ai\venv\Scripts\python.exe -m unittest -v test_sidecar_separation

# 主题与素材辅助
npm run themes:check
python scripts/gen_mkv_fixtures.py

# 桌面端到端（需先关闭运行中的实例，按本机路径与素材配置后运行）
python scripts/e2e_stage7_and_clip_ui.py --tag <run-tag>
python scripts/e2e_mkv_subtitles.py
python scripts/verify_installer.py
```

仓库中的 `docs/` 保留了架构与阶段研发报告；原验收截图、音频及逐项证据日志因含本机路径与个人素材信息未纳入公开仓库。

## 9. 已知限制

1. **二进制运行时不随源码分发**：`libmpv-2.dll`、FFmpeg、Python venv、AI 模型权重均需按第 5、6 节准备；模型权重因许可原因（BandIt CC BY-SA 4.0）不得随包再分发。
2. **许可边界**：应用按 LGPL-3.0-or-later 方式使用官方 `-Dgpl=false` libmpv；若自行打包含 `libx264` 的 FFmpeg，需自行确认 GPL 再分发合规，详见 `THIRD_PARTY_NOTICES.md` 与 `licenses/`。
3. **未签名提示**：本地构建的 exe 未经代码签名，Windows SmartScreen 或杀毒软件可能提示「未知发布者」；正式分发建议 EV/OV 代码签名，不建议关闭系统防护。
4. **平台与构建环境**：仅针对 Windows x64 / MSVC 验证；`scripts/*.bat` 中的 `SDKVER` 与 VS BuildTools 路径需按本机调整。
5. **验收脚本需本机配置**：`scripts/` 与 `prototypes/` 中的部分脚本为开发期验收脚本，含 `<USERPROFILE>` / `<WORKSPACE>` 占位符和外部素材依赖，不能假定开箱即跑。
6. **功能边界**：图像字幕（PGS/VobSub/DVBSUB）仅原生显示与提取原始素材，OCR 转文字尚未实现；音源分离仍存在少量背景人声残留（B-01，待后续优化）。
7. **网络与隐私**：AI 主题生成会向用户所选服务商发送主题描述、设计令牌与 Schema（不含视频、录音、字幕或本地项目路径）；模型下载会访问所选镜像/官方源。

## 10. 更新记录

完整版本演进见 [`CHANGELOG.md`](CHANGELOG.md)。摘要：

- **1.1.1**（当前）：libmpv 0.42.0 核心播放架构稳定版；源码整理、路径脱敏与版本标识统一后首次公开托管。
- **1.1.0**：libmpv 集成迁移、Windows 嵌入与音频 A1 方案。
- **1.0.6**：MP4 多编码兼容与便携运行包修复。
- **1.0.0**：large-v3 下载链路修复与标准 Windows NSIS 安装程序。
- **0.7.0**：视频导出核心链路、组合混音与左侧学习片段 UI 收尾。
- **0.6.0**：项目管理、设置中心与 AI Theme Studio。
- **0.1.0 ~ 0.5.x**：架构设计、基础桌面软件、字幕系统、音源分离与播放交互迭代。

## 11. 贡献与许可

- 欢迎提交 Issue 与 Pull Request，规范见 [`CONTRIBUTING.md`](CONTRIBUTING.md)。提交前请运行第 8 节中的前端、Rust 与 Python 测试，并确保不包含个人路径、密钥、用户音视频资料或模型权重。
- 本项目源码采用 [MIT 许可](LICENSE)；随项目引用的第三方库、字体、模型与系统组件遵循各自许可，清单与署名见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) 及 `licenses/`。
