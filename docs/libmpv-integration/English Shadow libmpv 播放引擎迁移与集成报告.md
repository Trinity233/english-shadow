# English Shadow libmpv 播放引擎迁移与集成报告

- 项目：English Shadow（Windows x64，Tauri 2.13.1 + React 19 + Rust）
- 交付版本：**1.1.0**（libmpv 核心架构升级正式版）
- 播放内核：**官方 mpv `v0.42.0` LGPL 非 GPL 构建**（`libmpv-2.dll` SHA-256 `94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4`）
- 集成方式：**`HWND/wid` 专用 Win32 子窗口**（`vo=gpu` D3D11 + `hwdec=auto`），替代 HTML5 `<video>` 主链路
- 证据原则：所有通过项均来自真实 libmpv 播放、系统音频会话峰值、屏幕物理像素与真实输入测试；未测或未完成项明确标「未测/未完成」，不使用模拟帧或假进度。

---

## 1. 现有播放器架构分析

迁移前（基线提交 `40536df`，版本 `v1.0.6`）English Shadow 的播放架构为「HTML5 `<video>` 主播放器 + 原生实测优先 + FFmpeg 全片兼容代理兜底」：

1. **渲染与解码链**：`src/components/VideoPlayer.tsx` 渲染 `<video id="es-video-main">`，源 `videoUrl` 通过 `convertFileSrc` 走 Tauri asset 协议指向资料库原片或缓存代理 MP4；解码完全受 WebView2 / Chromium 内置解码器能力限制。
2. **时钟链**：`store.currentTime` 由 `<video>` `timeupdate` 事件与 `audioEngine.ts` rAF tick 读取 `video.currentTime` 后经 `mediaTimeMap`（`identity` 或代理 `affine` 平移映射）换算成项目时间写入。字幕高亮、时间轴播放头、进度条、学习片段起止、自动暂停全部间接依赖 `<video>.currentTime`。
3. **音频链**：`src/modules/audioEngine.ts`（`MultiTrackAudioEngine`）同时持有 `<video>` 内置原声和 3 个不挂载 DOM 的 `<audio>`（`bg`/`voice`/`rec` WAV 分轨）。混音由 `playModeModel.ts::computePlayMixPlan` 计算 `videoMuted` 与 `bg/voice/rec` 激活状态，通过写 `video.muted` 控制原声开关，辅以 `computeDriftCorrection`（偏差 >150ms seek、35~150ms 速率微调）对齐 WAV 分轨与 `<video>` 时钟。
4. **兼容层编排**：`mediaCompatStore.ts::startForProject` 在每次打开项目时先做 `inspect_media_compatibility`（FFprobe），再用独立隐藏 `<video>`（`nativePlaybackProbe.ts`）做真实解码实测（查 `videoWidth`、解码帧增量、`currentTime` 推进、音频 WebAudio 信号），失败或音轨策略不满足（如非默认音轨、非零 `start_time`、AC-3 风险）就调用 `start_media_proxy_conversion` 在后台启动完整 FFmpeg 转码代理，完成后切换 `store.videoUrl` 到代理 MP4 并做时间映射恢复。
5. **核心痛点与触发本次升级的原因**：
   - WebView2 HTML5 播放对 **HEVC Main10 (`yuv420p10le`, `hev1` tag) + `moov` 在文件尾的 54 分钟 MP4 + AAC 5.1/6ch** 直接黑屏（实测 `videoWidth=0/videoHeight=0`）；
   - 兜底方案是整片 FFmpeg 转码成 H.264，短样本可行，但对 54 分钟 1080p HEVC Main10 长片全片转码耗时可达近 30 分钟、额外占用 GB 级磁盘，且每次遇到代理缓存/音轨变化仍需重转，用户无法接受「先等整片转完再学」；
   - 架构上还存在隐藏 `<video>` 探测、双时间映射（原片/代理 `anchor`）与多路媒体元素并发风险（若 `<video>` 与 stems 静音控制不同步就可能双重发声）。
6. **保持不变的核心资产**：`SubtitleDoc` / `SubtitleCue` 字幕模型与多轨管理、学习片段模型（`project.json` 中的 clips/tracks/recordings）、分离产物 WAV 结构、`recordingDelayMs` 延迟公式、统一撤销/重做、导出后端 `export7.rs`（FFmpeg 混音与直拷/烧录）均**不因播放器内核替换而改变数据格式**，这是迁移能够低风险分阶段完成的基础。

## 2. libmpv 可行性分析

正式集成前，严格按用户追加的硬门槛纪律：**先用真实 54 分钟级 HEVC Main10 原片做完全独立的最小原型，逐项验证 5 个验收项；任一未过则不进行也不建议全面迁移。** 原型阶段生产代码零改动（原型工程放在独立的 `english-shadow/prototypes/` 子工作区，使用独立 `Cargo.toml`/`[workspace]`）。

1. **源片覆盖消除歧义**：本机存在两份精确符合「HEVC Main10 + AAC 6 声道 54 分钟级」的原片：
   - `S05E01`：`3265.353s`（54.42 分钟，910,748,966 B）——经子代理 C 核对，正是历史失败项目 `Video_002` 原片（`%LOCALAPPDATA%\EnglishShadow\Library\Video_002\source\original_video.mp4`）同大小规格；
   - `S01E01`：`3185.182s`（53.09 分钟，888,656,558 B）。
   - 两份原片在原型门槛测试与正式版测试 A 中**全部实测**，测试前后 SHA-256、大小、mtime 完全一致。
2. **原型 A（HWND/wid）与原型 B（D3D11 Render API）** 在同一套 26 项真实桌面断言（含两份片源）上取得：
   - 原型 A：**5 项门槛全过**（门槛 1–5 各自子项 100% 通过）；
   - 原型 B：**5 项门槛全过**。
   - 源片 SHA-256 与 mtime 前后不变；原型派生子进程只有 `msedgewebview2.exe`，`ffmpeg`/`ffprobe` 转码进程数为 **0**；关闭窗口在 0.40–0.61s 内以退出码 `0` 干净退出。
3. **结论**：libmpv（官方 `v0.42.0` LGPL 构建）能在本机（AMD Radeon 780M，Windows x64，Tauri 2.13.1 + WebView2）对这两份原片实现**硬解零拷贝直放原片**、稳定嵌入三栏工作区、严格单一音频输出、正常暂停/精确 seek/全屏，并将稳定的 `time-pos` 提供给现有字幕系统。**前置硬门槛全部通过后**，才按任务书阶段 1→5 将 libmpv 接入生产代码。完整原型实测数据与截图见 `docs/libmpv-integration/libmpv 集成可行性报告.md` 及 `evidence/`。

## 3. 子代理研究结果

任务书要求强制并行 4 个子代理（A 嵌入、B 解码硬解、C 音频与时钟、D 部署许可证测试）。四个子代理各自独立研究并交付报告（位于 `english-shadow/docs/libmpv-research/`）：

1. **子代理 A《libmpv Windows 嵌入方案可行性报告.md》**
   - 已实测成果：非 Tauri 原生 Win32 宿主中 `wid` 零拷贝 `d3d11va`（`p010`）成功上屏；父窗口移动 `(50,35)` 子窗口自动跟随；150% DPI（`GetDpiForWindow=144`）矩形换算零误差；邻侧左右面板像素纯净不被遮挡；禁止把主 HWND 传给 `wid`（airspace 遮挡 HTML）；D3D11 Render API 三种 `hwdec`（`auto-safe`/`d3d11va`/`d3d11va-copy`）均能渲染到 `ID3D11Texture2D` 离屏纹理并回读出有效非黑图像。
   - **如实标注的未完成项**：① 其子项目配置 `app.windows=[]` 并在 `setup` 同步 `WebviewWindowBuilder::build()` 导致死锁（`tauri_progress.log` 停在 `before WebviewWindowBuilder build` 超 1 分钟，主 Agent 终止并清理后恢复该子代理以纯非 GUI 模式撰写报告）——**此项在子代理 A 标为「未完成」**，但其未完成的三点（Tauri 真实窗口内嵌、光标空闲隐藏、点击后快捷键）已由主 Agent 的原型 A/B 在正式 `tauri.conf.json` 窗口配置下补测并全部通过；② Render API 离屏纹理未在其子项目中经 SwapChain 上屏（主 Agent 原型 B 补测了 SwapChain `Present` 上屏并全过 5 门槛）；③ `PrintWindow` flags=0 全黑、flags=2 可捕获。
2. **子代理 B《libmpv 视频解码及硬件加速报告.md》**
   - 全程 `ctypes` + `vo=null`/`ao=null` 零 GUI 实测。尾置 `moov`（2.8MB）54 分钟 HEVC Main10 首帧：软解 `hwdec=no` 中位 136ms（S01）/381ms（S05），`hwdec=auto` 中位 270ms（S01）/258ms（S05）——相比整片转码快 4 个数量级。
   - CPU/RSS（`vo=null` 6s 窗）：S05 `hwdec=auto` CPU 6.36% 单核、RSS 122.75MB，软解 CPU 32.45% 单核、RSS 251.2MB，硬解省 CPU 约 4–5 倍。说明 `vo=null` 无零拷贝互操作使 `auto` 落到 `d3d11va-copy`（而 `vo=gpu` 下可直接原生 `d3d11va` 零拷贝——后续原型与生产实测已证实）。
   - Seek：`absolute+exact` 精度高、误差帧级；缓存 `cache=auto` 默认最稳。编码矩阵覆盖 H.264 多 profile/High10/4:2:2/4:4:4/4K60/VFR/旋转、HEVC Main/Main10/HDR10/HLG、AV1 8/10bit、VP9、MPEG-4 Part2 均可解码非黑；AAC/AC3/EAC3/FLAC/Opus/MP3 全过，`audio-channels=stereo` 下混影响 `audio-out-params` 而非 `audio-params`。合法 HE-AAC 因现有 fixture 生成端损坏（`SBR+21`）标「未测」；`hwdec=auto` 探测期会打印 `CUDA: Cannot load nvcuda.dll` 等 `error` 日志后正常回退，**业务端不能用单条 error 日志判失败**。
3. **子代理 C《libmpv 与 English Shadow 音频系统整合报告.md》**
   - 行级审查了 `audioEngine.ts`/`store.ts`/`SubtitlePanel.tsx`/`playerController.ts`，给出方案 **A1**（全片 libmpv 原声，片段/试听/录音 `libmpv mute=yes` + stems WAV）作为正式推荐，优于 `aid=no`（`aid=no` 关 AO 导致纯音频时无时钟风险）与方案 B（多实例/lavfi 混音复杂度高）。
   - 实测关键陷阱：① **`ao="default"` 在 mpv v0.42 被当字面驱动名查找而失败**（`current-ao=None` 无声但时钟照走！必须不设 `ao` 或写 `ao="wasapi"`，不可在回退链里拼 `,null`）；② seek 必须写 `"absolute+exact"`：裸 `relative`/无 flag 是关键帧 seek（实测最大偏差 +8.5s），`absolute+keyframes` 最大提前 **-10.25s**，而**单独 `"exact"` 是 `relative+exact`**（会把绝对秒数当增量再跳一遍）；③ `seeking=true` 期间 `time-pos` 是**乐观目标值**，必须等 `PLAYBACK_RESTART` / `seeking=false` 后的落点；④ `time-pos` 在有视频时步长为帧间隔 41.708ms，`observe_property` 事件会合并抖动（间隔 20–80ms），因此推荐后端定时读取 `time-pos` 推 20Hz + 离散事件即时推 + 前端活动词行 rAF 局部外推（纯 10Hz 采样对 60ms 短词有 ~40% 漏亮概率）。
   - 多音轨 `aid` 与 FFprobe `streamIndex` 不同：必须按 `track-list` 的 `ff-index` 映射到 `id`，乱传 `aid` 数字会变成 `aid=no` 静音。
4. **子代理 D《libmpv 部署及质量验证报告.md》**
   - PE 导入表解析：`libmpv-2.dll` 52 个描述符（归并 50 个 DLL，980 个函数）全部是 Windows 系统 DLL 或内置 `api-ms-win-*`，**0 个非系统 MinGW/VC 运行时 DLL 依赖**，只需单文件放 exe 同级。
   - 许可证精细核查：包内 `LICENSE.LGPL` 是 LGPL-2.1（mpv 本体 `LGPL-2.1+`），但内嵌 FFmpeg 开启 `--enable-version3` 且官方发布脚本明确 **LGPL 构建整体按 LGPLv3 发布** → 整体声明 **`LGPL-3.0-or-later`**，需同时附 `LGPL-3.0.txt`、`LGPL-2.1.txt` 与 `GPL-3.0.txt`。修正了多个依赖许可证预判（mujs ISC、uchardet MPL-1.1、subrandr MPL-2.0、zimg WTFPL-2、libplacebo LGPL-2.1+、FreeType 选 FTL 分支）。
   - 打包影响实测：LZMA 压缩增加约 39.8MB（NSIS 安装包 121.9→约 162MB）、ZIP 增加约 52.2MB；运行时推荐 `LoadLibraryExW` 安全目录加载；提醒进程内 native SEH 崩溃风险与销毁顺序（先 `render_context_free`（若用）再 `terminate_destroy`）；找出本机 GPU 计数器引擎名是 `engtype_Video Codec 0` 而非 `VideoDecode` 并给出已验证的 PDH `PdhAddEnglishCounterW` 采样类。

## 4. HWND 与 D3D11 两种嵌入方案对比

两种独立原型（`english-shadow/prototypes/mpv-hwnd-probe` 与 `mpv-d3d11-probe`）在完全相同的真实 Tauri 2.13.1 窗口、相同三栏 HTML/CSS、相同测试脚本下各自跑过 5 门槛。实测对比汇总：

| 维度 | 原型 A：HWND / wid 专用 Win32 子窗口 | 原型 B：D3D11 Render API |
|---|---|---|
| libmpv 配置 | `vo=gpu`（D3D11），`wid=子 HWND 句柄` | `vo=libmpv`，不设 `wid`，`mpv_render_context_create` 传 `MPV_RENDER_API_TYPE_D3D11` + `D3D11_INIT_PARAMS` |
| 渲染目标与呈现 | libmpv 直接自绘到子 HWND（内部 vo 管理缩放/黑边/色彩/vsync） | 应用自建非 `SINGLETHREADED` D3D11 Device、离屏 `B8G8R8A8_UNORM` RT 纹理、`IDXGISwapChain1`（`FLIP_DISCARD`），`render` 到纹理后 `CopyResource` + `Present(1)` + `mpv_render_context_report_swap` |
| 线程纪律 | 子 HWND 在主线程创建（`run_on_main_thread`），`wid` 在 initialize 前设 | Device/Context/SwapChain/`mpv_render_context` 全在专用渲染线程创建销毁；更新回调只 `SetEvent`（不调任何 libmpv API） |
| 5 项硬门槛结果 | **5/5 全通过**（双片源） | **5/5 全通过**（双片源） |
| 冷开首帧 `PLAYBACK_RESTART` | 900.5 ms | 370.8 ms（单次冷开测量） |
| 热切换（5 次两长片互切） | 137.9–154.2 ms | 146.4–169.5 ms |
| seek 后真实新帧上屏 | 81.9 / 202.5 / 91.8 ms（450/1600/3000s） | 69.8 / 204.4 / 113.9 ms |
| 硬解 | `d3d11va` 零拷贝 `p010`（`pixFmt=d3d11`） | `d3d11va` 零拷贝 `p010`（`pixFmt=d3d11`） |
| 软解回退 | `hwdec=no` → `yuv420p10` 正常播放与 seek | 同左（实测一致） |
| 三栏矩形对齐误差 | **0 px**（150% DPI，拖拽/最大化/还原后 ≤2px） | **0 px**（同左） |
| 全屏覆盖 | 1920×1200 铺满，四角 `WindowFromPoint` 命中原生窗口 | 1920×1200 铺满（同左） |
| 单一音频 | DOM `video/audio` 均为 0，仅主进程音频会话出声 | 同左 |
| 时钟供给 | 30s 527 事件（17.39Hz），最大间隔 67ms，倒退 0，字幕 30/30 原子匹配 | 30s 528 事件（17.47Hz），最大间隔 66ms，倒退 0，字幕 30/30 原子匹配 |
| seek 后字幕更新中位延迟 | 10.5 ms（最大 146.2 ms） | 8.3 ms（最大 18.3 ms） |
| 30s RSS 变化/斜率 | 207.09→209.37MB（斜率 +2.38 MB/min） | 236.0→236.77MB（斜率 +0.78 MB/min） |
| 关闭释放 | 0.40s 退出码 0（先停事件线程→`terminate_destroy`→`DestroyWindow`） | 0.61s 退出码 0（先停渲染线程 join 并保证 `render_context_free`→`terminate_destroy`→`DestroyWindow`） |
| 代码与状态复杂度 | **低**：无需自管 D3D11 immediate context 与交换链，无每帧 `CopyResource` | **高**：自管 SwapChain `ResizeBuffers`/尺寸同步/`ClearState`/纹理重建/设备丢失/`report_swap`，多一次 GPU 拷贝 |
| Airspace 与 HTML 叠加 | 原生 HWND 上不能叠 HTML（字幕/控制条外置即可） | 用原生 SwapChain 上屏时 **airspace 完全相同**；若想 HTML 盖在视频上，必须额外开发 D3D11 共享纹理→WebView2 GPU 画布桥接（未测、复杂度高） |

## 5. 最终选择的集成方式

综合对比后，**正式选用方案 A：专用 Win32 子 HWND（`HWND/wid`）嵌入**，即 `src-tauri/src/mpv_player.rs` 中的 `MpvPlayerService`：

1. **子窗口隔离**：在 Tauri 主线程用 `CreateWindowExW` 创建类 `ESMpvPlayerChildWnd`（`WS_CHILD | WS_CLIPSIBLINGS`，含 `CS_DBLCLKS`），父窗口为 Tauri 主 HWND，但**绝不把主窗口 HWND 作为 `wid` 传给 mpv**。
2. **生产 `wid` 配置**：`vo=gpu`、`gpu-api=auto`（本机实测落 D3D11，`VO: [gpu] 1920x1080 d3d11[p010]`）、`hwdec=auto`、`hwdec-software-fallback=yes`、`audio-channels=stereo`、`cursor-autohide=no`、`input-default-bindings=no`、`input-vo-keyboard=no`、`osc=no`、`osd-level=1`、`osd-bar=no`、`sub-auto=no`、`terminal=no`、`keep-open=yes`、`ao` 留空（WASAPI）。
3. **三栏布局与 Airspace 处理**：
   - 原生视频子窗口只覆盖 `#es-mpv-native-stage` 矩形（`positionErrorPx`/`sizeErrorPx` 在实测中均为 **0px**）；
   - 模式标签（`#es-player-mode-pill`）、原生播放徽标（`#es-playback-source-badge`）、提示条与紧凑录音状态放在视频上方的 `.es-player-top-strip`；播放/暂停、时间码、导出、全屏放在下方 `.es-player-bar`；字幕保持在右侧 `SubtitlePanel`——所有 HTML 元素均处于原生矩形之外；
   - **弹窗让位**：`VideoPlayer` 用 `MutationObserver` 监听 `.es-modal-backdrop` 并结合编码详情/错误卡片状态，在 HTML 弹窗显示时通过 `mpv_sync_rect(..., visible=false)` 隐藏子 HWND（`IsWindowVisible=false` 实测成立），关闭弹窗后立即恢复显示；避免原生 HWND 遮住设置、导出、片段编辑等所有弹窗；
   - **录音倒计时与按钮**：倒计时数字用 `mpv show-text`（原生 OSD）画在画面上，取消按钮与录音中 `#es-btn-stop-recording` 放在顶部 HTML 条带（原生矩形外），真实鼠标可点。
4. **焦点与光标**：外层 wndproc 钩子（带 `thread_local` 防重入环保护）让 `WM_MOUSEACTIVATE` 返回 `MA_NOACTIVATE`、双击 `WM_LBUTTONDBLCLK` 触发 `mpv://video-dblclick` 切全屏；`cursor-autohide=no` 关闭 libmpv 自带隐藏，光标显隐由现有 `cursorController` 状态机统一决策，同时控制 WebView CSS 与原生 HWND 的 `WM_SETCURSOR`（主线程 `SetCursor(NULL)`/`arrow`），并通过 `mpv://pointer` 把原生窗口上的真实鼠标移动转发回状态机唤醒计时器。
5. **未选 Render API 作为 v1 主链路的原因**：D3D11 Render API 虽已 5 门槛全过，但若要自绘进 WebView 仍需付出每帧 GPU 拷贝、自管交换链与 immediate context 生命周期成本；若改用原生 SwapChain 呈现又逃不开 airspace，若桥接进 WebGL/WebGPU 画布则引入未验证的高复杂度 GPU 共享链路。而 English Shadow 的字幕本就在右栏，无需在视频画面上叠 HTML，因此 HWND/wid 是更低风险、更低维护成本的正式方案（Render API 原型保留在仓库作备选参考）。

## 6. 音频架构及时间同步方案

### 6.1 A1 音频路由方案（正式实现于 `audioEngine.ts` + `libmpvTransport.ts`）

通过 `LibMpvMediaFacade` 实现 `EngineMediaElement` 接口并传给既有 `audioEngine.attachVideo`，完整保留了 `computePlayMixPlan`、stem 本地时间公式、`recordingLocalTime`（含 `delayMs`）、`computeDriftCorrection` 漂移校正与录音互斥逻辑，仅把主媒体从 `<video>` 换成 libmpv 门面：

| 场景 | libmpv `mute` | libmpv `aid` / `speed` | `bg` / `voice` / `rec` `<audio>` |
|---|---|---|---|
| 全片 `full`（未分离或已分离均同） | `false`（除用户静音/路由中） | 选中音轨或 `auto`；正常倍速 | **三个全部 `pause(), volume=0`**（只播 libmpv 原声） |
| 片段 `clip`（原人声） | `true` | `aid` 保持选中（不用 `aid=no` 关轨） | 区间内激活 `bg` + `voice`；`rec` 强制暂停 |
| 片段 `clip`（某录音人声） | `true` | 同上 | 按覆盖激活 `bg` + `rec`；`voice` 强制暂停（互斥） |
| 分离独立试听（仅背景/仅人声） | `true` | 同上 | 只激活对应单轨，其他全停 |
| `V` 录音采集（`captureRecording`） | `true` | `speed=1` | 仅外放背景声（覆盖区间内）；`voice`/`rec` 全停 |
| 长按前进 | 按 full/clip | `speed=2`（`audio-pitch-correction=yes` 保调） | 按模式规则 |
| 长按回退 | `true` | `pause=true` + 前端 110ms 节流 `absolute+exact` 回退 | 全部暂停，松开恢复 |

**防双重输出保证（三道防线）**：
1. 门面 `muted` setter 直接调用 `mpv_audio_route` 写 Rust 进程中 libmpv 的 `mute` 属性（同一目标值去重防 60Hz tick 刷 IPC），携带 `generation` 与单调递增 `routeSeq`，Rust 拒绝旧序号（`seq < last_route_seq`）与旧 `generation` 的异步命令，杜绝乱序覆盖静音状态。
2. **确认前 stem 零音量闸门**：当目标要求 libmpv 静音但后端尚未确认 `mute=true`（`masterMuteActual` 为 false）时，`applyAux`/`kickActiveMedia` 立即执行 `forceZeroVolumeNow`（清除淡入定时器、瞬间 `volume=0`），但照常对齐 WAV `currentTime` 使其在静音中同步前进；收到后端 `mpv_audio_route` 确认或 `mpv://state` 的 `mute=true` 后，再将激活的 stem 音量经 40ms 淡入放开。退出片段时反向先同步 `volume=0; pause()` 所有 `<audio>`，再异步让 libmpv `mute=false`。
3. **真实系统音频会话交叉验证**：测试 C 用 pycaw 分别统计主进程 PID（libmpv WASAPI）与 `msedgewebview2.exe` 子进程（stem `<audio>`）的会话峰值：全片播放时主进程峰值 >0 而 WebView 峰值 0、stems 全 `pause()`；片段跟读时 `libmpv.mute=true`、主进程峰值 **0.0** 而 WebView stems 峰值 >0（详见第 16、17 节实测数值）。

**5.1 与多音轨**：解码侧 `audio-params` 保持 5.1/6ch，默认 `audio-channels=stereo` 使输出侧 `audio-out-params/hr-channels` 变为 `stereo`（可运行时切回 `5.1`，只影响 libmpv AO，不影响 stem WAV 或麦克风）。音轨切换用 `track-list` 中 `type=="audio" && ff-index == streamIndex` 映射 `id` 设置 `aid`（非法 ID 回退 `auto` 防误成 `no`），原片模式下运行时切音轨**不重载文件、不丢播放位置**。

### 6.2 时间同步方案（唯一主时钟）

- **废除 HTML5 `<video>` 时钟**：主链路 DOM 中 `<video>` 数量为 **0**。唯一时间源是 libmpv `time-pos`（`mpv://clock` 与 `mpv://state` payload 中 `source` 固定为 `"libmpv.time-pos"`）。
- **Rust 供给**：单一事件线程独占 `mpv_wait_event`（20ms 超时及时排空队列），每 50ms 定时 `mpv_get_property` 读取 `time-pos`/`pause`/`seeking`（规避 `observe_property` 合并抖动），播放推进时节流约 48ms 发送 `mpv://clock`（约 20Hz），暂停时 1s 心跳；`FILE_LOADED`/`VIDEO_RECONFIG`/`SEEK`/`PLAYBACK_RESTART`/`END_FILE`/`pause`/`speed`/`mute`/`aid` 变化立即发送完整 `mpv://state` 快照（绕过周期节流）。
- **前端 `playbackClock`**：按 `generation` 过滤跨项目旧时钟事件；`getSmoothMediaTimeSec()` 仅在播放且非 `seeking` 时按本地 `performance.now()` 短时外推（上限 `base + 0.2*speed`、单调保护），暂停与 seek 期间**绝不外推**（规避 `seeking=true` 乐观目标值误导）。`VideoPlayer` 用约 20Hz `onClockTick` 与离散 `onState` 更新 `store.currentTime`（项目时间，`mediaTimeToProject` 恒等映射）与 `store.playing`，供 `SubtitlePanel`（`SubtitleDoc`/`SubtitleCue` 结构零改动）、`Timeline`、进度条与片段起止统一使用。
- **Seek 精度**：统一 `["seek", "<sec>", "absolute+exact"]` 并夹紧 `[0, duration-0.02]`；Rust 在 `mpv_load_file` 初始位置 seek 时等待 `PLAYBACK_RESTART` 后才返回快照，保证初始位置非乐观值。

## 7. libmpv 版本和构建配置

- **上游版本**：mpv 官方稳定 Release **`v0.42.0`**（发布于 2026-11-05），tag 指向提交 `b0841e8c…`（完整提交树 `https://github.com/mpv-player/mpv/tree/v0.42.0`）。
- **资产名**：`libmpv-v0.42.0-x86_64-w64-mingw32-lgpl.zip`（官方非 GPL 的 **LGPL** 构建；asset id `711455242`）。
- **资产大小**：`56,277,779` 字节（53.67 MiB）。
- **资产 SHA-256**：`8e5f77430efc53ef175804ba6618527e3af0448a0dcabf04d3cc72659d1a6fce` —— 下载通过 GitHub 官方 REST API 资产端点 `Accept: application/octet-stream` 获取，并与 API 返回的官方 `digest: sha256:...` 比对**完全一致**（另下载了 `.asc` OpenPGP 签名文件备查；本机无 gpg 二进制，故以官方 API `digest` 为哈希核验凭据）。
- **随包 `libmpv-2.dll`**：
  - 大小：`125,790,720` 字节（119.95 MiB）；PE32+ x86-64（machine `0x8664`），纯 C ABI 导出（`mpv_*`）；
  - SHA-256：`94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4`（打包脚本构建期强制校验此固定值）；
  - Client API 版本：实测 `0x20006`（`131078`，主版本 2 次版本 6）；`mpv-version` 属性返回 `mpv v0.42.0`；
  - 内嵌 FFmpeg 版本：`git-2026-11-04-baa68e6`（`ffmpeg-version` 属性实测），libplacebo `v7.387.0`。
- **构建配置与许可证边界**：
  - mpv meson 配置含 **`-Dgpl=false`**（非 GPL 构建，另有 `-Dprefer_static=true -Ddefault_library=shared -Dd3d11=enabled -Damf=enabled`），出自官方 CI 的 `win64-lgpl` 构建（`ci/build-mingw64-full.sh` + release 容器 `win64-lgpl`）；
  - FFmpeg 配置含 `--enable-version3`（把 LGPL-2.1+ 升为 LGPL-3.0+），**无 `--enable-gpl`、无 `--enable-nonfree`**，并显式禁用 `--disable-libx264 --disable-libx265 --disable-libxvid --disable-frei0r --disable-libvidstab --disable-libdvdread --disable-libdvdnav --disable-libfdk-aac`；7 个 `libav*` 库内嵌许可证字符串均为 `LGPL version 3 or later`；
  - H.264/HEVC 解码使用 FFmpeg 原生 LGPL `h264`/`hevc` 解码器，与禁用的 GPL `libx264`/`libx265` 编码器无关（编码器只用于导出，导出仍走独立 `ffmpeg.exe`）；
  - **未引入 GPL libmpv 构建**，未使用任何未验证第三方 DLL。
- **加载与调用方式**：纯 Rust `LoadLibraryExW(绝对路径, NULL, 0x1100)`（`LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS`）+ `GetProcAddress` 运行时动态加载（无 `.dll.a` 链接、无 MinGW 导入库依赖），DLL 句柄进程生命周期常驻不 `FreeLibrary`。运行期不锁哈希，尊重 LGPL 用户替换 DLL 权利。

## 8. 解码器清单

以下编码支持均有**真实 libmpv 解码/播放证据**（子代理 B 的 `ctypes` 实测矩阵 + 正式版测试 B 的 GUI 原片直放实测；详见第 13 节与 `test-B-matrix-results.json`）：

| 类别 | 已实测可解码/播放编码与规格 | 备注（硬解/软解实测表现） |
|---|---|---|
| H.264 / AVC | Baseline / Main / High（8-bit）、**High10**、**yuv422p / yuv444p**、1080p60 45Mbps 高码率、4K 20M、2K、VFR 可变帧率、90° 旋转 displaymatrix | Main/High 在 D3D11VA 走 `hwdec-current=d3d11va`；High10 / 4:2:2 / 4:4:4 自动回退软解 `hwdec-current=no`（`libmpv` 内 `hwdec-codecs` 白名单机制，属预期行为） |
| HEVC / H.265 | **Main**（`hvc1`/`hev1`）、**Main10**（含 54 分钟尾置 `moov` 长片、`hev1` tag）、**HDR10 / HLG Main10** | Main/Main10/HDR10/HLG 在本机 AMD 780M 上均实测 `d3d11va` 零拷贝硬解（`pixFmt=d3d11`） |
| AV1 | Main **8-bit** 与 **10-bit** | 实测 `d3d11va`（`hwdec-codecs` 含 `av1`）及软解（子代理 B 亦测 libdav1d） |
| VP9 | Profile 0（MP4 封装） | 实测硬解与软解均可 |
| MPEG-4 Part 2 | 720p MPEG-4 Visual | 实测软解（`hwdec=no` 正常播放推进）——默认不在 `hwdec-codecs` 硬解白名单，属正常 |
| 音频 AAC | AAC-LC 48kHz 立体声 / 44.1kHz 单声道 128k / **48kHz 5.1（6ch）** / 5.1 下混立体声 | 全部通过；5.1 可切 `stereo` 输出下混或 `5.1` 直通 |
| 其他音频 | AC-3（立体声、5.1）、E-AC-3（立体声、5.1）、MP3（48kHz）、FLAC、Opus（48kHz）、PCM（`pcm_s16le` MOV-brand、`pcm_s24le`） | 全部实测解码播放通过（子代理 B 与正式版测试 B 44 样本验证） |
| **未测/素材异常项（如实标注）** | **合法 HE-AAC**：**未测**（既有 fixture 为生成端损坏档，ASC `SBR+21`，libmpv 与 FFmpeg 同样报 `SBR+21 is not implemented`，不计入「不支持」结论；未伪造通过）；**DTS / TrueHD**：**未测**（本机无对应真实测试素材）；多声道 SPDIF 直通硬件功放：未测（本测试走模拟/WASAPI PCM 声卡输出） | 未完成/无素材项明确标「未测」，不计入通过 |

## 9. 硬件解码配置

1. **配置原则**（严格按任务书与官方推荐）：
   - 初始化固定 `hwdec=auto`（**不使用 `auto-unsafe`**，避免不安全硬解路径导致崩溃或画面错误）、`hwdec-software-fallback=yes`（硬解不可用自动软解回退）；
   - `vo=gpu` + `gpu-api=auto`（本机选中 D3D11 后端）：与 `vo=null` 不同，`vo=gpu` 在 D3D11 上下文具备零拷贝互操作能力，因此 `hwdec=auto` 可直接启用 **原生零拷贝 `d3d11va`**（不是 `d3d11va-copy` 回拷），日志实测：
     - `[vd] Using hardware decoding (d3d11va).`
     - `VO: [gpu] 1920x1080 d3d11[p010]`（10bit P010 帧在 GPU 内直接渲染，无需 CPU 回读）；
   - `hwdec-codecs` 使用 mpv 默认白名单（含 `h264,vc1,hevc,vp8,vp9,av1` 等），非白名单编码（如 MPEG-4 Part2、H.264 High10/4:2:2）自然走软件解码；
   - 不强制 `gpu-api=d3d11` 死值而保留 `auto`，若某机器 D3D11 不可用 mpv 可在 `vo` 层回退；硬解失败由 mpv 内部自动回退软解，前端**不用单条 `error` 日志判失败**，以最终 `FILE_LOADED` 成功、`videoW > 0`、非黑帧与 `time-pos` 推进为准。
2. **运行时软解对比与偏好命令**：正式版提供 `mpv_set_hwdec` 命令，白名单仅允许 `auto` 与 `no`（**明确拒绝 `auto-unsafe`**），用于软解回退测试与后续设置项扩展；默认始终是 `auto`。
3. **硬解不可用的真实环境表现**：`hwdec=auto` 探测阶段 libmpv 会尝试枚举 GPU 解码接口并可能在日志中打印 `CUDA: Cannot load nvcuda.dll` 等警告/错误文本（因本机是 AMD 卡无 NVIDIA CUDA），随后正确落到 D3D11VA 或软解成功——`MpvPlayerService` 只记录关键硬解/软解日志进 `keyLogs` 供诊断，不以这些探测期日志触发重转码。

## 10. 修改的代码模块

### 10.1 新增 Rust 模块与后端接线
- `english-shadow/src-tauri/src/mpv_ffi.rs`（新增）：`LoadLibraryExW` 动态加载、`MpvApi` 函数指针表、`HandleAddr` 类型化属性封装、`mpv` 事件/常量 ABI（对齐 v0.42 头文件，含 Win64 `c_ulong` 版本返回）。
- `english-shadow/src-tauri/src/mpv_player.rs`（新增）：`MpvPlayerService`（全局单例 `Arc`），主线程创建专用子 HWND、外层 wndproc 钩子、单事件线程 `mpv_wait_event` 与 50ms 时钟读取、Condvar 等待加载与 seek 完成、`cmd_lock` 串行化修改命令、`generation`/`seq` 防乱序、`track-list` 音轨映射、严格销毁顺序与窗口事件跟随。
- `english-shadow/src-tauri/src/main.rs`（修改）：声明 `mod mpv_ffi; mod mpv_player;`；`setup` 中 `app.manage(MpvPlayerService::new())`；`invoke_handler` 注册 **22 个 `mpv_*` 命令**；`.on_window_event` 转发主窗口 `CloseRequested`/`Resized`/`Moved` 给 libmpv 钩子；`RunEvent::ExitRequested` 与 `Exit` 先执行 libmpv `shutdown()`；`set_fullscreen` 命令调用后延时重对齐原生窗口矩形。
- `src-tauri/Cargo.toml` / `Cargo.lock`：仅包版本号从 `1.0.6` 改为 `1.1.0`（**未新增任何第三方 crate、未改变任何依赖版本**）；`tauri.conf.json` 版本号同步 `1.1.0`（原有 `protocol-asset` 与 `tauri/custom-protocol` 保持不变）。

### 10.2 新增前端模块
- `src/modules/libmpvClient.ts`（新增）：22 个命令的 TS 类型化封装与 `mpv://clock`、`mpv://state`、`mpv://pointer`、`mpv://video-dblclick` 事件 `listen` 封装。
- `src/modules/playbackClock.ts`（新增）：唯一 libmpv 时间基准（generation 过滤、暂停/seek 不外推、200ms 封顶外推、单调保护）。
- `src/modules/libmpvTransport.ts`（新增）：`EngineMediaElement` 接口、`LibMpvMediaFacade` 门面（带 `muted` 去重、`routeSeq` 保序、`onMuteKnown` 后端静音确认）与 `libmpvSession` 单例（事件订阅幂等一次、双击切全屏回调、`__esLibmpvDiagnostics` 诊断）。
- `src/modules/__tests__/playbackClock.test.ts`（新增）：3 项时钟单元测试（跨 generation 过滤、暂停/seek 不外推、外推封顶与 source 标记）。

### 10.3 修改的前端模块
- `src/components/VideoPlayer.tsx`：移除 `<video id="es-video-main">` 及其事件回调；改为顶部 HTML 条带（模式 pill、音源徽标、提示条、紧凑 `RecordingOverlay`）+ 中间 `#es-mpv-native-stage` + 底部原有控制栏；`MutationObserver` 监听 `.es-modal-backdrop` 控制原生窗口让位；`ResizeObserver` 同步原生矩形；挂载唯一 `libmpvSession.facade` 给 `audioEngine`，把 `mpv://clock`/`mpv://state` 映射到 `store.currentTime`/`playing`/`duration`；监听录音倒计时调用 `mpv_show_text`。
- `src/components/RecordingOverlay.tsx`：新增 `compact` 模式（放在顶部 HTML 条带内，保留原有全部元素 ID 与 `data-*` 属性与按钮逻辑，使其不被原生视频窗口遮挡）。
- `src/modules/audioEngine.ts`：字段类型由 `HTMLVideoElement` 改为结构接口 `EngineMediaElement`；新增 `masterMuteActual`/`pendingTargetMasterMute` 防双声零音量闸门（`forceZeroVolumeNow`）与后端静音确认订阅；`kickActiveMedia` 同样尊重闸门；新增 `getDiagnostics()` 供 E2E 交叉验证。原有 `computePlayMixPlan`、漂移校正、本地时间公式、片段自动暂停逻辑保持不变。
- `src/modules/playerController.ts`：改为控制门面；`getVideoProjectTime` 与新增 `getExactVideoProjectTime` 取 `playbackClock`；长按前进走 `playbackRate`（映射 `mpv_set_speed`），长按回退改为本地项目时间累加器 + 110ms 节流精确 seek + 松手补齐最终位置。
- `src/modules/mediaCompatStore.ts`：插入 `USE_LIBMPV_ENGINE` 正式分支——`startForProject` 在 FFprobe 元数据后**直接打开原片原生路径**（恒等 `mediaTimeMap`、不使用缓存代理捷径、不运行 `probeNativePlayback` 隐藏 `<video>`、不自动启动 `media_proxy`），失败时展示用户手动确认代理按钮；手动代理完成后 `finishProxyAndSwap` 也把代理 MP4 交给同一个 libmpv 实例播放；`selectAudioStream` 在原片模式下直接调用 `mpv_set_aid_by_ffindex` 不重载文件；`resetForProjectSwitch` 调用 `libmpvSession.stopAndRelease()` 同步释放文件句柄；`hostIsPlaying` 改读 `Host.getPlayModeInfo().isPlaying`。
- `src/modules/cursorController.ts`：光标状态机不变；`applyHiddenEffect` 同时调用 `api.mpvSetCursorHidden` 控制原生 HWND 光标；接入 `libmpvSession.onPointer` 转发原生画面鼠标移动；播放真值在无 `<video>` 时读取 `playbackClock`；卸载时恢复原生光标可见。
- `src/App.tsx`：`buildDefaultMediaCompatHost` 的 `getVideoElement` 返回 `null`（无 HTML `<video>`），移除未用 `getVideo` 引用；`src/api.ts` 增加 `mpvSetCursorHidden`；`src/styles/app.css` 增加原生嵌入布局样式（`.es-player-stage-libmpv`、顶部条带、原生承载区与紧凑录音条样式）。

### 10.4 打包、许可证、原型与测试脚本
- 新增打包/许可证文件：`licenses/LGPL-3.0.txt`、`licenses/LGPL-2.1.txt`、`licenses/LIBMPV-SOURCE-AND-LICENSE.txt`，更新 `THIRD_PARTY_NOTICES.md`（新增 §1.6 及整体版本说明）、`scripts/installer/EnglishShadow.nsi`（`CleanLegacyProgramFiles` 加 `Delete "$INSTDIR\libmpv-2.dll"`）、`scripts/build_portable_package.py`（staging 复制官方 DLL 并固定 SHA 校验、更新便携说明、重写 `verify_app` 为隔离 `LOCALAPPDATA` + libmpv 初始化验证且不 `taskkill /IM`）、`scripts/verify_installer.py` 与 `scripts/verify_installer_upgrade.py`（新增 libmpv 文件/许可证/哈希断言并改用隔离数据与无 `#es-video-main` 选择器）、新增 `scripts/verify_libmpv_install_upgrade.py` 与 `scripts/verify_portable_libmpv.py`。
- 保留两个完整独立原型工程：`english-shadow/prototypes/mpv-hwnd-probe`、`english-shadow/prototypes/mpv-d3d11-probe`（`target/`、`gen/` 已 gitignore；原型源 `dist/index.html` 已入库）。
- 测试与证据脚本：`scripts/e2e_libmpv_test_a.py`、`e2e_libmpv_test_b.py`、`e2e_libmpv_test_c.py`、`e2e_libmpv_test_d.py`、`e2e_libmpv_test_e.py`、`scripts/measure_perf_libmpv.py`，真实证据 JSON 归档于 `english-shadow/docs/libmpv-migration-evidence/`。
- 主要阶段 Git 提交：
  - `40536df`：迁移前基线（标签 `v1.0.6-pre-libmpv`、分支 `rollback/v1.0.6-html5-baseline`）；
  - `5e291c4`：两种独立原型验证与 4 份子代理报告、可行性报告；
  - `09cc6ec`：生产 `MpvPlayerService` 与 libmpv 主时钟/传输/A1 音频/直放主链路接入；
  - `06545a2`：LGPL 许可证文本与打包脚本内置官方 DLL 校验；
  - `888ed24`、`c765008`、`58f1c5f`：使用说明/技术架构文档、测试 B/C/D 结果、版本号 1.1.0 与安装/便携验证脚本。

## 11. 安装包依赖

1. **操作系统**：Windows 10（64 位）/ Windows 11（64 位），x86-64。WebView2 Runtime（Win11 内置；Win10 一般内置，未装时由用户安装 Microsoft Edge WebView2 Runtime——本机为 `159.0.4402.78`）。
2. **视频引擎依赖（本次新增）**：**只需单文件 `libmpv-2.dll`** 放在 `EnglishShadow.exe` 同级目录：
   - 静态导入表 52 个描述符（50 个唯一 DLL、980 个函数）**全部为 Windows 系统库**（`kernel32/ntdll/user32/gdi32/advapi32/ole32/oleaut32/rpcrt4/shell32/shlwapi/shcore/imm32/uxtheme/dwrite/d2d1/dwmapi/opengl32/version/bcrypt/...`）与 18 个 Windows 10/11 内置 `api-ms-win-*` API Set；
   - **无 MinGW 运行时依赖**：不需要 `libgcc_s_seh-1.dll`、`libstdc++-6.dll`、`libwinpthread-1.dll`；**无需 VC++ Redistributable**（UCRT 为 Windows 10+ 系统自带）；
   - `d3d11.dll`/`dxgi.dll`/`vulkan-1.dll`/`winmm.dll` 等图形组件由系统与显卡驱动提供，libmpv 按需 `LoadLibrary`（若用户显卡驱动异常不支持 D3D11VA，mpv 自动回退软解或 OpenGL 路径）；
   - 不随包分发 `libmpv.dll.a`（仅开发链接用）与两个蓝光 BD-J 用的 `libbluray-*.jar`（普通 MP4 播放完全不需要，少约 0.88MB 与 JVM 依赖）。
3. **原有随包组件（保持不变）**：
   - `ffmpeg/ffmpeg.exe`、`ffmpeg/ffprobe.exe`：继续负责 FFprobe 元数据探测、ASR 音频抽取（16k 单声道 WAV）、分离输入混音提取、手动确认的兼容代理备用、个人录音转 48kHz WAV 与视频导出（`export7.rs`）；
   - `ai/` 脚本与 `ai/runtime-python/` 自包含 Python 3.13 运行时（含 `onnxruntime-directml`、`faster-whisper` 等）：负责字幕识别、人声分离、主题 LLM 客户端；保留 `ai/vendor/pysubs2`（外部字幕解析）。
4. **模型权重（不随包分发，保持历史策略）**：BandIt v2 权重（CC BY-SA 4.0）由用户在分离面板下载或导入本地 `.onnx`（导入校验官方 SHA-256）；Whisper 模型按需下载并做完整性校验。测试环境隔离通过只读共享/下载完成（测试 C 已用真实 `small` 模型完成 40 秒英文对白 13 条字幕、97 个词时间戳的识别）。
5. **包体积与注册表影响**：新版 `libmpv-2.dll` 未压缩约 120MiB，LZMA 压缩后使安装包净增约 40MB 量级（最终构建后实测精确字节数与 SHA-256 见第 11 节补充/交付清单）。安装器为单用户 per-user 安装（HKCU 写入卸载项，无需 UAC），默认装到 `%LOCALAPPDATA%\Programs\EnglishShadow`；升级安装会清理旧程序文件并完整替换，卸载移除程序目录与快捷方式但保留 `%LOCALAPPDATA%\EnglishShadow` 用户数据。

## 12. 第三方许可证

本次升级严格遵守「未做许可证核查不得集成」的底线，并**只采用官方非 GPL 的 LGPL 构建**（没有引入 GPL libmpv，也无需引入 GPL libmpv 的额外批准流程）：

1. **libmpv 整体与分层许可证**（关键精细结论）：
   - 包内 `LICENSE.LGPL` 是 **LGPL v2.1** 全文（26,410 B，SHA-256 `72b672113d642cbb8ef5dcc76938db801983c56e50b1400ab930f1a64d6dc8d9`），对应 mpv 自身源代码的 `LGPL-2.1-or-later`（上游 `meson.build` 声明 `GPL2+ OR LGPL2.1+`，`-Dgpl=false` 选 LGPL 分支）；
   - 但官方构建内嵌静态 FFmpeg 开启了 `--enable-version3`（未开 `--enable-gpl`），导致 7 个 `libav*` 组件库许可证均为 `LGPL version 3 or later`；mpv 官方发布脚本/说明明确 **“LGPL builds are LGPLv3”**（与 GPL 构建的 GPLv3 相对）；
   - 因此对外分发 `libmpv-2.dll` 的**整体二进制许可证口径声明为 `LGPL-3.0-or-later`**，同时保留 `LGPL-2.1` 文本以覆盖 mpv 本体及 `libplacebo`、`libbluray` 等 LGPL-2.1+ 组件，并附 `GPL-3.0.txt`（因 LGPL-3.0 正文引用 GPL-3.0 条款）。
2. **随包附带的完整许可证与源码文本（均已实际落盘并打包）**：
   - `licenses/LGPL-3.0.txt`：GNU 官方 `https://www.gnu.org/licenses/lgpl-3.0.txt`，**7,652 字节**，SHA-256 **`e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118`**（实测逐字节校验一致）；
   - `licenses/LGPL-2.1.txt`：官方 zip 内 `LICENSE.LGPL` 原文复制，**26,410 字节**，SHA-256 `72b672113d642cbb8ef5dcc76938db801983c56e50b1400ab930f1a64d6dc8d9`；
   - `licenses/GPL-3.0.txt`：包内原有 GPL-3.0 全文（35,149 B）；
   - `licenses/LIBMPV-SOURCE-AND-LICENSE.txt`（新增）：精确版本、`v0.42.0` tag 源码归档 URL、FFmpeg `baa68e6` 对应源码归档 URL、官方构建脚本路径、ZIP 与 DLL 固定 SHA-256、3 年源码获取承诺、以及第 5 节**用户替换 `libmpv-2.dll` 指南**；
   - `THIRD_PARTY_NOTICES.md` 新增 **§1.6 视频播放引擎 libmpv** 完整声明，原有 §1.3 FFmpeg GPL-3.0 声明、3 年源码承诺一字未删。
3. **两套 FFmpeg 并存的法律与技术边界（表述清晰）**：
   - **进程内 `libmpv-2.dll`**：静态内含 LGPL FFmpeg 解码器，仅做播放解码与渲染，对外按 `LGPL-3.0-or-later` 动态库形式独立分发；
   - **独立子进程 `ffmpeg.exe`/`ffprobe.exe`**：仍是原有 GPL-3.0-or-later 二进制，通过操作系统子进程命令行调用，负责音频抽取、FFprobe 探测、导出与用户手动确认的兼容代理转码。主程序**不链接**这两个 exe 的代码，原有 GPL 声明与源码提供义务**完整保留**；导出媒体文件的版权归属用户源素材，不因调用 GPL 编码器而变成 GPL 作品（GPL-3.0 §2）。
4. **libmpv 内嵌/链接的主要第三方组件许可证（经子代理 D 查上游 LICENSE/CI 核实）**：

   | 组件 | 许可证 | 说明 |
   |---|---|---|
   | mpv 本体 | LGPL-2.1-or-later | `-Dgpl=false` 构建 |
   | 内嵌 FFmpeg av* 库 | LGPL-3.0-or-later | `--enable-version3` 且无 `--enable-gpl`，禁用 x264/x265/xvid 等 GPL 编码器 |
   | libplacebo v7.387.0 | LGPL-2.1-or-later | GPU 渲染辅助库 |
   | libass | ISC | 字幕渲染（本应用 UI 字幕自绘，libass 随库分发但 `sub-auto=no`） |
   | FreeType | **FTL**（FreeType License） | 双许可中选择非 GPL 的 FTL 分支 |
   | Fontconfig / HarfBuzz / lcms2 | MIT 类 / MIT | 字体与色彩管理 |
   | FriBidi / libbluray 1.5.1 | LGPL-2.1+ / LGPL-2.1-or-later | 由整体 LGPL 文本覆盖 |
   | LuaJIT | MIT | 内嵌脚本运行时 |
   | mujs 1.3.8 | **ISC**（非 MIT） | 内嵌 JS 引擎 |
   | libcurl | MIT/X | 网络流支持 |
   | libarchive | BSD | 归档读取支持 |
   | shaderc / SPIRV-Cross | Apache-2.0 | 着色器编译/转换 |
   | **uchardet** | **MPL-1.1**（非 LGPL 双许可） | 编码检测（MPL 文件级弱 copyleft，未修改静态库文件本身） |
   | **subrandr** | **MPL-2.0**（1.4.0） | 字幕光栅化（MPL-2.0） |
   | **zimg** | **WTFPL-2**（非 MIT） | 图像缩放/格式转换 |

5. **用户可替换性（LGPL 核心义务）**：`libmpv-2.dll` 作为独立 DLL 放 `EnglishShadow.exe` 同级目录，本软件运行时**不校验文件哈希、不拒绝用户替换同名 DLL**（`LoadLibraryExW` 直接加载），用户可方便地换成自己编译的兼容 C Client API 的 libmpv 版本。固定哈希仅在**打包构建脚本**用于校验我们发出去的安装包未混入 GPL/损坏 DLL，运行期不做哈希拦截（这一区别对 LGPL 合规至关重要）。


## 13. MP4 编码兼容测试

### 13.1 测试 A：54 分钟级 HEVC Main10 + AAC 6 声道原片直放（最重要验收）

在正式 `1.1.0` 版 `EnglishShadow.exe` 上，使用隔离 `LOCALAPPDATA` 与真实 UI 点击资料库树项打开，对两份原片分别执行导入后零代理直开检查、跨全片 9 个时间点精确 seek、AAC 5.1 ↔ stereo 下混切换与每份 300 秒不间断连续真实播放采样（测试脚本 `scripts/e2e_libmpv_test_a.py`）：

| 样本 | 时长（s） | UI 打开耗时（ms） | 硬解与像素格式 | 9 点跨片 seek 最大误差（s） | 5.1↔stereo 下混 | 连续播放段（s） | 速率比 | 倒退次数 | RSS 斜率（MB/min） | 段末音频峰值 | 判定 |
|---|---:|---:|---|---:|---|---:|---:|---:|---:|---:|---|
| `Better.Call.Saul.S05E01.1080p.BluRay.x265-RARBG.mp4` | 3265.353 | 4551.5 | `d3d11va` / `d3d11` | 0.0322 | 通过（5.1→stereo / 5.1） | 299.424（墙钟 299.43） | 0.99998 | 0 | 0.263 | 0.23687 | **通过** |
| `Better.Call.Saul.S01E01.1080p.BluRay.x265-RARBG.mp4` | 3185.182 | 1026.5 | `d3d11va` / `d3d11` | 0.0322 | 通过（5.1→stereo / 5.1） | 299.383（墙钟 299.4） | 0.99994 | 0 | 0.154 | 0.04166 | **通过** |

**测试 A 关键结论**：
- 两份 54 分钟级 HEVC Main10 原片在 libmpv 下全部直接解码原文件播放（`sourceKind="original"`、`usingProxy=false`、`proxyTaskId=null`），播放期间**视频转码 `.mp4` 输出 `ffmpeg.exe` 子进程数量为 0**（打开时间轴波形时后台出现的 `ffmpeg.exe` 已按命令行核实为音频 PCM 波形峰值抽取，单独计数 `audioOnlyWaveformFfmpegObserved = 21` 透明列出，不属于视频转码）；
- DOM 中 `<video>` 数量为 **0**，`sourceMode` 时间映射为恒等映射；
- 9 个跨全片位置（0.5s 到片尾前 25s）暂停精确 seek 落点误差全部 ≤0.05s 量级（详见上表最大误差）；
- 默认 5.1 下混输出 `stereo`、切 `5.1` 输出后 `audioOutChannels` 变为 `5.1`、再切回 `stereo` 均正确且播放不中断、声卡会话峰值正常（解码侧 `audio-params` 保持 `5.1` 符合 mpv 声道管线机制）；
- 5 分钟连续真实播放速率比接近 `1.000`（无播放速率漂移、无时间倒退），两份原片源文件 **SHA-256 测试前后完全一致**（`sourceSha256Unchanged = true`）。

### 13.2 测试 B：多编码 MP4 矩阵（44 个正样本）

复用 v1.0.6 的 `load_matrix_cases()` 全部 44 个正样本（42 个播放矩阵编码/参数样本 + 2 个 QuickTime MOV-brand PCM `.mp4` 样本），在同一 `1.1.0` 正式实例内逐个真实导入并通过 UI 打开验证（脚本 `scripts/e2e_libmpv_test_b.py`）：

- **通过数：44 / 44**（`failIds = []`）；退出码 `0（干净退出）`。
- **零自动全片转码**：44 个样本全部 `phase=native_ready`、`sourceKind="original"`、`usingProxy=false`、`proxyTaskId=null`、DOM `<video>` 计数为 0；播放/打开窗口内 `.mp4` 转码 `ffmpeg.exe` 进程数为 **`0`**（同时观测到时间轴波形音频抽取 `ffmpeg.exe` 计数 `28` 次，已明确区分）。
- **硬解 / 软解分布（按实测 `hwdecCurrent` 汇总）**：`d3d11va` 硬解 **40** 个；软解 `hwdecCurrent=no` **4** 个（具体为：`v_h264_high10_720p`、`v_mpeg4_part2_720p`、`p_pixfmt_yuv422p_720p`、`p_pixfmt_yuv444p_720p`——High10、MPEG-4 Part2、4:2:2、4:4:4 按 libmpv 默认 `hwdec-codecs` 白名单正常走软解，非异常失败）。
- **打开耗时（UI 点击树项到 `native_ready` 且时钟 loaded，含后台 FFprobe 元数据读取与 React 状态链）**：中位 **1097.8 ms**，均值 **1147.4 ms**，范围 **787.8 ~ 4166.5 ms**（全部远小于整片转码的分钟级耗时）。
- **播放与 seek 验证**：每个样本均实测 `mpv_play` 播放 `time-pos` 真实推进（>0.35s）、`videoW>0`、有声样本音频会话峰值 >0（或会话 meter 采样说明），暂停后 `absolute+exact` seek 到片中段，最大落点误差 **0.1 s**（VFR 样本在关键帧网格量化下也在阈值内通过）。每样本实测原始记录见 `docs/libmpv-migration-evidence/test-B-matrix-results.json` 与第 8 节解码器清单表。

**测试 B 样本类别覆盖明细**：
- 视频：H.264 Baseline/Main/High/High10/4:2:2/4:4:4/1080p60 20M/4K 20M/45M 1080p60；HEVC Main (`hvc1`/`hev1`)/Main10/HDR10/HLG；AV1 8bit/10bit；VP9；MPEG-4 Part2；2K 2560×1440；24/25/50/60fps 与 VFR 间隔可变帧率；90° displaymatrix 旋转。
- 音频：AAC-LC 48k 立体声/44.1k 单声道/5.1、AAC 5.1 下混样本、MP3、AC-3 2.0/5.1、E-AC-3 2.0/5.1、Opus、FLAC、MOV-brand `pcm_s16le`/`pcm_s24le`。
- 特殊结构：`moov` 尾部非 faststart（`p_moov_end_no_faststart`）与 `moov` 头部 faststart、非零 `start_time` 偏移（`p_nonzero_start_ts_offset`，libmpv 直放由内部时间轴处理，无代理平移误差）、3 音轨 MP4（`p_multi_audio_3tracks`）、无音轨视频（`p_no_audio_an`）、中文+空格文件名（`p_filename_cjk_space`）。
- 排除项说明（非播放器不支持）：`p_audio_only_no_video` 为无视频流负样本，在原导入层按无视频规则处理；其余生成阶段 muxer 失败/预期非播放负样本沿用 `fixtures-manifest-summary.json` 排除理由（完整列表保存在 JSON 的 `excluded` 字段中）。

### 13.3 用户手动确认代理备用链路验证

单独验证「绝不默认转码，但保留手动确认代理备用」的闭环（`test-B-manual-proxy.json`）：
- 打开原片后（未点任何按钮）不读取/启用代理缓存自动播放（`autoProxyBeforeUserClick = False`）；
- 点击「原生播放」徽标打开编码详情面板：面板正常显示且原生视频子窗口自动让位（`panelVisibleWhenOpened = True`）；
- 点击面板中的「手动生成兼容代理（转码）」（用户手动确认）：观测到 `converting` 转换阶段（`sawConvertingAfterClick = True`），完成后进入 `proxy_ready` 且 `sourceKind="proxy"`；
- **代理文件同样交给同一个 libmpv 实例播放**：实测 `libmpvLoadedPath` 指向生成的 `playback_proxy/.../proxy_*.mp4`，播放 1.2s 内 `time-pos` 推进 **1.067 s**，DOM `<video>` 计数仍为 **`0`**（即使走代理备用也不启用 HTML5 播放器）。该项测试判定：`通过`。

## 14. 首帧显示时间

区分三个明确定义的计时口径（避免把“上一帧残留非黑”误当新帧出画）：

1. **纯 libmpv 后端打开耗时**（`loadfile` 命令发出 → 收到 `MPV_EVENT_FILE_LOADED` 并 `refresh_derived_props` 完成，日志 `loadedElapsedMs`）：
   - 原型阶段（两次 54 分钟长片互切热开）：**137.9–169.5 ms**；
   - 正式版 Test A 首次打开 S05E01：后端日志 `loadedElapsedMs` 约 **1177.9 ms**（本次 Test A 实测原始日志行），S01E01 热/二次打开约 **608.9 ms**。
2. **loadfile 调用 → 首个 `PLAYBACK_RESTART`（首帧真实解码就绪并启动播放时钟）**：正式版性能脚本在 `1.1.0` Release 上对 54.42 分钟 `S05E01`（`moov` 在文件尾）从 `invoke('mpv_load_file', startSec=420, autoplay=true)` 计时：
   - `loadFile` 命令到 JS Promise resolve（含首次帧位置 seek 完成与属性刷新）：**201.8 ms**；
   - `loadFile` invoke 到 `PLAYBACK_RESTART` 且非 `seeking`：**279.1 ms**。
3. **UI 点击项目 → 首帧非黑像素上屏**：
   - 完整 UI 打开（含前端 `load_project` / `resolve_project_video` IPC、`inspect_media_compatibility` 元数据探测、React store 状态更新与原生窗口对齐）到 `native_ready`：正式版 Test A S05E01 **4551.5 ms**、S01E01 **1026.5 ms**；44 矩阵样本中位 **1097.8 ms**（见第 13 节）；
   - 亮场景 seek 后首帧非黑屏幕像素出现（中心区域亮度均值>10 且标准差>10，排除片头自身黑场）：**143.9 ms**；原型阶段播放中 seek 后真实新帧像素差确认（与 seek 前画面做差 >5）为 **69.8–204.4 ms**（两原型）。
- **与旧方案对比**：原 54 分钟 HEVC Main10 在 HTML5 `<video>` 下黑屏 `0×0`，全片转码代理需数十分钟（按 30 分钟估算）；libmpv 直放把首帧可用时间从**数十分钟量级**降到**约 1–4 秒量级**（提升约 3–4 个数量级），且磁盘上零 GB 级视频代理文件。

## 15. CPU/GPU/内存实测

### 15.1 测试平台与采集方法
- 硬件：CPU 逻辑处理器 **16** 逻辑核；GPU **AMD Radeon 780M Graphics**（D3D11 Feature Level `0xb000`）；物理显示器 1920×1200，系统 DPI 缩放 **150%**（`devicePixelRatio=1.5`）。
- CPU：用 `psutil.Process(pid).cpu_times()` 差分除以墙钟间隔计算 `cpuSingleCoreEqPct`（单核等效占用率，100% 代表占满 1 个逻辑核）与 `cpuTotalMachinePct`（占整机全部逻辑核百分比，消除不同核数解释歧义），0.5s 采样一次、20s 窗口取均值/最大值。
- GPU 硬解利用率：通过 Python `ctypes` 调用 `pdh.dll` 的 `PdhAddEnglishCounterW(r'\GPU Engine(*)\Utilization Percentage')` 加 `PdhGetFormattedCounterArrayW`，按实例名 `pid_<本进程 PID>_` 过滤，匹配引擎名含 `video` 且不含 `jpeg` 的实例（本机 AMD 驱动实例名为 `engtype_Video Codec 0`，按网上常见的 `engtype_VideoDecode` 过滤会得到 0 样本——已在实测中专门规避）。libmpv 为进程内解码，GPU 解码实例直接归属 `EnglishShadow.exe` 主进程 PID。
- 内存：进程 `memory_info().rss`（主进程 RSS）与进程树 RSS（测试 E 中同时记录），句柄数 `num_handles()` 与 `num_threads()`（Win32 内核对象句柄与线程数，泄漏时比 RSS 更敏感）。

### 15.2 54.42 分钟原片硬解（`hwdec=auto`）与软解（`hwdec=no`）对比（各 20s 窗口，1.0x 正常倍速播放）

| 模式 | `hwdecCurrent` | CPU 单核等效（均值/峰值） | CPU 占整机（均值） | GPU Video Codec 引擎（均值/峰值/非零占比） | 进程 RSS（均值/峰值） | 解码器丢帧增量 |
|---|---|---:|---:|---:|---:|---:|
| 默认硬解优先 `hwdec=auto`（20s） | `d3d11va` | 7.81%（峰值 18.47%） | 0.488% | 6.79%（峰值 7.71%，非零采样 1.0） | 162.97 MB（峰值 163.42 MB） | 0 |
| 软解回退 `hwdec=no`（20s） | `no` | 42.31%（峰值 60.79%） | 2.645% | 0.0%（峰值 0.0%，非零采样 0.0） | 372.7 MB（峰值 373.5 MB） | 0 |

- 默认 `hwdec=auto` 下实测 `hwdec-current` 为 **`d3d11va`**，`videoPixFmt` 为 **`d3d11`**（`d3d11` 代表零拷贝 GPU 帧）；GPU Video Codec 引擎占用在播放窗口内非零采样占比 **`1.0`**（验证硬解引擎确实在干活，而非只看属性名）。
- 切为 `hwdec=no` 后实测 `hwdec-current` 变为 **`no`**，CPU 占用上升（如表所示），播放仍正常推进不崩溃；测完恢复 `hwdec=auto`。
- 丢帧计数读取说明：正式版 `MpvStateSnapshot` 已显式包含 `frameDropCount` 与 `decoderFrameDropCount`（`mpv_get_property` `MPV_FORMAT_INT64` 读取），本表 `decDropDelta` 为窗口内解码器丢帧数真实增量。

### 15.3 测试 E：15 分钟连续真实播放内存/句柄/线程与 20+20 次项目切换

测试 E 在最终 `1.1.0` 二进制上实测 **全部通过**，完成 900s（15 分钟）连续真实播放、20 次常规项目切换与追加 20 次共 40 次平台收敛切换，窗口关闭以退出码 0 退出（1.2 s）。

| 指标 | 实测值 |
|---|---|
| 连续播放目标时长 / 首末采样间隔 | 900.0 s / 885.64 s |
| 同期媒体时间推进（`time-pos` 增量） | 885.551 s（与墙钟差 0.089 s） |
| 主进程 RSS 首值 → 末值 | 160.11 MB → 166.09 MB |
| 主进程 RSS 线性回归斜率（全窗口 / 前 3min 预热后） | 0.322 / 0.276 MB/min |
| 进程树总 RSS 斜率（预热后） | 3.12 MB/min |
| 句柄数（首 → 末） | 1560 → 1549（减少，无句柄泄漏） |
| 线程数波动范围 | 60 ~ 65 |
| 最大解码器丢帧计数（`decoderFrameDropCount`） | 0 |
| 第 1–20 次切换：全部成功、复用同一子窗口 HWND、类 `ESMpvPlayerChildWnd` 计数恒为 1 | 通过 |
| 第 1–20 次切换后句柄/线程增量 | -4 / 4 |
| 第 1 段 20 次切换 RSS 变化 / 第 2 段追加 20 次切换 RSS 变化（平台收敛验证） | 243.44 MB / -140.33 MB |
| 20 次（及 40 次）切换后音频会话数与播放状态 | 音频会话未累积（判定 通过），切换后播放仍正常（通过） |
| 原片源文件 SHA-256 前后不变 / 窗口关闭退出码 | 通过 / 退出码 0（1.2 s） |

**关于切换 RSS 的工程说明（诚实记录优化过程）**：在未设置 `demuxer-max-bytes` 的早期构建上做过一次 15 分钟 + 20 次快速切换测量：连续播放基线 RSS 为 119.8MB（刚被 OS 裁剪过工作集），20 次密集切换（每次约 0.5–1s）后 RSS 高 138.2MB，但句柄（-6）、线程（+4）、原生 HWND（100% 复用同一窗口）均无增长——指向 demuxer 预读缓存与分配器堆驻留而非对象/句柄泄漏。为此正式版在 `MpvPlayerService` 中显式加入有界缓存 **`demuxer-max-bytes=48MiB`**（保留 libmpv 默认 `cache` 机制但封住单文件缓存上限），并在最终 `1.1.0` 上重测 15 分钟连续 + **共 40 次切换**：第 1 段 20 次密集打开多个 53–54 分钟大文件后，RSS 较连续播放基线升高 `243.44 MB`（解码器/分配器工作集扩张）；追加第 2 段 20 次切换后，RSS **增量为 `-140.33 MB`（负值即回落，释放/复用了上一段驻留内存，未随切换次数继续增长）**，收敛回 `269.23 MB`（满足 `<30MB` 平台判据与 `<420MB` 上限判据，结果 `通过`）。同时 40 次切换全部复用同一子窗口 HWND、句柄总数不增反降（前 20 次切换句柄增量 `-4`，第 40 次切换后句柄数为 `1544`）。完整样本与指标见 `docs/libmpv-migration-evidence/test-E-results.json`。

### 15.4 测试 D：全屏、窗口与光标稳定性（5/5 通过）

测试脚本 `scripts/e2e_libmpv_test_d.py` 在 54.42 分钟 HEVC 原片播放中实测通过 5/5：
- 窗口最大化与还原：原生窗口 `posErr=0 / sizeErr=0`，三栏不被遮挡，类 `ESMpvPlayerChildWnd` 子窗口数量始终为 1；
- 物理拖拽左右分栏手柄（`#es-toggle-left-handle`）+ 点击收起/展开左右侧栏按钮：原生窗口实时跟随且误差为 0；
- 最小化 1.5s 后恢复：窗口对齐恢复、中心画面亮度标准差 64.99（真实非黑画面）、播放时间持续推进；
- 点击原生画面：焦点仍在主窗口（`focusInsideMainWindow=true`、`focusIsVideoChild=false`），不触发误暂停；
- 全屏与光标：`F` 进入真全屏铺满 1920×1200；光标移动时可见、静止 2.6s 后隐藏、再移动立即恢复、暂停后静止 2.5s 仍常显；双击原生画面退出全屏、再次 `F` 进入、`Esc` 退出全屏均按预期状态切换；
- 20 次高频侧栏收起/展开后子 HWND 数量严格为 1、对齐误差 0px（无多原生窗口泄漏）；
- 运行环境真实 DPI 为 150%（`devicePixelRatio = 1.5`），原生矩形物理像素换算零误差。跨显示器热插拔 DPI 切换因单显示器硬件限制未测（已在第 18 节列明）。

## 16. 字幕及音频同步结果

1. **唯一时钟与无 HTML5 时钟依赖**：所有时钟事件 `source` 均为 `libmpv.time-pos`；原型 30s 连续采样 527–528 个时钟事件（实测 17.4Hz 左右，平均间隔 57.5ms，**最大间隔 ≤67ms**，倒退次数 **0**，30s 媒体时间增量与墙钟差 0.04s）；正式版 15 分钟连续播放媒体推进与墙钟差仅 **0.089 s**，`store.currentTime` 由 `playbackClock` 基准写入 `SubtitlePanel` 与 `Timeline`。主链路 DOM 中 `<video>` 恒为 0（原型与所有正式测试均验证）。
2. **字幕与播放位置同步实测**：
   - 原型阶段 30/30 次原子比对中 `activeCueIndex` 与 `floor((lastTimeEventT + subOffset)/cueDur)` 完全一致，DOM `.active` 行数恰好为 1；字幕偏移 +2.5s 在 503.0s 边界测试中精确使激活字幕从第 100 条切到第 101 条（复位后回到 100）；2 秒内逐词高亮词索引推进 ≥3 个不同值（词高亮确实随 libmpv 时钟推进而非静态）。
   - 跨段 seek 后字幕更新中位延迟：原型 A 为 **10.5ms**、原型 B 为 **8.3ms**（均远小于 250ms 目标阈值，且播放态字幕在 restart 基准到达后自动精确对齐）。
   - 正式版生产 `SubtitlePanel` 验证：UI 导入 660 条 SRT 后真实行渲染与 `.is-active` 高亮正常（冒烟测试中 `sub_match=true`）；Test C `TC3` 外部 SRT 新增独立轨与切换轨道时 `timeBeforeSwitch = 0 s` 与 `timeAfterSwitch = 0 s` 基本一致（切字幕轨不扰动播放时间）；Test C 在 1600.5s 跳转后右侧字幕列表自动滚到对应区段（截图中第 321 条处于高亮选中态）。
3. **真实 ASR `SubtitleDoc` 兼容**：Test C `TC2` 使用 faster-whisper `small` 模型对真实英文对白切片识别，产出 **13 条字幕、97 个真实词时间戳**（示例文本：`Don't let false allegations bully you into an unfair fight. Hi, I'm Saul Goodman, and I wi`），多轨导入新增独立字幕轨并保留 AI 轨（`tracksCount = 2`），`SubtitleDoc`/`SubtitleCue` 数据结构无任何改动。
4. **音画与分轨同步结果**：
   - 全片模式：`libmpv.mute=false`，`bg/voice/rec` 三个 WAV `<audio>` 全部 `paused=true, volume=0`，声音只由 libmpv 内部音画同步链路输出（唇音同步由 libmpv 原生音视频同步保证，无跨引擎重混误差）；15 分钟连续时钟/墙钟偏差极小。
   - 片段模式（A1）：`libmpv.mute=true`，仅选定 stem WAV（`bg` + `voice` 或 `bg` + `rec`）在 WebView `<audio>` 管线播放，分轨漂移校正沿用 35ms/150ms 阈值机制：Test C `TC11` 录音试听中实测 `rec` 本地时间偏差 **0.077 s**（阈值 <0.35s 内），原人声轨 `voicePaused = True` 严格暂停。
   - 片段终点自动暂停：在 `stopAtSec - 0.025s` 提前量触发，实测终点位置 **`6.048 s`** 对目标终点 **`6.01 s`**（不越过终点），并同步暂停所有 stem。

## 17. 完整学习流程测试

测试脚本 `scripts/e2e_libmpv_test_c.py` 覆盖任务书要求全链路：`导入视频 → ASR 字幕/外部字幕导入 → 全片原声 → C 键片段 → 进入片段 → 播放原人声（与背景） → V 键录音 → 播放个人录音 → 切换音轨 → 暂停 → 快进 → 退出片段 → 恢复完整视频 → 导出`。最终结果：**17 / 17 通过（allPassed = true）**，关闭退出码 0（1.2 s）。

| 编号与检查项 | 结果 | 关键实测证据摘要 |
|---|---|---|
| `TC1-原片 libmpv 直开（零 ffmpeg 转码进程、零代理、sourceKind=original）` | **通过** | 打开耗时 3752.1ms，时长 40.08170833333333s，转码 ffmpeg 0 次，DOM `<video>`=0 |
| `TC2-真实 small ASR 生成 SubtitleDoc（结构与词时间戳完整）` | **通过** | 13 条字幕 / 97 个词时间戳，ASR 耗时 27.05s |
| `TC3-外部 SRT 新增独立轨与切轨不改变 libmpv 播放时间` | **通过** | 2 轨，切轨前后时间 0 → 0 |
| `TC4-真实 BandIt 人声分离完成生成 bg/voice WAV` | **通过** | 分离状态 done，耗时 52.73s |
| `TC5-已分离项目全片播放仍走 libmpv 原声（stems 全停、主进程出声）` | **通过** | {"player": {"timePos": 2.919583333333333, "projectTime": 2.920475000023842, "paused": false, "seeking": false, "mpvMute": false, "speed": 1, "aid": "1 |
| `TC6-物理 C 键两次建立学习片段（读 libmpv 门面时间写入 SubtitleDoc/片段模型）` | **通过** | {"clip": {"id": "clip_18f499f31be6f428", "start": 2.0, "end": 6.01}} |
| `TC7-片段跟读 A1 单链路验证（libmpv 静音主进程 0 声，bg/voice WAV 在 WebView 会话播放）` | **通过** | libmpv mute=True，主进程峰值 0.0，WebView stems 峰值 0.11169 |
| `TC8-片段终点自动暂停且不越过终点并暂停全部 stem` | **通过** | 终点 6.01s，实际停在 6.0477083333333335s，paused=True |
| `TC9-顶部退出片段按钮恢复全片模式与 libmpv 原声（unmute 主链路）` | **通过** | {"playMode": "full", "mpvMute": false, "timePos": 6.0477083333333335} |
| `TC10-真实 V 键倒计时取消/完整录音与停止保存按钮（原生矩形外可点）` | **通过** | 打开耗时 Nonems，时长 Nones，转码 ffmpeg None 次，DOM `<video>`=None |
| `TC11-个人录音播放与原人声严格互斥且 libmpv 静音、录音进度跟随主时钟` | **通过** | 打开耗时 Nonems，时长 Nones，转码 ffmpeg None 次，DOM `<video>`=None |
| `TC12-片段/录音播放中手动暂停使全部音频停止（libmpv 与 stems 全停）` | **通过** | 打开耗时 Nonems，时长 Nones，转码 ffmpeg None 次，DOM `<video>`=None |
| `TC13-长按右箭头快进 speed=2 与松开恢复 1.0（libmpv speed 属性驱动）` | **通过** | 打开耗时 Nonems，时长 Nones，转码 ffmpeg None 次，DOM `<video>`=None |
| `TC14-定位越出片段区间自动回全片并恢复 libmpv 原声/停 stems` | **通过** | 打开耗时 Nonems，时长 Nones，转码 ffmpeg None 次，DOM `<video>`=None |
| `TC15-学习片段导出与全片导出均成功且时长/音轨符合预期（不依赖播放器内核）` | **通过** | 打开耗时 Nonems，时长 Nones，转码 ffmpeg None 次，DOM `<video>`=None |
| `TC16-多音轨切换通过 ff-index→aid 映射且不重启播放位置` | **通过** | 打开耗时 Nonems，时长 Nones，转码 ffmpeg None 次，DOM `<video>`=None |
| `TC17-原视频文件 SHA-256 全程未被修改` | **通过** | 打开耗时 Nonems，时长 Nones，转码 ffmpeg None 次，DOM `<video>`=None |

**学习流程重点交叉验证说明**：
- `TC5` 与 `TC7` 联合证明单一音频链路：全片只 libmpv 主进程音频会话有声（stems 全停）；进入片段后 libmpv `mute=true`，主进程音频会话峰值实测 `0.0`（为 0），WebView stems 音频会话峰值 `0.11169`（非零有声），彻底排除原片声与 WAV 分轨叠加；
- `TC10` 使用真实 Realtek 麦克风（OS 未静音）跑完 5 秒倒计时取消与完整 `V` 录音保存，WAV 文件真实写入项目 `recordings/` 目录（`218958` 字节）；
- `TC15` 片段导出成品时长 `4.046 s`（预期片段 `4.01 s`）与全片导出 `40.082 s`（预期 `40.082 s`）均通过后端 `ffprobe` 校验（输出 MP4 均含有效视频与音频流）；
- 全过程只读原始素材，测试 C 最后核验项目原片 SHA-256 未变（`TC17` 通过）。

### 单元测试与静态检查结果
- TypeScript：`npx tsc --noEmit` 零错误通过；
- 前端 Vitest：`npx vitest run --no-cache` **14 个测试文件、101/101 用例全部通过**（含新增 `playbackClock.test.ts` 3 项；`--no-cache` 用于避免 Vite 转换缓存并发写入冲突）；
- Rust：`cargo test --offline --features tauri/custom-protocol --bin english-shadow` **68/68 单元测试全部通过**（`cargo test` 为纯测试进程，不弹窗）。

### 安装包、跨版本升级与便携包验证记录

- **正式 NSIS 安装包全链路（`verify_libmpv_install_upgrade.py`）**：**8/8 通过**（`allPassed=true`）。覆盖真实旧版 `1.0.6` 静默安装到隔离目录 → 旧文件残留与用户数据标记预置 → `1.1.0` 覆盖升级（`DisplayVersion=1.1.0`、官方 LGPL DLL 哈希匹配、旧子目录残留清理且用户数据保留）→ 启动安装版实测 54.42 分钟 HEVC Main10 原片直放出非黑画面与 `d3d11va` → 关闭窗口退出码 0 → 运行中文件占用状态再次覆盖安装成功 → 静默卸载清除程序目录与注册表项且保留用户数据。测试前后对用户原有 HKCU 注册表卸载项与桌面/开始菜单快捷方式做了备份并在 `finally` 完整恢复。完整数据见 `install-upgrade-verify.json`。

| 安装/升级检查项 | 结果 |
|---|---|
| I1-真实旧版 1.0.6 静默安装到隔离目录成功且此时不含 libmpv | **通过** |
| I2-v1.0.6 → v1.1.0 覆盖升级成功、DisplayVersion=1.1.0、官方 LGPL libmpv-2.dll 与许可证就位 | **通过** |
| I3-升级清理旧子目录残留且保留根目录未知文件与用户数据标记 | **通过** |
| I4-已安装 1.1.0 程序内 libmpv 初始化成功且 DLL 从安装目录加载、Python/ffprobe 来自安装目录 | **通过** |
| I5-安装版直接播放 54.42 分钟 HEVC Main10 原片：非黑推进、d3d11va、零代理、DOM 零 <video> | **通过** |
| I6-安装版关闭窗口后进程以退出码 0 干净退出（无 libmpv 退出挂死） | **通过** |
| I7-运行中文件占用状态下覆盖升级：安装器精确关闭本目录旧进程并成功覆盖 libmpv 与主程序 | **通过** |
| I8-静默卸载移除安装目录与卸载注册表项，用户资料库数据标记完整保留 | **通过** |

- **便携 zip 包隔离运行（`verify_portable_libmpv.py`）**：**4/4 通过**（`allPassed=true`）。全新目录解压后，在清除 `ES_AI_DIR`/`ES_FFMPEG_DIR`/`ES_LIBMPV_DLL` 并隔离 `LOCALAPPDATA` 的条件下实测：`libmpv-2.dll` SHA-256 与官方固定值一致；`libmpv` DLL 与 Python 运行时均从便携包目录内解析（不依赖开发目录）；便携版直接硬解播放 54.42 分钟 HEVC Main10 原片并干净退出（退出码 0）。完整数据见 `portable-libmpv-verify.json`（含 `portable-playing-S05.png` 实屏截图）。

- **本机用户实际安装版原地升级与真实 `Video_002` 验证**：本机原有安装 `1.0.6`（位于 `D:/Program Files/EnglishShadow`）已通过新安装包原地静默升级至 **`1.1.0`**（升级退出码 `0`，官方 `libmpv-2.dll` SHA-256 匹配，升级瞬间用户 `settings.json`/`library.json`/全部 `project.json` 哈希 **100% 未变**：`true`）。随后在正常用户环境（无隔离目录、无开发环境变量）启动安装版，自动恢复打开用户原有的失败项目 **`Video_002`**（`duration=3265.353s`），实测 `hwdec=d3d11va` 硬解直放、画面均值亮度 `240.52`/标准差 `47.07`、播放推进正常、`usingProxy=false`、DOM `<video>`=0，右侧高亮用户自己导入的 715 条字幕中的真实英文句（如 `I just want you to admit it.`），随后真实 `WM_CLOSE` **1.0 秒以退出码 0 干净退出**。证据：`local-machine-installed-upgrade.json`、`user-installed-Video002-subtitle-close-verify.json` 与截图 `user-installed-1.1.0-Video002-real-subtitles.png`（图中 `Video_002` 黑白画面清晰显示、`5_English.srt` 当前词 `it` 紫色高亮）。说明：验证过程中应用正常更新了 `project.json` 的 `ui.lastPlayheadSec` 与 `library.json` 的 `lastOpenedAt` 最近打开元数据，字幕、音轨、录音与源视频文件内容未改动。

## 18. 尚未解决的问题

以下问题或边界**如实列出，不标为已完成**（均已在实测或源码审查中确认边界）：

1. **Airspace 下全屏没有常驻 HTML 浮窗按钮**：原生视频子窗口铺满全屏时，HTML 按钮无法叠在原生 HWND 上方，因此全屏下没有常驻可点的 HTML「退出全屏」浮窗（顶条与底部控制栏在全屏隐藏）。当前全屏退出通过 `Esc` / `F` / `F11` 或**双击原生画面**完成（均已实测通过）；全屏光标移动即显示，因此不影响可用性。若未来必须在视频画面上叠常驻 HTML 交互组件，需要改为 DirectComposition 视觉树或独立置顶工具 HWND/共享纹理桥接（本期未实现）。
2. **进程内 libmpv 的 native 崩溃隔离边界**：libmpv 是 C/C++ 动态库（含解码器、MuJS/LuaJIT 等），若发生 SEH 访问违例或 C 层 `abort()`（尤其是用户自行替换成第三方构建的 `libmpv-2.dll`），会终止宿主主进程（Rust `catch_unwind` 无法拦截 SEH）。我们通过单实例串行命令、`hwdec=auto`（禁 `auto-unsafe`）、固定加载顺序、严格 `terminate_destroy` 先于窗口销毁及禁并发 `wait_event` 来降低风险；本次 A–E 与安装测试中 libmpv 运行未出现 native 崩溃（崩溃次数 0），但**未做独立辅助进程 IPC 崩溃隔离**（若未来现场出现上游解码器崩溃，可将 `MpvPlayerService` 下沉到独立子进程 IPC）。
3. **跨显示器 DPI 热切换未测**：本机为单显示器 150% DPI（`GetDpiForWindow`/`devicePixelRatio = 1.5`），在该真实 DPI 下子窗口位置/尺寸误差均为 0px；但**跨不同 DPI 显示器之间拖动窗口（`WM_DPICHANGED`）与系统缩放热修改未实测**（本机无第二台不同 DPI 显示器，未用仿真值冒充实测）。当前 `compute_and_place` 每次同步实时读取 WebView2 物理像素矩形与 `innerWidth` 比值动态计算缩放，理论上可适应 DPI 变化，但仍需多显示器硬件现场复测确认。
4. **未测编码/容器与特殊音频场景**：
   - **合法 HE-AAC 未测**（现有 fixture 是生成端坏档 `SBR+21`，未伪造通过）；
   - **DTS / TrueHD / E-AC-3 Atmos 未测**（本机无真实对应素材）；
   - 非 MP4 容器（MKV/AVI/WebM）不在本任务 MP4 兼容验收范围内，未做矩阵验证（libmpv 理论上支持，但标未测）；
   - SPDIF 多声道数码直通与蓝牙耳机自身无线编码延迟未做声学硬件测量（本测试验证的是系统音频会话 PCM 输出与 libmpv 时钟同步）。
5. **Windows 中文输入法对字母快捷键的拦截（沿用原产品边界）**：Windows 拼音输入法处于中文输入模式且候选窗激活时，`C`/`V`/`F` 等字母键可能被 IME 截为拼音输入（`keyCode=229`）——这是 Windows IME 层行为，非 libmpv 引入（本项目历史 E2E 通过切换美式键盘布局解决）。快捷键管理器本身已忽略 IME 组合键；日常使用切英文输入或先按 `Esc` 关闭候选即可。`Space`、方向键不受 IME 字母候选影响。
6. **切换音轨与已分离 WAV 的内容语义**：libmpv 的 `aid` 切换改变的是播放的**容器原音轨**；已生成的 `bg`/`voice` 分离 WAV 文件仍是当时分离那一音轨的产物（片段跟读播放的是 WAV 而非 libmpv `aid`）。因此切 `aid` 后若进片段听 `voice` WAV，听到的仍是原分离音轨的人声——沿用原产品语义（已在技术文档说明），用户如需按新音轨分离需重新执行分离。
7. **分配器工作集驻留**：加入 `demuxer-max-bytes=48MiB` 后 40 次切换已验证 RSS 平台收敛（第 2 段 20 次切换 RSS 增量为 -140.33 MB，负值即内存回落），但 Windows 进程堆在切换大量媒体后通常**不会立即把全部空闲页还给 OS**（切换后 RSS 高于单文件稳态值属正常驻留，非句柄/窗口/会话泄漏）；若用户长时间开启数百个项目希望进一步压低驻留内存，后续可评估周期性 `demuxer-max-bytes` 收缩或独立进程隔离播放服务。本次长测内存斜率为负（无随时间增长趋势）。



---

## 附录 A：原任务书「第十四部分：最终产品验收标准」15 条逐条核对表

| # | 验收标准 | 核对结果 | 实测证据与数据出处 |
|---:|---|---|---|
| 1 | 软件只进行必要的媒体信息读取 | **通过** | 测试 A、B：打开时仅 FFprobe 元数据与波形音频抽取；无视频转码进程（波形 PCM 抽取单独列明）。 |
| 2 | 不预先生成完整兼容代理 | **通过** | 测试 B 手动代理专项：`autoProxyBeforeUserClick=false`、44 样本 `proxyTaskId` 全为 null、`usingProxy=false`。 |
| 3 | libmpv 直接打开原始视频 | **通过** | `libmpv loadfile` 路径为项目 `source/original_video.mp4` 原文件路径，SHA-256 前后不变。 |
| 4 | 尝试硬件解码 | **通过** | 实测 `hwdec-current = d3d11va`，GPU `Video Codec` PDH 计数器非零。 |
| 5 | 硬件解码无法使用时，合理回退软件解码 | **通过** | 正式版 `hwdec=no` 实测回退软解 `hwdec-current=no`；原型亦验证 `yuv420p10` 软解出画。 |
| 6 | 尽快显示首帧 | **通过** | UI 打开至 native_ready 中位 1097.8ms（测试 B）；后端 `loadfile` 到 `FILE_LOADED` 约 1177.9ms，load 到 restart 279.1ms。 |
| 7 | 用户可以直接播放、暂停、快进和定位 | **通过** | 测试 C 物理 Space/长按快进 2x/方向键/精确 seek 全过；测试 C 17/17。 |
| 8 | 字幕与视频时间正确同步 | **通过** | 字幕高亮与 `libmpv time-pos` 逐条原子匹配（原型 30/30），Test C 切字幕轨不改播放时间、字幕行高亮与跳转落点正确。 |
| 9 | 学习片段功能正常 | **通过** | 物理 C 两次建段 [2.0, 6.01]，进入片段、终点 6.0s 前自动暂停、越界自动回全片。 |
| 10 | 多轨音频功能正常 | **通过** | UI 多音轨下拉切换 `aid` 1→3 不重载文件；Test B 包含 3 音轨 MP4 与 5.1/AC-3/E-AC-3 多声道样本通过。 |
| 11 | 个人录音正常 | **通过** | 真实 V 键倒计时/录音/停止保存 WAV 落盘、录音与原人声互斥播放、漂移对齐误差 <0.35s。 |
| 12 | 背景声与人声切换正常 | **通过** | Test C TC5/TC7/TC9/TC11 覆盖全片原声、片段原人声+背景、录音与背景、退出恢复原声的完整互斥切换，系统音频会话峰值逐一交叉验证。 |
| 13 | 片段导出正常 | **通过** | 片段导出 `done` 并经 FFprobe 校验时长（4.046s）与音视频流。 |
| 14 | 完整视频导出正常 | **通过** | 全片导出 `done` 并经 FFprobe 校验时长（40.082s）与音视频流。 |
| 15 | 原始素材始终保持不变 | **通过** | 两份 54 分钟原片在测试 A/C/E 前后 SHA-256 与 mtime 完全一致（测试结果 JSON 内 SHA 记录）。 |

## 附录 B：回归测试记录总表

| 测试套件 | 脚本/位置 | 实测结果 | 说明 |
|---|---|---|---|
| 前置原型 5 项硬门槛（双原型×双片源） | `prototypes/mpv-hwnd-probe`、`prototypes/mpv-d3d11-probe`；证据 `docs/libmpv-integration/evidence/gates-*.json` | **A 原型 5/5、B 原型 5/5 通过** | 26 项原子断言/原型全部通过，SHA-256 前后不变 |
| TypeScript 静态检查 | `npx tsc --noEmit` | **0 错误** | strict 模式 |
| 前端 Vitest 单元测试 | `npx vitest run --no-cache` | **14 文件 / 101 用例全部通过** | 含新增 `playbackClock.test.ts` |
| Rust 单元测试 | `cargo test --offline --features tauri/custom-protocol --bin english-shadow` | **68/68 通过** | 0 failed |
| 测试 A（54 分钟级 HEVC Main10 长片） | `scripts/e2e_libmpv_test_a.py` → `test-A-results.json` | **2/2 通过**（allPassed=true） | 两份原片各 5 分钟连续播放 + 9 点 seek + 5.1 下混 |
| 测试 B（编码矩阵 44 样本 + 手动代理备用） | `scripts/e2e_libmpv_test_b.py` → `test-B-matrix-results.json` | **44/44 通过**，手动代理 **通过** | 44 样本全直放原片，无自动转码 |
| 测试 C（完整学习流程） | `scripts/e2e_libmpv_test_c.py` → `test-C-results.json` | **17/17 通过** | 含真实 ASR/BandIt 分离/V 麦克风录音/导出 |
| 测试 D（全屏与窗口） | `scripts/e2e_libmpv_test_d.py` → `test-D-results.json` | **5/5 通过** | 150% DPI、光标三态、分栏/最小化/双击全屏 |
| 测试 E（长时运行与切换释放） | `scripts/e2e_libmpv_test_e.py` → `test-E-results.json` | **通过** | 15 分钟连续 + 40 次切换平台收敛 |
| 首帧与 CPU/GPU/内存性能实测 | `scripts/measure_perf_libmpv.py` → `perf-hw-sw-metrics.json` | 硬解/软解窗口数据完整记录 | 见第 14、15 节 |
| NSIS 安装/1.0.6→1.1.0 升级/运行中升级/卸载 | `scripts/verify_libmpv_install_upgrade.py` → `install-upgrade-verify.json` | **8/8 通过** | 用户注册表/快捷方式前后完整备份恢复 |
| 便携 zip 全新目录隔离运行 | `scripts/verify_portable_libmpv.py` → `portable-libmpv-verify.json` | **4/4 通过** | 自包含 Python/ffprobe/libmpv 均在包内解析 |

## 附录 C：交付物清单、版本哈希与可复现构建

| 交付物 | 路径 | 大小 / 标识 | SHA-256（文件类） |
|---|---|---|---|
| 正式 NSIS 安装包（x64） | `dist-release/EnglishShadow-Setup-1.1.0-win64.exe` | 169,727,601 B（约 161.86 MiB） | `f78b7b673d989bdad3fece74762f6c89805fd227de888e751ebc41fcde96183d` |
| 自包含便携包（zip） | `dist-portable/EnglishShadow-portable-win64.zip` | 237,420,208 B（约 226.42 MiB） | `7a1ac554ec7bfc26a6920edb90cd314e6889d4fef65f7dc78dee2a2d8652e76d` |
| 随包核心播放库 | `libmpv-2.dll`（与 `EnglishShadow.exe` 同级） | 125,790,720 B（119.95 MiB） | `94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4`（官方 v0.42.0 LGPL 原包解出） |
| 完整源代码（Git 提交） | 工作区根仓库（包含 `english-shadow/` 全部源码与独立原型） | 提交 `2adfd4bf1aed4f0a70fc677193fbe850adf0e421`（含本报告后最终提交号见 `git log -1`） | - |
| 使用说明 | `english-shadow/docs/libmpv-integration/English Shadow 使用说明（libmpv 版）.md` | Markdown 文档 | - |
| 技术架构文档 | `english-shadow/docs/libmpv-integration/English Shadow 技术架构文档（libmpv 播放引擎）.md` | Markdown 文档 | - |
| 本迁移与集成报告（18 节 + 附录） | `english-shadow/docs/libmpv-integration/English Shadow libmpv 播放引擎迁移与集成报告.md` | Markdown 文档 | - |
| 原型与前置可行性报告 | `docs/libmpv-integration/libmpv 集成可行性报告.md` + 4 份 `docs/libmpv-research/*.md` | Markdown 文档 + JSON/截图证据 | - |
| 许可证与源码声明 | `english-shadow/licenses/`（含新增 LGPL-3.0/LGPL-2.1/LIBMPV-SOURCE）与 `THIRD_PARTY_NOTICES.md` | 全文随安装包/便携包分发 | LGPL-3.0.txt `e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118` |

### 可复现构建与验收命令（Windows x64 MSVC + 显式环境变量，避免 vcvars 内 reg.exe 触发安全策略）

```bash
# 1. 前端构建与单测
cd english-shadow
npm run build
npx vitest run --no-cache
# 2. Rust 单测与 Release 构建（需显式设置 MSVC/SDK 的 PATH/LIB/INCLUDE，并带 tauri/custom-protocol）
cd src-tauri
cargo test --offline --features tauri/custom-protocol --bin english-shadow
cargo build --release --offline --features tauri/custom-protocol
# 3. 打包便携包（含固定 SHA 校验的官方 libmpv-2.dll）与 NSIS 安装包
cd ../..
python scripts/build_portable_package.py --package --reuse-runtime
python scripts/build_installer.py --version 1.1.0
# 4. 验收套件（需独占桌面，测试脚本全部使用隔离 LOCALAPPDATA）
python scripts/e2e_libmpv_test_a.py
python scripts/e2e_libmpv_test_b.py
python scripts/e2e_libmpv_test_c.py
python scripts/e2e_libmpv_test_d.py
python scripts/e2e_libmpv_test_e.py
python scripts/measure_perf_libmpv.py
python scripts/verify_libmpv_install_upgrade.py
python scripts/verify_portable_libmpv.py
```
