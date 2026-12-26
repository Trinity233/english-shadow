# libmpv 集成可行性报告（集成可行性评估）

- 项目：English Shadow（Tauri 2.13.1 + WebView2 + React/Zustand + Rust，Windows x64）
- 评估阶段：阶段 0 / 阶段 1 前置门槛——**独立最小原型验证**（生产代码零改动）
- 测试内核：mpv 官方 Release `v0.42.0` 非 GPL 的 LGPL 构建 `libmpv-2.dll`（Client API `0x20006` / `131078`，FFmpeg `git-2026-11-04-baa68e6`，`-Dgpl=false`）
- 报告性质：所有结论均以真实运行数据、OS 级 `WindowFromPoint` 窗口归属、屏幕物理像素（`ImageGrab`）、Windows 音频会话峰值（pycaw）、`GetCursorInfo` 光标状态与物理键盘鼠标输入为依据；未通过或未完成项明确标出。
- 证据目录：`english-shadow/docs/libmpv-integration/evidence/`（含完整 JSON、验收脚本与真实屏幕截图）

---

## 0. 执行摘要与硬门槛判定

用户硬门槛原话要求：**基于 54 分钟 HEVC Main10 视频实现独立最小原型，逐项验证 5 个验收项；任一项未通过时不进行也不建议全面迁移；仅当全部通过后再按阶段接入现有 English Shadow。**

### 最终判定：5 项门槛全部通过（原型 A 与原型 B 双双通过）

| 用户门槛 | 原型 A：HWND / wid 专用 Win32 子窗口 | 原型 B：D3D11 Render API | 判定 |
|---|---|---|---|
| 1. 无需全片转码即可显示画面 | **通过**（`hwdec=d3d11va` 零拷贝 `p010`、S01E01 首帧 restart 900.5ms / S05E01 打开到 restart 亚秒–秒级、热切换 138–170ms、全程零 `ffmpeg/ffprobe` 子进程、软解 `hwdec=no` 回退同样出画） | **通过**（`hwdec=d3d11va` 零拷贝 `p010`、S01E01 首帧 restart 370.8ms、DXGI SwapChain Present 上屏实测 307 帧/采样窗 100% Present 成功、全程零转码子进程） | ✅ 通过 |
| 2. 原生视频窗口能正确嵌入当前三栏工作区 | **通过**（左资料库 + 右字幕 + 顶状态条 + 底控制栏，原生窗口位置/尺寸误差 **0px**，150% DPI 实测 `devicePixelRatio=1.5`，物理拖拽分隔条/侧栏收起/最大化还原后误差均 ≤2px，点击原生画面后焦点仍在主窗口，`Space`/方向键/F/Esc 均生效） | **通过**（同一套三栏 DOM 与几何断言全部通过，误差 **0px**，物理输入与焦点断言全部通过） | ✅ 通过 |
| 3. 音频仅由单一链路输出，不出现双重播放 | **通过**（DOM `video=0/audio=0`；播放时音频会话仅存在于原型主进程 PID，`mainProcessPeakMax` 0.18–0.21，WebView2 子进程会话峰值为 0.0；libmpv 静音时主进程峰值归零且时钟继续走；暂停峰值归零；AAC 5.1 6ch 识别与 `stereo` 下混实测 `audio-out-params` 切为 `stereo`） | **通过**（指标与 A 一致：主进程会话峰值 >0.17、WebView 子进程峰值 0.0、静音/暂停归零、5.1↔stereo 下混正常） | ✅ 通过 |
| 4. 暂停、拖动进度和全屏操作正常 | **通过**（暂停冻结时间差 0.0000s 且画面像素冻结、静音归零；暂停长距离精确 seek 在 `PLAYBACK_RESTART` 后落点误差 ≤0.024s；播放中 seek 真实新帧出画 82–203ms；进度条拖拽仅提交 **1 次** seek 无洪泛；F 进入真全屏 1920×1200 四角均命中原生窗口；光标静止隐藏零闪烁/移动即显/暂停常显；Esc 恢复三栏；双击原生画面全屏；5 次跨片切换全部正常） | **通过**（同一套断言全部通过；暂停精确 seek 误差 ≤0.024s；播放 seek 新帧 70–204ms；全屏与光标全部通过；5 次切换全部正常） | ✅ 通过 |
| 5. 播放时间能稳定、可靠地提供给字幕系统 | **通过**（唯一时间源 `libmpv.time-pos`（payload `source` 字段核验），30s 内 527 次事件、实测 17.39Hz、平均间隔 57.5ms、最大间隔 67ms、倒退 0 次、30s 媒体时间增量 30.28s 对墙钟 30.24s、解码丢帧 0；字幕激活行 30/30 次原子比对与数学公式完全一致；偏移 ±2.5s 与逐词高亮推进正常；跨段 seek 字幕更新中位 10.5ms（含一次 146.2ms）） | **通过**（30s 528 次事件、17.47Hz、平均间隔 57.3ms、最大间隔 66ms、倒退 0 次、丢帧 0；30/30 字幕原子匹配；seek 后字幕更新中位 **8.3ms**、最大 **18.3ms**） | ✅ 通过 |

**诚信与源文件保护核验**：
- 两份原片测试前后 **SHA-256、字节大小、mtime（纳秒）完全一致**（`integrity unchanged = true`）：
  - `Better.Call.Saul.S01E01.1080p.BluRay.x265-RARBG.mp4`：`888,656,558` 字节，时长 `3185.182s`（53.09 分钟），HEVC Main10 `yuv420p10le` + AAC LC 48kHz 6ch `5.1`，SHA-256 `0907cd26331190d3c835b58e6f8f77441439dcc3bd26ef3361400ec46c91091e`；
  - `Better.Call.Saul.S05E01.1080p.BluRay.x265-RARBG.mp4`：`910,748,966` 字节，时长 `3265.353s`（54.42 分钟），HEVC Main10 + AAC LC 48kHz 6ch，SHA-256 `6ecb1ed892834ad59e8cea7b96ba9416792efdd921d0caf702b3689ce9c220a3`。
  - 补充核对：子代理 C 确认用户历史项目中失败的 `Video_002` 原片（`%LOCALAPPDATA%\EnglishShadow\Library\Video_002\source\original_video.mp4`，910,748,966 字节）**正是 S05E01 这一份 54.42 分钟 HEVC Main10 文件**；S01E01 则为另一份 53.09 分钟同类文件。两份均已完成五项门槛测试，消除了“53 分钟还是 54 分钟”的指代歧义。
- 进程树审计：两原型全程派生进程仅为 `msedgewebview2.exe`（WebView2 运行时），`ffmpeg.exe` / `ffprobe.exe` 子进程数量为 **0**（50ms 轮询采样 + 最终汇总断言）。
- 正常关闭：通过 `WM_CLOSE` 触发窗口关闭钩子，A 0.40s、B 0.61s 以退出码 `0` 干净退出，无残留进程。

**结论**：硬门槛已全部通过，具备按阶段将 libmpv 接入现有 English Shadow 的原型前提。本报告在原型验证通过的基础上给出可行性评估与正式嵌入选型建议（正式生产风险与测试 A–E 仍须在后续生产迁移阶段逐项实测）。

---

## 1. 测试环境与方法学

- 硬件与系统：Windows x64，GPU **AMD Radeon 780M Graphics**（D3D11 Feature Level `0xb000`，支持 HEVC Main10 D3D11VA 硬解），物理显示器 **1920×1200**，系统 DPI 缩放 **150%**（`GetDpiForWindow` = 144 / 1.5）。
- Tauri 版本：`tauri 2.13.1` / `tauri-build 2.8.1` / `tauri-runtime-wry 2.14.0` / `wry 0.58.2`（与生产 `Cargo.lock` 完全一致，离线 `cargo build --release --offline` 编译）。
- 原型工程（完全独立 `[workspace]`，不引用或修改生产 Rust/TS 代码）：
  - 原型 A：`english-shadow/prototypes/mpv-hwnd-probe`（二进制 `mpv-hwnd-proto.exe`，窗口标题 `ES_MPV_PROTO_A_HWND_54MIN`）。
  - 原型 B：`english-shadow/prototypes/mpv-d3d11-probe`（二进制 `mpv-d3d11-proto.exe`，窗口标题 `ES_MPV_PROTO_B_D3D11_54MIN`）。
- libmpv 加载方式：纯 `LoadLibraryW` + `GetProcAddress` 运行时动态加载（不依赖 MinGW `.dll.a` 导入库、不要求启动前 DLL 硬存在），ABI 结构体严格按包内 `include/mpv/*.h` 原文核对（如 `mpv_client_api_version` 返回 `unsigned long` 在 Win64 下为 32 位 `c_ulong`；`mpv_d3d11_fbo` 仅 `void *tex` 单字段）。
- 子代理并行研究（任务书要求的 4 个子代理，已各自交付独立报告）：
  - 子代理 A：《libmpv Windows 嵌入方案可行性报告.md》（`docs/libmpv-research/`）
  - 子代理 B：《libmpv 视频解码及硬件加速报告.md》（`docs/libmpv-research/`）
  - 子代理 C：《libmpv 与 English Shadow 音频系统整合报告.md》（`docs/libmpv-research/`）
  - 子代理 D：《libmpv 部署及质量验证报告.md》（`docs/libmpv-research/`）

---

## 2. 原型 A：HWND / wid 专用 Win32 子窗口实现要点

1. **专用子 HWND 而非主窗口 HWND**：主窗口 `hwnd()` 绝不传给 `wid`。我们在主窗口下创建类名 `ESMpvProtoVideoChildWnd`、样式 `WS_CHILD | WS_CLIPSIBLINGS`、类样式含 `CS_DBLCLKS` 的专用子窗口，`proto_init` 在 `mpv_initialize` **之前**用十进制字符串设置 `wid = childHwnd`。
2. **必须在拥有消息循环的主线程创建子窗口**（本原型实测踩坑修正）：
   - 第一版在 `spawn_blocking`（Tokio 阻塞工作线程）中 `CreateWindowExW`，工作线程退出后 Windows 自动销毁其拥有的窗口，同时该线程没有消息泵导致 `vo/gpu/win32: unable to create window!`。
   - 修复：`proto_init` 通过 `window.run_on_main_thread` 在 Tauri 主线程创建子 HWND 并同步回传句柄，之后 `IsWindow` 始终有效、消息正常派发。
3. **libmpv 初始化选项**：`wid`、`vo=gpu`、`gpu-api=auto`（实际选定 D3D11，`VO: [gpu] 1920x1080 d3d11[p010]`）、`hwdec=auto`（未使用 `auto-unsafe`）、`input-default-bindings=no`、`input-vo-keyboard=no`、`osc=no`、`osd-level=0`、`terminal=no`、`keep-open=yes`、`screen=0`、`sub-auto=no`。**未设置 `ao`（留空默认解析为 WASAPI，绝不写 `ao=default`）**。
4. **嵌入矩形同步与 DPI**：通过 `EnumChildWindows` 找 `Chrome_WidgetWin_*` WebView2 子 HWND，取 `GetWindowRect` 物理像素矩形；缩放系数用 `WebView2 物理宽度 / window.innerWidth`（150% DPI 下精确为 1.5），`ScreenToClient(mainHwnd)` 后 `SetWindowPos(child, HWND_TOP, ..., SWP_NOACTIVATE)`。前端 ResizeObserver、窗口 `resize`、200ms 变更检查与后端 `WindowEvent::Resized/Moved` 共同保证跟随。
5. **焦点与快捷键**：窗口过程后钩子（带线程局部重入保护防与 libmpv 自身 subclass 形成环路）处理 `WM_MOUSEACTIVATE` 返回 `MA_NOACTIVATE(3)`、`WM_SETCURSOR` 按隐藏标志置光标、`WM_LBUTTONDBLCLK` 发事件给前端切全屏；`CS_DBLCLKS` 保证双击消息由系统生成。钩子安装在 `mpv_initialize` 后及 `FILE_LOADED`/`VIDEO_RECONFIG`/loadfile 后 650ms 主线程执行。
6. **字幕与状态栏的 airspace 规避**：Windows 原生 HWND 与 WebView2 存在 airspace 竞争，HTML 无法叠在原生 HWND 上方。原型把所有 HTML 状态徽标放在**上方状态条**、播放/进度/全屏控制放在**下方控制条**（均在原生视频矩形之外），字幕面板放在**右侧栏**（与 English Shadow 现有 `SubtitlePanel` 位置完全一致），因此不存在 HTML 被原生画面遮挡的问题。
7. **光标隐藏**：`SetCursor` 只作用于调用线程，后台线程直接调 `SetCursor(NULL)` 无效。原型由光标线程判定（指针在视频子窗口内、主窗口在前台、未暂停且静止 >2s），通过 `PostMessageW(child, WM_SETCURSOR, ...)` 在**主线程消息泵**中执行 `SetCursor(NULL)`，50ms 周期保持隐藏，移动或暂停立即恢复箭头——实测 `GetCursorInfo` 确认 `hCursor == NULL` 隐藏、1.2s 内 24 次采样零闪烁、移动即显、暂停常显。
8. **关闭顺序**：`CloseRequested` 幂等清理 → 停事件线程并 `join` → `mpv_terminate_destroy`（先于销毁子窗口，使 libmpv 解除自身 HWND subclass）→ `DestroyWindow(child)`。实测 0.40s 干净退出。

## 3. 原型 B：D3D11 Render API 实现要点

1. 严格按本版 `render.h` / `render_d3d11.h`：参数枚举 `API_TYPE=1`（值 `"d3d11"`）、`D3D11_INIT_PARAMS=21`（`mpv_d3d11_init_params { void *device }`）、`D3D11_FBO=22`（`mpv_d3d11_fbo { void *tex }`，本版**只有 `tex` 字段**）。`mpv_initialize` 前设 `vo=libmpv`、`hwdec=auto`（不设 `wid`）。
2. D3D11 Device 使用 `D3D11_CREATE_DEVICE_BGRA_SUPPORT` 且**绝不带 `D3D11_CREATE_DEVICE_SINGLETHREADED`**（否则 `d3d11va` 非 copy 硬解无法使用 immediate context）。实测 `hwdec-current=d3d11va`、`video-params/pixelformat=d3d11`（零拷贝）。
3. **线程纪律**：D3D11 Device、Immediate Context、DXGI 交换链（`B8G8R8A8_UNORM`、`FLIP_DISCARD`）、离屏目标纹理（`USAGE_DEFAULT` + `BIND_RENDER_TARGET`、非 mipmap、非多采样）、Staging 回读纹理与 `mpv_render_context` 全部在**同一个专用渲染线程**内创建、使用与销毁，COM 指针不跨线程传递。Immediate context 只被渲染线程触碰（符合“其他线程不得在 `mpv_render_*` 运行时同时用 immediate context”的要求）。
4. **更新回调约束**：`mpv_render_context_set_update_callback` 回调内**只做 `SetEvent(render_event)` 唤醒渲染线程**，不调用任何 libmpv 函数、不加锁、不分配内存。
5. **呈现与像素校验**：渲染循环 `mpv_render_context_update` 取 flags → `MPV_RENDER_UPDATE_FRAME` 时 `mpv_render_context_render` 渲染到目标纹理 → `ClearState` → `CopyResource` 到交换链后台缓冲 → `Present(1)` → `mpv_render_context_report_swap`。实测 `rendersErr=0`、`presentsOk == framesRendered`，GPU 纹理 staging Map 读回亮度均值约 69.9、标准差 39.1（真实非黑画面），同时屏幕截图与 A 在同时间点像素统计完全一致。
6. **关闭顺序**：停事件线程 → 置 `RENDER_STOP` 并 `SetEvent` 唤醒渲染线程并 `join`（渲染线程退出前执行 `set_update_callback(None)` + `mpv_render_context_free`）→ `mpv_terminate_destroy` → `DestroyWindow(child)`，严格保证 `render_context_free` 先于核心销毁。实测 0.61s 干净退出。

---

## 4. 两种嵌入方式对比表

| 对比维度 | 原型 A：HWND / wid 专用子窗口（实测） | 原型 B：D3D11 Render API（实测） | 说明 |
|---|---|---|---|
| libmpv VO 模式 | `vo=gpu`（gpu-api auto→D3D11）+ `wid` | `vo=libmpv` + D3D11 Render API | 均成功硬解 54 分钟 HEVC Main10 |
| 视频呈现载体 | libmpv 自绘到 `wid` 子窗口 | 应用离屏纹理 → `CopyResource` → 自建 `IDXGISwapChain1` `Present` 到子 HWND | 两者本原型最终都经原生 HWND 上屏 |
| 硬解模式 | `d3d11va` 零拷贝（`p010` / `d3d11`） | `d3d11va` 零拷贝（`p010` / `d3d11`） | 两者 CPU 占用低、丢帧均为 0 |
| 打开到 `PLAYBACK_RESTART`（冷开） | **900.5 ms** | **370.8 ms** | 单次冷开测量；B 少一次 VO 子窗口复合初始化路径 |
| 长片热切换（5 次互切） | **137.9–154.2 ms** | **146.4–169.5 ms** | 两者均为亚秒级直开 |
| seek 后真实新帧上屏（图像差>5 验证） | **81.9 / 202.5 / 91.8 ms**（目标 450/1600/3000s） | **69.8 / 204.4 / 113.9 ms** | 两者相当，远快于整片代理 |
| 软解回退（`hwdec=no`） | `yuv420p10` 正常播放/seek（1600.3s） | `yuv420p10` 正常播放/seek（1600.3s） | `auto` 切回后恢复 `d3d11va` |
| 三栏矩形对齐误差 | **0 px**（拖动/最大化/还原后 ≤2px 实测通过） | **0 px**（同左） | 150% DPI 下精确 |
| 全屏覆盖与恢复 | 1920×1200 全覆盖，四角 `WindowFromPoint` 命中子窗口；Esc 恢复误差 0px | 1920×1200 全覆盖（同左） | 全屏物理截图均为真实彩色视频 |
| 音频链路 | WASAPI 主进程单会话，WebView 零会话 | WASAPI 主进程单会话，WebView 零会话 | 完全一致 |
| 30s 时钟（`time-pos` 事件） | 17.39Hz / 最大间隔 67ms / 倒退 0 / 丢帧 0 | 17.47Hz / 最大间隔 66ms / 倒退 0 / 丢帧 0 | 两者时钟供给稳定可靠 |
| seek 后字幕更新中位延迟 | 10.5 ms（最大 146.2 ms） | 8.3 ms（最大 18.3 ms） | 均远优于 250ms 阈值 |
| 30s RSS 斜率 | +2.38 MB/min（207.1→209.4 MB） | +0.78 MB/min（236.0→236.8 MB） | 短窗斜率低；长时 15min 斜率留测试 E 验证 |
| 30s 结束 RSS 水平 | 较低（207–209 MB） | 略高（约 236 MB） | B 多持有 D3D11 纹理/交换链与管线资源 |
| 代码与维护复杂度 | **低**：只需管理 1 个子 HWND 矩形与 1 个 `wid`，缩放/黑边/色彩/vsync 全由 mpv `vo` 负责 | **高**：需自管 Device/Context/SwapChain/RT 尺寸/Flush/ResizeBuffers/帧率节流/`report_swap`/设备丢失重建与纹理生命周期 | B 每帧还多一次 GPU CopyResource |
| Airspace 限制 | 原生 HWND 上方不能叠 HTML（字幕放右侧栏/外圈） | 若用 SwapChain 在原生 HWND 上屏，**airspace 完全相同**；若要 HTML 盖住视频，必须把 D3D11 纹理桥接进 WebView2（如共享句柄 + ANGLE/WebGL/WebGPU），本阶段未测、成本高 | 子代理 A 报告同样指出此点 |
| 自定义 GPU 合成/画面后处理灵活性 | 受 mpv VO 管线约束（可用 mpv `vf`/着色器钩子） | 高（调用方可拿到帧纹理做自有 D3D11 合成/录制） | English Shadow 当前不需要自有 D3D11 合成 |

---

## 5. 最终嵌入选型建议

**正式选用：原型 A 路线——专用 Win32 子 HWND（`wid`）+ `vo=gpu`（D3D11）+ `hwdec=auto` 作为 v1 主嵌入方案。**

理由：
1. 与任务书强约束完全一致（“HWND / wid 专用 Win32 子窗口嵌入，严禁把 Tauri 主窗口 HWND 直接传给 `wid`”）。
2. 5 项门槛全部通过，且在 150% DPI、真实 Tauri 2.13.1 窗口、三栏拖拽/收起/最大化/全屏/光标/物理快捷键下零误差闭环（补齐了子代理 A 原生测试未完成的 Tauri 内嵌、光标、快捷键验证）。
3. 代码量与运行时状态面最小：无自管 D3D11 immediate context / SwapChain 与 mpv 渲染线程锁竞争风险，视频缩放、黑边、色彩管理（HDR/Main10 → SDR 显示）由 mpv 成熟 `vo` 处理；`mpv_terminate_destroy` 单点负责解除 subclass 与释放渲染资源。
4. English Shadow 的字幕主体本就在**右侧 `SubtitlePanel`**，天然处于原生视频矩形之外，airspace 限制对主字幕体验零影响。
5. **原型 B（D3D11 Render API）已完整通过 5 项门槛**，作为已通过验证的备选架构保留其独立原型代码与报告证据；只有在未来产品明确要求“视频画面上直接叠加 HTML 动态组件且必须走 WebView2 合成”时，才需要单独评估“D3D11 共享纹理 → WebView2 GPU 画布桥接”（本期不建议引入该高复杂度链路）。

**`wid` 方案补充生产配置约束**（结合子代理 A/B/C/D 实测）：
- `vo=gpu`（本机 `gpu-api=auto` 已落到 D3D11；生产可显式 `gpu-context=d3d11` 优先或保持 `auto` 并在日志记录 `current-vo`/`gpu-context`）、`hwdec=auto`（**禁默认 `auto-unsafe`**）、`hwdec-software-fallback=yes`、`cache=auto`（保留默认缓存，seek 更稳）、`ao` 留空（解析 `wasapi`，绝不写 `default`）、`audio-channels` 默认 `stereo`（与普通声卡/耳机听感及现有 stem WAV 一致，可切 `5.1`）、`input-default-bindings=no`、`input-vo-keyboard=no`、`osc=no`、`osd-level=0`（避免与 React 字幕/提示重叠）、`sub-auto=no`、`sid=no`（外挂/内嵌字幕统一交 `SubtitleDoc` 管理或按需显式控制）。

---

## 6. 当前 English Shadow 架构与迁移影响分析（只读审查结果）

基于生产源码与子代理 C 的行级审查（详见 C 报告 §2–§3）：

1. **主播放器与时间写入链**：
   - `src/components/VideoPlayer.tsx` 持有 HTML5 `<video>`，`store.ts` 的 `currentTime` / `playing` / `duration` 由 `<video>` `timeupdate` 与 `audioEngine` rAF tick 驱动；`mediaCompatStore.ts` / `nativePlaybackProbe.ts` / `mediaCompatModel.ts` 负责“原生实测优先 + FFmpeg 全片代理兜底”，对 54 分钟 HEVC Main10 会触发整片 FFmpeg 转码代理（用户指出的核心痛点）。
   - `src/modules/playerController.ts`（`seekBy`、`startForwardHold`/`startReverseHold`/`stopHold`）、`App.tsx`（快捷键绑定，约 `:105–107`）、`SubtitlePanel.tsx`（`handleCueSeek`、点击字幕跳转、`currentTime` 订阅与 `findActiveCueIndex`）、`Timeline.tsx`（时间轴 seek）均最终调用 `store.seekTo` 或 `audioEngine.seek` 写 `video.currentTime`。
2. **音频引擎**（`src/modules/audioEngine.ts` `MultiTrackAudioEngine`）：
   - 持有 3 个不挂载 DOM 的 `<audio>`（`bg`/`voice`/`rec`）+ `<video>` 内置原声，通过 `computePlayMixPlan`（`playModeModel.ts:107-175`）决定 `videoMuted` 和哪些 stem WAV 激活；
   - 分轨 WAV 只含分离区间 `[rangeStartSec, rangeEndSec]`，本地时间 `stemLocalTime` 需减 `rangeStartSec`；个人录音本地时间公式 `t - clip.startSec + recordingDelayMs/1000`（`playModeModel.ts:101-104`）；
   - 漂移校正 `computeDriftCorrection`（>0.15s seek、0.035–0.15s 速率微调）与 `voice`/`rec` 互斥、录音采集只外放背景声逻辑已经 P1/P3 多轮验证，**应完整保留复用**。
3. **字幕体系**：`SubtitleDoc` / `SubtitleCue`（`subtitleModel.ts`、`SubtitlePanel.tsx`、Rust `subtitle.rs`/`subtitle_tracks.rs`）与 ASR/外部字幕导入完全解耦于播放器内核，迁移只需替换**时间来源与 seek 执行目标**，**不改动 `SubtitleDoc`/`SubtitleCue` 数据结构与导出格式**。注意 `findActiveCueIndex` 当前为 O(N) 线性扫描（`subtitleModel.ts:97-104`），可在时钟改造时顺手升级为二分/缓存索引以避免高频率全局扫描。
4. **第 4 个 `<audio>` 特例**：`MicSettingsPanel.tsx:502-508` 的麦克风测试试听 `<audio>` 不在 `MultiTrackAudioEngine` 内，**不属于主播放器**，保留独立（其 `currentTime` 不可改为 libmpv 时间），测试断言“主播放器无 HTML5 `<video>` 媒体播放、无双原声输出”而非粗暴断言全应用永远不能存在任何 `<audio>` 设置试听控件。
5. **音频同步核心风险与防双发不变量**：
   - 根因：libmpv 的 `mute` 在 Rust 进程里，**不受 `video.muted`、`video.pause()` 或 `<video>` 卸载影响**。凡旧代码只写 `video.muted`/`pause()` 的地方若漏改，就会出现“原片声 + stem 声”双重发声。
   - 不变量（迁移后必须由测试强制断言）：
     - 全片 `full`：`libmpv.mute=false`（用户主动静音除外），`bg/voice/rec` 三元素全部 `paused=true` 且 `volume=0`；
     - 片段 `clip` / 独立试听 / 录音采集 / 长按快退：`libmpv.mute=true`，激活的至多一组 WAV 轨发声（`voice` 与 `rec` 永远互斥，`captureRecording=true` 时 `voice`/`rec` 强制停）；
     - 切换项目/删除/退出：先递增 `projectGeneration`（前端忽略旧项目时钟事件）→ 停全部辅助 `<audio>` → 后端 `mpv stop`（切换）或 `mpv_terminate_destroy`（退出）；
     - 命令乱序防护：所有修改性命令携带 `generation` 与单调 `seq`，Rust 端拒绝旧序号命令。

---

## 7. 音频整合方案（正式采用子代理 C 实测推荐的 A1 方案）

| 模式 | libmpv 原声（`mute` / `aid` / `speed`） | `bg` / `voice` / `rec` `<audio>` | 发声来源 |
|---|---|---|---|
| 全片 `full`（未分离/已分离均同） | `mute=false`（用户静音键除外），`aid` 为映射后音轨 ID 或 `auto`，`speed` 正常倍速 | 三个全部 `pause(), volume=0` | **仅 libmpv 原片原声**（零提取 WAV、零 627MB 落盘、原生唇音同步） |
| 片段 `clip` / 独立试听 / 录音采集 | **`mute=true`**（不用 `aid=no`，保持音轨选中与 WASAPI AO 时钟连续，避免重开 AO 爆音与延迟） | 按现有 `computePlayMixPlan` / `applyRecordingCapturePlan` 激活对应 WAV，本地时间用 `stemLocalTime`/`recordingLocalTime` 与 libmpv 项目时间做 `computeDriftCorrection` | 仅选定的 stem WAV（或录音采集时的背景声） |
| 长按快进（默认 2x） | `speed=2`（`audio-pitch-correction=yes` 保调）、`mute=false`（full）/`true`（clip） | 按模式规则 | 与现语义对齐 |
| 长按快退 | `pause=yes` + `mute=true`，前端定时器按墙钟递减目标时间并发 `seek absolute+exact` | 全部停 | 静音画面回退 |

**过渡与手势衔接（子代理 C §7.4 两步法）**：用户手势同步栈内先 `pauseAllAuxiliary()`（`volume=0`）并发出 libmpv `mute` 命令，同时需要发声的 `<audio>` 以 `muted=true` 在手势栈内先调 `play()` 拿到播放权限；待 libmpv `mute` 命令确认后再放开对应 `<audio>` 音量（40ms 淡入）。反向退出片段时**先同步停掉全部 `<audio>`，再异步恢复 libmpv `mute=no`**——宁可有几毫秒静音缝隙也绝无重叠发声。

**5.1 与 `aid` 映射**：
- `audio-channels`（属性名不是 `channels`）运行时设 `stereo` → `audio-out-params/hr-channels` 实测变为 `stereo`（2ch），切回 `5.1` 恢复 6ch；只影响 libmpv AO，不影响 `<audio>` WAV 与麦克风。
- 前端 `preferredAudioStreamIndex` 是 FFprobe 容器流索引，需通过 `track-list` 中 `type=="audio" && ff-index == streamIndex` 映射到该项 `id` 再设 `aid`，禁止直接拿 `streamIndex` 当 `aid`（越界会让 `aid` 变成 `"no"` 直接无声）。

---

## 8. 硬件解码、解码矩阵与“禁止默认全片转码”策略

1. **直放能力结论**（子代理 B 报告 + 本原型 GUI 实测）：
   - 尾置 `moov`（2.8MB 在文件尾）的 54 分钟 HEVC Main10 原片，libmpv 直接读取原片**首帧 `PLAYBACK_RESTART` 约 0.37–0.9s（热切换 0.14–0.17s）**，而旧整片 FFmpeg 代理需数十分钟，提速约 **3–4 个数量级**，且磁盘零 GB 级代理文件。
   - 硬解 `hwdec=auto` 优先（本机实测 `d3d11va` 零拷贝 `p010`，CPU 相比软解下降约 4 倍，GPU `Video Codec` 引擎 PDH 计数独立佐证）；硬解不可用或 `hwdec=no` 时自动软解 `yuv420p10` 正常出画（本原型已在真实 GUI 下验证）。不默认 `auto-unsafe`。
   - 编码覆盖（子代理 B 对 15 个指定 fixtures + 20 个扩展 fixtures 实测全部非黑可播）：H.264（含 High10/4:2:2/4:4:4/4K60/VFR/旋转）、HEVC Main/Main10（含 HDR10/HLG）、AV1 8/10bit、VP9、MPEG-4 Part2、MP3/AAC/AC3/EAC3/FLAC/Opus 音轨；中文+空格+方括号 UTF-8 路径、`moov` 损坏文件（异步 `END_FILE` 干净报错不崩溃）、多音轨切换均实测通过。**合法 HE-AAC 缺合法素材未测**（旧 fixture 为生成端损坏档，libmpv 与 FFmpeg 同样报 `SBR+21 is not implemented`），如实标注。
2. **导入与打开禁止默认全片转码**：
   - 阶段 4 迁移后，打开任何视频一律先交 libmpv 直接加载原文件路径（传原生绝对路径，**不要传 `convertFileSrc` 的 HTTP URL**），默认**不启动** `media_proxy` 整片转码。
   - 仅当 libmpv 原生加载/解码失败（收到 `END_FILE` 非 EOF 错误或超时未出视频且无音轨可播）且软解回退也失败时，才弹出**用户手动确认**对话框，由用户显式选择“使用兼容代理备用方案”才触发 `media_proxy`（保留旧代理代码作为手动备用而非删除能力，历史已生成代理文件不强制删除）。
   - 失败判定不能用单条 `error` 日志（`hwdec=auto` 探测阶段会打 `CUDA: Cannot load nvcuda.dll` 等日志随后正常回退软解），必须看 `END_FILE` 事件 `error` 字段与最终轨道/解码状态（子代理 B 实测提示）。

---

## 9. 时间源、IPC 与快捷键整合方案（已在原型验证）

1. **唯一时间源**：废除 HTML5 `<video>` 时间源。libmpv `time-pos` 为唯一主时钟，驱动 `store.currentTime`、`playing`（`pause` 取反 + `end-file` 判停）、`duration`、字幕 `SubtitlePanel` 高亮、`Timeline` 播放头、学习片段起止与自动暂停。
2. **低 IPC 时钟供给（原型实测 20Hz 节流档）**：
   - Rust 单一事件线程独占 `mpv_wait_event`（短超时 20ms 及时排空队列），每 ~50ms 定时读取 `time-pos`/`pause`/`seeking` 推 `mpv://clock`（原型采用 45ms 节流实测稳定 17.4Hz、最大间隔 67ms；生产按 50ms 周期实测约 20Hz）；
   - 离散事件 `FILE_LOADED`、`pause` 属性变化、`SEEK`、`PLAYBACK_RESTART`、`END_FILE` **立即推送**绕过周期节流；
   - payload 带 `generation` 与递增 `seq`、`timePos`、`duration`、`paused`、`seeking`、`speed`、`source="libmpv.time-pos"`。原型 30s 时钟与墙钟偏差仅 0.04s、倒退 0 次。
3. **前端外推与逐词高亮**（采纳子代理 C 计算结论，避免纯 10Hz 漏掉 60ms 短词）：
   - 全局 `store.currentTime` 只在收到后端基准（约 20Hz + 离散事件）时更新，避免 60Hz Zustand 全局面板重渲染；
   - 当前激活字幕行的逐词高亮抽成局部组件/hook，用 `performance.now()` + `requestAnimationFrame` 从最新 `baseSec` 外推，**仅在 `paused || seeking || ended` 为 false 时外推**，外推时长封顶 `min(baseSec + 0.2*speed, ...)`，偏差 >50ms 硬对齐；只有整数 `wordIndex` 改变才 setState（不重渲染整个字幕列表）。暂停与 `seeking=true`（乐观目标期）绝不外推。
4. **Seek 规范**：
   - 绝对跳转统一 `["seek", format!("{:.3}", sec), "absolute+exact"]`（本原型实测 `PLAYBACK_RESTART` 后落点误差典型 8–23ms，最大 ≤24ms）；相对 ±5s 快捷键计算当前精确位置后走同一绝对精确 seek 或 `relative+exact`。
   - **严禁**裸 `relative` / 无 flag seek（落关键帧偏差实测最高 +8.5s）与 `absolute+keyframes`（最大提前 10.25s），**严禁**单独传 `"exact"`（等于相对跳转，会把绝对秒数当增量叠加！）。
   - 进度条拖动过程只预览，松手 `change` 提交一次精确 seek（原型物理拖拽验证仅 1 次 IPC seek，零洪泛）。
5. **快捷键统一由应用控制**：`input-default-bindings=no`、`input-vo-keyboard=no` 关闭 libmpv 自带按键；应用键盘监听挂 WebView 窗口，过滤规则只屏蔽文本/数字输入框与下拉框（**不屏蔽 `<input type="range">`**，避免拖完进度条后 `Space/F` 失灵——本原型实测修复）；原生视频子窗口 `WM_MOUSEACTIVATE` 返回 `MA_NOACTIVATE` 确保点击画面不抢 WebView2 键盘焦点（原型实测点击后 `focusInsideMainWindow=true`、`focusIsVideoChild=false`，物理 Space/方向键正常触发）。

---

## 10. 部署、许可证与崩溃风险（子代理 D 核实结论）

1. **DLL 依赖与分发**：官方 `libmpv-2.dll`（未压缩约 119.95 MiB）PE 导入表共 52 个描述符（50 个 DLL、980 个函数），**全部为 Windows 系统库 / `api-ms-win-*`**，无 `libgcc_s`/`libstdc++`/`libwinpthread` 等 MinGW 运行时依赖。放到 exe 同级目录（`$INSTDIR\libmpv-2.dll`）单文件即可工作（已在仅含该 DLL 的干净 PATH 环境实测播放 HEVC）。包内两个 `libbluray-*.jar` 只服务蓝光 BD-J 菜单，MP4 无需，不随包分发。
2. **LGPL 许可证分层（重要精细结论，避免误标）**：
   - 包内 `LICENSE.LGPL` 是 **LGPL-2.1** 全文（mpv 配置 `-Dgpl=false`）；
   - 但包内 FFmpeg 以 `--enable-version3`、无 `--enable-gpl` 构建，内嵌 7 个 `av*` 库许可证字符串均为 `LGPL version 3 or later`，且官方发布脚本 `publish-release.sh` 明确 **LGPL 构建整体以 LGPLv3 发布** → **随包整体声明应为 `LGPL-3.0-or-later`**，同时附带 `LICENSE.LGPL`（作为 `licenses/LGPL-2.1.txt`）与官方 `licenses/LGPL-3.0.txt`（SHA-256 已核）；
   - 显式禁用了 `libx264/libx265/libxvid`（H.264/HEVC 解码走原生 LGPL 解码器不受 GPL 编码器影响）；其他静态依赖许可证修正：mujs=ISC、libplacebo=LGPL-2.1+、libbluray=LGPL-2.1+、uchardet=MPL-1.1、subrandr=MPL-2.0、zimg=WTFPL-2、FreeType 选 FTL 许可分支；
   - **不引入 GPL libmpv 构建**（本任务全程使用并固定该 LGPL 构建 SHA-256 `8e5f77430efc53ef175804ba6618527e3af0448a0dcabf04d3cc72659d1a6fce` 对应 zip，安装包打包时校验 `libmpv-2.dll` 固定 SHA 与 `mpv-configuration` 含 `-Dgpl=false` 防混装）；
   - **两套 FFmpeg 并存定位**：libmpv 内嵌 LGPL FFmpeg 仅负责播放解码；现有独立 `ffmpeg.exe`/`ffprobe.exe`（GPL-3.0）子进程继续负责探测、音频抽取、分离与导出，保留原 GPL-3.0 声明与源码提供说明，并在 `THIRD_PARTY_NOTICES.md` 新增 libmpv 小节、源码获取地址与 LGPL 下用户可替换 `libmpv-2.dll` 的说明。
3. **包体积影响**：LZMA1 压缩后 DLL 约增加 **39.8 MiB**（NSIS 安装包预计 121.9 → 约 162 MiB）；ZIP Deflate 后约 **52.2 MiB**（便携 zip 预计 174 → 约 226 MiB）。NSIS `CleanLegacyProgramFiles` 需补 `Delete "$INSTDIR\libmpv-2.dll"`，卸载 `RMDir /r "$INSTDIR"` 自动清理。
4. **Native 崩溃风险与隔离**：libmpv 为 C/C++ 动态库，若发生 SEH 访问违例/`abort` 会直接终止宿主进程（Rust `catch_unwind` 无法捕获）。首版采用进程内 `MpvPlayerService` 专用线程 + 严格销毁顺序 + 参数边界校验 + 禁并发 `wait_event`；同时记录崩溃转储/日志，若测试 A–E 中出现 native crash 再升级为独立辅助进程 IPC 隔离（权衡：进程内 IPC 零视频跨进程开销、延迟低、实现简单；独立进程隔离性更强但需额外共享内存纹理/窗口嵌入与生命周期管理）。

---

## 11. 尚未解决或需在后续阶段继续验证的风险清单

以下事项**不阻塞原型门槛判定（原型 5 项已全部通过）**，但必须在生产接入阶段（测试 A–E 与打包阶段）逐项实测关闭，不得提前宣称完成：

1. **Airspace 下视频矩形内部的浮层位置**：原生视频子窗口上方不能放 HTML 浮层。生产 `VideoPlayer` 若有录像提示、片段名水印、加载遮罩、右键菜单等叠在 `<video>` 正上方的 UI，需放到原生矩形之外（顶/底状态条）、右侧栏或改用原生菜单/libmpv `show-text`（注意原型把 `osd-level=0` 关闭了内置 OSD，若用 `show-text` 需允许 OSD 级别或自绘非重叠提示）。
2. **多实例与单实例保护**：`MpvPlayerService` 必须保证全局只有一个 libmpv 主实例（禁止项目切换时旧实例未销毁又 `mpv_create` 造成双重音频）；退出应用 `RunEvent::Exit`/`ExitRequested` 必须显式 `stop` + `mpv_terminate_destroy`（防关窗残留尾音与句柄占用）。
3. **录音链路兼容**：`V` 键 `getUserMedia` 录音与 `recordingDelayMs` 校准、`MediaRecorder` 编码格式与后端 `write_recording_wav` 转换需完整跑通 C 流程实测（子代理 C 已梳理出 `getVideo()` 依赖点清单）。
4. **全片代理切换残留**：切换已生成代理的历史项目时需确保 libmpv 打开的是 `original_video` 原片而不是旧代理路径（或提供用户可见的原片/代理选择），并移除默认自动转码触发。
5. **长时内存与 20 次切换（测试 E）**：原型只做了 30s 短窗斜率（<2.4 MB/min）与 5 次文件互切；正式迁移后需实测 15 分钟连续播放 RSS 斜率与 20 次项目切换后句柄/线程/音频会话释放（不出现音频会话累积或 HWND 泄漏）。
6. **原生 DPI 切换与多显示器**：本机已在 150% DPI（单显示器）验证 0px 误差；跨不同 DPI 显示器拖动与系统缩放热切换（`WM_DPICHANGED`）将在生产测试 D 中实测验证。
7. **HE-AAC 合法素材与 DTS/TrueHD 片源**：现有 HE-AAC fixture 生成端损坏未测；DTS/TrueHD 无测试素材标未测（如用户提供真实片源可补测，非当前 MP4 AAC 主链路阻塞项）。
8. **子代理 A 未完成项说明**：其子项目里的 `tauri.conf.json` 设 `app.windows=[]` 并在 `setup` 内同步 `WebviewWindowBuilder::build()` 死锁（主 Agent 已终止并清理），子代理 A 已如实标注未完成；该问题由主 Agent 的两个正式 `tauri.conf.json` 窗口原型（A、B）完成真实 Tauri 内嵌验证并全部通过。

---

## 12. 回滚基线与证据索引

- **基线回滚点**：提交 `40536df`（v1.0.6）；
  - 标签：`v1.0.6-pre-libmpv`
  - 分支：`rollback/v1.0.6-html5-baseline`
- 原型源代码：
  - `english-shadow/prototypes/mpv-hwnd-probe/`（原型 A，可独立 `cargo build --release --offline`）
  - `english-shadow/prototypes/mpv-d3d11-probe/`（原型 B，可独立 `cargo build --release --offline`）
- 四份子代理研究报告：`english-shadow/docs/libmpv-research/` 下四份 `.md`。
- 本报告证据文件（`english-shadow/docs/libmpv-integration/evidence/`）：
  - `gates-A_HWND.json`、`gates-B_D3D11.json`（5 门槛 26 项检查全量原始数据与源文件前后 SHA-256）
  - `supp_verify.json`（首帧 restart、真新帧 seek、软解回退、30s RSS）
  - `e2e_proto_gates.py`、`supp_verify.py`（可复现的验收脚本）
  - 截图：`protoA-hwnd-maximized-3col.jpg`（三栏最大化真实画面+字幕高亮）、`protoA-hwnd-fullscreen.jpg`（1920×1200 真全屏）、`protoA-hwnd-after-esc-restore.jpg`（Esc 恢复三栏）、`protoA-hwnd-left-collapsed.jpg`（收起左栏）、`protoA-hwnd-S05E01-54min.jpg`（54.42 分钟原片）、`protoB-d3d11-maximized-3col.jpg`、`protoB-d3d11-fullscreen.jpg`。
