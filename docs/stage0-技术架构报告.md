# English Shadow — 阶段 0 报告：架构审查与基础设计

- 项目：English Shadow V2.0（本地化英语影子跟读 + AI 个性化界面定制）
- 阶段：阶段 0（架构审查与基础设计）
- 日期：2026-12-23
- 依据：《English Shadow 项目总开发任务书 V2.0》
- 结论：全新项目，从零搭建；3 项关键技术决策待确认（见第 12 节）

---

## 0. 结论摘要

1. **工作区为空**，没有任何既有代码，不存在"重写已有项目"的问题，按任务书选型从零搭建。
2. **本机无 NVIDIA GPU（AMD Radeon 780M 核显）** → 所有 AI 推理（字幕识别、人声分离）必须按 **纯 CPU** 设计，长视频耗时必须如实显示进度与剩余时间，不能承诺速度。
3. **当前 Windows 账户不是管理员，且未安装 MSVC / Visual Studio Build Tools** → 任务书优先推荐的 Tauri 2 缺少构建链，需要先做一次最小构建验证（或改用零编译器依赖的 Electron）。
4. **huggingface.co 在本机不可达**（实测超时），hf-mirror.com / ModelScope 可达 → 模型下载必须内置镜像策略，否则"模型按需下载"会直接失败。这是阶段 0 发现的最高优先级风险。
5. 阶段 0 已产出**框架无关**的基础设计文件（Design Token 体系、主题 JSON Schema、项目 JSON Schema、默认快捷键表），无论最终选 Tauri 还是 Electron 都能直接复用，不会白做。

---

## 1. 环境检查（实测结果）

### 1.1 仓库与项目现状

| 检查项 | 结果 |
|---|---|
| 工作区目录 | `<USERPROFILE>/WorkBuddy/2026-12-23-18-32-01`，**空目录** |
| 既有源码 / 配置 / 打包脚本 | 无 |
| Git 仓库 | 未初始化（Git 2.55.0 可用） |
| 结论 | **全新项目**，无历史功能可复用，按任务书第十六部分阶段 0 执行 |

### 1.2 系统与硬件

| 项 | 实测值 | 影响 |
|---|---|---|
| 操作系统 | Windows 11 家庭版 中文版 10.0.26300 | 目标系统 OK |
| CPU | 16 逻辑核心 | CPU 推理可行 |
| 内存 | 13.8 GB | 可跑 small/medium/large-v3(int8)；**禁止同时加载多个大模型** |
| GPU | AMD Radeon 780M（共享显存 2 GB），无 `nvidia-smi` | **无 CUDA 加速**，AI 全部走 CPU |
| 磁盘 | C 盘可用 84.5 GB | 满足模型 + 缓存 + 资料库（预留 20 GB） |

### 1.3 开发工具链

| 工具 | 状态 | 说明 |
|---|---|---|
| Node.js / npm | v22.23.4 / 10.9.9 | 前端构建可用 |
| Python | 3.13.14（WorkBuddy 自带便携版）+ WindowsApps 存根 | **不可作为产品运行时**，应用需自管 Python |
| Rust / Cargo | **未安装** | Tauri 必需 |
| MSVC / VS Build Tools | **未安装**（且当前账户非管理员） | Tauri 链接器必需 |
| FFmpeg / FFprobe | **未安装** | 需随应用分发 |
| .NET SDK | 未安装 | 本项目不需要 |
| WebView2 Runtime | **159.0.4402.78 已安装** | Tauri 运行时前提已满足 |
| winget | v1.30.320 | 可用于用户级安装 |
| Git | 2.55.0 | 可用 |

### 1.4 网络连通性（实测，直接决定下载方案）

| 源 | 结果 | 用途与对策 |
|---|---|---|
| registry.npmjs.org | 200 / 1.5s | 前端依赖正常 |
| pypi.org | 200 / **12.0s（慢）** | Python 依赖建议配国内镜像（清华/阿里） |
| github.com | 200 / **10.8s（慢）** | 工具链下载偏慢，需重试与断点 |
| **huggingface.co** | **超时不可达** | ⚠️ Whisper 模型默认下载源，必须走镜像 |
| hf-mirror.com | 200 / 2.4s | **作为 HuggingFace 镜像** |
| modelscope.cn | 200 / 0.7s | **作为第二镜像源** |
| dl.fbaipublicfiles.com | 根路径 403（具体文件待测） | Demucs 权重下载源，需实测 |
| static.rust-lang.org | 200 / 3.1s | Rust 工具链可下载 |

---

## 2. 技术选型

### 2.1 桌面框架（待确认，见第 12 节）

| 维度 | 方案 A：Tauri 2（任务书优先） | 方案 B：Electron |
|---|---|---|
| 安装包体积 | 约 10–20 MB | 约 90–120 MB |
| 运行时内存 | 更低（复用系统 WebView2） | 更高（自带完整 Chromium） |
| 构建依赖 | Rust 工具链 + 链接器（MSVC 需管理员；或 `x86_64-pc-windows-gnu` + `rust-mingw`，需实测） | **仅 Node/npm，零编译器** |
| 本机可行性 | 需先装 Rust 并做最小构建验证 | **立即可开工** |
| 视频播放 / 全屏 | WebView2 + 原生窗口全屏 | Chromium + 原生窗口全屏 |
| 录音（AudioWorklet） | 支持 | 支持 |
| 密钥安全存储 | `keyring`（Windows 凭据管理器）或 Stronghold | 内置 `safeStorage`（DPAPI） |
| Python sidecar 管理 | 支持（sidecar / 子进程 + stdio） | 支持（child_process + stdio） |
| 主题化能力 | 相同（都是 Web 前端 + CSS 变量） | 相同 |
| 打包安装包 | NSIS（安装向导/快捷方式/卸载） | electron-builder NSIS（同上） |
| 主要风险 | 构建链（非管理员 + 无 MSVC） | 体积与内存偏大 |

**建议路线**：先安装**用户级** Rust 工具链（无需管理员）并做一次 Tauri 2 最小构建验证；验证通过走 Tauri 2，失败则自动降级到 Electron。两条路线的前端（React + TypeScript）、Design Token、Schema、AI sidecar 完全共用，切换成本只落在宿主后端一层。

### 2.2 前端与 UI

| 项 | 选择 | 理由 |
|---|---|---|
| 框架 | React 19 + TypeScript + Vite | 任务书指定方向；类型安全利于长期维护 |
| 状态管理 | Zustand（轻量） | 避免 Redux 体量；模块级 store 便于解耦 |
| 样式 | **原生 CSS 变量（Design Token）+ CSS Modules** | 主题引擎必须能动态改写样式，重量级 UI 库（AntD/MUI）会与令牌体系冲突 |
| 组件 | 自建轻量组件 + 无样式原语（可选 Radix） | 保证所有主要组件都能被令牌驱动 |
| 图标 | 单一图标集（lucide-react） | 任务书要求图标风格统一 |
| 时间轴/波形 | **自研 Canvas 2D**（分层绘制 + peaks 缓存） | 第三方波形库难以接入令牌与多轨高亮语义 |
| 字幕列表 | 虚拟滚动 | 长视频字幕上千条时保持流畅 |

### 2.3 后端与数据存储

- 宿主后端（Tauri 为 Rust / Electron 为 Node）负责：文件操作、项目读写、sidecar 进程管理、密钥存取、导出编排。
- **本地数据用 JSON 文件，不引入 SQLite**（任务书允许"经过设计的项目 JSON 配置"）：
  - `project.json`（单项目状态，含稳定 ID + 相对路径）
  - `library.json`（资料库索引）
  - `settings.json`（设置，**不含任何密钥**）
  - `layout.json`（工作区布局，与主题分离）
  - `themes/*.esh-theme.json` + `themes-history.json`
- 所有写入采用**原子写**（写临时文件 + rename），避免断电/崩溃损坏项目。
- 理由：项目数据天然是"少量结构化 + 大量二进制素材"，JSON 可读、可备份、可手工修复；引入 SQLite 属于任务书原则 12 禁止的过度设计。

### 2.4 AI 独立进程（Python sidecar）

- **形态**：独立 Python 进程，主程序通过 **stdio 行分隔 JSON（JSON-RPC 风格）** 通信，**不监听任何网络端口**（避免端口冲突与本地安全面）。
- **能力**：任务提交、真实进度事件、取消（cancel token）、错误码、日志。
- **运行时管理**：使用 `uv`（单文件、用户级、无需管理员）自动安装 Python 3.11 + 创建隔离环境 + 按锁定版本装依赖；Python 3.11 生态兼容性最好（torch / ctranslate2 / onnxruntime 均有稳定 wheel）。
- **镜像策略**：PyPI 走清华/阿里镜像；模型走 hf-mirror.com → ModelScope 备选；下载失败给出明确提示与手动导入入口。

### 2.5 音视频处理（FFmpeg）

- 随应用分发静态构建的 `ffmpeg.exe` / `ffprobe.exe`（放在应用目录，不写系统 PATH）。
- **许可证处理（重要）**：
  - 默认导出采用**视频流直接复制（stream copy）+ 音频 AAC 编码** → 保留原始分辨率/帧率/画质，且**不需要 libx264（GPL）**。
  - 仅当用户勾选"烧录字幕"时才需要重编码视频，此时提供编码器选择并明确许可提示（libx264 为 GPL；可选 OpenH264 等）。
- 用途：读取媒体信息、提取原始音频 WAV、波形解码、导出合成。

### 2.6 语音识别选型

| 方案 | 许可 | 逐词时间戳 | CPU 表现 | 结论 |
|---|---|---|---|---|
| **faster-whisper**（CTranslate2） | 代码 MIT；Systran/faster-whisper-* 模型 MIT | 支持（`word_timestamps`，基于 cross-attention DTW） | int8 量化下 CPU 友好 | **默认选型** |
| WhisperX | MIT | 更精确（wav2vec2 强制对齐） | 需 torch + 额外模型，更重 | 备选（阶段 2 视效果决定） |
| sherpa-onnx（Whisper/Paraformer/SenseVoice） | Apache-2.0 | 部分模型支持 | 纯 ONNX，轻 | 无 torch 依赖的兜底路径 |
| openai-whisper（原版） | MIT | 支持 | 慢、依赖重 | 不选 |

- 模型档位：`tiny/base/small/medium/large-v3`，**按需下载、默认 small**（英语场景性价比最高），用户可在设置中切换。
- 逐词高亮：仅在模型返回可靠逐词时间戳时启用；不伪造时间戳。

### 2.7 音源分离选型（重点，任务书第六部分）

任务书要求"尽可能保留原始背景声 + 提取目标人物讲话声"，且**不得用声道分离/滤波冒充 AI 分离**。候选评估：

| 方案 | 类型 | 许可（需阶段 3 逐个核对权重文件） | 对白/背景适配 | 资源 | 结论 |
|---|---|---|---|---|---|
| **Demucs `htdemucs` / `htdemucs_ft`** | 音乐源分离（vocals / drums+bass+other） | 代码 MIT；htdemucs 权重随仓库 MIT 发布 | 对白通常进入 vocals；BGM 与音效进入 other/drums/bass → **背景声保留较完整**；不区分说话人 | 需 torch（CPU wheel 约 200 MB）+ 权重约 80 MB/个 | **默认候选** |
| `audio-separator`（UVR 内核）MDX-Net / VR / Roformer | ONNX / Torch | 代码 MIT；**多数模型权重为 CC BY-NC-SA（非商用）** | 有针对人声/对白微调的模型；ONNX CPU 友好 | onnxruntime 约 15 MB + 模型 60–300 MB | **可选引擎**（需明示非商用限制） |
| ClearerVoice-Studio（MossFormer2） | 语音增强 / 语音分离 | MIT（以仓库为准） | 偏去噪去混响；"背景 = 原音频 − 语音" 的残差方案质量待验证 | torch + 模型约 200 MB | 备选 |
| AudioSep | 文本条件分离 | MIT | 可按 "speech" / "music" 灵活查询 | CPU 上扩散模型**极慢** | 不作为默认 |
| Spleeter | 音乐分离 | MIT | 质量明显落后于 Demucs | 轻 | 不选 |

**决策**：
1. 通过 `VoiceSeparationService` 抽象支持多引擎，**默认引擎为 Demucs `htdemucs`**（MIT、可商用、CPU 可跑、背景声保留策略清晰）。
2. **阶段 3 必须用真实英语视频做 A/B 试听对比**（至少 htdemucs vs 一个 MDX-Net 对白模型），根据实测结果再定默认，不凭知名度定案。
3. 如实声明：**任何开源模型都无法 100% 分离**，电影音效/环境声可能被误分到人声轨；软件提供试听与导出前预览，由用户判断。
4. 分离输出：`original_voice.wav` + `background.wav`（背景 = 非人声各 stem 求和），**原始混合音频永久保留，绝不覆盖**。

### 2.8 录音与播放引擎

- **录音**：Web Audio API + `AudioWorklet` 采集 PCM → 直接落盘 WAV（避免 MediaRecorder 的 Opus 压缩与编码延迟），同时用 `AnalyserNode` 做输入电平表。
- **播放**：视频用 `<video>`；背景声 + 当前人声轨用 Web Audio（`AudioBufferSourceNode`，采样级调度）；以视频时间为主时钟，音频跟随，漂移校正。
- **防爆音**：轨道切换使用 5–20 ms 增益斜坡（gain ramp）过渡。
- **同步**：只做**手动录音延迟校准**（ms 参数），录音与回放使用同一参数；**不实现**自动延迟估算/自动波形对齐（任务书明确禁止过度扩展）。

### 2.9 密钥安全存储

- API Key **绝不**写入 `settings.json`、主题文件、前端代码或日志。
- 存储位置：Windows 凭据管理器（Tauri: `keyring` crate / Stronghold；Electron: `safeStorage` DPAPI 加密）。
- 支持：修改、删除、连接测试；日志只打印脱敏片段（如 `sk-****abcd`）。
- AI 请求**仅在用户主动使用 AI 主题功能时**发出。

### 2.10 明确不引入（避免过度设计）

账号体系、在线主题市场/服务器、自动音画同步算法、断点续算体系、循环播放功能、自动延迟估算、重量级 UI 组件库、SQLite、内置大模型。

---

## 3. 目录结构

### 3.1 源码项目

```
english-shadow/
├── README.md
├── package.json
├── docs/
│   ├── stage0-技术架构报告.md          ← 本文件
│   ├── 阶段报告/                        ← 后续每阶段报告
│   └── 素材与许可清单.md                ← 模型/工具许可证核对表
├── schemas/                             ← 阶段 0 产出（框架无关）
│   ├── esh-theme.schema.json
│   └── project.schema.json
├── design/                              ← 阶段 0 产出（框架无关）
│   ├── tokens.default.json
│   ├── tokens.css
│   └── shortcuts.default.json
├── src/                                 ← 前端（React + TS）
│   ├── main.tsx
│   ├── app/                             工作区与路由
│   ├── components/                      通用组件（全部接入令牌）
│   ├── modules/                         16 个核心模块的前端侧
│   ├── styles/                          tokens.css + 模块样式
│   └── types/
├── src-tauri/  或  electron/            ← 宿主后端（取决于确认结果）
├── ai-worker/                           ← Python 独立进程
│   ├── es_worker/
│   │   ├── __main__.py                  stdio JSON-RPC 入口
│   │   ├── rpc.py
│   │   ├── models.py                    模型下载/校验/释放（镜像策略）
│   │   └── tasks/                       transcribe / separate / waveform / export
│   ├── pyproject.toml
│   └── requirements.lock
├── scripts/
│   ├── bootstrap-runtime.mjs            uv 安装 Python + 依赖
│   ├── fetch-ffmpeg.mjs
│   └── package.mjs
└── packaging/
    └── nsis/                            安装包脚本（向导/快捷方式/卸载）
```

### 3.2 运行时数据（用户数据目录，非安装目录）

```
%LOCALAPPDATA%\EnglishShadow\
├── Library\                             ← 资料库（可在设置中改位置）
│   ├── Video_001\
│   │   ├── source\        original_video.mp4 / original_audio.wav
│   │   ├── subtitles\     subtitles.srt / subtitles.vtt
│   │   ├── audio\         background.wav / original_voice.wav / waveform_cache\
│   │   ├── recordings\    clip_001\recording_01.wav ...
│   │   ├── exports\
│   │   └── project.json
│   └── Video_002\
├── library.json
├── settings.json                        ← 不含密钥
├── layout.json                          ← 布局（与主题分离）
├── themes\                              ← 用户主题 *.esh-theme.json
├── themes-history.json
├── models\                              ← AI 模型缓存（按需下载）
├── runtime\python\                      ← uv 管理的 Python + 依赖
├── cache\                               ← 临时缓存（可安全清理）
└── logs\
```

---

## 4. 核心模块清单

| 模块 | 运行位置 | 输入 | 输出 | 职责要点 |
|---|---|---|---|---|
| VideoEngine | 前端 + 宿主 | 视频路径 | 播放状态、时长、帧率 | 播放/暂停/全屏/跳转、保持原始宽高比、真正的窗口全屏 |
| TimelineEngine | 前端（Canvas） | 轨道与片段数据、播放位置 | 渲染结果、交互事件 | 多轨波形、播放头、片段高亮、边界拖拽、时间码定位 |
| AudioEngine | 前端（Web Audio） | 轨道文件、增益 | 混音输出 | 背景声常驻 + 人声轨互斥、增益斜坡防爆音、漂移校正 |
| VoiceSeparationService | Python | 原始音频 WAV | background.wav / original_voice.wav + 进度 | AI 分离、引擎可替换、异常即终止并保护原始素材 |
| SpeechRecognitionService | Python | 音频、语言、模型 | 字幕 cues（含可选逐词时间戳）+ 进度 | 本地识别、模型按需加载与释放、离线可用 |
| RecordingService | 前端 + 宿主 | 麦克风设备、延迟参数 | recording_NN.wav | AudioWorklet 采 PCM、5 秒倒计时、提前停止、多版本不覆盖 |
| SubtitleManager | 前端 + 宿主 | cues | SRT/VTT、编辑事件 | 增删改、时间调整、搜索、自动滚动、点击定位、自动保存 |
| ProjectManager | 宿主 | 项目操作 | project.json / library.json | 创建/打开/重命名/删除、原子写、稳定 ID、恢复上次状态 |
| ShortcutManager | 前端 | 按键事件、配置 | 动作派发 | 作用域、输入框屏蔽、长按判定、冲突检测、改后立即生效 |
| SettingsManager | 宿主 + 前端 | 设置项 | settings.json | 分类设置、即时生效、默认值恢复 |
| ThemeEngine | 前端 | 主题 JSON | CSS 变量注入 | 加载/校验/应用/预览/回滚；**只改令牌，绝不执行代码** |
| AIThemeStudio | 前端 + 宿主 | 自然语言描述、当前令牌 | .esh-theme.json | 生成→本地校验→预览→确认应用→历史与恢复 |
| AIProviderAdapter | 宿主 | Provider 配置、密钥 | 结构化主题数据 | OpenAI 兼容接口、超时/取消、响应解析、错误分类 |
| FileStorageManager | 宿主 | 路径操作 | 文件结果 | 资料库目录、相对路径解析、临时缓存、磁盘空间检查 |
| ExportEngine | 宿主 + FFmpeg | 画面 + 背景声 + 选定人声 | 导出视频 | 按片段替换人声、不重复叠加、真实进度/ETA、可取消 |
| TaskRunner（补充） | 宿主 + 前端 | 任务请求 | 进度/ETA/取消 | 统一耗时任务体系（骨架屏、微光、剩余时间估算） |
| WaveformService（补充） | Python + 前端 | 音频文件 | peaks 缓存 | 真实波形生成、多级 LOD、缓存复用 |

**隔离原则**：AI 推理与音视频重处理全部在 Python / FFmpeg 独立进程，**永不阻塞 UI 线程**；前端只接收进度事件。

---

## 5. Design Token 体系（阶段 0 必须建立）

### 5.1 令牌分层与落地方式

```
tokens.default.json  ──►  ThemeEngine  ──►  CSS 自定义属性（--es-*）  ──►  所有组件
        ▲                      ▲
        │                      └── 主题文件 .esh-theme.json（经校验后）
        └── 内置主题（浅色/深色/多套配色）
```

- **所有主要样式必须来自令牌**，禁止在组件里写死颜色/字号/圆角/阴影。
- 令牌命名：JSON 中用 camelCase（如 `appBackground`），CSS 中映射为 `--es-color-app-background`。
- 主题应用 = 一次性改写 `documentElement` 上的 CSS 变量；**无需重新编译程序**。
- **预览**：在隔离作用域（预览容器 / `data-es-preview` 属性）内注入变量，不落盘、不影响真实项目数据。
- **布局与主题分离**：`layout.json` 存用户自行调整的面板尺寸；主题中的布局令牌/预设**必须先预览并经用户确认**才写入布局。

### 5.2 令牌清单（完整覆盖任务书第十三部分）

| 分组 | 令牌 |
|---|---|
| 颜色 | appBackground、panelBackground、secondaryBackground、primaryText、secondaryText、borderColor、accentColor、successColor、warningColor、errorColor、waveformColors{background, backgroundTrack, originalVoice, recording, playhead, clipHighlight, gridLine, selectedTrack} |
| 字体 | fontFamily（**枚举，禁止远程字体 URL**）、fontSize（small/medium/large）、fontWeight（regular/medium/semibold）、lineHeight（1.2–2.0）、letterSpacing（tight/normal/wide） |
| 组件 | buttonStyle、inputStyle、menuStyle、cardStyle、borderRadius、shadowStyle、panelStyle |
| 布局 | leftPanelWidth、rightPanelWidth、timelineHeight、panelSpacing、contentSpacing（均为受限像素范围） |
| 业务区域 | videoPlayerStyle、timelineStyle、audioTrackHeight、waveformStyle、subtitleStyle、subtitleHighlight、countdownStyle |

> 安全要点：`fontFamily` 只允许本地字体栈枚举，**禁止 `@font-face` 远程地址**，杜绝主题文件触发外部资源加载。

### 5.3 主题文件格式与校验管线

文件：`*.esh-theme.json`，完整 Schema 见 `schemas/esh-theme.schema.json`。

**导入/生成后的本地校验（8 步，全部由软件本地执行，不依赖大模型自约束）**：

1. 文件大小检查（≤ 256 KB）
2. JSON 解析（拒绝注释、尾逗号、非 UTF-8）
3. JSON Schema 校验（`additionalProperties: false`）
4. 字段白名单校验（未知字段 → **拒绝并明确列出键名**）
5. 颜色格式校验（仅 `#RGB` / `#RRGGBB` / `#RRGGBBAA`）
6. 数值范围校验（像素/透明度/行高等边界）
7. 枚举值校验（样式风格类令牌）
8. 版本兼容校验（`schemaVersion` 必须为 1；未知版本拒绝并提示）

补充：**显式危险键扫描**（`script`、`html`、`js`、`eval`、`command`、`path`、`url`、`import` 等）——Schema 层面本就不存在此类字段，扫描用于给出更明确的拒绝原因。

处理策略：
- **外部导入主题** → 未知字段一律**拒绝**并提示。
- **AI 生成主题** → 严格校验失败时，允许自动执行一次"仅保留白名单字段"修复并明确提示用户（不静默通过）。

---

## 6. 核心数据结构

### 6.1 `project.json`（完整 Schema 见 `schemas/project.schema.json`）

```jsonc
{
  "format": "english-shadow-project",
  "schemaVersion": 1,
  "projectId": "prj_7f3a9c1e",          // 稳定 ID，文件夹改名不变
  "displayName": "Video_001",
  "createdAt": "2026-12-23T10:00:00Z",
  "updatedAt": "2026-12-23T10:12:00Z",
  "source": {
    "video": { "relPath": "source/original_video.mp4", "durationSec": 312.4,
               "width": 1920, "height": 1080, "fps": 23.976,
               "videoCodec": "h264", "audioCodec": "aac",
               "audioSampleRate": 48000, "audioChannels": 2, "sizeBytes": 123456789 },
    "audio": { "relPath": "source/original_audio.wav", "sampleRate": 48000, "channels": 2 }
  },
  "subtitles": {
    "srt": "subtitles/subtitles.srt", "vtt": "subtitles/subtitles.vtt",
    "language": "en", "engine": "faster-whisper", "model": "small",
    "generatedAt": "...", "edited": true, "cueCount": 128, "wordTimestamps": true
  },
  "separation": {
    "status": "done",                    // none | running | done | failed
    "engine": "demucs", "model": "htdemucs", "completedAt": "...",
    "background": { "relPath": "audio/background.wav" },
    "voice": { "relPath": "audio/original_voice.wav" }
  },
  "clips": [
    {
      "clipId": "clip_01", "startSec": 12.5, "endSec": 20.0, "label": "片段 1",
      "activeRecordingId": "rec_02",
      "voiceGroupDeleted": false,          // 非破坏删除标记
      "recordings": [
        { "recordingId": "rec_01", "relPath": "recordings/clip_01/recording_01.wav",
          "createdAt": "...", "durationSec": 7.5, "delayMs": 0, "deletedAt": null },
        { "recordingId": "rec_02", "relPath": "recordings/clip_01/recording_02.wav",
          "createdAt": "...", "durationSec": 7.4, "delayMs": 0, "deletedAt": null }
      ]
    }
  ],
  "tracks": [
    { "trackId": "trk_bg", "kind": "background", "relPath": "audio/background.wav", "gainDb": 0, "locked": true },
    { "trackId": "trk_voice", "kind": "originalVoice", "relPath": "audio/original_voice.wav", "gainDb": 0, "locked": false }
  ],
  "ui": { "lastPlayheadSec": 33.2, "selectedClipId": "clip_01",
          "selectedTrackId": "trk_voice", "activeVoice": "rec_02" },
  "aiState": { "subtitleTask": { "status": "done" }, "separationTask": { "status": "done" } }
}
```

### 6.2 关键设计约束

- **稳定 ID + 相对路径**：`projectId` / `clipId` / `recordingId` 一经生成不再变化；文件引用一律相对项目根，**不依赖绝对路径**。
- **原始素材保护**：`source/` 永不覆盖、永不删除；分离结果与录音写入独立目录。
- **非破坏删除**：Delete 先改引用与标记（`voiceGroupDeleted` / `deletedAt`），物理文件保留；撤销 = 恢复引用。
- **重启恢复**：`ui` + `clips` + `tracks` + `subtitles` + `separation` 完整还原；已完成的识别/分离**不重复执行**（依据状态标记 + 产物存在性校验）。

### 6.3 撤销/重做模型

- 统一命令栈（Command 模式），**片段编辑与素材删除必须纳入同一历史**。
- 覆盖：片段起点/终点设置、边界调整、片段删除与恢复、素材组删除与恢复、（阶段 2 起）字幕编辑。
- 栈为运行期内存结构；项目落盘只保存最终状态。

### 6.4 其他配置文件

| 文件 | 内容 |
|---|---|
| `library.json` | 资料库索引：projectId、文件夹名、相对路径、显示名、最后打开时间、排序 |
| `settings.json` | 外观、音频、AI、存储、快捷键自定义；**绝不含密钥** |
| `layout.json` | 左/右栏宽度、时间轴高度、折叠状态、播放区与时间轴比例 |
| `themes-history.json` | 主题应用历史（用于"恢复上一主题"） |

---

## 7. 快捷键架构

默认表见 `design/shortcuts.default.json`。架构要点：

1. **动作 ID 化**：所有快捷键绑定到 `actionId`（如 `clip.mark`、`record.start`），UI 与逻辑只认动作，不认按键。
2. **作用域（scope）**：`global` / `player` / `editor`；文字输入组件聚焦时**自动屏蔽冲突的播放器快捷键**。
3. **长按判定**：方向键长按以 **300 ms** 为初始阈值（可后续按体验微调），松开立即恢复原速。
4. **冲突检测**：同一作用域内按键组合重复 → 提示并阻止保存。
5. **改后立即生效**：修改即重建绑定表，无需重启。
6. **C 键状态机**：第 1 次=起点，第 2 次=终点（必须 > 起点），第 3 次=重新开始；每一步都进撤销历史。
7. **鼠标与键盘同一逻辑**：点击音轨与 `Ctrl+↑/↓` 切换调用同一播放函数。

---

## 8. 文件管理与存储设计

| 主题 | 设计 |
|---|---|
| 导入视频 | 复制到新项目 `source/`（**不移动、不删除、不覆盖**原文件）→ 读取媒体信息 → 建 `project.json` → 自动启动字幕任务 |
| 资料库位置 | 默认 `%LOCALAPPDATA%\EnglishShadow\Library`；可在设置中修改、打开目录、查看磁盘空间 |
| 项目重命名 | 右键或直接编辑；只改文件夹名与 `displayName`，**projectId 与内部相对路径不变**；同名文件夹禁止覆盖；完成后刷新目录树 |
| 缓存管理 | `cache/` 与 `waveform_cache/` 标记为"可安全清理"，清理前提示并列出占用 |
| 临时文件 | 统一放 `cache/tmp`，任务结束清理；异常中断残留可一键清理 |
| 路径安全 | 全部走 UTF-8 路径 API；支持中文与长路径；不向项目目录外写入 |

---

## 9. AI 适配接口设计

### 9.1 Provider Adapter（模块化）

```ts
interface AIProviderAdapter {
  id: string;                       // "openai-compatible" | 后续扩展
  displayName: string;
  validateConfig(cfg: ProviderConfig): ValidationResult;
  testConnection(cfg: ProviderConfig, apiKey: string, signal?: AbortSignal): Promise<TestResult>;
  generateTheme(req: ThemeGenerationRequest, cfg: ProviderConfig,
                apiKey: string, signal?: AbortSignal): Promise<ThemeGenerationResult>;
}
```

- 首期实现 **OpenAI 兼容接口**（自定义 Endpoint + 模型名），确保用户可接入任意兼容服务；不追求首版接入大量厂商。
- 错误分类：鉴权失败 / 超时 / 网络 / 限流 / 响应格式错误 / 被拒绝内容 —— 每类给出可读提示。
- 取消与超时：请求可取消；默认超时可配置。

### 9.2 主题生成请求契约

**发送给模型的内容（仅此三项）**：
1. 用户输入的主题描述；
2. 当前主题的设计令牌（必要部分）；
3. 软件支持的设计令牌与组件参数规范（Schema 摘要 + 枚举清单）。

**绝不发送**：视频、录音、字幕、项目文件、任何与外观无关的个人数据。UI 明确提示"将向 <服务商> 发送主题生成请求"。

**响应处理**：模型通常返回 JSON 文本（可能包在 ```json 代码块中）→ 本地提取 JSON → 本地组装 `.esh-theme.json` → 走 5.3 的 8 步校验 → 预览 → 用户确认 → 应用并自动保存原主题。解析失败最多自动重试一次（附"只输出 JSON"纠正提示），仍失败则报错，**不猜测、不放行**。

### 9.3 密钥安全

见 2.9。补充：日志与错误信息中的密钥一律脱敏；主题文件与导出的任何文件都不含密钥。

---

## 10. 技术风险与应对

| # | 风险 | 等级 | 应对 |
|---|---|---|---|
| 1 | **huggingface.co 不可达** → 模型下载失败 | 高 | 内置镜像链（hf-mirror → ModelScope）；设置中可配自定义源；提供"手动导入模型文件"入口 |
| 2 | **非管理员 + 无 MSVC** → Tauri 构建链不可用 | 高 | 先做最小构建验证；`x86_64-pc-windows-gnu` + rust-mingw 备选；失败降级 Electron |
| 3 | **无 NVIDIA GPU** → 识别/分离全部 CPU，长视频耗时 | 高 | 分块处理、真实进度 + 动态 ETA、后台任务、int8 量化、默认小模型；**不承诺速度** |
| 4 | **分离质量不完美**（对白/音效互相泄漏） | 高 | 阶段 3 真实视频 A/B 对比后定默认；引擎可替换；提供试听与导出前预览 |
| 5 | 内存 13.8 GB + 大模型 | 中 | 模型用完即释放；禁止同时加载多个大模型；默认 small/medium |
| 6 | PyPI / GitHub 慢 | 中 | 国内镜像 + 重试 + 离线安装脚本 |
| 7 | 多轨切换爆音 / 音画漂移 | 中 | Web Audio 统一时钟 + 增益斜坡 + 漂移校正；手动延迟校准 |
| 8 | 长视频内存与波形性能 | 中 | peaks 多级缓存、虚拟滚动、Canvas 分层、按需重绘 |
| 9 | 许可证（FFmpeg GPL 编码器、UVR 模型 NC） | 中 | 默认 stream copy + AAC；模型许可清单与提示；阶段 3 逐一核对权重 LICENSE |
| 10 | 麦克风权限 / 设备不可用 | 中 | 权限检测、明确提示、设备选择与电平显示 |
| 11 | 杀软误报 / 中文路径 / 长路径 | 中 | 代码签名建议、白名单说明、UTF-8 路径 API、长路径支持 |
| 12 | WebView2 版本较新（159）与 Tauri 兼容 | 低 | 阶段 1 实测；必要时随包携带固定版本 WebView2 |

---

## 11. 阶段 1 计划与验收

**阶段 1：基础桌面软件**

- 交付：桌面应用骨架、三栏工作区（可拖拽）、主题基础切换（浅/深 + 令牌驱动）、视频导入与项目创建、视频播放、真全屏、快捷键体系、时间轴基础结构。
- 验收标准（任务书）：**真实视频可导入、播放、暂停和切换项目**。
- 本阶段会附带：实际运行截图、测试日志、阶段报告。
- 前置依赖：第 12 节三项决策确认 + 构建链验证。

---

## 12. 需要你确认的决策（3 项）

1. **桌面框架路线**
   - (A) 先实测 Tauri 2（推荐）：我安装用户级 Rust 工具链做最小构建验证，成功走 Tauri，失败自动降级 Electron；
   - (B) 直接用 Electron：零编译器依赖、立刻开工，代价是安装包约 100 MB、内存占用更高；
   - (C) 直接用 Tauri 2，并由你以管理员身份安装 VS Build Tools。

2. **AI 模型与运行时策略**
   - (A) 按需下载（推荐）：安装包只含主程序，首次使用引导下载 Python 运行时与模型（走国内镜像）；
   - (B) 额外提供离线整合包：另做一个含运行时与模型的完整离线包（体积数 GB）。

3. **测试素材**
   - (A) 你提供真实英语视频（带对白 + 背景音乐），我用于阶段 2/3 实测；
   - (B) 我自备公开/合成测试素材，并在报告中标注来源。

---

## 13. 本阶段交付物

| 文件 | 说明 |
|---|---|
| `docs/stage0-技术架构报告.md` | 本报告 |
| `schemas/esh-theme.schema.json` | 主题文件 JSON Schema v1（严格、白名单、范围与枚举约束） |
| `schemas/project.schema.json` | 项目文件 JSON Schema v1（稳定 ID + 相对路径） |
| `design/tokens.default.json` | 默认浅色/深色设计令牌（覆盖任务书全部令牌项） |
| `design/tokens.css` | 令牌到 CSS 变量的映射（可直接引入前端） |
| `design/shortcuts.default.json` | 默认快捷键表（动作 ID + 作用域 + 长按阈值） |

以上均为**框架无关**产物，Tauri 与 Electron 两条路线共用。

---

## 14. 阶段 0 自检记录（实测，非声明）

**测试环境**：Windows 11 家庭版 10.0.26300 / Python 3.13.14 / jsonschema 4.26.0（Draft 2020-12）

**测试方法**：用 `jsonschema` 对本阶段产出的两个 Schema 做三向验证——① Schema 自身合法性；② 内置主题与示例项目能否通过；③ 恶意/越界/未知字段是否被拒绝。

| 用例 | 期望 | 实测结果 |
|---|---|---|
| `esh-theme.schema.json` 自身合法性 | 通过 | ✅ 通过 |
| 内置 light 主题 | 通过 | ✅ 通过 |
| 内置 dark 主题 | 通过 | ✅ 通过 |
| 非法颜色 `url(javascript:alert(1))` | 拒绝 | ✅ 拒绝（颜色正则不匹配） |
| 注入 `script` 字段 | 拒绝 | ✅ 拒绝（未知字段） |
| 未知版本 `schemaVersion=2` | 拒绝 | ✅ 拒绝（版本必须为 1） |
| 布局越界 `leftPanelWidth=9999` | 拒绝 | ✅ 拒绝（超出上限 560） |
| 非法枚举 `buttonStyle=neon` | 拒绝 | ✅ 拒绝（不在枚举内） |
| 远程字体 URL 注入 | 拒绝 | ✅ 拒绝（字体仅允许本地枚举） |
| 组件样式注入 `backgroundImage` | 拒绝 | ✅ 拒绝（不在白名单属性内） |
| 未知顶层字段 `layoutHack` | 拒绝 | ✅ 拒绝 |
| `project.schema.json` 自身合法性 | 通过 | ✅ 通过 |
| 完整示例 `project.json`（含三条轨道） | 通过 | ✅ 通过 |
| 背景声轨道 `locked=false` | 拒绝 | ✅ 拒绝（Schema 层强制锁定） |
| 背景声轨道缺少 `locked` | 拒绝 | ✅ 拒绝 |
| 录音轨道缺 `clipId` | 拒绝 | ✅ 拒绝 |
| 原声轨道缺 `relPath` | 拒绝 | ✅ 拒绝 |
| 绝对路径逃逸 `C:/Windows/...` | 拒绝 | ✅ 拒绝 |
| `..` 上跳 `../../evil.mp4` | 拒绝 | ✅ 拒绝 |
| 未知字段注入 `postInstall` | 拒绝 | ✅ 拒绝 |

**结论**：主题引擎的数据边界（不执行代码、不加载外部资源、不接受未知字段、不接受未知版本）与项目数据的路径安全、背景声锁定规则，已在**数据层**得到验证，不依赖大模型自我约束。

**未覆盖（属逻辑层，阶段 1+ 实现并测试）**：片段终点必须大于起点、撤销/重做历史完整性、非破坏删除的文件保留、布局变更需用户确认。

