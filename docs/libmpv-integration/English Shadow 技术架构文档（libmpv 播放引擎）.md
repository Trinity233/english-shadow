# English Shadow 技术架构文档（libmpv 播放引擎）

> 本文档描述 English Shadow 正式采用 libmpv 替换 HTML5 `<video>` 主播放链路后的运行时架构、线程与状态模型、音频路由、时钟供给、窗口嵌入与部署接口契约。

---

## 1. 架构总览

```
┌──────────────────────────── Windows 桌面进程：EnglishShadow.exe ────────────────────────────┐
│                                                                                           │
│  React UI 层（WebView2）                                                                   │
│  ├─ VideoPlayer.tsx        三栏容器 + 顶部状态条 + #es-mpv-native-stage + 底部控制栏        │
│  ├─ SubtitlePanel.tsx      SubtitleDoc/SubtitleCue 高亮、逐词高亮、点击跳转（订阅 currentTime）│
│  ├─ Timeline.tsx           播放头与轨道（读取 store.currentTime / 调用 seekTo）              │
│  └─ App.tsx                快捷键注册（shortcutManager）→ playerController / clip / record  │
│                                                                                           │
│  播放桥接模块（src/modules/）                                                              │
│  ├─ libmpvClient.ts        类型化 Tauri invoke 与 listen 封装                               │
│  ├─ playbackClock.ts       唯一主时钟基准（libmpv time-pos + 有限外推 + generation 过滤）    │
│  ├─ libmpvTransport.ts     libmpvSession 单例 + LibMpvMediaFacade（EngineMediaElement）     │
│  ├─ playerController.ts    togglePlay / seekTo / seekBy / 长按快进(2x speed)/回退(节流seek) │
│  ├─ audioEngine.ts         多轨混音引擎（bg/voice/rec WAV 漂移校正 + A1 主静音确认防双声）    │
│  ├─ mediaCompatStore.ts    导入/打开编排：FFprobe 元数据 → libmpv 直开；手动确认代理备用     │
│  ├─ cursorController.ts    光标单一决策状态机（驱动 WebView CSS 与原生 HWND 光标）           │
│  └─ windowController.ts    桌面真全屏（set_fullscreen）与原生全屏对账                        │
│                                                                                           │
│  ════════════════════════ Tauri IPC（命令 invoke + 低频/事件 emit） ═══════════════════════ │
│                                                                                           │
│  Rust 宿主层（src-tauri/src/）                                                             │
│  ├─ mpv_ffi.rs             LoadLibraryExW + GetProcAddress 动态加载与 libmpv C ABI 封装     │
│  └─ mpv_player.rs          MpvPlayerService（单例）                                        │
│      ├─ 主线程专用子 HWND（WS_CHILD | WS_CLIPSIBLINGS，wid）                                │
│      ├─ 单一事件线程：mpv_wait_event 独占读取事件、定时 50ms 读取 time-pos                  │
│      ├─ cmd_lock 串行化状态修改命令；Condvar 等待 FILE_LOADED/END_FILE/PLAYBACK_RESTART      │
│      └─ 严格销毁顺序与 RunEvent::ExitRequested/Exit 清理钩子                                │
│                                                                                           │
└─────────────┬────────────────────────────────────────────┬─────────────────────────────────┘
              │ 动态加载 C Client API                      │ 子进程 stdio/CLI（独立进程）
              ▼                                            ▼
   libmpv-2.dll（官方 v0.42.0 LGPL 构建）        ffmpeg.exe / ffprobe.exe（GPL-3.0，原职责）
   ├─ vo=gpu (D3D11) 渲染到专用子 HWND            ├─ ffprobe：媒体元数据探测（只读）
   ├─ hwdec=auto (d3d11va) 硬解/软解回退          ├─ 音频抽取（ASR / 分离输入 WAV）
   ├─ WASAPI 音频输出（full 模式原声 / clip 静音）└─ FFmpeg 导出混音编码（与播放器解耦）
   └─ 内嵌 LGPL FFmpeg 解码器（仅播放）                ＋ 仅在用户手动确认时生成兼容代理
```

**关键边界**：
- 播放画面与全片原声只来自 `libmpv-2.dll`（进程内动态库）；
- 主链路**不存在任何 HTML5 `<video>` 元素**，也从不把 HTMLVideoElement 当作隐藏第二播放器提供时间；
- `bg`/`voice`/`rec` 三个 `<audio>` 只播放分离或录音得到的 **WAV 文件**，在全片模式下全部 `pause()` 且 `volume=0`；
- `ffmpeg.exe` 继续承担音频抽取、探测与导出（含手动代理备用），不直接绘制播放窗口。

---

## 2. 模块与文件职责

### 2.1 Rust 层
- **`src-tauri/src/mpv_ffi.rs`**
  - 纯 `extern "system"` 动态加载 `LoadLibraryExW(path, NULL, LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS)`（`0x1100`），只从 DLL 目录与系统默认安全目录搜索依赖，避免 CWD/PATH 劫持；
  - 函数指针绑定 `mpv_client_api_version`（返回 `unsigned long` → Windows `c_ulong`）、`create/initialize/destroy/terminate_destroy/free`、`set_option_string/set_property_string/get_property/set_property/command/observe_property/wait_event/request_log_messages/error_string`；
  - `MpvApi` 为只读函数指针表（`unsafe impl Send + Sync`），`HandleAddr(usize)` 提供类型化 `get_double/get_i64/get_flag/get_str`（对返回字符串调用 `mpv_free` 防内存泄漏）与 `set_prop_*`/`cmd`/`observe`。
- **`src-tauri/src/mpv_player.rs`**
  - `MpvPlayerService`（以 `Arc<MpvPlayerService>` 注册进 Tauri `manage`）；
  - `mpv_ffi` 事件常量严格按 v0.42 头文件：`SHUTDOWN=1, LOG_MESSAGE=2, END_FILE=7, FILE_LOADED=8, VIDEO_RECONFIG=17, AUDIO_RECONFIG=18, SEEK=20, PLAYBACK_RESTART=21, PROPERTY_CHANGE=22`；`MPV_END_FILE_REASON_EOF=0, STOP=2, QUIT=3, ERROR=4`。

### 2.2 前端层
- **`playbackClock.ts`**：不依赖 Zustand store（无循环 import 风险）。持有媒体容器时间基准 `baseMediaSec`、本地 `performance.now()` 接收时间、速度、`paused`、`seeking`、`ended`、`generation`。
  - `applyClock/applyState`：丢弃 `event.generation < currentGeneration` 的跨项目旧事件；`generation` 增大时前进基准。
  - `getSmoothMediaTimeSec()`：仅当 `loaded && !paused && !seeking && !ended` 时按 `(now - receivedWallMs)/1000 * speed` 外推，封顶 `base + 0.2*speed`，并做单调不回退保护（-1ms 容差）；暂停/seek 期间恒返回基准值。
- **`libmpvTransport.ts`**
  - `LibMpvMediaFacade` 实现 `EngineMediaElement` 结构接口：`currentTime`（媒体秒，getter 取 `getSmoothMediaTimeSec()`，setter 置本地 seek 基准并调用 `mpv_seek(sec, exact=true)`）、`muted`（getter 取后端确认状态，setter 调 `requestMute`）、`playbackRate`（映射 `mpv_set_speed`）、`paused`/`duration`/`ended`/`play()`/`pause()` 与 DOM 风格事件（`play/pause/ended/seeked/ratechange`）。
  - `muted` 去重：`requestMute` 记录 `lastRequestedMute + lastRequestGen`，相同目标重复设置直接返回已应用 Promise，避免 `applyPlan` 在 rAF tick 中每秒发起 60 次静音 IPC。
  - 单调 `routeSeq`（应用生命周期内只增不减）+ `generation` 传给 `mpv_audio_route`，后端拒绝过期序号。
  - 后端事件桥接：`mpv://state` 中的 `playback_restart` 触发门面 `'seeked'`（驱动 `audioEngine` 在真实落点后对齐 stems）；`eof` 触发 `'pause'` 与 `'ended'`；`mute` 真实变化触发 `onMuteKnown` 回调更新 `audioEngine.masterMuteActual` 并放开 stem 音量。

---

## 3. 窗口嵌入与 Win32 Airspace 模型

### 3.1 专用子 HWND 创建与同步
- 绝不把 Tauri 主窗口 HWND 传给 `wid`。在 `mpv_init` 中通过 `window.run_on_main_thread` 在**主线程**创建类名 `ESMpvPlayerChildWnd` 的专用子 HWND（类样式 `CS_HREDRAW | CS_VREDRAW | CS_DBLCLKS`，窗口样式 `WS_CHILD | WS_CLIPSIBLINGS`），并把它的十进制句柄作为 `wid` 在 `mpv_initialize` 前设置。
  - 为什么必须在主线程创建：子 HWND 属于创建线程，无消息泵的 Tokio `spawn_blocking` 工作线程退出时系统会销毁其窗口并导致 `vo/gpu` 报 `unable to create window`（原型阶段已实测复现并修复）。
- 位置同步 `mpv_sync_rect(rect, visible)`：
  - 前端传 `#es-mpv-native-stage` 的 `getBoundingClientRect()` CSS 矩形与 `innerWidth/innerHeight`；
  - Rust 用 `EnumChildWindows` 找到可见 `Chrome_WidgetWin_*`（WebView2 宿主 HWND），取 `GetWindowRect` 物理屏幕矩形，用 `wv_phys_width / innerWidth` 计算当前 DPI 缩放（本机 150% DPI 实测 0px 误差）；
  - `ScreenToClient(mainHwnd)` 换算主客户区坐标，`SetWindowPos(child, HWND_TOP, ..., SWP_NOACTIVATE | SWP_SHOWWINDOW/SWP_HIDEWINDOW)`；
  - 若 `window.is_fullscreen()` 为真，直接铺满 `MonitorFromWindow` 显示器物理矩形；
  - `user_visible == false` 或无有效 CSS 矩形时自动隐藏（`SWP_HIDEWINDOW`），防止未对齐的原生黑块遮挡界面。
- 主窗口事件自动跟随：`main.rs` `.on_window_event` 对 `Resized/Moved` 在主线程重新执行 `compute_and_place`；`set_fullscreen` 命令额外在 240ms 后调度一次主线程重对齐以覆盖 Windows 全屏切换动画。

### 3.2 Airspace 规避与弹窗让位
Win32 原生 HWND 与 WebView2 存在 airspace 规则：HTML `z-index` 无法盖在原生 HWND 上方。架构采用四条规则消除影响：
1. **界面信息带外置**：模式 pill、`es-playback-source-badge`、提示条、紧凑录音状态条放在 `.es-player-top-strip`（原生矩形上方），播放控制栏放在下方 `.es-player-bar`（原生矩形下方），字幕放在右侧 `SubtitlePanel`。字幕从不叠加在原生视频画面上。
2. **模态框与详情面板自动隐藏原生窗口**：`VideoPlayer` 用 `MutationObserver` 监听 `body` 上的 `.es-modal-backdrop`，结合 `showCodecPanel / mediaError / converting` 状态计算 `nativeShouldBeVisible`；任一为假（不可见条件）时通过 `mpv_sync_rect(..., visible=false)` 隐藏子 HWND。用户看到的 HTML 弹窗完整可见、按钮可点击。
3. **倒计时数字走原生 OSD**：`V` 键 5 秒倒计时的大数字通过 `mpv_show_text`（`show-text` 命令，`osd-level=1` 且 `osd-bar=no, osc=no`）直接绘制在 libmpv 视频画面上，倒计时取消按钮放在顶部 HTML 条带（`#es-btn-cancel-recording`）。录音中的停止保存按钮 `#es-btn-stop-recording` 同样位于顶部 HTML 条带（原生矩形外），永不被原生窗口遮挡。
4. **全屏纯粹画面**：全屏时 `.es-player-top-strip` CSS 隐藏、底部控制栏条件卸载，原生窗口铺满显示器（实测 `(0,0,1920,1200)` 四角 `WindowFromPoint` 全部命中原生视频窗口）。

### 3.3 焦点、鼠标消息与光标单一归属
- 子 HWND 外层 wndproc 后钩子（带 `thread_local` 重入保护防与 mpv subclass 成环）：
  - `WM_MOUSEACTIVATE` → `MA_NOACTIVATE(3)`：点击原生画面不激活窗口、不夺走 WebView 键盘焦点；
  - `WM_LBUTTONDBLCLK` → 发送 `mpv://video-dblclick` → 前端 `toggleFullscreen()`（依赖 `CS_DBLCLKS` 类样式）；
  - `WM_MOUSEMOVE` / `WM_LBUTTONDOWN` → 发送节流后的 `mpv://pointer` 给前端 `cursorController`；
  - `WM_SETCURSOR` → 根据原子 `NATIVE_CURSOR_HIDDEN` 在主线程调用 `SetCursor(NULL)` 或 `SetCursor(arrow)` 并返回 `1`。
- **光标单一决策方**：`cursorController.ts` 的 `cursorModel` 纯状态机不变（仅在 `fullscreen && playing && !modalOpen && windowFocused` 且静止 2s 后隐藏，移动/点击/滚轮/暂停/失焦/退出全屏/弹窗立即恢复）。libmpv 选项设 `cursor-autohide=no` 关闭 mpv 自带隐藏逻辑。
  - `applyHiddenEffect` 同时切换 `html.es-cursor-hidden` CSS 与调用 `mpv_set_cursor_hidden(hidden)`（后者在主线程执行 `SetCursor` 并投递 `WM_SETCURSOR`）；
  - 原生视频上方的鼠标移动经 `mpv://pointer` 转发给 `cursorController` 状态机（解决原生 HWND 不产生 WebView DOM `mousemove` 的问题）。

---

## 4. libmpv 初始化参数与硬件解码

`mpv_init` 在 `mpv_initialize` 之前设置的固定参数：

| 参数 | 值 | 原因 |
|---|---|---|
| `wid` | 专用子 HWND 十进制字符串 | 必须在 initialize 前设置 |
| `vo` / `gpu-api` | `gpu` / `auto`（实测选定 D3D11） | 支持零拷贝 D3D11VA |
| `hwdec` / `hwdec-software-fallback` | `auto` / `yes` | 硬解优先（D3D11VA），失败自动软解；**不用 `auto-unsafe`** |
| `audio-channels` | `stereo`（运行时 `mpv_set_audio_channels` 可切 `5.1`） | 5.1/6ch 默认下混立体声，与 stem WAV 听感一致；只影响 libmpv AO |
| `ao` | **不设**（留空默认解析 `wasapi`） | 实测 `ao=default` 会报找不到驱动导致无声（详见子代理 C 报告） |
| `input-default-bindings` / `input-vo-keyboard` | `no` / `no` | 关闭 mpv 默认按键绑定，快捷键完全由应用统一控制 |
| `cursor-autohide` | `no` | 关闭 mpv 光标自隐，统一归 `cursorController` |
| `osc` / `osd-level` / `osd-bar` | `no` / `1` / `no` | 隐藏 mpv 鼠标控制条与进度 OSD，保留 `show-text` 倒计时能力 |
| `terminal` / `keep-open` / `screen` | `no` / `yes` / `0` | 后台运行、播完保持最后一帧 |
| `sub-auto` | `no` | 外挂字幕统一交给 English Shadow `SubtitleDoc` 多轨体系 |
| `audio-pitch-correction` / `save-position-on-quit` / `resume-playback` | `yes` / `no` / `no` | 倍速保调、播放位置由应用自身持久化 |

---

## 5. 时间源与字幕时钟架构

### 5.1 后端推送模型
- 单一事件线程独占 `mpv_wait_event(mpv, 0.02)`（20ms 超时便于及时排空事件队列）；
- 每 50ms 定时用 `mpv_get_property` 读取 `time-pos`、`pause`、`seeking`（不依赖 `mpv_observe_property` 推送时间，因为官方文档说明队列非空时属性事件会合并导致间隔 20–80ms 抖动）；
- 发送两类事件：
  - **`mpv://clock`**（播放推进时节流 ≥48ms，约 20Hz；暂停时 1s 心跳）：`{ generation, seq, timePos, duration, paused, seeking, speed, source: "libmpv.time-pos", emitWallMs }`；
  - **`mpv://state`**（离散状态立即推送，绕过周期节流）：`FILE_LOADED`、`VIDEO_RECONFIG`、`AUDIO_RECONFIG`、`SEEK`、`PLAYBACK_RESTART`、`END_FILE`、`pause`/`speed`/`mute`/`aid`/`hwdec-current` 属性变化，以及命令完成即时快照。payload 为完整 `MpvStateSnapshot`（含 `tracks`、`hwdecCurrent`、`audioOutChannels`、`endFileError` 等）。

### 5.2 前端 `store.currentTime` 与逐词高亮
- `store.currentTime` 统一为**项目时间**（`mediaTimeToProject`）：原片直放时 `mediaTimeMap` 被设为 `sourceMode:'native'` 的 `IDENTITY_TIME_MAP`（恒等映射，libmpv `time-pos` == 项目时间）；手动代理模式时映射为代理的平移时间图（沿用 `mediaTimeMap` 纯函数）。
- `VideoPlayer` 订阅 `libmpvSession`：
  - `onClockTick`（~20Hz）写入 `store.currentTime` 与 `store.playing`；
  - `onState`（离散事件）立即同步精确 `currentTime`、`duration` 和 `playing` 并触发 `persistProjectUi` 防抖保存；
  - 同时过滤 `s.generation < playbackClock.getGeneration()` 的陈旧事件。
- `SubtitlePanel`、字幕高亮、`Timeline` 播放头、学习片段起止继续消费 `store.currentTime`（不改动 `SubtitleDoc`/`SubtitleCue` 结构）。
- `playbackClock` 提供平滑时间供门面 `currentTime` 与 `audioEngine` 的 rAF tick 使用（暂停/seek 不外推，防 `seeking=true` 期间 libmpv 乐观目标值误导 stem 对齐）。

---

## 6. 音频整合 A1 状态机与防双重输出保证

### 6.1 路由表
| 场景 | libmpv `mute` | libmpv `aid` / `speed` / `pause` | `bg` / `voice` / `rec` `<audio>` |
|---|---|---|---|
| 未加载/加载中/切换中 | `true` | `aid` 保留，`pause` 按命令 | 全部 `volume=0; pause()` |
| 全片 `full`（无论是否分离） | **`false`**（用户静音键除外） | 选中音轨；正常倍速；跟传输暂停 | 三个全部 `pause(), volume=0` |
| 片段 `clip` / 独立试听 `solo` | **`true`** | 音轨保留（`aid` 不变，不用 `aid=no`），`speed` 跟传输 | 按计划激活 `bg` + 互斥的 `voice` 或 `rec` |
| 录音采集 `captureRecording=true` | **`true`** | `speed=1` | 仅 `bg`（覆盖区间内）激活；`voice`/`rec` 强制停 |
| 长按快进（forward hold） | `full` 时 `false` | `speed=2`（`audio-pitch-correction=yes` 保调） | 按当前 full/clip 规则 |
| 长按快退（reverse hold） | **`true`** | `pause=yes`，前端 110ms 节流 `absolute+exact` seek | 全部停 |
| 切项目/删除/重命名/退出 | 先 `mute=true` 再 `stop` 或 `terminate_destroy` | — | 全部停 |

### 6.2 防双声三道防线
1. **后端显式静音而非 `video.muted` 假设**：`audioEngine.applyPlan` 把 `this.holdMuted || plan.videoMuted` 写到门面 `muted` setter → 转成 `mpv_audio_route`（携带 `generation` 与单调 `seq`），直接设置 Rust 进程中 libmpv 的 `mute` 属性。Rust 端 `last_route_seq` 检查丢弃乱序旧包。
2. **确认前强制 stem 零音量闸门（`masterMuteActual`）**：
   - 当目标需要 libmpv 静音（`pendingTargetMasterMute == true`）但后端尚未确认 `mute=true` 时，`applyAux` 调用 `forceZeroVolumeNow` 立即把 `<audio>.volume` 置 `0`（清除定时器、不走 40ms 淡入残留音量），但照常做 `currentTime` 漂移对齐并保持与主播放头同步前进；
   - 后端执行 `mpv_audio_route` 后立即 emit `mpv://state` 并通过命令 Promise 返回 → `notifyMuteKnown(true)` → `audioEngine.masterMuteActual = true` → 重新 `applyPlan` 并把激活 stem 音量按 40ms 淡入放开；
   - 反向（片段 → 全片）：`deactivateAux` 同步把 `<audio>` `volume=0` 并 `pause()`，随后异步到达 libmpv 的 `mute=false` 生效——先停 stems 再开原声，宁可有毫秒级静音缝隙也绝不重叠。
3. **可验证性**：所有状态通过 `audioEngine.getDiagnostics()` 和 `mpv_get_state` 暴露给 E2E，使用 pycaw 按 **进程 PID 分组**测量系统音频会话峰值（libmpv WASAPI 会话归属主进程 PID，`bg/voice/rec` 归属 `msedgewebview2.exe` 子进程），能精确证明全片只主进程出声、片段只 WebView 出声。

### 6.3 音轨选择映射（`ff-index` → `aid`）
- 前端/FFprobe 的 `preferredAudioStreamIndex` 是容器流索引（FFprobe `stream.index`）；
- Rust 通过 `track-list/count` 与 `track-list/{i}/id|type|ff-index|lang` 读取 libmpv 轨道表；
- 查找 `kind == "audio" && ffIndex == preferredStreamIndex` 的项，将其 `id` 字符串设为 `aid`；
- 合法性兜底：`mpv_set_aid` / `mpv_audio_route` 对数值 `aid` 校验必须在音频轨道 `id` 集合内（或列表为空时放行数字由 mpv 验证），非法值回退 `"auto"`，绝不意外设置成 `"no"` 导致原片静音。
- 运行时切换音轨（`selectAudioStream`）在 libmpv 原片模式下只调用 `mpv_set_aid_by_ffindex`，**不重载文件、不中断当前位置**。

---

## 7. 文件加载、Seek 与文件句柄释放

### 7.1 打开与代际管理
1. 前端 `store.openProject` → `mediaCompatStore.startForProject`：
   - 递增前端 `flowGen`（旧流程异步续作全部作废）；
   - 设置 `setActivePlaybackTimeContext` 为恒等映射；
   - 调用 `api.inspectMediaCompatibility(projectId, false, preferred)` 获取 FFprobe 元数据与音轨信息（仅元数据读取，不启动转码）；设置 `inspection` 供「编码详情」面板与多音轨列表使用。
2. 调用 `libmpvSession.openFile` → `mpv_load_file`（Rust `spawn_blocking`）：
   - 拒绝 `http://`、`https://`、`asset:` URL（必须原生本地绝对路径且 `is_file()`）；
   - 获取 `cmd_lock`；`generation.fetch_add(1) + 1`，`last_route_seq` 清零；先设 `mute=true, pause=true` 防切换爆音；
   - 记录当前 `file_loaded_count` 与 `end_file_count`，发送 `loadfile <nativePath> replace`（同步 `mpv_command` 约 0.1ms 返回）；
   - 用 **Condvar + Mutex** 等待事件线程在 `FILE_LOADED`（`file_loaded_count` 增加）或 `END_FILE`（`end_file_error` 非空）时 `notify_all()` 唤醒；超时 25s 报错。绝不使用固定 `sleep` 猜测加载完成；
   - 成功后设 `audio-channels`、映射 `aid`；若 `startSec > 0.02` 在 `pause=true` 下执行 `seek <start> absolute+exact` 并等待 `PLAYBACK_RESTART`（最多 2.5s 兜底），确保起始位置是真实解码位置而非乐观值；
   - 最后设置目标 `mute` 与 `pause=!autoplay`，emit `mpv://state("loaded_command_done")` 并返回快照。
3. 前端校验 `isFlowCurrent(gen, projectId)` 后更新 `store.videoUrl`（仅作逻辑「已加载视频」非空标志与徽标显示，**不绑定任何 `<video>` src**）、`store.duration`、`currentTime` 和 `mediaCompatStore`（`phase:'native_ready', sourceKind:'original', usingProxy:false, nativeVerified:true`）。

### 7.2 Seek 规范
- 绝对定位统一 `["seek", format!("{:.3}", sec), "absolute+exact"]`（`sec` 夹紧到 `[0, duration-0.02]`）；
- 禁用裸 `relative`（关键帧跳转偏差可达数秒）与单独 `"exact"`（会被解释为相对增量）。相对 ±5s 通过读取当前 `time-pos` 加上 `delta` 后执行同一 `absolute+exact`；
- 拖拽进度/时间轴时松手提交单次精确 seek（原型验证零洪泛）；长按快退采用本地累加器 + 110ms 节流 seek + 松手补最终位置。

### 7.3 文件句柄同步释放（重命名/删除安全）
`mpv_stop` 在 Rust 中执行 `stop` 后**轮询 `path` 属性直至为空（最长 4s）**——确认 demuxer 关闭、磁盘 MP4 文件句柄已释放后才返回。前端的 `resetForProjectSwitch()` 在 `store.openProject`、`deleteProject` 时即调用 `libmpvSession.stopAndRelease()`，让重命名文件夹/移入回收站不再依赖 `<video>` 异步释放句柄（保留原有短暂等待与失败回滚兜底逻辑以双层保险）。

---

## 8. 降级与失败处理矩阵

| 场景 | 系统行为 |
|---|---|
| `libmpv-2.dll` 缺失/无法加载 | `mpv_init` 返回带完整检查路径的中文错误；前端弹出 Toast 并在播放区显示错误信息，应用其余功能（资料库管理等）不崩溃 |
| `hwdec=auto` 硬解初始化失败 | mpv 内部按 `hwdec-software-fallback=yes` 自动回退软解（日志可见 `Fallback`/`Using software decoding`），播放继续；不以单条探测期 `error` 日志判失败 |
| 文件损坏/格式不受支持 | `mpv_load_file` 收到 `END_FILE` 非零 error 立即返回 Err；前端 `phase='failed'`，显示错误卡片与「重试 libmpv 原片直放」「手动确认生成兼容代理（转码备用）」按钮；**不自动启动任何代理转码** |
| 用户点击手动生成代理 | 进入既有 `regenerateProxy` → `beginProxyInternal` FFmpeg 转码流程（带进度、ETA 与取消）；完成后 `finishProxyAndSwap` 把 `proxy.absPath` **交给同一个 libmpv 实例** `openFile` 播放（代理路径通过 `mediaTimeMap` 映射回项目时间），DOM 依然 0 个 `<video>` |
| 导入无视频流的纯音频 MP4 | 仍由原导入层/FFprobe 校验处理（与历史项目数据结构兼容） |
| 应用退出 | `CloseRequested` / `RunEvent::ExitRequested` / `RunEvent::Exit` 幂等执行 `svc.shutdown()` |

---

## 9. 销毁顺序与单实例保证

1. **单实例**：`MpvPlayerService::new()` 全局只创建一次并通过 `app.manage` 托管，同时缓存进 `OnceLock<Arc<...>>`；`init_blocking` 幂等（已初始化直接返回现有信息，绝不二次 `mpv_create`）。整个进程生命周期只有一个 libmpv 主实例和一个专用子 HWND（E2E 断言 `EnumChildWindows` 类 `ESMpvPlayerChildWnd` 计数恒为 1）。
2. **退出顺序**（`MpvPlayerService::shutdown`，`shutting_down.swap(true)` 保证幂等）：
   - `event_stop = true` 并 `cv.notify_all()`；
   - `join` 事件线程（事件线程在 `wait_event` 20ms 超时内退出）；
   - `mpv_terminate_destroy(mpv)`（先让 libmpv 停止播放、关闭解码器并解除对子 HWND 的引用/subclass）；
   - `DestroyWindow(child_hwnd)`（`shutdown` 由主线程事件调用，在主线程销毁其拥有的 HWND）。
   - `MpvApi` 动态库句柄常驻不调用 `FreeLibrary`（避免残留解码器/LuaJIT 后台线程执行已卸载代码导致 UAF），随进程退出由系统回收。

---

## 10. Tauri 命令与事件清单

### 10.1 新增 Tauri Commands（22 个）
- `mpv_init(dllPath?) -> MpvInitInfo`
- `mpv_load_file(generation, nativePath, startSec?, preferredStreamIndex?, autoplay, initialMute?, audioChannels?) -> MpvStateSnapshot`
- `mpv_play()` / `mpv_pause()` / `mpv_toggle_pause() -> boolean`
- `mpv_seek(sec, exact?) -> number` / `mpv_seek_relative(delta) -> number`
- `mpv_set_speed(speed)`
- `mpv_audio_route(generation, seq, mute, speed?, aid?, volume?) -> boolean`
- `mpv_set_aid(aid) -> string` / `mpv_set_aid_by_ffindex(streamIndex) -> string`
- `mpv_set_audio_channels(channels)`（`stereo` / `5.1` / `7.1` / `auto` / `2` / `6`）/ `mpv_set_hwdec`（白名单 `auto`/`no`）/ `mpv_set_mute(mute)`
- `mpv_show_text(text, durationMs?)`
- `mpv_sync_rect(rect, visible?) -> MpvRectInfo` / `mpv_set_surface_visible(visible)`
- `mpv_set_cursor_hidden(hidden)`
- `mpv_stop()` / `mpv_get_state() -> MpvStateSnapshot` / `mpv_shutdown()`

### 10.2 后端 → 前端事件
- `mpv://clock`：周期时钟基准（~20Hz）；
- `mpv://state`：离散状态完整快照；
- `mpv://pointer`：原生视频子窗口上的真实鼠标移动/按下活动（转发给 `cursorController`）；
- `mpv://video-dblclick`：双击原生视频画面（前端切换桌面全屏）。

### 10.3 前端诊断全局接口（E2E 与用户排障）
- `window.__esLibmpvDiagnostics()`：初始化信息、时钟快照、门面媒体时间、项目时间、DOM `<video>` 数量与 `extra`（store 时间/播放状态/模式/片段数/`audioEngine.getDiagnostics()`/最新矩形对齐信息）；
- `window.__esMediaCompatDiagnostics()`：既有元数据/代理/阶段诊断（保留兼容，`mainVideo` 因无 HTML `<video>` 返回 `null`）；
- `window.__esCursorDiagnostics()`：光标状态机内部状态（沿用）。

---

## 11. 打包、部署与许可证布局

- **目录位置**：`libmpv-2.dll` 固定放在 `EnglishShadow.exe` 同级（NSIS `$INSTDIR\libmpv-2.dll`、便携包 `EnglishShadow\libmpv-2.dll`）。开发/本地直接运行 `src-tauri/target/release/english-shadow.exe` 时解析顺序为：显式参数 → 环境变量 `ES_LIBMPV_DLL` → exe 同级 → `src-tauri/target/{release,debug}` → 工作区 `.libmpv-runtime/official-lgpl-v0.42.0/`。
- **不随包分发**：两个 `libbluray-*.jar`（仅蓝光 BD-J 菜单用）与 `.dll.a` 导入库不随包分发；无 `libgcc_s`/`libwinpthread` 等外部运行时依赖。
- **构建期校验**：`scripts/build_portable_package.py` 打包时校验源 `libmpv-2.dll` SHA-256 等于官方固定值 `94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4`，不匹配直接拒绝打包（防误带 GPL 构建）。
- **运行期可替换**：应用运行期不校验 DLL 哈希（遵循 LGPL 第 4 条用户替换权），采用 `LoadLibraryExW` 安全搜索目录动态加载。
- **许可证随附文件**：`licenses/LGPL-3.0.txt`（官方 7652B）、`licenses/LGPL-2.1.txt`（上游 `LICENSE.LGPL` 26410B）、`licenses/GPL-3.0.txt`（LGPL-3.0 引用全文）、`licenses/LIBMPV-SOURCE-AND-LICENSE.txt`（精确源码 URL、SHA-256、用户替换指南），加上 `THIRD_PARTY_NOTICES.md` §1.6 完整第三方组件清单。原有 `ffmpeg/` GPL-3.0 声明原样保留（两套 FFmpeg 职责不同：进程内 LGPL 播放解码 vs 独立子进程抽取/探测/导出）。
- **NSIS 清理**：`CleanLegacyProgramFiles` 增加 `Delete "$INSTDIR\libmpv-2.dll"`（随后由 `File /r` 拷入新 DLL）；卸载由 `RMDir /r "$INSTDIR"` 完整移除。

---

## 12. 回滚策略

- 迁移基线保存在提交 `40536df`（v1.0.6）：
  - 标签 `v1.0.6-pre-libmpv`
  - 分支 `rollback/v1.0.6-html5-baseline`
- 本次升级采用 Git 分支/提交分阶段推进（原型提交、主链路提交、许可证打包提交、测试修复提交各自独立可 revert）；回滚分支上的旧 `media_proxy` 自动转码与 HTML5 `<video>` 实现完整可用。
- 用户数据（`project.json`、`SubtitleDoc`、`SubtitleCue`、录音 WAV、分离产物）未改变 schema，回滚到旧分支后资料库与字幕/录音文件仍然兼容可读。
