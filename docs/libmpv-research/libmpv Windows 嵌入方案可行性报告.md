# libmpv Windows 嵌入方案可行性报告

- 项目：English Shadow（Tauri 2 + WebView2 + Win32 桌面端）
- 报告范围：Windows 平台 libmpv 视频嵌入的两种主流路线——**专用 Win32 子 HWND（`wid`）**与 **D3D11 Render API（`vo=libmpv` + `mpv_d3d11_fbo`）**，以及 Tauri 主窗口内嵌集成的前置验证。
- 证据性质说明：本报告严格区分三类结论，并在正文中显式标注：
  - **[实测]**：已在 `.libmpv-agent-work/A/proto/` 原型中真实运行，并有落盘 JSON、日志或截图文件支持；
  - **[机制推导]**：基于 Win32 窗口/线程/消息机制、WebView2 airspace 模型以及 libmpv v0.42.0 官方头文件（`include/mpv/render.h`、`render_d3d11.h`）推导的工程结论，未逐一在本机开窗口验证；
  - **[未完成 / 未测]**：测试未执行或在中途卡死终止，绝不视为通过。
- 重要边界声明：本报告撰写阶段仅整理已有落盘证据，未再启动任何 GUI 窗口、未修改生产代码、未做任何 git 操作。Tauri 内嵌测试在 `setup` 主线程同步执行 `WebviewWindowBuilder::build()` 时死锁，被主 Agent 终止，状态为**「未完成（在 setup 同步构建 WebviewWindow 死锁，已停止）」**。

---

## 0. 结论先行（执行摘要）

1. **推荐主嵌入方案（v1）**：**专用 Win32 子 HWND（`wid`）+ GPU VO（`gpu-next` / `gpu`）+ D3D11（`gpu-api=d3d11` 或 `gpu-context=d3d11`，`angle` 作备选）**。它在非 Tauri 原生 Win32 宿主中已完成「真实上屏 + 零拷贝 `d3d11va` 硬解 + 画面非黑 + 邻侧栏不被遮挡 + 缩放/移动跟随 + 150% DPI 精确换算 + 鼠标点击不夺窗口激活」的端到端闭环验证 **[实测]**。
2. **D3D11 Render API 当前证据只覆盖「离屏纹理渲染」，尚未完成「呈现到屏幕并叠 HTML」的后半程**。`d3d11va`、`d3d11va-copy`、`auto-safe` 三种配置均能渲染到 `ID3D11Texture2D` 纹理并读出真实画面 **[实测]**，但原型**没有把纹理通过 DXGI SwapChain / DirectComposition 上屏，也没有把纹理送进 WebView2 的 `<canvas>`/WebGL/WebGPU 合成**。若 Render API 仍通过原生子 HWND SwapChain 上屏，**HTML airspace 遮挡问题依然存在**；若要消除遮挡让 HTML 真正盖在视频上，必须额外攻克「D3D11 共享纹理 → WebView2 可合成的 GPU 画布」桥接或承担每帧 CPU 回读与二进制传输开销 **[机制推导]**。
3. **为什么不能把 Tauri 主窗口 HWND 直接传给 `wid`**：会把 mpv 渲染面铺满整个 WebView2 客户区，引发与 WebView2 子窗口/DirectComposition 的 Z-order 与 airspace 竞争，遮挡所有 HTML 控制层、字幕、侧栏与时间轴 **[机制推导]**。正确做法是创建**独立的 `WS_CHILD` 宿主 HWND**，只覆盖 DOM 中预留为空白占位的一个矩形区域。
4. **airspace 是硬约束**：Win32 原生 HWND 一旦盖在视频矩形上，HTML 字幕、HTML 按钮、模式徽标、提示浮层**无法靠 CSS `z-index` 盖在它上方** **[机制推导]**。字幕与控制条的稳妥落点是：右侧栏（现有 `SubtitlePanel` 已在右栏）、底部黑边/独立字幕带、原生窗口矩形之外的区域，或直接交给 libmpv/libass 画进原生视频画面内。
5. **Tauri 内嵌集成状态为未完成**：`tauri.conf.json` 中 `app.windows=[]`，原型改在 `setup` 内同步 `WebviewWindowBuilder::build()`，日志停在 `before WebviewWindowBuilder build` 后超过 1 分钟无进展，最终进程被 TaskStop 回收；没有生成 `tauri_results.json`，也没有生成任何 `tauri_*.ppm` 截图 **[实测：失败/卡死证据]**。因此 Tauri/Wry 下的父窗口选择（主 HWND vs `WRY_WEBVIEW`）、Z-order 遮挡关系、Tauri 全屏/恢复、WebView2 焦点行为均**尚未实测**，本报告只给出基于机制的集成约束和下一轮（非本阶段）验收清单。
6. **现有实测也有未完全通过或判定不足的项目，必须如实保留**：
   - 光标空闲自动隐藏：**未获有效实证**。测试脚本把未取反的 `cursor_showing()` 写进了名为 `hidden_after_idle` 的字段，且 `CURSOR_SHOWING` 标志对 `SetCursor(NULL)` 光标的判定不充分（详见 3.1.8）；
   - `MA_NOACTIVATE` 后键盘路由：点击计数 `subclass_click_delta=1` 证明点击仍进入窗口过程，但随后按 `K` 时 `panel_keys_delta_after=0`、`host_keys_delta_after=0`，未观察到预期面板按键计数增加，键盘投递链路需在修复后重测；
   - mpv 自身点击暂停不可依赖：运行时把 `input-default-bindings` 设为 `yes`（返回码 `0`）后，点击前后 `pause` 均为 `false`，未切换；合成鼠标移动后 `mouse-pos` 返回 `{"x":0,"y":0,"hover":false}` **[实测]**。单击暂停/双击全屏应由应用自己的 Win32 子类化消息处理实现。
7. **销毁顺序是安全底线**：`wid` 方案先停事件循环并 `join`，再 `mpv_terminate_destroy`，最后才在窗口属主（UI）线程 `DestroyWindow` 宿主 HWND，且销毁期间主线程必须继续泵消息；Render API 方案必须先 `mpv_render_context_free`（在渲染线程退出前完成），再 `mpv_terminate_destroy`，违反后者在官方头文件中明确属于未定义行为（`render.h:120-124`）。

---

## 1. 测试环境、证据文件索引与未生成文件

### 1.1 运行与片源环境

- libmpv：官方 LGPL 版 `v0.42.0`（`libmpv-2.dll`），Client API 版本实测 `0x20006`（两路测试一致） **[实测]**。
- 片源：`Better.Call.Saul.S01E01.1080p.BluRay.x265-RARBG.mp4`。
  - 视频：HEVC（H.265）1920×1080，23.976 fps，`video-params` 报告 `pixelformat="d3d11"`、`hw-pixelformat="p010"`（Main10 P010）、`colormatrix="bt.709"`、`colorlevels="limited"`、`aspect=16:9` **[实测]**；
  - 音频：AAC 6 声道 48000 Hz，mpv 日志显示 `AO: [wasapi] 48000Hz 5.1 6ch float`（测试设了 `mute=yes`） **[实测]**。
- 原生窗口测试 DPI：`GetDpiForWindow(main) = 144`，缩放比 `scale = 1.5`（150%），测试进程显式调用 `SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)` **[实测]**。
- Tauri 原型计划使用的版本（代码常量记录）：Tauri `2.13.1`、`tauri-runtime-wry` `2.14.0`、wry `0.58.2`（来自 `src/main.rs:309`，因窗口创建即卡死，运行时未走到读取/验证这些版本的后续步骤）。
- GPU 背景：同机前序报告《libmpv 视频解码及硬件加速报告.md》确认本机为 AMD Radeon 780M，`d3d11va` 零拷贝要求 VO 为 `gpu`/`gpu-next` 且上下文为 `d3d11`/`angle`；本报告的 `wid` 与 Render API 测试均实际观察到了 `d3d11va` 零拷贝生效，补上了该前序报告在 `vo=null` 下无法验证零拷贝的缺口。

### 1.2 证据根目录与关键文件

证据根目录（下文相对路径均以此目录 `P = .libmpv-agent-work/A/proto/` 为基准）：

`<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.libmpv-agent-work\A\proto\`

| 类别 | 文件（相对 `P`） | 说明与状态 |
| --- | --- | --- |
| HWND/wid 结果 JSON | `out/native_results.json` | `ok=true`，完整原生 Win32 宿主测试数据 |
| HWND/wid 测试源码 | `src/bin/native_wid.rs`、`src/wid_common.rs`、`src/mpv.rs` | 原生宿主、子类化、截图统计、libmpv 动态绑定 |
| HWND/wid 屏幕截图（PNG） | `out/native_screen_frame.png` | 原始 980×900 宿主矩形屏幕 BitBlt 帧（已人工查看） |
| HWND/wid 缩放后截图（PNG） | `out/native_resized.png` | 缩放后 910×810 宿主矩形屏幕帧（已人工查看） |
| 屏幕 BitBlt 对照截图 | `out/native_scr_40372892.png`、`out/native_scr_35261144.png`（另含早期窗口句柄编号同名文件） | 宿主与内部 `mpv` 子 HWND 的屏幕捕获 |
| `PrintWindow` 标志 2 截图 | `out/native_pw2_40372892.png`、`out/native_pw2_35261144.png` 等 | `PW_RENDERFULLCONTENT`（flags=2）捕获结果（已人工查看 `35261144`） |
| 原始 PPM | `out/native_*.ppm` | 像素统计对应的原始无损 P6 数据 |
| Render API 结果 JSON | `out/d3d11_results.json` | 最终一轮（run3）三种 `hwdec` 模式结果数组，共 3 项 |
| Render API 日志 | `out/d3d11_run.log`、`d3d11_run2.log`、`d3d11_run3.log` | 首轮失败（renders=0）记录 + 两轮全部成功的运行记录 |
| Render API 纹理截图 | `out/d3d_texture_auto_safe.png`、`d3d_texture_d3d11va.png`、`d3d_texture_d3d11va_copy.png`（及同名 `.ppm`） | 从离屏 D3D11 渲染目标纹理经 staging 回读后导出的 1280×720 图像（三张均已人工查看） |
| Render API 测试源码 | `src/bin/d3d11_render.rs` | `vo=libmpv` + `mpv_d3d11_fbo` 离屏渲染与回读逻辑 |
| Tauri 原型源码与配置 | `src/main.rs`、`tauri.conf.json` | 计划做但**未完成**的 Tauri 内嵌测试代码 |
| Tauri 卡死日志 | `out/tauri_progress.log` | 最后一行停在 `before WebviewWindowBuilder build` |
| **未生成（证明未完成）** | `out/tauri_results.json`、所有 `out/tauri_*.ppm` / `tauri_*.png` | 目录核查确认均不存在；`run_tauri_tests` 从未被调用 |

---

## 2. 两种嵌入方案的原理与对比

### 2.1 方案一：专用 Win32 子 HWND（`wid`）+ `vo=gpu` / `vo=gpu-next`

**原理**：
1. 应用自行创建一个专用 Win32 子窗口作为视频宿主（`CreateWindowExW`，样式 `WS_CHILD | WS_CLIPSIBLINGS | WS_VISIBLE`），获得其 `HWND`。
2. 在 `mpv_initialize` **之前**调用 `mpv_set_option_string(mpv, "wid", "<十进制 HWND>")`，同时设置 `gpu-api=d3d11`（或 `gpu-context=d3d11` / `angle`）、`vo=gpu` 或 `vo=gpu-next`（或不设 `vo` 让默认选择）等选项。
3. libmpv 在该宿主下创建/管理自己的渲染窗口并运行 GPU VO 交换链（SwapChain）。**[实测]** 原型传入宿主 HWND `40372892` 后，宿主下出现了 **1 个类名为 `"mpv"` 的子窗口（HWND `35261144`）**，屏幕矩形与宿主完全一致（`[271,65,980,900]`，`native_results.json` 的 `child_windows_under_host`）。
4. mpv 自己负责窗口内缩放、宽高比适配（letterbox 黑边）、GPU 呈现与垂直同步、以及可选的 OSC/libass 字幕渲染；应用通过外部调整宿主 HWND 的矩形来控制视频位置与尺寸。
5. 关于 `gpu-context=d3d11` / `angle` 与 `gpu-api=d3d11`：mpv 在较新版本中使用 `gpu-api` 选择图形 API（`d3d11` 原生上下文，或 `opengl` 经 `gpu-context=angle` 走 ANGLE-on-D3D11）。本原型实测设置的是 `gpu-api=d3d11`（`rc=0`），`vo` 选项未显式传值（`vo_option` 查询为空字符串 `""`），默认选中了 `current-vo = "gpu-next"`，日志为 `VO: [gpu-next] 1920x1080 d3d11[p010]` **[实测]**。显式 `vo=gpu` 与 `angle` 组合本次未单独开窗口测试 **[未测]**，但同属官方支持的 GPU VO + D3D11/ANGLE 路径。

### 2.2 方案二：D3D11 Render API（`vo=libmpv` + `mpv_render_context_create` + `mpv_d3d11_fbo`）

**原理**：
1. 不设置 `wid`，而设置 `vo=libmpv`，使 libmpv 不自行创建显示窗口，而是暴露 `render.h` 渲染接口。
2. 应用创建 `ID3D11Device` 与 immediate `ID3D11DeviceContext`（原型 flag 为 `D3D11_CREATE_DEVICE_BGRA_SUPPORT`，**未**使用 `D3D11_CREATE_DEVICE_SINGLETHREADED`）。官方 `render_d3d11.h:62-68` 说明：`d3d11va` 解码发生在 mpv 解码线程上使用同一 `device`（mpv 会启用设备多线程保护），若设备用 `SINGLETHREADED` 创建则零拷贝 `d3d11va` 不可用，只能退回 `d3d11va-copy`。
3. `mpv_render_context_create` 参数（原型 `d3d11_render.rs:86-96`）：
   - `MPV_RENDER_PARAM_API_TYPE`（type=1）：`"d3d11"`；
   - `MPV_RENDER_PARAM_D3D11_INIT_PARAMS`（type=21）：`mpv_d3d11_init_params { device }`；
   - `MPV_RENDER_PARAM_ADVANCED_CONTROL`（type=10）：`1`。
4. 通过 `mpv_render_context_set_update_callback` 注册回调；**回调内只 `SetEvent`**，严禁调用任何 libmpv API（原型 `d3d11_render.rs:27-31` 遵守了此规则，`render.h:66-67` 明文要求）。
5. 专用渲染线程循环：等待事件信号或超时 → `mpv_render_context_update` → 若返回标志包含 `MPV_RENDER_UPDATE_FRAME`（`& 1 != 0`）则调用 `mpv_render_context_render`，目标参数为 `MPV_RENDER_PARAM_D3D11_FBO`（type=22），指向 `mpv_d3d11_fbo { tex }`。
6. 纹理要求（`render_d3d11.h:88-112`）：`ID3D11Texture2D`、必须与 `create` 时同一个 `ID3D11Device` 创建、`Usage=D3D11_USAGE_DEFAULT`、至少带 `D3D11_BIND_RENDER_TARGET`、非多重采样、非纹理数组、无 mip 链、非 sRGB 格式（原型使用 `DXGI_FORMAT_B8G8R8A8_UNORM`，满足要求）。纹理归调用者所有，mpv 不保留引用。
7. D3D11 状态与线程约束（`render_d3d11.h:45-60`）：mpv 使用设备的 immediate context 且**不恢复管线状态**，应用后续绘制需自行重置状态（约定 `ClearState()` 基线）；`mpv_render_*` 执行期间其他线程不能并发操作同一 immediate context。原型在渲染线程内串行执行 `render` 与 `CopyResource`/`Map`，天然避免了 immediate context 并发冲突。
8. **呈现由应用负责**：`render_d3d11.h:41-43` 明确写明「API 用户负责创建并呈现纹理（例如通过 DXGI swap chain）」。应用拿到纹理后，还要自行决定：缩放/黑边、色彩/HDR 映射、DPI、全屏、帧同步，以及最终怎么进入 Tauri/WebView2 界面。

### 2.3 两方案核心对比表

| 维度 | 方案一：`wid` 专用 Win32 子 HWND（`gpu` / `gpu-next`） | 方案二：D3D11 Render API（`vo=libmpv` + `mpv_d3d11_fbo`） |
| --- | --- | --- |
| 渲染与窗口归属 | libmpv 在宿主 HWND 下创建并管理 `mpv` 子窗口和交换链（宿主下实测有 1 个 `class="mpv"` 子 HWND） **[实测]** | libmpv 不建窗口，只往应用给的 D3D11 纹理画；呈现目标（SwapChain HWND / DComp / WebView2 画布）完全由应用负责 **[实测+机制]** |
| GPU 配置 | `vo=gpu` 或 `gpu-next`；`gpu-api=d3d11`（本机实测默认选中 `gpu-next` + `d3d11`），或 `gpu-context=d3d11` / `angle` | `vo=libmpv` + `MPV_RENDER_API_TYPE_D3D11`（`"d3d11"`）+ `mpv_d3d11_init_params.device` |
| 零拷贝硬解 `d3d11va` | `hwdec=auto-safe` 实测落到 `d3d11va`，`pixelformat=d3d11`、`hw-pixelformat=p010` **[实测]** | 传入非 `SINGLETHREADED` 的 D3D11 设备后，`d3d11va` 与 `auto-safe` 实测 `hwdec_current="d3d11va"`、`hw-pixelformat=p010` **[实测]** |
| 画面缩放与宽高比 | mpv 自动按宿主客户区适配并绘制黑边（非 16:9 宿主实测上下黑边正常） **[实测]** | 应用负责目标纹理尺寸、清屏与非 16:9 视口/黑边（原型纹理固定 1280×720，恰好 16:9，未测非 16:9 目标） **[实测边界+机制]** |
| HTML 叠层盖在视频上 | **不能**（原生 HWND airspace，CSS `z-index` 无效） **[机制推导]** | **取决于呈现路径**：若呈现到原生 SwapChain 子 HWND，**同样不能**；只有先把像素合成进 WebView2 画布（WebGL/WebGPU 等）才能与 HTML 同层合成，桥接复杂 **[机制推导]** |
| 字幕摆放路线 | (a) HTML 字幕放右侧栏/底部字幕带等**宿主矩形之外**；(b) libass/内嵌字幕直接渲染进原生画面；全屏时可采用「全屏窗口 + 视频留字幕带」 **[机制推导，部分实测]** | 若像素进入 WebView2 画布，HTML 字幕可直接叠在画布上（最理想但桥接未验证）；否则同样受 airspace 限制，可用 libass 画进视频 **[机制推导]** |
| 鼠标点击/双击 | 需对宿主及其 `mpv` 子 HWND 做子类化（`WM_MOUSEACTIVATE`、`WM_LBUTTONUP`/`DBLCLK`）；`CS_DBLCLKS` 才能收到双击消息 | 若输入事件落在 WebView2 画布上则由 DOM 处理（最自然）；若落在原生呈现 HWND 上则同样需要 Win32 子类化 |
| 焦点与键盘 | `input-default-bindings=no`、`input-vo-keyboard=no` + `MA_NOACTIVATE` 保留宿主外焦点；实测焦点未丢，但按键投递计数有一项未复现（需整改） **[实测]** | 若像素在 WebView2 `<canvas>` 内，键盘自然留在 WebView2，无 Win32 焦点抢占问题；这是 Render API 真正潜在的架构优势 **[机制推导，未实测]** |
| 光标隐藏 | CSS `cursor:none` 管不到原生 HWND，需子类化 `WM_SETCURSOR` + `SetCursor(NULL)` 并处理 `WM_MOUSEMOVE` 恢复；本次自动隐藏判定不充分 **[实测不足+机制]** | 像素在 WebView2 内则由 CSS/JS 光标自动隐藏统一处理（复用现有 `attachCursorAutoHide`）；原生 SwapChain 则与 `wid` 相同 |
| DPI / 移动 / 缩放 | 实测 144 DPI（1.5×）矩形分毫不差；父窗口移动 `(50,35)` 子窗口自动跟随 `(50,35)`；`SetWindowPos` 缩放精确 **[实测]** | 若呈现到原生 HWND 则同样需要跟随；若呈现进 WebView2 画布则由 CSS 尺寸自动缩放，但需处理画布后备缓冲分辨率与 DPI |
| 帧同步与音画同步 | mpv 内部管理 vsync、帧调度和交换链呈现，开箱即用 **[机制推导+实测播放推进正常]** | 开启 `ADVANCED_CONTROL` 后应用承诺调用时序；需正确处理 `BLOCK_FOR_TARGET_TIME`、目标时间与 `mpv_render_context_report_swap()`（原型关掉了阻塞等待且未做 vsync 呈现，**帧同步未验证**） **[实测边界+官方头文件]** |
| 截图 / `PrintWindow` | 屏幕 BitBlt 正常；`PrintWindow` flags=0 黑屏，flags=2（`PW_RENDERFULLCONTENT`）可抓到有效帧 **[实测]** | 应用自己持有渲染目标纹理，可直接读回或复制保存，不依赖 `PrintWindow` **[机制推导，原型已用 staging 回读证明]** |
| 死锁与崩溃风险 | 同进程加载 libmpv，解码器/驱动崩溃会带崩主进程；窗口消息跨线程同步与错误销毁顺序可致死锁 **[机制推导]** | 同进程崩溃风险相同；此外 `ADVANCED_CONTROL` 对渲染线程锁依赖极严（违反时 mpv 核心线程可**永久死锁**，`render.h:81-83`） **[官方头文件机制]** |
| 实测成熟度（本项目） | **原生 Win32 宿主端到端通过**；**Tauri 宿主未完成（setup 死锁）** | **离屏纹理渲染两轮重复通过**；**上屏呈现与 WebView2 合成未测** |
| 工程复杂度与风险 | 中等：重点在 HWND 矩形同步、airspace 布局避让、子类化输入、线程消息泵与销毁顺序 | 高：渲染循环只是前半段，难点在 WebView2 GPU 合成桥接或原生呈现层、帧同步、设备丢失恢复 |

---

## 3. 已落盘实测结果逐项核对

### 3.1 方案一：`HWND/wid` 原生 Win32 宿主测试（已完成，`ok=true`）

测试代码：`P/src/bin/native_wid.rs`；结果文件：`P/out/native_results.json`。宿主结构为三栏原生 Win32 顶层窗口（主类 `ES_MPV_PROTO_A_NATIVE_ROOT`，左栏 `ES_MPV_PROTO_A_PANEL` 宽 240px，右栏同面板类宽 300px），中间放置视频宿主 `ES_MPV_PROTO_A_VIDEO_HOST`（HWND `40372892`，类名 `ES_MPV_PROTO_A_HOST`）。所有窗口创建与 Win32 消息泵（`PeekMessageW` / `TranslateMessage` / `DispatchMessageW`）都在**主线程**执行，测试编排与 libmpv 调用放在**工作线程**执行（`native_wid.rs:317-374`）。

#### 3.1.1 初始化、选项返回码与输出链路

- `init_rc = 0`，`option_rcs` 中 `config`、`terminal`、`osc`、`osd-level`、`input-default-bindings`、`input-vo-keyboard`、`gpu-api`（=d3d11）、`hwdec`（=auto-safe）、`keep-open`、`mute`（=yes）、`wid` 全部为 `0` **[实测]**。
- `wid` 在 `mpv_initialize` 之前以十进制字符串传入：`wid_before_initialize_decimal = "40372892"` **[实测]**。
- VO：`vo_option`（`vo` 属性）为 `""`（表示未显式固定某个 vo 值），`current_vo = "gpu-next"`；日志：`cplayer: VO: [gpu-next] 1920x1080 d3d11[p010]` **[实测]**。
- 硬解：`hwdec_current = "d3d11va"`，日志：`vd: Using hardware decoding (d3d11va).`；`video-params`：`pixelformat="d3d11"`、`hw-pixelformat="p010"`、`w=1920, h=1080`、`dw=1920, dh=1080` **[实测]**。这证明 D3D11 零拷贝解码直出到 GPU 渲染管线生效，没有回退软解或 copy 模式。
- `mpv_poll_event_export_addr = 0`：本构建 libmpv 未导出旧式 `mpv_poll_event` 符号；原型正确使用 `mpv_wait_event` 在独立事件线程轮询（超时 0.05s），运行正常 **[实测]**。

#### 3.1.2 加载时序、播放推进、Seek 与事件计数

| 指标（均从 `loadfile` 起算，除特别注明外） | 实测值 | 说明 |
| --- | --- | --- |
| `FILE_LOADED` 事件 | `251 ms` | 文件解析完成 |
| 视频宽度属性就绪（`width > 0`） | `253 ms` | 首次轮询命中 |
| `VIDEO_RECONFIG` 首次事件 | `857 ms` | 视频链重配置 |
| `PLAYBACK_RESTART` 首次事件 | `1238 ms` | 播放恢复/启动 |
| 屏幕首次非黑帧（`nonblack_ratio>0.08` 且 `luma_std>8`） | `3304 ms` | 屏幕捕获（BitBlt）检测到真实画面；对应区域 `nonblack_ratio=0.656`、`zero_ratio=0.344`（含上下黑边）、`luma_std=93.08` |
| 播放推进 | `2.0854s → 4.2960s` | 间隔 `sleep(2.2s)`，`time-pos` 前进约 `2.2105s`，实时速率正常 |
| Seek `["seek","120","absolute"]` | 1.5s 后 `time-pos = 121.4964s` | seek 后继续播放，位置已越过 120s 约 1.5s，落点正确 |

事件计数（`event_counts`，键为事件 ID，ID 含义与 `src/mpv.rs` 常量一致）：
- `6`（`START_FILE`）：1；`8`（`FILE_LOADED`）：1；`17`（`VIDEO_RECONFIG`）：2；`18`（`AUDIO_RECONFIG`）：3；
- `20`（`SEEK`）：1；`21`（`PLAYBACK_RESTART`）：2（首次启动 + seek 后各一次）；`22`（`PROPERTY_CHANGE`）：301（脚本调用了 `mpv_observe_property` 观察 `time-pos`、`pause`、`hwdec-current`）；`2`（`LOG_MESSAGE`）：8（日志缓冲上限与采样窗口内计数）。

#### 3.1.3 画面真实性与黑边适配（已用 ViewImage 查看 PNG）

- `native_screen_frame.png`（980×900 宿主区域）：可见黑白电影画面（本片该时段为黑白影像）及上下对称黑色 letterbox 黑边；全区域统计 `meanRGB≈(109.06,109.06,109.05)`、`luma_std=89.50`、`nonblack_ratio=0.612`、`zero_ratio=0.388` **[实测]**。
- `native_resized.png`（910×810）：调整尺寸后仍保持 16:9 画面加黑边，人物与场景清晰可辨、无拉伸变形、无花屏；统计 `meanRGB≈(72.09,72.09,72.09)`、`luma_std=73.95`、`nonblack_ratio=0.628` **[实测]**。

#### 3.1.4 邻侧原生面板不被遮挡（airspace  sibling 隔离的正向验证）

- 左侧面板采样均值：`mean_r=35, mean_g=170, mean_b=90`，`luma_std=0`，`zero_ratio=0`；右侧面板：`mean_r=70, mean_g=90, mean_b=210`，`luma_std=0`。
- 与 `native_wid.rs:337-338` 创建面板时传入的纯色 `(35,170,90)`、`(70,90,210)` **完全一致** **[实测]**。说明在原生 Win32 兄弟窗口布局下，只要面板位于视频宿主矩形之外，视频渲染不会侵蚀相邻面板像素。

#### 3.1.5 `SetWindowPos` 缩放与父窗口移动跟随

- 显式缩放：期望屏幕矩形 `[x=306, y=110, w=910, h=810]`，实测 `actual = [306,110,910,810]`，**逐项相等**；对应 `native_resized.png` 画面非黑 **[实测]**。
- 父窗口整体移动：对顶层主 HWND 调用 `SetWindowPos(..., SWP_NOSIZE|SWP_NOACTIVATE)` 移动 `(+50, +35)`，不单独调用子窗口 `SetWindowPos`，子窗口屏幕坐标位移实测 `parent_move_child_screen_delta = [50, 35]` **[实测]**。验证了 `WS_CHILD` 由系统自动跟随父窗口平移的机制；随后测试把父窗口移回原位。

#### 3.1.6 150% DPI（144 DPI）换算精确性

- `dpi=144`、`scale=1.5`，按 `round(css * 1.5)` 计算物理像素并经屏幕坐标→父客户区坐标转换后调用 `SetWindowPos`：
- `expected_screen_px = [298, 96, 926, 838]`，`actual_screen_px = [298, 96, 926, 838]`，**完全相等** **[实测]**。

#### 3.1.7 焦点、键盘与 `input-default-bindings` 运行时测试

测试前通过 `PostMessage(WM_UI_SETFOCUS)` 将焦点设置到左侧面板（类 `ES_MPV_PROTO_A_PANEL`）。对宿主下子窗口安装了 1 个子类化钩子（`descendant_subclass_count = 1`，即内部 `mpv` 子 HWND）。

| 阶段 | 配置 | 点击前 `hwndFocus` / `focusClass` | 点击后 `hwndFocus` / `focusClass` | 其他观测 |
| --- | --- | --- | --- | --- |
| A（无 `MA_NOACTIVATE`） | `no_activate=false` | `39061844` / `ES_MPV_PROTO_A_PANEL` | `39061844` / `ES_MPV_PROTO_A_PANEL` | `hwndActive=41486870`、`hwndForeground=41486870` 前后不变 |
| B（仅 `MA_NOACTIVATE`） | `no_activate=true` | `39061844` / `ES_MPV_PROTO_A_PANEL` | `39061844` / `ES_MPV_PROTO_A_PANEL` | `subclass_click_delta=1`（点击消息确实到达被点击窗口的子类化过程）；点击+移动后按 `K`：`panel_keys_delta_after=0`、`host_keys_delta_after=0`；`mouse_pos_node="{\"x\":0,\"y\":0,\"hover\":false}"`；点击前后 `pause` 均为 `false` |
| C（`MA_NOACTIVATE` + 点击后 `SetFocus`） | `refocus_after_click=true` | `39061844` / `ES_MPV_PROTO_A_PANEL` | `39061844` / `ES_MPV_PROTO_A_PANEL` | 焦点保持在目标面板 |
| 运行时开启默认绑定 | 动态设 `input-default-bindings=yes`（rc=0） | `pause_pre_click=false` | `pause_post_click=false`（点击未改变暂停态） | 随后恢复 `input-default-bindings=no` |

补充对照数据：`phase_b` JSON 中的 `panel_keys_delta_before=1` 实际是**点击视频之前的基线按键测试**（`native_wid.rs:184-185`）产生的计数：基线按 `K` 时左侧面板 `WM_KEYDOWN` 计数 `+1`、宿主计数 `+0`。而在阶段 B 点击视频、移动鼠标后再按 `K`，面板与宿主的按键计数增量都变成了 `0`。

**对这组数据的严谨解读**：
1. **[实测]** 三个阶段 `focus` 均未离开面板，`MA_NOACTIVATE` 下鼠标左键点击仍能进入子类化 WndProc（`subclass_click_delta=1`）。因此「点击原生视频子窗口而不丢失原 UI 焦点、且保留接收点击的能力」有正面证据。
2. **[实测异常/未解释]** 阶段 A（无 `MA_NOACTIVATE`）焦点也没变，说明在该原生父子层级下单纯点击 mpv 子窗口并未触发预期中的焦点切换（可能与子窗口样式/mpv 内部处理有关）；不能把阶段 A 解读为「不开 `MA_NOACTIVATE` 就一定会抢焦点」，但 `MA_NOACTIVATE` 仍应作为确定性防护保留。
3. **[未通过/需重测]** 阶段 B 的 `K` 键既未计入面板也未计入宿主，且合成鼠标移动后 mpv `mouse-pos` 为 `{"x":0,"y":0,"hover":false}`。可能原因涉及合成输入（`keybd_event`/`mouse_event`/`SetCursorPos`）与窗口线程消息队列、`hover` 状态或 mpv 输入开关的交互 **[机制推导，原因未证实]**。**结论：键盘路由与 mpv `mouse-pos` 上报不能凭本次测试宣称验证通过。**
4. **[实测]** 不能指望 mpv 默认绑定提供「单击画面暂停」：本次即使在运行时把 `input-default-bindings` 改回 `yes`，点击也没有切换 `pause`。应用必须在宿主/`mpv` 子窗口子类化中自行处理单击（向工作线程队列投递异步 `cycle pause`）与双击全屏。

#### 3.1.8 光标测试（重要更正：自动隐藏未获有效实证）

`native_results.json` 中 `cursor` 字段为：
```json
{"visible_initial": true, "hidden_after_idle": true, "restored_on_move": true, "visible_when_paused": true}
```
核对源码 `native_wid.rs:235-250` 与 `wid_common.rs:335-337` 后必须指出：
- 测试助手函数 `cursor_showing()` 返回的是 `CURSORINFO.flags & CURSOR_SHOWING != 0`（光标处于显示状态为 `true`）。
- 但 `native_wid.rs:241` 写的是 `let cursor_hidden_after_idle = wid::cursor_showing();`，**漏写了逻辑非 `!`**，随后直接赋给 JSON 的 `hidden_after_idle`。因此四个字段实际上都是「调用 `GetCursorInfo` 时光标处于 `CURSOR_SHOWING` 状态」，全部为 `true`。
- 此外，`SetCursor(NULL)` 是把当前光标图像句柄设为空（光标不可见但显示计数未减），而 `CURSOR_SHOWING` 主要反映 `ShowCursor`/显示计数层面的可见性；且 `SetCursor` 在子类化 `WM_SETCURSOR` 外被工作线程直接调用时，后续 `WM_SETCURSOR` 还可能被窗口原过程改回光标。

**严谨结论**：初始可见、移动后可见、暂停时可见这三项与预期一致；而「空闲 2 秒自动隐藏光标」**未得到可靠证据证明生效（不能引用 `hidden_after_idle=true` 作为成功证据）**。正确实现与验证方法见 4.7（`WM_SETCURSOR` 中 `SetCursor(NULL)` 返回 `TRUE`、检查 `CURSOR_SUPPRESSED` 或用屏幕光标区域截图/光标句柄检查验证，并务必同时钩住 `mpv` 子 HWND）。

#### 3.1.9 暂停态 `PrintWindow` 与屏幕 BitBlt 对照

`pause_printwindow_vs_screen` 在暂停时分别对宿主（`40372892`）和 `mpv` 子窗口（`35261144`）做了三种捕获：

| 目标 | 方式 | `meanRGB` | `luma_std` | `nonblack_ratio` | `zero_ratio` |
| --- | --- | --- | --- | --- | --- |
| 宿主 `ES_MPV_PROTO_A_HOST` | 屏幕 BitBlt | `(63.74, 63.74, 63.74)` | `69.31` | `0.627` | `0.370` |
| 宿主 | `PrintWindow` flags=`0` | `(18, 22, 30)` | `0.00009` | `1.0`（仅非纯黑背景色，非画面） | `0.0` |
| 宿主 | `PrintWindow` flags=`2` | `(62.79, 62.80, 62.79)` | `69.58` | `0.610` | `0.388` |
| `mpv` 子 HWND | 屏幕 BitBlt | `(63.74, 63.74, 63.74)` | `69.31` | `0.627` | `0.370` |
| `mpv` 子 HWND | `PrintWindow` flags=`0` | `(0, 0, 0)` 全黑 | `0.0` | `0.0` | `1.0` |
| `mpv` 子 HWND | `PrintWindow` flags=`2` | `(62.79, 62.80, 62.79)` | `69.58` | `0.610` | `0.388` |

`native_pw2_35261144.png` 经人工查看，是一帧完整清晰、上下带黑边的黑白电影画面（酒吧内坐姿人物场景），与屏幕捕获分布高度一致（`luma_std` 69.58 vs 69.31，`meanRGB` 62.8 vs 63.7，差异来自暂停时序/画面微调，不宣称逐像素相等） **[实测]**。结论：**截图/缩略图功能若使用 `PrintWindow`，必须传 flags=`2`（`PW_RENDERFULLCONTENT`），flags=0 对 `mpv` 硬件加速子窗口得到全黑图**；屏幕 BitBlt 也可作为前台截图兜底。

#### 3.1.10 原生测试销毁过程

源码顺序（`native_wid.rs:305-313, 364-367`）：先置 `ev_stop` → `mpv_wakeup` → `join` 事件线程 → 发 `stop` 命令 → `mpv_terminate_destroy` → 恢复光标位置 → 主线程泵完消息后 `remove_all_subclasses` → 依次 `DestroyWindow(host/left/right/main)` → 落盘 `native_results.json` 并退出。**实测进程正常跑完并写出 JSON，未发生销毁崩溃或退出挂死。**

### 3.2 方案二：D3D11 Render API 离屏纹理测试（已完成离屏部分，未做上屏呈现）

测试代码：`P/src/bin/d3d11_render.rs`；结果 JSON：`P/out/d3d11_results.json`（最终 run3）。目标纹理固定 `1280×720`、`DXGI_FORMAT_B8G8R8A8_UNORM`、`D3D11_USAGE_DEFAULT`、`D3D11_BIND_RENDER_TARGET`，另建同尺寸 `USAGE_STAGING`（CPU read）纹理用于 `CopyResource` + `Map` 读取像素统计并导出图像。选项含 `vo=libmpv`、`hwdec=<模式>`、`video-timing-offset=0`；渲染参数含 `ADVANCED_CONTROL=1`、`BLOCK_FOR_TARGET_TIME=0`（`d3d11_render.rs:80,123-130`）。

#### 3.2.1 三种硬解配置最终结果（`d3d11_results.json`）

| 指标 | `hwdec=d3d11va` | `hwdec=d3d11va-copy` | `hwdec=auto-safe` |
| --- | --- | --- | --- |
| `init_rc` / `render_create_rc` | `0` / `0` | `0` / `0` | `0` / `0` |
| `vo` / `hwdec_current` | `libmpv` / `d3d11va` | `libmpv` / `d3d11va-copy` | `libmpv` / `d3d11va` |
| `file_loaded_ms` | `49 ms` | `108 ms` | `33 ms` |
| `first_nonblack_render_ms` | `2795 ms` | `2449 ms` | `2173 ms` |
| 成功渲染次数 `render_count`（rc>=0） | `368` | `382` | `387` |
| 首个非黑样本（宽度/高度/pitch/rc） | 1280×720，pitch=5120（=1280×4 精确紧凑），rc=0 | 同左 | 同左 |
| 首个非黑样本像素统计 | `meanRGB≈(194.01,194.05,194.01)`，`luma_std=10.02`，`nonblack_ratio=1.0`（render_index=48） | `meanRGB≈(193.69,193.73,193.69)`，`luma_std=10.04`，`nonblack_ratio=1.0`（render_index=53） | `meanRGB≈(194.73,194.76,194.73)`，`luma_std=10.33`，`nonblack_ratio=1.0`（render_index=49） |
| Seek `320` 后 `seek_landed_ms`（首个重启事件） | `26 ms` | `53 ms` | `19 ms` |
| 暂停位置稳定性 `pause_pos_1` vs `pause_pos_2` | `328.953625` vs `328.953625`（完全相等） | `328.953625` vs `328.953625` | `328.995333` vs `328.995333` |
| 相对 seek `+0.5s` 并恢复播放 1.2s 后 `pos_after_resume` | `337.7541`（恢复前另有 seek，位置按时间线推进） | `337.7124` | `337.7541` |
| `video_params_node` 关键字段 | `pixelformat="d3d11"`, `hw-pixelformat="p010"`, 1920×1080 | `pixelformat="p010"`（内存拷回帧）, `hw-pixelformat` 无，1920×1080 | `pixelformat="d3d11"`, `hw-pixelformat="p010"`, 1920×1080 |

注：表中 `first_nonblack_render_ms` 在源码里取自渲染线程启动起的墙钟时间（`d3d11_render.rs:111,184`），采样间隔约 `180ms` 且前序包含片源起始黑场/淡入帧，因此它比纯解码耗时偏大，**不能当作纯首帧解码延迟**与 `file_loaded_ms` 直接相减解释。`property_change_samples` 为 `{}` 是因为该脚本没有调用 `mpv_observe_property`（源码 `d3d11_render.rs` 无 observe 调用），**不是「libmpv 不产生属性变化事件」的证据**。

#### 3.2.2 重复运行与首轮失败记录

- `out/d3d11_run.log` 保留了最早一次失败的运行：三种 `hwdec` 虽然 `file_loaded` 成功（160–404ms）、暂停位置稳定，但 `renders=0`、`first_nb=Null`。说明 Render API 的更新/渲染循环一旦写错，就会出现「解码正常加载但一帧也渲染不出来」的故障。
- 修正后 `out/d3d11_run2.log` 与 `out/d3d11_run3.log` 连续两轮、每轮三种硬解模式全部成功：
  - run2 首个非黑纹理时间：`2685 / 2833 / 2242 ms`（对应 `d3d11va / d3d11va-copy / auto-safe`），渲染次数 `368 / 369 / 386`；
  - run3（即 JSON 当前内容）：`2795 / 2449 / 2173 ms`，渲染次数 `368 / 382 / 387`。
- 两次重复成功率说明最终循环在本机对该片源是稳定的，但首轮失败也提醒：**Render API 对 update 回调、事件唤醒与 `MPV_RENDER_UPDATE_FRAME` 判断的正确性高度敏感**。

#### 3.2.3 纹理截图人工核验

已用 ViewImage 查看三张 PNG：
- `d3d_texture_auto_safe.png`（369,615 字节）与 `d3d_texture_d3d11va.png`（同为 369,615 字节）：画面视觉一致，为同一人物侧脸、手持物品、背景有竖向板缝的暗调黑白近景，方向正立（无上下翻转）、无花屏、无条带错位；
- `d3d_texture_d3d11va_copy.png`（363,604 字节）：同一场景相近帧，人物姿态与轮廓清晰、方向正立、画质完整。

这证明 `mpv_d3d11_fbo` 输出的 BGRA 纹理排布与像素内容正确，且零拷贝 `d3d11va` 与拷回 `d3d11va-copy` 都能产出有效画面。

#### 3.2.4 Render API 本次未验证的边界（必须明确）

1. **未上屏**：只渲染到内存中的 D3D11 纹理并 `Map` 读回，未创建 DXGI SwapChain、未调用 `Present`、未接 DirectComposition，也未进入 WebView2。
2. **未验证帧同步与 vsync**：原型设置了 `video-timing-offset=0` 且传 `BLOCK_FOR_TARGET_TIME=0`，源码中未见 `mpv_render_context_report_swap` 调用。`render.h:304-317` 指出关闭 `BLOCK_FOR_TARGET_TIME` 时若不自行按 `target time` 等待，音画同步会略有偏差；原型离屏循环的 `render_count` 只是离屏吞吐量，**不代表上屏后的帧率稳定性、丢帧或音画同步质量**。
3. **未测非 16:9 目标矩形与缩放/DPI**：目标纹理与视频同为 16:9，非 16:9 目标的黑边/裁切行为未在 Render API 路径验证。
4. **未测设备丢失（TDR/Device Removed）恢复、HDR 输出、字幕混合效果与 `PrintWindow` 等效表现**。

### 3.3 Tauri 内嵌测试（`WebviewWindowBuilder` + `wid`）：未完成（在 setup 同步构建 WebviewWindow 死锁，已停止）

#### 3.3.1 实际发生的事实（证据）

- `tauri.conf.json` 配置了 `"app": { "windows": [] }`，因此主窗口没有由 Tauri 配置文件预声明创建，而是交由 `src/main.rs:340` 的 `.setup(...)` 回调调用 `win_create_initial` 动态创建。
- `out/tauri_progress.log` 完整内容（时间戳为 `SystemTime` Debug 格式）：
  ```
  fresh
  SystemTime { intervals: 134427020247708751 } main entry
  SystemTime { intervals: 134427020247968260 } tauri app built
  SystemTime { intervals: 134427020247992560 } setup entry
  SystemTime { intervals: 134427020248025896 } before WebviewWindowBuilder build
  ```
- 最后一条日志对应 `src/main.rs:349`（`trace("before WebviewWindowBuilder build")`），紧接着第 351–355 行执行 `WebviewWindowBuilder::new(...).title(...).inner_size(1500,900).position(35,35).resizable(true).decorations(true).always_on_top(true).visible(true).focused(true).data_directory(...).build()?`。
- 此后 **没有出现** `after WebviewWindowBuilder build`，也没有出现 `coordinator thread started`。卡死持续时间超过 1 分钟，随后主 Agent 通过 TaskStop 终止卡死运行并回收了残留的 `es_mpv_proto_a.exe` 测试进程树。
- 由于 `build()` 未返回，宿主视频 HWND 尚未创建（宿主创建在后面的协调线程 `ui(...)` 闭包里，`main.rs:365-371`），`libmpv` 未在 Tauri 进程内 `LoadLibrary`/`mpv_initialize`，`run_tauri_tests`（`main.rs:161`）从未进入。
- 目录中不存在 `out/tauri_results.json`，不存在任何 `tauri_*.ppm` 或 `tauri_*.png`。

#### 3.3.2 因此明确标为「未测」的 Tauri 集成项（计划代码存在 ≠ 测过）

`main.rs:161-334` 写了但**全部未执行**的测试项包括：
1. 宿主作为 Tauri 主窗口 HWND 子窗口置于 `HWND_TOP`（在 `WRY_WEBVIEW` 之上）时，左/右/中心/`html_overlay_sample` 区域的实际屏幕像素；
2. 把宿主 `SetWindowPos` 插到 `WRY_WEBVIEW` 之下（`hWndInsertAfter = wry`）的对照遮挡测试；
3. 在 WebView2 存在时的三阶段焦点/键盘测试（主 HWND 父 vs `WRY_WEBVIEW` 父）；
4. `set_fullscreen(true/false)` 配合 JS `__setFsMode` 的全屏进入/退出与恢复矩形、像素检查；
5. Tauri 窗口 `set_size` 后的宿主矩形跟随、DPI awareness 上下文读取；
6. WebView2 存在时的暂停 `PrintWindow`（flags 0 / 2）以及 mpv 后代子窗口捕获。

**本报告后续任何关于 Tauri/Wry 下 `WRY_WEBVIEW` Z-order、全屏恢复和 HTML 叠层位置的建议，均标记为 [机制推导]，不是上述测试的结果。**

#### 3.3.3 对 setup 死锁的分析（区分事实与假设）

- **事实** [实测]：卡点发生在 `WebviewWindowBuilder.build()` 内部，尚未执行到 `CreateWindowEx` 视频子窗口或任何 libmpv 调用。因此这次死锁**与 mpv、wid、libmpv 窗口消息循环无关**，根因位于 Tauri/Wry 窗口与 WebView2 初始化路径或调用时机。
- **可能机制** [机制推导，具体锁点未做调试器断点取证]：
  1. `setup` 闭包本身在 Tauri 主/UI 线程上同步执行；某些 Tauri/Wry 版本的窗口/WebView2 创建内部会派发并等待需要在主消息循环上处理的异步操作（例如 WebView2 `EnsureCoreWebView2` 初始化、窗口句柄或事件通道同步等待）。当调用方正是主线程且不返回消息泵时，形成主线程自我等待/重入死锁。
  2. 自定义 `.data_directory(udf)` 新建独立 WebView2 用户数据目录、同时 `.focused(true).always_on_top(true)` 触发窗口激活/前台焦点切换，可能引入额外的消息往返（具体是否为诱因未证实）。
- **整改方向** [机制推导，留待后续非本阶段验证]：
  - 首选在 `tauri.conf.json` 的 `app.windows` 中**声明式配置主窗口**，让 Tauri 按框架标准生命周期创建 WebView2，而不是 `windows: []` + `setup` 同步 `build()`。
  - 若必须动态创建窗口，应在 `setup` **返回之后**（如 `RunEvent::Ready` 或主消息循环开始正常泵送后的消息回调中）触发，绝不在 `setup` 里同步阻塞等待主线程异步任务。
  - 对原型中的 `ui(app, f)` 辅助函数（`main.rs:36-50`，内部 `app.run_on_main_thread(...)` 后 `rx.recv_timeout(15s)`）增加防护：若当前线程已经是主线程，直接执行 `f` 而不能再投递并阻塞等待 `recv`（否则闭包排在队列后面、调用线程在等它，15 秒必超时甚至死锁）。

---

## 4. 基于 Windows / Win32 与 Tauri/Wry 机制的严谨工程分析

### 4.1 为什么专用 Win32 子 HWND 必须在拥有消息循环的主线程创建，而不是无消息泵工作线程

1. **线程拥有权与消息队列绑定** [机制推导，原型线程分工实证支持]：在 Win32 中，调用 `CreateWindowEx` 创建窗口的线程自动成为该窗口的属主线程，窗口的 WndProc 只能在该属主线程执行。如果窗口是由一个没有消息循环的 `std::thread` 或 Tauri command 临时工作线程创建的：
   - `WM_PAINT`、`WM_ERASEBKGND`、`WM_SIZE`、`WM_MOVE`、`WM_MOUSEMOVE`、`WM_SETCURSOR`、`WM_NCDESTROY` 等队列消息无人分发；窗口不重绘、黑屏或残影；
   - 其他线程对它发送同步消息（`SendMessage`、部分窗口管理器/DWM/mpv 内部跨线程窗口调用）会阻塞在等待该属主线程从消息队列取消息的状态；一旦属主线程正在等另一个锁或事件，就形成**跨线程锁-消息死锁**。
2. **libmpv 与宿主存在窗口级交互**：原型实测 `wid` 宿主下会创建类名 `mpv` 的子窗口；mpv 的 VO、DPI、尺寸和输入处理依赖宿主与内部子 HWND 的正常窗口消息流转。对 Tauri/Wry 而言，顶层主窗口与 `WRY_WEBVIEW` 都由主/UI 线程拥有，宿主若建在别的线程（甚至跨线程 `SetParent`）会引入不同 UI 线程队列之间的输入附加（`AttachThreadInput`）、焦点同步和同步 `SendMessage` 风险。
3. **原型实证对比**：原生测试刻意把 `create_child_host` 放在 `main()` 主线程（`native_wid.rs:343`），主线程随后运行 `while !done { PeekMessageW ... DispatchMessageW }` 泵循环（`357-363`），测试和 mpv 调用全在协调工作线程——该组合实测跑通。而在 Tauri 中，主线程即 UI 线程：
   - 宿主 HWND 的创建、`SetParent`、`SetWindowPos`、`DestroyWindow`、子类化钩子的安装与摘除，都应通过 `app.run_on_main_thread` 投递到主线程执行，但**工作线程等待结果时主线程必须保持泵消息**，且主线程自身调用时直接执行（见 3.3.3）。
   - 工作线程可以并发执行耗时的 libmpv 控制命令和 `mpv_terminate_destroy`，**前提是主线程此时仍在泵消息**（见 4.9 的跨线程 SendMessage 风险）。

### 4.2 为什么不能把 Tauri 主窗口 HWND 直接传给 `wid`（覆盖 WebView2 / airspace）

1. **把主 HWND 传给 `wid` 的后果** [机制推导，部分由原生布局实测佐证]：
   - mpv 会在该 `wid` 客户区创建铺满整个矩形的渲染子窗口（实测 `mpv` 子窗口矩形与宿主矩形一致，`[271,65,980,900]`）。若直接传 Tauri 顶层窗口 HWND，视频矩形将覆盖**整个主窗口客户区**，包括左侧文件树、右侧 `SubtitlePanel`、底部 `Timeline` 和播放器控制栏。
   - 在 Tauri 中，WebView2 本身已经以子 HWND（`WRY_WEBVIEW` 容器内的浏览器窗口）占据主窗口客户区。再把 mpv 子窗口铺进同一个顶层 HWND，二者成为互相重叠的兄弟/同层 HWND：Z-order 靠前者直接盖住靠后者，无论谁在上都必然导致「要么视频被 WebView2 盖住不可见，要么 WebView2 的 HTML UI 被视频盖住不可见」。
2. **WebView2 airspace（空域隔离）本质** [机制推导]：WebView2 通过 Win32 子窗口树与 DirectComposition/ANGLE 交换链合成像素，而普通 HTML/CSS 元素（`position:absolute; z-index:9999`、`backdrop-filter`、`<canvas>` 2D 覆盖层）是在 WebView2 自己的合成表面内绘制的。**它们不在 Win32 顶层窗口的 GDI 绘制表面里**，所以：
   - CSS `z-index` 再高，也无法盖在与 `WRY_WEBVIEW` 同级或位于其上方 Z-order 的原生视频 HWND 之上；
   - 即使把原生视频 HWND 放到 `WRY_WEBVIEW` 的下面（`hWndInsertAfter = wry`），WebView2 默认不透明的页面/背景也会把它挡住，而且 WebView2 的透明打孔（transparent background）在 DirectComposition 与窗口样式组合下不可靠、不受 Win32 裁剪保证。**不要以「把视频 HWND 塞到 WebView2 后面再靠 CSS 透明背景露出」作为主方案。**
3. **正确模型**：创建独立 `WS_CHILD` 视频宿主 HWND，置于顶层主窗口下并位于 `WRY_WEBVIEW` 的 Z-order 上方（`HWND_TOP`），DOM 中用占位容器精确留出同样大的矩形区域（该区域内部不放需要显示在画面上的 HTML 元素），所有 HTML UI 放在该矩形**之外**。

### 4.3 `WS_CHILD | WS_CLIPSIBLINGS`、Z-order 与 `WS_CLIPCHILDREN`

- `WS_CHILD` [实测+机制]：坐标相对于父窗口客户区而非屏幕；自动随父窗口移动（实测父移 `(50,35)` 子跟 `(50,35)`）；被裁剪在父客户区内；不占任务栏图标；父窗口销毁前应先主动销毁它（或让系统连带销毁，但本方案必须先停 mpv）。原型 `create_child_host` 使用了 `WS_CHILD | WS_VISIBLE`（`wid_common.rs:190`），建议生产加上 `WS_CLIPSIBLINGS`。
- `WS_CLIPSIBLINGS` [机制推导]：作用不是「不被 HTML 穿透」，而是防止**同一父窗口下的重叠兄弟 HWND 互相绘制进对方客户区**。在分隔条拖动、布局切换、全屏过渡期间若原生面板或占位层与视频宿主矩形短暂重叠，`WS_CLIPSIBLINGS` 可避免 sibling 互相污染像素。
- Z-order 管理 [机制推导，Tauri 内待验证]：
  - 用 `SetWindowPos(host, HWND_TOP, x, y, w, h, SWP_NOACTIVATE | SWP_NOOWNERZORDER)` 显式保持视频宿主在它所在层级内的目标 Z-order，并始终带 `SWP_NOACTIVATE` 避免激活窗口。
  - 若父是 Tauri 顶层主 HWND，Z-order 只需在「主 HWND 的子窗口」这一层比较（`WRY_WEBVIEW` 与 `host` 是兄弟）；**不需要也不能靠 HTML 的 `z-index` 参与这个排序**。
  - 若改为把宿主 `SetParent` 到 `WRY_WEBVIEW` HWND 下，则坐标基准变为 `WRY_WEBVIEW` 客户区，裁剪和层级也在 `WRY_WEBVIEW` 内部；两种父选择不要混用坐标系。鉴于 Tauri 下两种父模式的对比未实测，落地时应先做一次小验证再定死。

### 4.4 `WM_MOUSEACTIVATE` 防抢焦点与 `input-default-bindings=no` / `input-vo-keyboard=no`

- `WM_MOUSEACTIVATE` 返回值 [实测支持]：
  - 返回 `MA_NOACTIVATE`：告诉系统本次鼠标按下**不激活窗口、不把键盘焦点移给该 HWND**，但鼠标消息本身继续派发。原型阶段 B 实测 `subclass_click_delta=1`，说明鼠标点击未被吃掉，同时 `hwndFocus`、`hwndActive`、`hwndForeground` 全部保持原值。
  - 不要误用 `MA_NOACTIVATEANDEAT`，它会**吃掉这次鼠标点击**（`[机制推导]`）。
  - 钩子必须装在**真正收到鼠标消息的那个窗口**上：实测宿主下铺满了 mpv 自己的 `class="mpv"` 子窗口，鼠标命中的是它而不是外层宿主。只子类化外层宿主会收不到落在内部 `mpv` 子窗口上的 `WM_MOUSEACTIVATE` / `WM_SETCURSOR`（原型因此递归 `EnumChildWindows` 安装了 `subclass_count=1` 的子类化，`wid_common.rs:229-245`）。
  - **动态重建陷阱** [机制推导]：mpv 在 VO/视频重配置（如 `MPV_EVENT_VIDEO_RECONFIG`、切换视频输出、窗口表面重建）时有可能销毁并重建内部 `mpv` 子 HWND。原型只在播放开始后调用了一次 `install_subclass_tree`（`descendant_subclass_count=1`），生产实现应在收到 `VIDEO_RECONFIG`、窗口显示/恢复或低频巡检时**补装新出现的未挂钩后代 HWND**，并在子类化的 `WM_NCDESTROY` 分支自动清理映射表、恢复原 `GWLP_WNDPROC`（原型 `sub_proc` 已写了 `WM_NCDESTROY` 恢复与移除逻辑，`wid_common.rs:126-134`）。
- libmpv 输入选项（两项本次 `option_rcs` 均为 `0`，[实测]）：
  - `input-default-bindings=no`：关闭 mpv 内置键位表（避免 `Space`/`k`/方向键等与 English Shadow 自己的 `shortcutManager` 重复触发，例如 `k` 暂停一次 + mpv 暂停一次导致相互抵消）。即使如此，本次实测表明也不要反向依赖 mpv 默认绑定来处理单击暂停。
  - `input-vo-keyboard=no`：禁止视频输出层截获键盘输入。
  - 建议继续配 `osc=no`（非全屏时）与 `osd-level=0`：减少 mpv 在原生画面内画 HTML 无法管理的控制条/文字（全屏若需要原生控制提示可单独开关 `osc`）。注意 **`osd-level=0` 不会关闭普通字幕轨渲染**，libass 字幕由 `sub-visibility` / `sid` 等控制。
- 键盘回到 WebView2 的正确目标 [机制推导]：WebView2 的真正键盘焦点窗口是 `WRY_WEBVIEW` 内部的 `Chrome_WidgetWin_*` 等子 HWND，而不一定是顶层 Tauri HWND。点击原生视频后需要把焦点还给前端快捷键时，优先在主线程调用 Tauri WebviewWindow 的 `set_focus()`（框架会聚焦 WebView2），必要时对 `WRY_WEBVIEW` 内子窗口做 `SetFocus`；同时解决本次 `K` 键未计入面板的异常后再做端到端键盘验收。原生单击暂停命令从 Win32 子类化过程里只做轻量入队/发消息，**不要直接在 WndProc 内同步调用阻塞型 `mpv_command`**（应投递到 libmpv 控制线程或用 `mpv_command_async`）。

### 4.5 双击全屏：`CS_DBLCLKS` 类样式与子类化协同

- **窗口类必须注册 `CS_DBLCLKS`** [机制推导，原型未包含]：Win32 只有在窗口类 `style` 带 `CS_DBLCLKS` 时才生成 `WM_LBUTTONDBLCLK` 消息；否则双击只会到达为两次 `WM_LBUTTONDOWN`。检查原型 `wid_common.rs:178`，WNDCLASS 样式只有 `CS_HREDRAW | CS_VREDRAW`，**没有 `CS_DBLCLKS`**，且原型未做双击测试——因此双击全屏属于**未测功能**。
- 实现位置 [机制推导]：外层宿主类注册时加 `CS_DBLCLKS`；同时由于点击落在内部 `mpv` 子窗口，子类化过程（`sub_proc`）也会收到 `WM_LBUTTONDBLCLK`，必须在子类化过程里一并处理并 `return 0` 消费掉，避免系统蜂鸣或消息泄漏给无关过程。
- 全屏状态机归属：双击处理应调用**应用统一的全屏控制器**（与现有 `App.tsx:96` 的 `player.fullscreen`、`App.tsx:97` 的 `exitFullscreen`、F11 键处理 `App.tsx:176-189` 以及 `watchNativeFullscreen` 共用同一状态机，通过自定义 Tauri 事件通知前端或直接由后端切换 Tauri 全屏后事件同步 store）。**禁止调用 mpv 的 `fullscreen` 属性**去全屏一个 `wid` 子窗口——那会让 mpv 试图按独立播放器语义改变自己的窗口几何，与宿主管理冲突。
- 单击与双击冲突策略（UX 决策项）：若单击同时绑定暂停，首次 `WM_LBUTTONDOWN` 会先于 `WM_LBUTTONDBLCLK` 到达。若产品要求双击全屏时播放状态不抖动，可用 `SetTimer` 延迟一个系统双击间隔（`GetDoubleClickTime()`）执行单击暂停，期间收到双击则取消定时器；若允许「双击时快速切一次暂停再全屏」则逻辑更简单。推荐前者并写明这是产品行为选择。

### 4.6 全屏与最大化时 HTML 叠层 / 字幕摆放策略（受 airspace 硬约束）

核心原则 [机制推导，原生侧栏外置已实证]：**HTML 元素只能摆放在原生视频 HWND 矩形之外，或者直接放弃「HTML 在视频像素上方悬浮」，改由 libmpv/libass 在原生画面内绘制。**

结合 English Shadow 现有结构（`App.tsx` 右侧已有 `<SubtitlePanel />`，`App.tsx:262` 的全屏逻辑目前会卸载左右面板和时间轴；`VideoPlayer.tsx` 的 `es-player-mode-pill` 模式胶囊、`es-playback-source-badge` 来源徽标、`es-media-notice-bar` 提示条、`es-media-compat-overlay` 兼容提示卡都渲染在播放器区域内）给出三套可落地方案：

1. **窗口最大化 / 普通工作态（推荐布局）**：
   - 视频宿主 HWND 只占中间 `.es-player-stage` 的物理像素矩形；右侧 `SubtitlePanel`、底部 `Timeline`、左栏都位于宿主矩形**之外**（原生三栏测试已证明外侧面板颜色像素不受视频污染）。
   - HTML 字幕若需要大号跟随显示，放在播放器矩形下方专门划出的字幕条区域（例如底部黑边延伸出的 72–120px HTML 字幕带，宿主 HWND 只占据上方画面矩形），或放在右侧 `SubtitlePanel` 的「当前句高亮」视图。
   - `VideoPlayer.tsx` 现有的模式胶囊、来源徽标、媒体提示条**必须移出宿主矩形**（移到 stage 顶部工具条、底部信息条或右侧栏）；当弹出模态框（设置、导出、兼容提示卡等需要盖在视频区域上方的 HTML 卡片）时，临时 `ShowWindow(host, SW_HIDE)` 隐藏原生视频宿主（或暂停呈现/遮挡遮罩专用原生窗口），模态关闭后再 `SW_SHOW` 并重新对齐矩形。**[机制推导]** `SW_HIDE` 比把窗口移到屏幕外更干净，但要注意隐藏期间是否暂停解码/音频由产品策略决定（只隐藏画面通常不影响 mpv 播放音频，重显时直接恢复渲染）。
2. **全屏方案 A——「全屏窗口 + 原生画面留出字幕带」（推荐用于 HTML 字幕党）**：
   - 窗口本身进入全屏（`set_fullscreen(true)` 或无边框覆盖显示器 `rcMonitor` 的顶层窗口），因此桌面其他应用与任务栏均被全屏窗口盖住。
   - 但**原生视频 HWND 不铺满整个客户区**：给它分配上方适配后的画面区域（或从全高里减去底部字幕带高度 `band_h`，剩余矩形交给 mpv 自动 letterbox），底部留出的一条区域完全由 WebView2 HTML 绘制双语字幕、进度与控制按钮。
   - 这样 HTML 字幕/控制条与原生视频 HWND **没有任何重叠**，绕开 airspace；字幕字号、样式、交互按钮全部沿用现有 React 组件。
3. **全屏方案 B——「纯满屏画面 + libass 原生字幕」（推荐用于纯粹观影画质）**：
   - 原生视频宿主铺满全屏客户区，隐藏/卸载覆盖在视频区域的 HTML 叠层（HTML 只保留不参与绘制或在隐藏时不可见的状态）。
   - 当前字幕文本与样式转换为临时 ASS（或把内嵌/外挂字幕轨交给 mpv `sub-add`），由 mpv 的 libass 直接渲染进原生视频表面，天然不受 airspace 限制，还支持 ASS 字体描边、阴影、位置与双语样式定制。
   - 全屏时退出键（Esc）、F11 等通过保留焦点的窗口键盘通道处理；鼠标移动时可临时开启 mpv 原生 OSC 或显示底部字幕带模式作为替代。
4. **全屏进入/退出与 Tauri store 同步** [机制推导，Tauri E2E 未测]：
   - 现有 `App.tsx:165-188` 已经有 `watchNativeFullscreen()` 用于处理 F11/系统快捷键退出全屏时 `store.fullscreen` 失配的问题，原生方案应继续复用该机制，不要另起一套互相打架的全屏标志。
   - 进入/退出全屏、窗口最大化（`WM_SIZE` 带 `SIZE_MAXIMIZED`/`SIZE_RESTORED`）后，重新读取占位 DOM 的 `getBoundingClientRect()` 并在主线程更新宿主 HWND 矩形；Tauri 全屏过渡动画期间和结束后各对齐一次，避免只更新一次导致尺寸停在旧值。

### 4.7 光标隐藏与恢复（Win32 原生光标 vs WebView2 CSS 光标）

- 两个区域分开治理 [机制推导]：
  - WebView2 HTML 区域：现有前端 `attachCursorAutoHide()`（`App.tsx:168` 已接入）通过 CSS/类名控制 `cursor: none`，继续沿用。
  - 原生视频 HWND 区域：CSS 完全无效，且鼠标位于 `mpv` 子 HWND 上时，Windows 会反复向该子 HWND 发送 `WM_SETCURSOR`（鼠标每移动一次或窗口重绘都会触发），mpv/DefWindowProc 会调 `SetCursor` 把光标设回箭头。因此**必须对内部 `mpv` 子窗口的子类化过程拦截 `WM_SETCURSOR`**（原型 `wid_common.rs:96-100` 与 `137-139` 的做法方向正确）：
    - 隐藏态：`SetCursor(None)`（即 `SetCursor(NULL)`）并 `return LRESULT(1)`（非零返回告诉系统已处理该消息，不再走默认光标设置）；
    - 显示态：不要无脑 `return 1`，返回 `None`/交回原窗口过程处理，或使用统一保存的 `IDC_ARROW`（以及文本/手型光标若未来需要）。
- 状态机与计时器 [机制推导 + 本次实测教训]：
  - 只应在**正在播放且未暂停**时累计无鼠标移动时间（例如 >2000ms，与原生测试阈值一致）；`pause` 属性变化、窗口失焦（`WM_KILLFOCUS`/`WM_ACTIVATE`）、鼠标离开宿主区域（`WM_MOUSELEAVE`，需 `TrackMouseEvent`）、应用打开模态框或销毁宿主时，立即清除隐藏态并恢复光标。
  - 计时器建议在属主（UI）线程用 `SetTimer`/`WM_TIMER` 实现，或工作线程只发 `PostMessage` 通知主线程改状态并调 `SetCursor`；不要在后台线程随意直接改光标句柄。光标隐藏状态布尔值与 `SetCursor` 必须成对维护，防止多次 `SetCursor(NULL)` 后只恢复一次造成漏恢复。
  - 验证方法：不要只测 `CURSOR_SHOWING`（见 3.1.8），还应检查 `CURSORINFO.flags` 中 `CURSOR_SUPPRESSED`（若系统使用 suppressed 方式隐藏）、或读取 `GetCursor()` 是否非空、或用屏幕光标截图/物理视觉确认。
- 输入事件安全 [实测提醒]：原型测试代码用 `SetCursorPos` 和 `mouse_event` 物理移动/点击了系统鼠标（结束时恢复了原光标坐标）。**生产代码绝对禁止用 `SetCursorPos` 模拟用户移动光标来刷新隐藏计时器**，只被动消费真实到达的 `WM_MOUSEMOVE` 更新 `last_move_ms`。

### 4.8 DPI 换算与窗口拖动缩放跟随

1. **DPI Awareness 前提** [实测]：进程必须处于 Per-Monitor V2（原型调用了 `SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)`，实测 `GetDpiForWindow=144`）。生产 Tauri 应用通常 manifest 已声明 PerMonitorV2，集成时应读取并记录 `GetWindowDpiAwarenessContext` 确认未被宿主覆盖为 System Aware（否则跨屏拖动时 Win32 与 WebView2 坐标会不一致）。
2. **从 JS/CSS 坐标到 `SetWindowPos` 物理像素** [机制推导，原生 144 DPI 公式已实测精确]：
   - JS 侧 `div.getBoundingClientRect()` 得到的是 **WebView2 视口内的 CSS 逻辑像素** `{left, top, width, height}`（或相对 stage 容器的 `x/y`），不是屏幕物理坐标，也不是相对顶层主窗口外框的坐标。
   - 换算步骤（假设宿主 HWND 的父窗口是 Tauri 顶层主 HWND）：
     ```
     scale = GetDpiForWindow(main_hwnd) / 96.0   // 可用 window.devicePixelRatio 交叉校验
     wry_origin_screen = ClientToScreen(wry_container, {0,0}) // WRY_WEBVIEW 客户区左上角的屏幕物理坐标
     screen_left   = round(wry_origin_screen.x + css_left * scale)
     screen_top    = round(wry_origin_screen.y + css_top  * scale)
     screen_right  = round(wry_origin_screen.x + (css_left + css_width)  * scale)
     screen_bottom = round(wry_origin_screen.y + (css_top  + css_height) * scale)
     pt = ScreenToClient(parent_of_host, {screen_left, screen_top})
     SetWindowPos(host, HWND_TOP, pt.x, pt.y, screen_right-screen_left, screen_bottom-screen_top,
                  SWP_NOACTIVATE)
     ```
   - 用 `right-left`、`bottom-top` 代替分别 `round(width*scale)`，可保证视频宿主右/下边缘与相邻 HTML 面板接缝对齐到 1 物理像素以内（避免连续四舍五入产生 1px 缝隙或重叠）。注意**不要直接对 `main_hwnd` 调 `ClientToScreen` 当 WebView2 视口原点**：主窗口客户区顶部可能还包含自定义标题栏/非客户区或 `WRY_WEBVIEW` 的偏移，原型 `main.rs:66-69` 特意使用 `find_wry_container` 的屏幕原点就是正确思路（但该函数随 Tauri 卡死未实测）。
   - 多显示器负坐标：副屏在主屏左侧/上方时屏幕坐标可能为负，所有中间变量必须用 `i32`（有符号）计算，不要用 `u32`。
3. **拖动与缩放的实时跟随** [机制推导，部分基础已实测]：
   - 父窗口整体拖动：因 `WS_CHILD` 自动随父平移（已实测 `[50,35]`），普通拖动不需要重发 `SetWindowPos`；但如果宿主父窗口是顶层主窗口而占位矩形只随 WebView2 内容偏移变化，两者仍一致。
   - 分隔条拖动、左右栏折叠、底部时间轴折叠：由前端 `ResizeObserver` 监听占位 `div` 尺寸/位置，节流（如 `requestAnimationFrame` 合并）后通过自定义 Tauri 事件/命令通知后端；后端只缓存最新目标矩形，并 `run_on_main_thread` 执行 `SetWindowPos`。
   - **Windows 模态缩放/移动循环（用户拖窗口边框不松手）** [机制推导]：按住边框拖动时 Windows 进入模态循环（`WM_ENTERSIZEMOVE` … `WM_EXITSIZEMOVE`），WebView2 的 JS `ResizeObserver` 和 `requestAnimationFrame` 可能延迟或合并派发，导致视频 HWND 比窗口边框慢半拍、露底或遮挡侧栏。解法是在主窗口/宿主窗口的 Win32 消息过程（子类化顶层主 HWND 或利用窗口过程钩子）里处理 `WM_WINDOWPOSCHANGED` / `WM_SIZING` / `WM_SIZING` 后的 `WM_SIZE` / `WM_DPICHANGED`：按当前客户区尺寸与已知布局比例直接在 UI 线程同步调整宿主矩形，或投递一个合并去重的自定义消息 `WM_APP_SYNC_VIDEO_RECT`（避免重复 `SetWindowPos` 抖动）。同时监听 `WM_DPICHANGED`，在跨 DPI 显示器拖动时更新缓存的 `scale` 并建议性使用系统提供的 `lparam` 目标矩形调整主窗口。
   - 子类化主 Tauri 窗口时的安全：保存并调用原窗口过程，在 `WM_NCDESTROY` 恢复原过程，切勿在卸载 libmpv 后继续保留指向已释放状态的 `GWLP_USERDATA` 指针。

### 4.9 libmpv 销毁顺序（`wid` 与 Render API 分开）及跨线程消息陷阱

#### 4.9.1 `wid` 方案（原型已按此顺序实测正常退出）

严格顺序：
1. 前端停止发起新的控制命令，或后端拒绝进入销毁态之后的新命令（加原子 `closing` 标志）。
2. 通知 libmpv 事件线程退出（`ev_stop = true`），调用 `mpv_wakeup` 唤醒阻塞在 `mpv_wait_event` 的线程，**`join` 事件线程**确保不再有任何线程读取 `mpv_event`。
3. 可选发送 `stop` 命令（原型在销毁前发了 `stop`），随后在工作线程调用 `mpv_terminate_destroy(mpv)` 同步销毁 mpv 核心、VO、内部 `mpv` 子窗口、音频与解码器。`mpv_terminate_destroy` 是同步接口，返回后句柄不可再使用（无需再调 `mpv_destroy`）。原型中没有卸载 `libmpv-2.dll`（`MpvApi` 用 `Box::leak` 常驻），避免了 DLL 卸载时静态线程局部析构风险——生产也建议进程生命周期内不 `FreeLibrary` libmpv。
4. **确认 `mpv_terminate_destroy` 完全返回后**，才在宿主窗口的属主线程（UI 主线程）执行：恢复光标 → `remove_all_subclasses()`（或依赖各子 HWND 的 `WM_NCDESTROY` 自动摘钩）→ `DestroyWindow(host)`（mpv 的内部 `mpv` 子窗口正常已被 terminate 连带销毁，销毁前可用 `IsWindow` 检查句柄）→ 最后释放宿主状态结构体内存。
5. 绝对禁止「先 `DestroyWindow(host)` 再 `mpv_terminate_destroy`」：否则 mpv 的 VO/渲染线程在渲染或处理消息时其目标 HWND 被外部销毁，触发 `WM_DESTROY`/`WM_NCDESTROY` 重入、无效句柄绘制、访问已释放宿主状态或驱动崩溃。

**关键跨线程消息陷阱** [机制推导，原型结构实证支持]：`mpv_terminate_destroy` 内部可能需要停止 VO 窗口并向它发送同步窗口消息；若宿主或内部 `mpv` 子窗口属于主/UI 线程，而 `mpv_terminate_destroy` 放在工作线程执行，主线程**必须仍在运行消息泵**，才能应答这些同步 `SendMessage`。原型正是工作线程跑 `mpv_terminate_destroy`（`native_wid.rs:311`）而主线程持续 `PeekMessageW/DispatchMessageW` 直到 `done=true`（`358-363`），因此未死锁。反过来，如果在主线程上直接调用 `mpv_terminate_destroy` 并同时用另一个锁等待工作线程退出，而工作线程又在向主线程窗口 `SendMessage`，就会双向死锁。生产规则：
- 工作线程做 `mpv_terminate_destroy` + 主线程保持泵消息（用非阻塞事件通知完成），最稳妥；
- 若必须在主线程销毁，则先确保所有可能向 UI 发同步消息的工作线程已退出，并严格避免持锁调用。

#### 4.9.2 Render API 方案销毁顺序（原型代码符合官方要求）

1. 阻止新的绘制调度，置渲染线程 `stop = true` 并 `SetEvent(update_event)` 立即唤醒等待（原型 `d3d11_render.rs:215-216` 做了 `SetEvent`，正确）。
2. **等待渲染线程结束（`join`）**；渲染线程在退出循环后、自身返回前调用 `mpv_render_context_free(rctx)`（原型 `d3d11_render.rs:155` 正是在渲染线程内执行的）。
3. `mpv_render_context_free` 必须在 `mpv_terminate_destroy` **之前**完成。官方 `render.h:120-124` 明确写明：`mpv_render_context_free()` 会停用活动视频；**必须在 mpv core 销毁前释放渲染上下文，否则产生未定义行为（undefined behavior）**。原型顺序为渲染线程先 `free` → `join` 返回 → 主测试线程 `mpv_terminate_destroy`（`d3d11_render.rs:155,219`），正确。
4. 释放渲染上下文后，再释放目标纹理、staging 纹理、RTV、DXGI SwapChain 等 D3D11 资源；最后释放 `ID3D11Device`/`ID3D11DeviceContext`（`render_d3d11.h:76-77` 说明 mpv 在 `create` 时对 device 加了引用，即使调用者早释放引用也安全，但晚释放对确保底层 GPU 资源清理顺序更直观）。
5. 另需注意 `render.h:90-95`：`mpv_render_context_free` 对于**其他** render context 指针并不属于可安全跨线程并发的 API；因此固定同一个渲染上下文的所有 `mpv_render_*` 调用都在同一个专用渲染线程串行完成（原型也是这么做的）。

### 4.10 native 崩溃隔离风险与缓解

1. **同进程风险不可消除（仅代码层面无法根治）** [机制推导]：
   - 两种方案都是把 `libmpv-2.dll` 通过 `LoadLibrary` 加载进 Tauri 主进程。解码器/ffmpeg/字幕解析中的越界写、堆损坏、GPU 驱动（D3D11 用户态驱动）异常、栈溢出，都会直接使**整个 English Shadow 进程崩溃或退出**，WebView2 里的未保存编辑状态也会丢失。
   - Rust 的 `std::panic::catch_unwind`（原型在测试体里使用了它）只能捕获 Rust panic，**捕获不了访问冲突（SEH 0xC0000005）等 native 异常**，更不能撤销已发生的内存堆损坏。
   - libmpv 内部死锁或驱动 TDR 卡死同样可能拖累宿主进程；若在工作线程死锁，虽然 UI 短时间还能动，但播放与退出流程会卡死。
2. **Render API 额外的 `ADVANCED_CONTROL` 死锁放大效应** [官方头文件机制]：`render.h:72-83` 明确规定渲染线程不得产生「等待另一个持有非安全 libmpv API 调用锁的线程」的依赖，否则普通模式只降级并报超时日志，而开启 `MPV_RENDER_PARAM_ADVANCED_CONTROL=1` 时「**真实死锁会永久冻结 mpv 核心线程**」。原型设了 `ADVANCED_CONTROL=1`。因此若后续采用 Render API，渲染线程内严禁获取前端状态大锁、严禁同步等待 Tauri IPC 往返或主线程 UI 任务，update 回调里只能 `SetEvent` 之类的无锁通知。
3. **缓解策略（按投入产出分级）**：
   - **v1 进程内硬约束**（推荐随主方案落地）：所有非渲染类 libmpv API（`mpv_command`/`set_property`/`get_property`/`initialize`/`terminate_destroy`）只在专用控制线程执行，UI 线程与 WndProc 零阻塞调用；使用异步命令或投递到控制队列；控制线程设看门狗心跳检测长时间无响应；在应用层保证项目元数据自动保存（English Shadow 已有 `project.json` 持久化机制），崩溃重启后恢复工程与播放位置。
   - **高隔离需求（二期可选）**：把 libmpv 放进独立播放器子进程（helper / sidecar，项目 `src-tauri` 已有 `sidecar.rs` 进程管理经验可借鉴）。
     - 对 `wid` 方案：helper 进程创建自己的子窗口（或由主进程创建空宿主后跨进程 `SetParent` 给 helper 的窗口——跨进程子窗口可行但输入、焦点、DPI 与销毁责任更复杂），helper 崩溃时主进程只丢失视频窗口，重启 helper 即可恢复播放；主进程通过 `JobObject`（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`）保证主进程退出时 helper 不残留。
     - 对 Render API：跨进程共享 D3D11 纹理需 `D3D11_RESOURCE_MISC_SHARED` + 句柄传递 + keyed mutex 同步，复杂度和故障面更高，这也是不支持用跨进程方案包装 Render API 作为 v1 的理由。

---

## 5. Tauri 内主方案落地蓝图（设计建议，未在本阶段执行验证）

1. **主窗口创建**：在 `tauri.conf.json` 的 `app.windows` 声明主窗口（尺寸、标题、最小尺寸、`decorations`、`resizable` 等），避免 `windows: []` 后在 `setup` 同步 `WebviewWindowBuilder::build()` 的死锁路径。宿主 HWND 在拿到 Tauri 主窗口 `hwnd()` 后于主线程创建，且所有后续几何变更走主线程。
2. **推荐初始 mpv 参数**（基于实测组合，未测项单独标注）：
   - `config=no`（或显式受控配置）、`terminal=no`、`mute` 按业务（测试为隔离声音用了 `yes`，正式不应 mute）；
   - `wid=<专用宿主 HWND 十进制>`（必须在 `mpv_initialize` 前）；
   - `gpu-api=d3d11`（实测 rc=0；若项目统一封装用 `gpu-context`，需注意 v0.42 选项名与兼容性）；ANGLE 备选路径为 `gpu-context=angle`（本次未单独实测）；
   - `vo`：实测默认（`""`）选中了 `gpu-next` 并输出 `d3d11[p010]`。生产可显式设 `vo=gpu-next`（默认行为一致），初始化或运行 VO 失败时回退 `vo=gpu`（显式 `gpu` 在本原型未单独跑，需在联调清单中补测一次）；
   - `hwdec=auto-safe`（实测选中零拷贝 `d3d11va`；若部分机器零拷贝失败，可监控 `hwdec-current` 并回退 `d3d11va-copy`）；
   - `input-default-bindings=no`、`input-vo-keyboard=no`、`osc=no`（窗口态）、`osd-level=0`、`keep-open=yes`。
3. **前端占位与组件改造点**（仅设计，未修改代码）：
   - `VideoPlayer.tsx` 在保留的 `<video>`（可作软解/兼容预览回退）之外提供专用视频占位 `div` 引用；原生模式激活时占位 `div` 不放置 HTML 覆盖子元素。
   - 把模式胶囊（`es-player-mode-pill`）、播放源徽标（`es-playback-source-badge`）移到 `.es-player` 的顶部非视频工具区或底部状态条；兼容提示覆盖卡（`es-media-compat-overlay`）打开时通知 Rust 隐藏/恢复宿主 HWND。
   - 字幕大字体悬浮需求优先走「右侧 `SubtitlePanel` 当前句高亮」或「播放器下方字幕带」；纯观影全屏走 libass 字幕（`sub-add` 临时 ASS 文件，字幕轨/偏移/样式变更时增量更新或重载字幕轨）。
4. **事件与属性桥接**：沿用 libmpv 事件线程（`mpv_wait_event`），`time-pos` 观察或低频轮询（例如 10–20 Hz）经 Tauri 事件发给前端，避免 60–100 Hz 的事件洪峰压垮 WebView2 IPC（原生测试在观察属性开启下有 301 次 `PROPERTY_CHANGE`，含 `time-pos` 高频更新，生产应对时间轴更新做前端节流与播放/暂停即时事件分离）。

---

## 6. 最终选型建议与分期路线

### 6.1 主选型结论

**推荐 English Shadow v1 采用「专用 Win32 子 HWND（`wid`）+ `vo=gpu-next`（回退 `vo=gpu`）+ D3D11（`gpu-api=d3d11` / `gpu-context=d3d11`）」作为主嵌入方案**，理由如下：

1. **证据链最完整、端到端已闭环**：两方案里只有 `wid` 路径已经证明了「解码 → GPU 零拷贝渲染 → 屏幕上真实像素出现 → 16:9 黑边正确 → 侧栏像素不受污染 → 窗口缩放/移动/DPI 150% 精确跟随 → `PrintWindow(2)` 可抓帧 → 正常销毁退出」全链路 **[实测]**。
2. **Render API 的核心优势在本项目尚未兑现且成本被低估**：Render API 能消除 airspace 的前提是把纹理送进 WebView2 内部合成（与 HTML 同画布合成）。若只是用 Render API 渲染到纹理再 Blit/Present 到另一个原生 SwapChain 子 HWND，airspace 一点没少，反而白白接手了缩放、DPI、帧同步、vsync 回调、设备丢失恢复等 mpv 原本免费提供的功能。而要把 D3D11 纹理高效送进 WebView2 画布，涉及 DXGI 共享纹理与 WebView2/WebGL/WebGPU 底层的非标准桥接（或每帧 1080p BGRA 约 8.3MB、24fps 约 200MB/s 量级的 CPU 回读与拷贝上传，4K 更高达约 800MB/s 原始数据率），原型尚未做任何呈现桥接验证 **[实测边界 + 机制推导]**。
3. **airspace 缺点与 English Shadow 的界面形态兼容**：English Shadow 的字幕数据主体本来就在右侧 `SubtitlePanel` 和字幕列表里，底部已有时间轴区域；全屏时可以通过「全屏窗口 + 底部 HTML 字幕带（在原生视频矩形之外）」或「满屏视频 + libass 原生字幕」两条路满足字幕需求，不必强求把 HTML DOM 直接叠在画面像素上方。
4. **D3D11 Render API 定位为二期备选/专项升级**：仅当产品验收明确要求「任意 HTML 浮层（按钮、气泡、双语字幕框）必须直接悬浮在视频画面正上方且不能被原生遮挡」，并且团队愿意为「D3D11 共享纹理 → WebView2 GPU 合成画布」或原生自绘字幕合成器投入原型验证时，再切换到 Render API。届时本报告 3.2 已验证的 `mpv_render_context_create` / `mpv_d3d11_fbo` 离屏参数组合可直接复用，但必须补齐 `render.h` 帧同步、`report_swap` 与呈现桥测试。

### 6.2 进入生产前必须补做的验证门禁（留待后续有排他窗口环境时执行，本阶段未做）

1. 修复窗口创建方式（`tauri.conf.json` 声明主窗口或 `setup` 返回后异步创建），验证 Tauri/WebView2 内宿主 HWND 在 `HWND_TOP` 下不被 WebView2 遮挡、邻侧 HTML 面板不被遮挡，落盘 `tauri_results.json` 与对应屏幕截图。
2. 验证 Tauri 下父窗口选择（顶层主 HWND vs `WRY_WEBVIEW` 容器）与 Z-order（`WRY_WEBVIEW` 之上/之下的对照）。
3. 补测 `CS_DBLCLKS` 双击全屏、单击暂停（不依赖 mpv 默认绑定）与退出全屏（F11、Esc、系统快捷键）矩形恢复，并与 `store.fullscreen` / `watchNativeFullscreen` 对账。
4. 修复并复测键盘路由（查清阶段 B 中 `K` 键 `panel_keys`/`host_keys` 增量均为 0 的原因），验证点击视频后 `K`/空格/方向键等 English Shadow 快捷键只触发一次；验证 Tauri `set_focus()` 后 WebView2 焦点正确恢复。
5. 用正确的判定方法（`WM_SETCURSOR` 返回非零 + 光标句柄/视觉截图验证）复测光标 2 秒空闲隐藏、移动恢复、暂停常显，覆盖新创建的 `mpv` 子窗口。
6. 补测 `vo=gpu`（与已测 `gpu-next` 对照）、`gpu-context=angle` 备选路径、非 16:9 窗口黑边、跨 DPI（100%↔150%）多显示器拖动跟随及 Windows 模态边框缩放期间的实时跟随流畅度。
7. 压力验证重复打开/关闭文件（多次 `loadfile`）、切换硬解模式、字幕轨切换（关注 mpv 子窗口是否重建从而需要补子类化）与快速连续关闭应用时的销毁时序（确保主线程始终泵消息直至 `mpv_terminate_destroy` 完成）。

---

## 7. 附：核心证据速查索引

- **原生 `wid` 成功总览**：`.libmpv-agent-work/A/proto/out/native_results.json`（`ok:true`、`init_rc:0`、`current_vo:"gpu-next"`、`hwdec_current:"d3d11va"`）。
- **原生 `wid` 画面截图**：
  - `native_screen_frame.png`（980×900，带黑边真实画面）
  - `native_resized.png`（910×810，缩放后带黑边真实画面）
  - `native_pw2_35261144.png`（`PrintWindow` flags=2 对 `mpv` 子窗口抓图成功）
- **Render API 离屏结果与截图**：`d3d11_results.json`、`d3d11_run2.log`、`d3d11_run3.log`；`d3d_texture_d3d11va.png`、`d3d_texture_d3d11va_copy.png`、`d3d_texture_auto_safe.png`（三张均已人工确认非黑、方向正确、画面清晰）。
- **Render API 首轮失败教训**：`d3d11_run.log`（`renders=0`、`first_nb=Null`）。
- **Tauri 卡死证据**：`tauri.conf.json`（`app.windows: []`）、`src/main.rs:340,347-356`、`out/tauri_progress.log`（末行 `before WebviewWindowBuilder build`）；无 `tauri_results.json`、无任何 `tauri_*` 截图。
- **官方接口约束**：`.libmpv-runtime/official-lgpl-v0.42.0/include/mpv/render.h`（线程安全、update 回调禁调 API、`ADVANCED_CONTROL` 永久死锁风险、必须先 `mpv_render_context_free` 再销毁 core）与同目录 `render_d3d11.h`（纹理格式/Usage 约束、immediate context 不恢复状态、`SINGLETHREADED` 设备不支持 `d3d11va` 零拷贝、应用负责呈现纹理）。
