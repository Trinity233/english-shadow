# English Shadow 项目技术交接文档（ENGLISH_SHADOW_HANDOFF）

- 生成日期：2026-12-26
- 交接性质：**项目状态梳理与上下文交接；未做新增功能开发、未改核心代码、未重新构建、未触碰用户数据**
- 依据：**实际代码仓库、配置文件、Git 历史、落盘测试证据 JSON/日志/截图、本机只读安装状态**；凡未实测或存在歧义处均显式标记
- 适用对象：未阅读此前对话的新 AI Agent

> **最重要的一句话**：此前已确定 libmpv 为核心播放引擎，且**该迁移已经不是"方案"或"部分代码"——它已在 v1.1.0 中完整集成并通过真实 Windows 桌面 A–E 全套验收，本机安装版也已升级至 1.1.0 并成功直放用户原失败项目 `Video_002`。** 下一阶段**不要重复做 libmpv 可行性研究或重新设计播放器**，应围绕本文第八节的剩余边界、未测项与真实用户场景问题推进。

---

## 0. 交接速查（30 秒版）

| 项目 | 实际状态（经核查） |
|---|---|
| Git 顶层仓库 | `<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01`（**不是** `english-shadow` 子目录） |
| 分支 / HEAD | `main` / `2e0ab23`（标签 `v1.1.0-libmpv`） |
| 当前软件版本 | **1.1.0**（`src-tauri/Cargo.toml`、`Cargo.lock`、`tauri.conf.json`、`scripts/build_installer.py` 一致；`package.json` 的 `0.1.0` 为历史前端包版本，未同步，非产品版本） |
| 正式安装包 | `dist-release/EnglishShadow-Setup-1.1.0-win64.exe`（169,727,601 B，SHA-256 `f78b7b673d989bdad3fece74762f6c89805fd227de888e751ebc41fcde96183d`） |
| 便携包 | `dist-portable/EnglishShadow-portable-win64.zip`（237,420,208 B，SHA-256 `7a1ac554ec7bfc26a6920edb90cd314e6889d4fef65f7dc78dee2a2d8652e76d`） |
| 本机已安装版 | `D:\Program Files\EnglishShadow`，注册表 `HKCU\...\Uninstall\EnglishShadow` 的 `DisplayVersion=1.1.0`，`libmpv-2.dll` SHA-256 `94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4` |
| 视频播放引擎 | **libmpv v0.42.0 官方 LGPL 构建（完整集成 + 真机 A–E 全过）**；HTML5 `<video>` 主链路已停用，DOM `<video>` 数为 0 |
| 最近一次真实运行结果 | 本机安装版 1.1.0 自动恢复打开用户 `Video_002`（54:25.353，HEVC Main10 AAC 6ch），`d3d11va` 硬解直放、715 条用户字幕逐词高亮、播放 3s 推进 3.003s、`WM_CLOSE` 1.0s 退出码 0 |
| 未提交修改 | 仅 3 个未跟踪文件：历史 `.miora` 两个（`01.miora`、`english-shadow/docs/stage7-evidence/after-D-multiple-recordings.miora`，**不要动**）与一个临时进度 JSON `english-shadow/docs/libmpv-migration-evidence/test-E-live-progress.json`；**无任何已跟踪文件的未提交改动** |
| 回滚点 | 标签 `v1.0.6-pre-libmpv` + 分支 `rollback/v1.0.6-html5-baseline`（提交 `40536df`） |

---

## 1. 产品定位及完整需求

**产品定位**：本地优先（Local-First）的 Windows 桌面英语影子跟读软件。核心工作流为「本地视频 → 字幕识别/导入与逐词高亮 → 人声/背景分离 → 选定学习片段 → 5 秒倒计时跟读录音 → 对比试听 → 片段/全片导出」，全部媒体处理在本机完成，不上传用户视频、录音或字幕。

### 1.1 核心功能与交互规则（以实际源码与 `README.md` 为准）

| 功能域 | 实际规则与入口 | 主要代码位置 |
|---|---|---|
| 本地视频管理 | 三栏工作区（左资料库/中播放器+时间轴/右字幕区）；分隔条可拖拽、侧栏可收起展开、布局持久化到 `layout.json`；导入后台复制并校验、FFprobe 探测，源视频只读 | `src/App.tsx`, `src/components/FileTree.tsx`, `src/components/Splitter.tsx`, `src-tauri/src/main.rs`, `src-tauri/src/media_compat.rs` |
| 字幕自动识别 | 本地 faster-whisper（Python sidecar，stdio NDJSON，不监听端口）生成真实逐词时间戳；任务进度非阻塞顶部横幅、可取消、结果按所属项目隔离；重新识别二次确认并先备份 | `ai/asr_worker.py`, `ai/asr_client.py`, `src-tauri/src/sidecar.rs`, `src/modules/subtitleTaskStore.ts`, `src/components/SubtitlePanel.tsx` |
| 外部字幕导入与多轨 | SRT/VTT/ASS/SSA/LRC/TXT；UTF-8/BOM/GBK/GB18030/UTF-16 按内容识别；`pysubs2 1.9.1`；导入冲突三选项；多轨独立切换/时间偏移/编辑/双语同显；轨道独立保存不污染 AI 轨 | `ai/subtitle_parse.py`, `ai/vendor/pysubs2/`, `src-tauri/src/subtitle_tracks.rs`, `src/modules/subtitleModel.ts`, `schemas/project.schema.json` |
| 字幕 UI 规则 | 右侧独立字幕区，虚拟滚动；真实 CSS `20px`、行高 `1.5`（时间戳小字号）；逐词高亮（基于真实词时间戳，带负字距补偿零布局跳动）；全量搜索；单击时间戳跳转、编辑/删除二次确认、`Ctrl+S` 与防抖自动保存 | `src/components/SubtitlePanel.tsx`, `src/styles/app.css`, `src/modules/subtitleHistory.ts` |
| AI 人声分离 | BandIt v2 Speech ONNX（DirectML 优先/CPU 回退），提取 48 kHz `audio/original_mix.wav`；分离输出 `original_voice.wav` + `background.wav`；按用户区间分离，每次原子发布到 `audio/separations/sep_<id>/`，历史版本可切换；独立 worker 子进程 + 取消看门狗 + Windows Job Object 防孤儿 | `src-tauri/src/separation.rs`, `ai/separation_worker.py`, `ai/separation.py`, `src/modules/separationStore.ts`, `src/components/SeparationPanel.tsx` |
| 背景声/原始人声/个人录音 | 三轨模型：背景轨锁定保护（不可删）；原始人声轨软删（`trk_voice` 标记 `deletedAt`，可撤销恢复）；个人录音每次生成独立 48 kHz WAV 版本 `Recording_01/02...`，支持试听、重命名、单独 WAV 导出、逐条 `delayMs` 延迟校准、已删版本一键恢复 | `src-tauri/src/clips.rs`, `src-tauri/src/store.rs`, `src/modules/recordingStore.ts`, `src/modules/audioEngine.ts` |
| 学习片段（`C` 键） | 第 1 次记起点、第 2 次设终点（须大于起点）建片段、第 3 次开启新一轮；支持时间码改起止、边界拖动、片段列表与「进入对应学习片段」；删除采用级联清理 + 非破坏撤销恢复 | `src-tauri/src/clips.rs`, `src/modules/clipStore.ts`, `src/components/ClipPanel.tsx`, `src/components/Timeline.tsx` |
| `V` 键五秒倒计时录音 | 5 秒圆形倒计时 + 每秒提示音（倒计时中再按 V 取消）→ 从片段起点同步播放背景声并开麦录音 → 到片段终点自动停止保存或再按 V 提前停止；录制中屏蔽原片人声轨与上一版录音轨防串音；结束后按 RMS 与有效发声帧占比判定有效录音 | `src-tauri/src/mic.rs`, `src/modules/recordingStore.ts`, `src/components/RecordingOverlay.tsx`, `src/modules/micModel.ts` |
| 全视频播放模式 / 片段跟读模式 | **全片模式**：libmpv 直接解码原片、播原始混合声、完整时间轴自由播放/暂停/精确 seek；**片段跟读**：libmpv `mute=true` 经后端确认后才放开 `bg`/`voice`/`rec` WAV 音量（严格互斥防双声），到终点自动暂停；退出片段恢复全片原声与当前位置 | `src/modules/mediaCompatStore.ts`, `src/modules/libmpvTransport.ts`, `src/modules/audioEngine.ts`, `src/modules/playModeModel.ts`, `src-tauri/src/mpv_player.rs` |
| 多轨音频切换 | FFprobe 读取多音轨列表，`ff-index → libmpv aid` 映射；UI 下拉或「编码详情」切换音轨**不重载文件、不丢播放位置**；5.1 默认下混 `stereo`，可切 `5.1`/`auto`；`Ctrl+↑/↓` 循环切换人声音轨（背景不参与） | `src-tauri/src/mpv_player.rs`（`mpv_set_aid_by_ffindex`）, `src/modules/mediaCompatStore.ts`, `src/modules/audioEngine.ts` |
| 视频及片段导出 | 支持片段导出（含当前激活外部字幕截取归零、SRT/VTT 独立输出与烧录）、全片导出、录音单独 WAV 导出；FFmpeg 独立子进程，进度解析、可取消，目标文件原子落盘 | `src-tauri/src/export7.rs`, `src/modules/exportStore.ts`, `src/modules/exportModel.ts`, `src/components/ExportModal.tsx` |
| AI Theme Studio | BYOK OpenAI 兼容接口（远端强制 `https://`，Key 只写 Windows 凭据管理器 `EnglishShadow/ThemeStudio/APIKey`，不写 `settings.json`/日志）；双层 JSON Schema + 字段白名单 + 危险内容校验；双栏真实组件切片预览；主题历史保留 30 个；4 款离线本地预设（明确标注非 AI 输出） | `src-tauri/src/theme_studio.rs`, `ai/theme_llm_client.py`, `src/modules/themeStudioModel.ts`, `src/components/AiThemeStudioModal.tsx`, `schemas/esh-theme.schema.json`, `themes-builtin/` |
| 快捷键管理 | 绑定到 `actionId` 而非物理键；`design/shortcuts.default.json` 默认表；改键立即生效并持久化到 `settings.shortcuts`，同 scope 冲突阻止保存；支持恢复默认；`editor` scope 在文本输入聚焦时屏蔽 | `design/shortcuts.default.json`, `src/modules/shortcutManager.ts`, `src/modules/shortcutModel.ts`, `src/components/ShortcutSettingsPanel.tsx` |
| UI 设计规范 | Design Token 驱动（`design/tokens.default.json` / `tokens.css`），6 个内置主题、浅色/深色/跟随系统；3 栏工作站布局；时间轴单行 36px 紧凑工具栏、10px 刻度、紧凑模式；字幕统一 20px | `src/styles/*.css`, `src/theme/themeEngine.ts`, `src/theme/builtinThemes.generated.ts`, `design/tokens.*`, `src/modules/layoutModel.ts` |
| 自动保存与撤销重做 | 项目 `project.json` 自动落盘；字幕编辑防抖自动保存 + `Ctrl+S`；统一撤销协调器按真实时间顺序跨「片段/字幕/音轨/延迟」域协调 `Ctrl+Z / Ctrl+Y`，切项目自动清空内存撤销栈防误撤 | `src-tauri/src/store.rs`, `src/modules/unifiedHistory.ts`, `src/modules/historyBridge.ts`, `src/modules/subtitleHistory.ts`, `src/store.ts` |
| 真正全屏与光标 | `F` / 全屏按钮进入，`Esc / F / F11` / 双击原生画面退出；全屏卸载左右面板/时间轴/控制条；统一光标状态机 2 秒静止隐藏、移动即显、暂停常显，同步驱动 WebView CSS 与原生视频 HWND 主线程 `SetCursor(NULL)` | `src/modules/cursorModel.ts`, `src/modules/cursorController.ts`, `src/modules/windowController.ts`, `src-tauri/src/mpv_player.rs`（`mpv_set_cursor_hidden`） |

---

## 2. 当前技术架构（按实际代码核查）

### 2.1 桌面框架与版本
- **Tauri `2.13.1`**（`src-tauri/Cargo.lock`）、`tauri-build 2.8.1`、`tauri-plugin-dialog 2.9.0`、`tauri-plugin-opener 2.7.3`、`windows 0.62.2`（`src-tauri/Cargo.toml`）。WebView2 使用系统内置 Edge WebView2。
- 应用标识 `com.englishshadow.app`，主窗口 `label="main"`，默认 1440×900，最小 1024×640，`dragDropEnabled=false`（`src-tauri/tauri.conf.json`）。
- 构建 cargo 时**必须带 `--features tauri/custom-protocol`**，否则 release 的自定义协议页面无法加载（历史已修复）。

### 2.2 前端技术
- React `19.0.0` / React DOM `19.0.0`、TypeScript `5.7.2`、Vite `6.0.5`、Zustand `5.0.2`、ajv `8.17.1`、lucide-react `0.468.0`、Vitest `2.1.8`（`package.json`）。
- 全局状态 `src/store.ts` + 领域 store（`src/modules/*Store.ts`）；播放器操作 `src/modules/playerController.ts`；libmpv 前端桥接 `src/modules/libmpvClient.ts`、`libmpvTransport.ts`、`playbackClock.ts`。

### 2.3 Rust 后端模块（`src-tauri/src/`）
`main.rs` 声明 18 个模块（另有 `media.rs` 未被 `mod` 引入，属历史文件）：
- `mpv_ffi.rs`（11 KB）：`LoadLibraryExW`（`LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR|DEFAULT_DIRS = 0x1100`）动态加载 `libmpv-2.dll`，纯 C ABI 函数指针；**不静态链接**，允许用户替换 DLL。
- `mpv_player.rs`（73 KB）：`MpvPlayerService` 完整实现 + 21 个 `mpv_*` Tauri commands（注册于 `main.rs`），主线程创建专用 `WS_CHILD|WS_CLIPSIBLINGS` 子 HWND、事件线程 50ms 读取 `time-pos` 约 20Hz 推送 `mpv://clock`、离散事件即时推送 `mpv://state`、音频路由 `generation/seq` 防乱序、模态框隐藏/恢复、光标控制、窗口跟随与退出清理。
- 其余：`clips.rs`、`export7.rs`、`media_compat.rs`、`recycle.rs`、`logging.rs`、`mic.rs`、`model.rs`、`separation.rs`、`sidecar.rs`、`storage5.rs`、`store.rs`、`theme_studio.rs`、`subtitle.rs`、`subtitle_tracks.rs`、`tasks.rs`、`waveform.rs`。

### 2.4 Python AI 处理模块
- 解释器：`english-shadow/ai/venv`（Python 3.13，随安装包/便携包带有 `ai/runtime-python`）。
- `ai/sidecar.py`：stdio NDJSON 长驻子进程，统一任务状态机；`ai/asr_worker.py` / `asr_client.py`（faster-whisper）；`ai/separation_worker.py` / `separation.py` / `separation_client.py`（BandIt v2 ONNX）；`ai/subtitle_parse.py`（外部字幕）；`ai/theme_llm_client.py`（主题 BYOK）；`ai/wav_io.py`；`ai/vendor/pysubs2-1.9.1`。
- 本地模型文件：
  - 仓库内 `english-shadow/ai/models/faster-whisper-small/`：`model.bin` **462 MB** + config/tokenizer/vocabulary；
  - 仓库内 `research/models/bandit-v2/bandit_v2_speech.onnx`：**80,780,627 B**（CC BY-SA 4.0，**不随安装包分发**，用户在分离面板下载/导入，SHA-256 校验）；
  - 用户缓存 `%LOCALAPPDATA%\EnglishShadow\models`：截至本次核查**仅有 `faster-whisper-small` 的 config/tokenizer/vocabulary 与 `.cache` 目录，无 `model.bin`，且无 `large-v3` 权重**。因此任何依赖 large-v3 应立即下载或明确报告未测，不能假设已就绪。

### 2.5 FFmpeg / FFprobe
- 开发目录 `.toolchain/ffmpeg/ffmpeg.exe`、`ffprobe.exe`；随包 `ffmpeg/` 目录（安装版位于 `D:\Program Files\EnglishShadow\ffmpeg\`）。
- `ffmpeg.exe`：`N-92722-gf22fcd4483`（`@ffmpeg-installer/win32-x64` 4.1.0，GPL-3.0-or-later）；
- `ffprobe.exe`：`2023-02-13-git-2296078397`（gyan.dev 5.1.0，GPL-3.0-or-later）。
- **只作为独立子进程**（音频抽取/波形峰值、元数据探测、按需兼容代理转码、视频/片段导出），主程序不链接 FFmpeg 库；GPL-3.0 声明见 `licenses/GPL-3.0.txt`、`licenses/FFMPEG-SOURCE-AND-BUILD.txt`、`THIRD_PARTY_NOTICES.md`。

### 2.6 数据库与项目文件结构
无传统数据库。**文件系统即数据库**：`%LOCALAPPDATA%\EnglishShadow\Library\library.json` 索引项目，每个项目目录含 `project.json`（schema 见 `schemas/project.schema.json`）、`source/original_video.mp4`、`audio/`（mix、stems、separations、recordings）、`subtitles/`（`current.json`、`parsed.json`、`*.srt`/`.vtt`、`original_*`、`backups/`、`revisions/`）、波形缓存 `audio/peaks`。项目内字幕多轨字段 `subtitleTracks`、`activeSubtitleTrackId`、`secondarySubtitleTrackId` 与 v1.0.5 报告完全一致（已核对代码与 schema）。

### 2.7 音频录制和播放引擎
- 录音：Windows Core Audio 端点（Rust `mic.rs` + WebRTC `getUserMedia`），48 kHz WAV 落盘；V 跟读默认关闭 AEC（保留 NS/AGC），设置页可切换原始采集模式与 AEC。
- 混音播放：`src/modules/audioEngine.ts` + HTML `<audio>` 元素仅用于 stem WAV（`bg`/`voice`/`rec`）**辅助轨**；主音轨不再由 HTML `<video>` 提供，而由 libmpv 单一链路提供。含防双声闸门（目标要求 libmpv 静音但后端未确认 `mute=true` 时，stem 音量立即强制为 0 且照常做漂移对齐，确认后再淡入）。
- 单一音频链路验证：测试 C 在系统音频会话层面实测片段跟读时 `libmpv` 主进程峰值 `0.0`、WebView stem 会话有声；全片模式只有 libmpv 主进程出声。

### 2.8 当前视频播放引擎（libmpv 状态判定）

**判定：已完成完整集成 + 已通过真实 Windows 测试（非"尚未开始/仅方案/仅部分代码"）。**

代码证据：
- `src-tauri/src/mpv_ffi.rs` + `mpv_player.rs` + `main.rs` 注册 21 个 `mpv_*` commands 与 `on_window_event` / `RunEvent::ExitRequested|Exit` 清理钩子；
- `src/modules/mediaCompatStore.ts:39` `USE_LIBMPV_ENGINE = true`，`:423` 起为原片直开分支（跳过缓存代理、跳过隐藏 `<video>` 探测、跳过自动全片转码），`:1084` 音轨切换不重载；
- `src/components/VideoPlayer.tsx` 不渲染 `<video>`，仅保留 `#es-mpv-native-stage` 原生子窗口矩形；`src/App.tsx:139` `getVideoElement: () => null`；
- 旧默认全片转码前置已停用；`beginProxyInternal` 手动代理备用保留，且代理生成后仍交给同一 libmpv 播放。

运行证据：
- `docs/libmpv-migration-evidence/test-A-results.json`（2/2）、`test-B-matrix-results.json`（44/44）、`test-C-summary.json`（17/17）、`test-D-summary.json`（5/5）、`test-E-results.json`（`passed=true`）、`perf-hw-sw-metrics.json`、`install-upgrade-verify.json`（8/8）、`portable-libmpv-verify.json`（4/4）、`local-machine-installed-upgrade.json`、`user-installed-Video002-subtitle-close-verify.json`。
- 独立原型代码在 `english-shadow/prototypes/mpv-hwnd-probe/`（HWND/wid）与 `mpv-d3d11-probe/`（D3D11 Render API），均 5 项硬门槛全过；前置可行性报告在 `docs/libmpv-integration/` 与 `docs/libmpv-research/`。

核心运行参数（`src-tauri/src/mpv_player.rs:923` 附近）：`vo=gpu`、`gpu-context=d3d11`、`hwdec=auto`、`hwdec-software-fallback=yes`、`demuxer-max-bytes=48MiB`、`input-default-bindings=no`、`input-vo-keyboard=no`、`osc=no`、`osd-level=0`、`cursor-autohide=no`（光标归应用统一状态机）、`ao` 留空（WASAPI）；`mpv_set_hwdec` 白名单仅 `auto`/`no`，明确拒绝 `auto-unsafe`。

---

## 3. 最新项目版本及报告

### 3.1 版本与构建状态
| 项 | 实际值 |
|---|---|
| 当前软件版本 | **1.1.0** |
| 最近一次正式构建版本 | 1.1.0 Release（`src-tauri/target/release/english-shadow.exe`，带 `tauri/custom-protocol`） |
| 最近一次安装包 | `dist-release/EnglishShadow-Setup-1.1.0-win64.exe`（见第 0 节哈希） |
| 最近一次便携包 | `dist-portable/EnglishShadow-portable-win64.zip`（见第 0 节哈希） |
| 官方 libmpv DLL | 固定 SHA-256 `94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4`（v0.42.0 非 GPL LGPL 构建，构建脚本会校验该值，运行期不锁哈希以符合 LGPL 第 4 条） |
| Git 分支 / 最新 Commit | `main` / `2e0ab23`（`release(libmpv): 交付 1.1.0 安装包/便携包验收证据与 18 节迁移与集成总报告`） |
| 标签 | `v1.1.0-libmpv`；历史 `v1.0.6-pre-libmpv`、`v1.0.5-subtitle-import`、`v1.0.6-mp4-compat` 等 |
| 未提交修改 | 仅 3 个未跟踪文件（见第 0 节），无已跟踪文件修改 |

### 3.2 最近一次测试报告与实际运行结果
- **总报告**：`english-shadow/docs/libmpv-integration/English Shadow libmpv 播放引擎迁移与集成报告.md`（18 节 + 附录 A 15 条验收标准逐条核对 + 附录 B 回归总表 + 附录 C 交付物哈希与可复现命令）。
- **其他正式文档**：同目录《English Shadow 使用说明（libmpv 版）.md》、《English Shadow 技术架构文档（libmpv 播放引擎）.md》、《libmpv 集成可行性报告.md》、《libmpv 集成可行性评估报告.md》；`docs/libmpv-research/` 下 4 份子代理研究报告。
- **最近一次实际运行**（2026-12-26 06:24–06:25，证据 `local-machine-installed-upgrade.json`、`user-installed-Video002-subtitle-close-verify.json`、`user-installed-1.1.0-Video002-real-subtitles.png`）：本机 `D:\Program Files\EnglishShadow` 已由 1.0.6 静默覆盖升级到 1.1.0；启动后自动恢复用户 `Video_002`（`prj_18f4926d6a99f814`，3265.353s），`d3d11va` 硬解直放、零代理、DOM `<video>`=0，播放 3s 时间推进 3.003s，右侧用户 715 条字幕（`5_English.srt`）高亮 `"I just want you to admit it."` 且词 `it` 高亮，`WM_CLOSE` 1.0s 退出码 0。
- **v1.0.5 外部字幕报告一致性核查**：`docs/English Shadow 外部字幕导入功能开发报告.md` 中记录的代码路径与数据结构**当前仍然存在且一致**：`ai/subtitle_parse.py`、`ai/vendor/pysubs2-1.9.1`（MIT）、`src-tauri/src/subtitle_tracks.rs`、`src/modules/subtitleModel.ts`、`src/components/SubtitlePanel.tsx`、`schemas/project.schema.json`，`SubtitleDoc`/`SubtitleCue`/`SubtitleTrack`（`trackId`, `source`, `format`, `originalRelPath`, `parsedRelPath`, `currentRelPath`, `offsetMs`, `cueCount`, `wordTimestamps`, `encoding`, `styleMeta` 等）、`subtitleTracks`/`activeSubtitleTrackId`/`secondarySubtitleTrackId` 字段均吻合。**重要边界**：该报告的 **25/25 E2E（`docs/subtitle-import-evidence/subtitle-import-e2e-results.json`）是在 v1.0.5 HTML5 `<video>` 主链路上跑的**；v1.1.0 切换为 libmpv 时间源后，已由测试 C（17/17）与本机 Video_002 实测覆盖字幕导入/切轨/高亮/跳转核心路径，但**未在 1.1.0 上完整重跑 v1.0.5 的 A–J 25 项全量**（涉及烧录导出/双语同显/项目隔离/冲突替换等细项），不可把 25/25 当作 1.1.0 的全量回归。

---

## 4. 已完成与未完成情况（功能状态表）

状态口径：**已完成**＝有代码且真机实测通过；**部分完成**＝代码存在但回归覆盖不全或存在明确边界；**未实现**＝无对应实现；**存在故障**＝当前会失败或已知错误。

| 功能名称 | 当前实现状态 | 对应代码模块 | 最近一次测试结果 | 已知问题 |
|---|---|---|---|---|
| 三栏工作区/分栏拖拽/侧栏收起/布局持久化 | **已完成** | `App.tsx`, `Splitter.tsx`, `layoutModel.ts`, `layout.json` | 测试 D 5/5（150% DPI 位置/尺寸误差 0px） | 全屏因 airspace 不显示顶条/侧栏（预期） |
| 本地视频导入/资料库管理/删除同步回收站 | **已完成** | `main.rs`, `recycle.rs`, `FileTree.tsx`, `storage5.rs` | v1.0.4 E2E `docs/stage7-fix3-evidence/libsync-wave-v104-results.json`；v1.1.0 测试 B/C 复用导入 | 无 |
| 字幕自动识别（faster-whisper）与词时间戳 | **已完成** | `ai/asr_worker.py`, `sidecar.rs`, `SubtitlePanel.tsx` | 测试 C TC2：真实 `small` ASR 13 条字幕/97 个真实词时间戳 | `large-v3` 权重本机未下载；耗时较长 |
| 外部字幕导入与多轨（v1.0.5） | **已完成，1.1.0 下部分回归** | `ai/subtitle_parse.py`, `subtitle_tracks.rs`, `SubtitlePanel.tsx` | 25/25（v1.0.5 基线）；1.1.0 测试 C TC3 + 用户真实 715 条字幕高亮通过 | A–J 全 25 项未在 1.1.0 重跑（见第 3.2 节） |
| AI 人声分离（BandIt v2 ONNX） | **已完成** | `separation.rs`, `separation_worker.py`, `SeparationPanel.tsx` | 测试 C TC4（52.73s 完成生成 bg/voice WAV） | 权重 CC BY-SA 4.0 不随包分发；切容器音轨后需按新音轨重新分离才更新 stems |
| 背景声/原始人声/个人录音管理与互斥播放 | **已完成** | `audioEngine.ts`, `clips.rs`, `recordingStore.ts`, `mpv_player.rs` | 测试 C 17/17（会话级防双声：主进程峰值 0、stem 有声） | 无 |
| 学习片段 `C` 键与级联删除/撤销 | **已完成** | `clips.rs`, `clipStore.ts`, `ClipPanel.tsx` | v1.0.4 修复验证 + 测试 C 物理 `C` [2.0, 6.01] 建段与越界回全片 | 无 |
| `V` 键 5 秒倒计时录音与延迟校准 | **已完成** | `mic.rs`, `RecordingOverlay.tsx`, `recordingStore.ts` | 测试 C 真实麦克风倒计时/录音/WAV 落盘/互斥播放；专项迭代 38/38 | 中文 IME 激活时字母键可能被截为拼音（Windows 层）；系统静音会中止录音并提示 |
| 全视频播放模式与片段跟读模式 | **已完成** | `mediaCompatStore.ts`, `libmpvTransport.ts`, `playerController.ts` | 测试 C 17/17（含长按快进 2x、暂停、退出恢复） | 无 |
| 多轨音频切换与 5.1 下混 | **已完成** | `mpv_player.rs`, `mediaCompatStore.ts`, `test-B` 矩阵 | 测试 B 44/44；测试 C UI 切 `aid` 1→3 不重载、位置不变；测试 A 5.1↔stereo | 切 `aid` 不改变已生成的 stem WAV 内容语义 |
| 视频/片段/字幕导出 | **已完成** | `export7.rs`, `exportStore.ts`, `ExportModal.tsx` | 测试 C 片段导出 4.046s + 全片导出 40.082s 经 FFprobe 校验；v1.0.5 烧录与字幕归零 | 无 |
| AI Theme Studio | **已完成** | `theme_studio.rs`, `theme_llm_client.py`, `AiThemeStudioModal.tsx` | 阶段 5/6 合并 65 项断言 + 补充测试通过 | 依赖 BYOK Key（仅写凭据管理器）；4 款本地预设非 AI 输出 |
| 快捷键管理与 UI 设计规范 | **已完成** | `shortcutManager.ts`, `design/shortcuts.default.json`, `src/styles/*` | 阶段 5/6 与专项迭代验证通过 | 中文 IME 候选窗字母键拦截（系统层） |
| 自动保存与统一撤销重做 | **已完成** | `store.rs`, `unifiedHistory.ts`, `historyBridge.ts`, `subtitleHistory.ts` | 阶段 5/6 跨域撤销顺序测试；v1.0.4 片段删除→Ctrl+Z→Ctrl+Y→重开 | 无 |
| libmpv 播放引擎迁移 | **已完成 + 真机全过** | `mpv_ffi.rs`, `mpv_player.rs`, `libmpvClient.ts`, `libmpvTransport.ts`, `playbackClock.ts`, `VideoPlayer.tsx` | 测试 A 2/2、B 44/44、C 17/17、D 5/5、E 全过、安装 8/8、便携 4/4 | 见第 8 节边界与风险 |
| 跨显示器 DPI 热切换 | **尚未验证** | `mpv_player.rs:compute_and_place` | 单屏 150% DPI 误差 0px；`WM_DPICHANGED` 未测 | 无第二台不同 DPI 显示器现场复测 |
| 合法 HE-AAC / DTS / TrueHD / MKV 等容器 | **尚未验证** | 无专门实现变更 | 无合法素材，如实标未测 | 现有 HE-AAC fixture 为生成端坏档（`SBR+21`） |
| 进程内 libmpv native 崩溃隔离 | **尚未实现** | 当前为进程内 `MpvPlayerService` | A–E 与安装测试 native 崩溃 0 次 | SEH/abort 可终止宿主，Rust `catch_unwind` 无法拦截 |

### 4.1 历史故障及最终修复状态（均有代码与证据）

| 历史故障 | 最终状态 | 代码依据 | 实测证据 |
|---|---|---|---|
| 学习片段删除后的音轨/波形残留 | **已修复** | `src-tauri/src/clips.rs`：`cascade_delete_clip_in`、`reconcile_orphan_separation_in`、`clear_orphan_selected_track`、`sep_reference_is_orphan` | `docs/stage7-fix3-evidence/libsync-wave-v104-results.json`、`docs/stage7-fix2-evidence/p1-waveform-results.json`、`docs/stage7-audit-evidence/p0-cascade-results.json`；含针对历史 `Video005` 真实残留的回归单测 `legacy_orphan_separation_matches_real_video005_residue_and_clears` |
| 全屏鼠标闪烁 / 暂停光标不显 | **已修复（并在 libmpv 版重新验证）** | `src/modules/cursorModel.ts`、`cursorController.ts`、`mpv_player.rs`（`mpv_set_cursor_hidden` 主线程 `SetCursor(NULL)` + `WM_SETCURSOR`） | `docs/stage7-fix2-evidence/p2-cursor-verify-results.json`；测试 D TD4；原型 1.2s 每 50ms 采样零闪烁 |
| large-v3 字幕生成与取消慢 | **已修复（但本机当前无 large-v3 权重）** | `src-tauri/src/tasks.rs` 统一状态机 `queued→running→cancelling→cancelled`、`cancel_task` 立即返回、原子提交竞争保护；`ai/asr_worker.py` 看门狗 | `docs/stage7-audit-evidence/largev3-53m-results.json`、`stage7-audit-verification-summary.json`（38/38） |
| 后台任务取消响应慢 | **已修复** | 同上 `tasks.rs` + `sidecar.rs` + 分离 worker 强制终止与 Job Object | `docs/stage7-audit-evidence/p1-p2-recheck-results.json`、`c5a-sep-ui-app.log`（分离面板弹出层外持久浮动取消条） |
| 麦克风调用（设备静音/无声/串音） | **已修复** | `src-tauri/src/mic.rs`（`get_mic_os_status`/`set_mic_os_state` 精确针对所选端点、`compute_pcm16_wav_stats`）、`src/modules/recordingStore.ts`（V 跟读默认关 AEC） | `docs/special-iteration-evidence/e2e-results.json`、`docs/stage7-audit-evidence/stage7-audit-verification-summary.json` C1 麦克风实测 |
| 学习片段精准导出 | **已修复** | `src-tauri/src/export7.rs`、`src/modules/exportModel.ts` | `docs/stage7-fix2-evidence/p3-export-results.json`（8/8）；测试 C 片段 4.046s / 全片 40.082s 导出 FFprobe 校验 |
| MP4 多编码兼容（54 分钟 HEVC Main10） | **已由 libmpv 彻底解决原片直放；旧代理策略保留为非默认手动备用** | `mpv_player.rs`、`mediaCompatStore.ts`、`media_compat.rs`、`mp4_compat` 相关模块 | v1.0.6 基线 44/44 正样本 + 15/15 核心 + 10/10 异常；1.1.0 测试 B 44/44 + 测试 A 两份 54 分钟原片 2/2 |
| 左侧资料库右键删除与磁盘外部删除同步 | **已修复** | `src-tauri/src/recycle.rs`、`main.rs` 文件监视/同步 | `docs/stage7-fix3-evidence/e2e-run-2.log`、`libsync-wave-v104-results.json` |
| 外部字幕导入（v1.0.5） | **已实现，1.1.0 部分回归** | 见第 3.2 节 | 25/25（v1.0.5）+ 测试 C + 用户 715 条字幕实测 |

---

## 5. 开源项目及技术选型

尽调原始记录：`research/01-第一轮尽调发现.md`、`research/02-功能对比矩阵.md`；第三方声明：`english-shadow/THIRD_PARTY_NOTICES.md`。**下列 9 个项目均已研究**（`Pawcast`/`Shadowing English`/`LLPlayer`/`SuViPlayer`/`Shadowing Player`/`Taichi Theme Generator`/`BandIt`/`UVR6`/`Open Video Craft`），无"完全未研究"项；但 `shadowing-english`、`llplayer`、`ultimatevocalremovergui`（UVR6）、`python-audio-separator` 因体积/网络**未整包下载，仅通过 GitHub API 逐文件读取关键文件**，其结论已按此口径标注。

| 项目 | 代码许可 / 权重许可 | 实际采用情况 |
|---|---|---|
| **BandIt / BandIt v2** | Apache-2.0 / 权重 **CC BY-SA 4.0** | **真正采用**：`bandit_v2_speech.onnx` 实测分离并集成到 `ai/separation_worker.py`；权重按许可不随包分发，由用户下载/导入并保留署名与 `ATTRIBUTION.txt` |
| **Taichi Theme Generator** | MIT | **参考**：提示词工程理念（AI 只产出受限令牌 + 内建对比度约束、"AI 基准 + 用户微调"双层），核心工作流自主实现 |
| **Open Video Craft** | ISC | **参考**：导出进度解析（`out_time_us`）、`AbortSignal` 取消、超时杀进程、在途进程清理、`THIRD_PARTY_NOTICES.md` 组织方式 |
| **Pawcast** | MIT | **参考**：`persistence` 迁移与损坏备份思路（本软件已实现原子写/校验）；其云端 BYOK **不采用**（违反本地优先） |
| **Shadowing English** | MIT | **参考**：逐词对齐思路（LCS + 缺失词加权填充 + 估算标记）；云端 BYOK **不采用** |
| **Shadowing Player** | MIT | **参考**：单槽任务队列与录音设备错误提示；本地 faster-whisper 路线方向一致 |
| **UVR 6（ultimatevocalremovergui）** | MIT（仅 UVR 自身代码）；依赖含 GPL-2.0 Rubber Band；模型权重各异 | **不采用**：依赖与模型许可组合风险高，改用 BandIt v2 |
| **LLPlayer** | **GPL-3.0** | **不采用**：GPL-3.0 与分发策略不兼容；仅本地优先路线方向一致 |
| **SuViPlayer** | **GPL-3.0** | **不采用**：同上，无录音/分离/导出 |

**其他实际采用的技术**：`pysubs2 1.9.1`（MIT，随包 vendored）、faster-whisper（本地 ASR）、官方 **libmpv v0.42.0 非 GPL LGPL 构建**（整体按 LGPL-3.0-or-later 声明；MSVC `-Dgpl=false -Dd3d11=enabled -Damf=enabled`；随附 `licenses/LGPL-3.0.txt`、`LGPL-2.1.txt`、`LIBMPV-SOURCE-AND-LICENSE.txt`；**未经用户确认不引入 GPL libmpv 构建**）。

### 5.1 libmpv 采用决策与 HWND/wid vs D3D11 对比
- 决策路径：先在用户的 53.09 分钟 `S01E01` 与 54.42 分钟 `S05E01`（均 HEVC Main10 + AAC 6ch）上做**两个完全独立原型**，5 项硬门槛（无需全片转码出画 / 嵌入三栏 / 单一音频链路 / 暂停拖动全屏 / 时间稳定供字幕）**全部真机通过后**才按阶段接入生产。
- **原型 A：`HWND/wid` 专用 Win32 子窗口**（`prototypes/mpv-hwnd-probe`，`vo=gpu` + `gpu-context=d3d11`）；**原型 B：`D3D11 Render API`**（`prototypes/mpv-d3d11-probe`，`vo=libmpv` + `mpv_render_context_create` + `mpv_d3d11_fbo` + 更新回调只置原子标志）。两者 5/5 通过，B 在切换新帧像素差上略快（70–204ms vs A 82–203ms），但 A 与现有三栏/字幕/模态框结合成本最低。
- **最终选型：HWND/wid 专用子窗口**。严禁把 Tauri 主窗口 HWND 直接传给 `wid`（会触发 airspace 遮挡 HTML）；子 HWND 必须在拥有 Win32 消息循环的主线程创建；字幕按产品原设计放右侧栏，顶条/底栏放原生矩形之外；模态框打开时原生窗口 `SW_HIDE` 让位。
- 证据：`docs/libmpv-integration/libmpv 集成可行性报告.md`、`libmpv 集成可行性评估报告.md`、`docs/libmpv-research/*.md`、`docs/libmpv-integration/evidence/`。

---

## 6. 当前 MP4 兼容性问题（历史问题与最终现状）

1. 用户导入过约 54 分钟的 **HEVC Main10 10-bit MP4**（`<USERPROFILE>\Downloads\Better.Call.Saul.S05E01.1080p.BluRay.x265-RARBG.mp4`，3265.353s / 54.42 分钟，即用户资料库中曾失败的 `Video_002` 同规格源；另有 `S01E01` 3185.182s / 53.09 分钟），且 `moov` 在文件尾、AAC LC 6 声道。
2. 原 WebView2/HTML5 `<video>` 播放该原片黑屏（`0×0`），v1.0.6 的处理方式是启动 FFmpeg 全片 H.264 代理转码，54 分钟片可能耗时近 30 分钟，**用户明确不可接受**。
3. 已决定并**已完成** libmpv 替换：导入与打开默认直放原片、零自动全片转码；`hwdec=auto` 优先 D3D11VA 零拷贝硬解，不可用时自动软解回退，禁默认 `auto-unsafe`；代理仅在原生软/硬解均失败且**用户手动点击确认**时生成，生成后仍由同一 libmpv 播放（测试 B 手动代理专项 `test-B-manual-proxy.json` 已验证）。
4. 实测结果：54.42 分钟原片 `loadfile → PLAYBACK_RESTART` **279.1ms**，亮场景非黑上屏 **143.9ms**，UI 完整 `native_ready` 中位约 1.1s；硬解 `d3d11va` CPU 单核均值 7.81%、GPU `Video Codec` 6.79%、RSS ~163MB、丢帧 0；切 `hwdec=no` 后 GPU 解码计数 0%、CPU 42.31%、RSS ~373MB（GPU 计数器交叉证明硬软解真实切换）。

---

## 7. 开发环境及运行方法

### 7.1 路径总览
| 项 | 路径 |
|---|---|
| Git 仓库根 / 工作区根 | `<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01` |
| 项目主目录 | `<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow` |
| 前端源码 / 后端源码 | `english-shadow\src\` / `english-shadow\src-tauri\` |
| Python 环境与脚本 | `english-shadow\ai\venv\Scripts\python.exe`、`english-shadow\ai\*.py` |
| 仓库内模型 | `english-shadow\ai\models\faster-whisper-small\model.bin`（462MB）；`research\models\bandit-v2\bandit_v2_speech.onnx`（80.8MB，不随包分发） |
| 官方 libmpv 运行时（开发/打包源） | `.libmpv-runtime\official-lgpl-v0.42.0\libmpv-2.dll`（+ `include/mpv/*.h`、`LICENSE.LGPL`）；库 zip SHA-256 `8e5f77430efc53ef175804ba6618527e3af0448a0dcabf04d3cc72659d1a6fce` |
| FFmpeg / FFprobe（开发） | `.toolchain\ffmpeg\ffmpeg.exe`、`.toolchain\ffmpeg\ffprobe.exe` |
| NSIS | `.toolchain\nsis\nsis-3.10\Bin\makensis.exe` |
| 用户数据目录 | `%LOCALAPPDATA%\EnglishShadow`（`settings.json`、`layout.json`、`Library\library.json`、`Library\<项目>\`、`models\`、`themes\`、`logs\`、`cache\`） |
| 日志目录 | `%LOCALAPPDATA%\EnglishShadow\logs\app.log`（安装器日志同目录 `installer-*.log`） |
| 本机已安装程序 | `D:\Program Files\EnglishShadow`（含 `EnglishShadow.exe`、`libmpv-2.dll`、`ffmpeg\`、`ai\`、`licenses\`） |
| 测试证据与报告 | `english-shadow\docs\libmpv-migration-evidence\`、`docs\libmpv-integration\`、`docs\libmpv-research\`、各阶段 `docs\*-evidence\` |

### 7.2 启动与构建命令（Windows x64 MSVC）

**重要环境约束**：`reg.exe` 被沙箱安全策略拦截，**不要运行 `vcvars64.bat`**（会间接调用 `reg.exe`）。直接用显式 MSVC/SDK 环境变量：

```bash
export MSVC="C:/Program Files (x86)/Microsoft Visual Studio/18/BuildTools/VC/Tools/MSVC/14.52.37025"
export SDK="C:/Program Files (x86)/Windows Kits/10"
export SDKV="10.0.26100.0"
export PATH="$MSVC/bin/Hostx64/x64:$HOME/.cargo/bin:$SDK/bin/$SDKV/x64:$PATH"
export LIB="$MSVC/lib/x64;$SDK/Lib/$SDKV/um/x64;$SDK/Lib/$SDKV/ucrt/x64"
export INCLUDE="$MSVC/include;$SDK/Include/$SDKV/ucrt;$SDK/Include/$SDKV/um;$SDK/Include/$SDKV/shared;$SDK/Include/$SDKV/winrt"

cd english-shadow
npm install                 # 首次
npm run build               # tsc --noEmit && vite build
npm run test:unit           # 或 npx vitest run --no-cache（--no-cache 避免缓存读写冲突）
cd src-tauri
cargo test --offline --features tauri/custom-protocol --bin english-shadow
cargo build --release --offline --features tauri/custom-protocol
# 本地直接运行需把官方 libmpv-2.dll 放在 english-shadow.exe 同级，或设置 ES_LIBMPV_DLL
```

开发期也可使用 `english-shadow/scripts/build-msvc.bat`（debug）与 `build-release-msvc.bat`（若沙箱允许）；`--webview-safe-mode` 用于受限 GPU 环境。

### 7.3 打包命令（在工作区根目录执行）

```bash
python english-shadow/scripts/build_portable_package.py --package --reuse-runtime
python english-shadow/scripts/build_installer.py --version 1.1.0
```

两个脚本均会从 `.libmpv-runtime/official-lgpl-v0.42.0/libmpv-2.dll` 复制并**校验固定 SHA-256**，自动把 `licenses/` 整树带入安装包/便携包；NSIS `CleanLegacyProgramFiles` 含 `Delete "$INSTDIR\libmpv-2.dll"`，卸载 `RMDir /r "$INSTDIR"` 自清。

### 7.4 测试命令（独占桌面；全部使用隔离 `LOCALAPPDATA`）

```bash
# 单元与类型
cd english-shadow && npx tsc --noEmit && npx vitest run --no-cache
cd src-tauri && cargo test --offline --features tauri/custom-protocol --bin english-shadow
cd ai && ./venv/Scripts/python.exe -m unittest test_model_download test_theme_llm_client test_subtitle_parse

# libmpv A–E 真实桌面验收与性能/安装/便携验证（在工作区根执行，逐条串行，勿并行抢前台）
python english-shadow/scripts/e2e_libmpv_test_a.py
python english-shadow/scripts/e2e_libmpv_test_b.py
python english-shadow/scripts/e2e_libmpv_test_c.py
python english-shadow/scripts/e2e_libmpv_test_d.py
python english-shadow/scripts/e2e_libmpv_test_e.py
python english-shadow/scripts/measure_perf_libmpv.py
python english-shadow/scripts/verify_libmpv_install_upgrade.py
python english-shadow/scripts/verify_portable_libmpv.py

# 历史专项脚本（v1.0.5 字幕 / v1.0.6 MP4 兼容 / 阶段7 修复）
python english-shadow/scripts/e2e_subtitle_import_v105.py
python english-shadow/scripts/e2e_mp4_compat_v106.py
python english-shadow/scripts/e2e_libsync_wave_v104.py
```

环境变量：`ES_FFMPEG_DIR`、`ES_AI_DIR`、`ES_LIBMPV_DLL`、`ES_MODELS_DIR`（见 `README.md`）；测试脚本通过 CDP（`WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=...`）+ Win32 物理输入驱动，中文 Windows 会切美式键盘布局避免 IME 拦截字母键。

---

## 8. 已知问题和下一阶段建议

### 8.1 必须解决的问题
**当前没有阻塞 1.1.0 发布的已知功能故障**（测试 A–E、安装/升级/便携与本机用户场景全部实测通过）。但以下两条属于"下一轮若要继续改动必须先确认"的硬约束：
1. **不要重新引入 HTML5 `<video>` 主播放器或默认全片转码前置**：`USE_LIBMPV_ENGINE = true` 与 `mpv://clock` 单时钟是现架构核心，任何"加个隐藏 video 拿时间"的改动都会破坏单一时钟与防双声验证。
2. **不要在未核验来源/许可的情况下替换 `libmpv-2.dll`**：进程内加载 C/C++ 库，第三方 GPL 构建或坏 DLL 会同时带来许可与 native 崩溃风险（详见 8.4）。

### 8.2 可以随后优化的问题
- 全屏常驻 HTML 浮窗按钮缺失（airspace 约束），若产品要求可评估 DirectComposition 视觉树或独立置顶工具 HWND/共享纹理桥接。
- README 中关于「全屏只保留视频与轻量模式/退出按钮」的历史表述与当前实现不一致（实际 CSS `.app-shell.is-fullscreen .es-player-stage-libmpv .es-player-top-strip { display: none; }`，全屏下顶条/浮窗 HTML 按钮均已隐藏，退出靠 `Esc/F/F11`/双击原生画面）；建议后续统一文档口径。
- `package.json` 的 `"version": "0.1.0"` 与产品版本 `1.1.0` 不一致，仅影响前端包元数据，可顺手同步。
- 未做代码签名；未签名 exe 拉起 Python/FFmpeg 子进程时可能触发 Windows SmartScreen/杀毒误报（历史已记录，正式分发建议 EV/OV 签名）。
- 分配器工作集驻留：加 `demuxer-max-bytes=48MiB` 后 40 次切换 RSS 平台收敛（第 2 段 20 次增量 -140.33MB，即回落），句柄与窗口无泄漏；若大量项目长期开启需进一步压低驻留，可评估独立播放子进程。
- 清除未跟踪的临时进度文件 `docs/libmpv-migration-evidence/test-E-live-progress.json`（证据主文件是 `test-E-results.json`），**但不要触碰两个 `.miora` 文件**。

### 8.3 尚未实现 / 尚未验证的功能
- 跨不同 DPI 显示器拖动窗口（`WM_DPICHANGED`）与系统缩放热修改未实测（本机单显示器 150% DPI 误差 0px）。
- 合法 HE-AAC（现有 fixture 为生成端坏档 `SBR+21`）、DTS / TrueHD / E-AC-3 Atmos、SPDIF 直通、蓝牙无线编码延迟未测。
- MKV / AVI / WebM 等非 MP4 容器**未做矩阵验证**（libmpv 理论支持，但不在已验收范围；**不要擅自启动 MKV 开发**）。
- v1.0.5 外部字幕 A–J 25 项全量未在 1.1.0 libmpv 主链路上重跑（仅核心路径由测试 C 与用户 715 条字幕实测覆盖）。
- 本机用户 `models` 缓存当前无 `large-v3` 权重，也无 `faster-whisper-small/model.bin`（仓库内有 462MB 副本，安装版需用户下载或指向本地导入）。

### 8.4 存在技术风险的模块
| 模块 | 风险 | 缓解/建议 |
|---|---|---|
| `mpv_player.rs` / `mpv_ffi.rs`（进程内 libmpv） | C/C++ SEH 访问违例或 `abort()` 会直接终止宿主进程，`catch_unwind` 拦不住；用户替换第三方 DLL 时风险更高 | 当前已单实例串行命令、`hwdec=auto` 禁 `auto-unsafe`、严格 `terminate_destroy` 先于子 HWND 销毁、禁并发 `wait_event`，A–E 与安装测试 native 崩溃 0 次；若现场出现崩溃，将 `MpvPlayerService` 下沉为独立辅助进程 IPC |
| Win32 airspace | 原生子 HWND 会盖住同矩形内的任何 HTML；全屏铺满时无 HTML 交互叠层 | 顶条/底栏/字幕均在原生矩形之外；模态框打开时 `mpv_set_surface_visible(false)` 隐藏原生窗口，关闭恢复；全屏用 `Esc/F/F11`/双击退出 |
| 音轨切换与已分离 stem WAV | `aid` 切换只改容器播放音轨，`bg`/`voice` WAV 仍是旧分离产物 | 已在技术文档说明，用户需按新音轨重新分离 |
| 中文输入法 | 拼音候选窗激活时 `C/V/F` 字母键被 IME 截为 `keyCode=229` | 非 libmpv 引入；快捷键管理器已忽略 IME 组合键，测试时切美式键盘布局 |

### 8.5 下一阶段已确认的方向
libmpv 迁移任务**已全部完成并交付**（详见 18 节总报告与 `v1.1.0-libmpv` 标签）。下一阶段应以**真实用户继续使用的稳定性与剩余边界**为主：
1. 若用户报告新兼容素材问题，优先用 `e2e_libmpv_test_b.py` 同口径加样本验证，不回退到默认代理转码；
2. 若需补齐 v1.0.5 字幕全量回归，在 1.1.0 上重跑 `e2e_subtitle_import_v105.py` 并核对所有选择器与时钟断言（该脚本为 HTML5 时代编写，需先适配 libmpv 时钟诊断接口）；
3. 若出现 native 崩溃再评估独立辅助进程 IPC；
4. 不要启动 MKV 开发，除非用户明确下达新任务。

---

## 9. 新 Agent 首先应检查的文件（按优先级）

1. **`english-shadow/docs/handover/ENGLISH_SHADOW_HANDOFF.md`**（本文件，整体状态与边界）
2. `english-shadow/README.md`（产品功能与运行方法；注意顶部为现行 libmpv 架构，中后段含历史阶段记录）
3. `english-shadow/docs/libmpv-integration/English Shadow libmpv 播放引擎迁移与集成报告.md`（18 节 + 15 条验收核对 + 证据索引）
4. `english-shadow/src-tauri/src/mpv_player.rs` + `mpv_ffi.rs`（生产播放服务、21 个命令、配置与销毁顺序）
5. `english-shadow/src/modules/mediaCompatStore.ts`（`USE_LIBMPV_ENGINE`、直开与手动代理分支）、`libmpvTransport.ts`、`playbackClock.ts`、`audioEngine.ts`（单一时钟与 A1 防双声）
6. `english-shadow/src/components/VideoPlayer.tsx`（原生子窗口矩形与顶部条带）+ `src/styles/app.css`（末尾 libmpv 嵌入样式）
7. `english-shadow/docs/libmpv-migration-evidence/`（A–E JSON、性能、安装/便携、本机 Video_002 实测与截图）
8. `english-shadow/docs/English Shadow 外部字幕导入功能开发报告.md` + `ai/subtitle_parse.py` + `src-tauri/src/subtitle_tracks.rs`（v1.0.5 字幕体系）
9. `english-shadow/docs/English Shadow MP4 多编码兼容性专项开发报告.md`（v1.0.6 历史兼容基线）
10. `research/01-第一轮尽调发现.md`、`research/02-功能对比矩阵.md`（开源选型与许可边界）

---

## 10. 交接声明

- 本文档所有状态判定均基于 2026-12-26 的实际仓库与本机只读核查；未把讨论中方案当作已实现代码，未把 UI 存在当作功能可用。
- 本次交接**未修改任何现有核心代码、未删除历史报告、未覆盖用户数据、未重新构建或破坏现有软件**。
- 用户数据与历史 `.miora` 文件保持原样；本机安装版维持已验证的 1.1.0。

---

## 11. 后续开发状态增补：MKV 播放与内嵌/外挂字幕管理（2026-12-26 当日晚）

> 本节为后续 Agent 完成 MKV 任务书后追加的状态更新；以上第 0–10 节保留 1.1.0 libmpv 交接时的历史快照，未改写。

- 用户已明确下达 MKV 新任务（满足原 §8.5「除非用户明确下达新任务」前提）。详细交付报告见 **`docs/English Shadow MKV 播放与内嵌字幕管理开发报告.md`**（含 15 节正文、交接差异表与证据索引）。
- **当前实际实现状态（有代码与桌面 E2E 证据）**：
  - MKV 直接由既有 libmpv 主链路原片直放（复制为 `source/original_video.mkv`），无整片转码；新增只读 EBML 解析器 `src-tauri/src/ebml.rs` 与业务模块 `src-tauri/src/mkv.rs`（零新增 Rust crate、不捆绑 MKVToolNix）。
  - 文本内嵌字幕（SRT/ASS/SSA/VTT 目标格式）提取后走现有 `pysubs2` 解析与 `SubtitleTrack` 体系：`source="imported"` 不变，新增可选 `origin="mkv_embedded"` + `mkvMeta`（含 `matroskaTrackNumber / mkvTrackIndex / trackUid / ffStreamIndex / codecId` 等明确编号映射），Rust/TS/schema 已同步。
  - PGS/VobSub 识别为图像轨：提取原始 `.sup` / `.idx+.sub` 到 `subtitles/extracted/si_<streamIndex>/`（不覆盖、清单 `subtitles/extracted/manifest.json`），用户选择时通过 `mpv_set_sid_by_ffindex` 在原生画面显示；OCR 留作后续独立功能。
  - 同目录同名/语言后缀严格外挂发现（白名单后缀、服务端候选路径校验防任意文件导入）；弹窗组件 `MkvSubtitleModal.tsx` + 右侧工具栏 `#es-btn-mkv-subtitles` 入口；新增非破坏轨道删除与撤销（`delete_subtitle_track` / `restore_deleted_subtitle_track`，目录搬移到 `subtitles/backups/deleted_tracks/dt_*`，接入统一历史 `subtitleTrack` 域）。
  - **libmpv 播放参数重要变化**：初始化 opts 现在除 `sub-auto=no` 外**显式包含 `sid=no`**，且 `mpv_load_file` 在 `FILE_LOADED` 后与放开播放前再次强制 `sid=no`（实测 `sub-auto=no` 不能阻止内嵌字幕默认烧屏）。`MpvTrackInfo` 增 `codec/image`，`MpvStateSnapshot` 增 `sid/subVisibility`。`mpv_*` 命令由 21 个增至 23 个，全应用新增共 8 个 Tauri 命令。
  - **交接差异更正**：原 §2.3 称 `media.rs` 未 `mod` 引入属误记——实际 `main.rs` 有 `pub(crate) mod media;` 且 `import_video` 调用 `media::probe_with_retry`；原 §0 HEAD 写 `2e0ab23`，本任务开始前实际已是交接提交 `5d403bb`。
- **验收结果（隔离 `LOCALAPPDATA`，不触碰用户真实 Library）**：
  - Rust 单测 **84/84**（release 构建 0 警告）；Vitest **115/115**（`tsc` 0 错误）；Python 字幕解析+主题客户端单测 **14/14**。
  - 开发模式全量桌面 E2E **39/39**（`docs/mkv-evidence/mkv-e2e-results.json`）；便携包 staging 模式（不注入 `ES_FFMPEG_DIR/ES_AI_DIR/ES_LIBMPV_DLL`）全量桌面 E2E **39/39**（`docs/mkv-evidence/packaged/mkv-packaged-e2e-results.json`，日志证实使用包内 `runtime-python` 与 `ffmpeg`）。
  - 原 1.1.0 `dist-portable` zip 与旧 `libmpv-migration-evidence` 证据未覆盖；本机已安装版 `D:\Program Files\EnglishShadow` 未改动（仍保持 1.1.0，未用未签名新包覆盖用户安装）。
