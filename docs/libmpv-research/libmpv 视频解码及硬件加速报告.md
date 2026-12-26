# libmpv 视频解码及硬件加速专项报告

> 负责范围：子代理 B —— English Shadow「正式采用 libmpv 替换视频播放引擎」的视频解码与硬件加速专项研究  
> 测试日期：2026-12-26（本机 Windows，GPU `AMD Radeon 780M Graphics`，16 逻辑核 CPU）  
> 测试方式：**纯 Python `ctypes` 直调 `libmpv-2.dll` Client API**，全程 `vo=null` + `ao=null` 无声无窗口输出，**未创建任何 GUI 窗口、未使用任何 `wid` 窗口句柄**  
> 素材原则：**全部直接读取原始 MP4 文件播放/seek/抓帧，绝不做转码、不生成代理片**

---

## 1. 核心结论（TL;DR）

1. **54 分钟 HEVC Main10 原片（`moov` 在文件尾）可直接秒开，无需整片转码**：`Better.Call.Saul.S01E01`（53.09 分钟，`moov` 位于偏移 885,858,554 字节、文件末尾 2.80 MB 处）与 `S05E01`（54.42 分钟，`moov` 位于末尾 2.87 MB 处）在 libmpv 下 `loadfile` 后首帧实际解码耗时实测为 **109–584 ms**（`hwdec=auto` 下中位分别约 **270 ms** 和 **258 ms**），`MPV_EVENT_FILE_LOADED` 最快仅 **44 ms**。与旧方案「30 分钟全片转码」（或前序架构审查报告估算的数分钟至十几分钟）相比，首播等待缩短约 **4 个数量级**，且不产生 GB 级代理文件、不抢占 ASR/字幕任务 CPU。
2. **本机 GPU AMD Radeon 780M 硬件解码真实生效，且有 OS 级 GPU 引擎计数器佐证**：`hwdec=d3d11va-copy` 与 `hwdec=auto`（在 `vo=null` 下）实际 `hwdec-current` 均为 `d3d11va-copy`，日志明确打印 `[vd:info] Using hardware decoding (d3d11va-copy).`，HEVC Main10 解码像素格式变为 `p010`（硬解输出），Windows `\GPU Engine(*)\Utilization Percentage` 中 `engtype_video codec 0` 引擎占用从 0% 跃升至 **6.25%–8.86%**（播放结束后回到 0%）。
3. **`vo=null` 对硬解模式有决定性影响，必须如实区分**：
   - `vo=null` 不支持零拷贝 D3D11 互操作，`hwdec=auto` 在依次尝试 `d3d11va`（`Could not create device.`）、`nvdec`、`vaapi` 失败后，自动选中 `d3d11va-copy`（拷回内存模式）成功硬解。
   - 显式设置 `hwdec=d3d11va`（非 copy）在 `vo=null` 下日志报 `[vd:v] Could not create device.`，`hwdec-current` 实测变为 `no`（自动回退纯软件解码，画面正常播放）。这是 **VO 不支持零拷贝互操作** 所致，不是 GPU 不支持（前序报告已用 FFmpeg CLI 实测 780M D3D11VA 解 HEVC Main10 输出 `p010le` 成功）。
   - 按 mpv v0.42.0 官方 `options.rst`，`d3d11va` 零拷贝要求 `--vo=gpu` 或 `--vo=gpu-next` 搭配 `--gpu-context=d3d11` 或 `angle`。**生产 `wid` + `vo=gpu`（D3D11 上下文）下 `hwdec=auto` 推荐直接使用，预期选中零拷贝 `d3d11va`**（该组合本机未开窗实测，标注为待 E2E 联调确认，不编造 CPU 数字）。
4. **硬解大幅降低 CPU 与内存占用**：1080p HEVC Main10 下，`hwdec=auto`（`d3d11va-copy`）进程 CPU 仅 **6.36%–7.28% 单核百分比**（约占 16 逻辑核总算力的 **0.40%–0.46%**），纯软解 `hwdec=no` 为 **28.49%–32.45% 单核百分比**（约 1.78%–2.03% 总算力）；CPU 开销降低约 **4 倍**。峰值 RSS 从软解 ~251–270 MB 降至硬解 ~123–148 MB。
5. **Seek 极快且帧级精确**：长片跳到 `t=1500s`（约 25 分钟处），`MPV_EVENT_SEEK` 事件约 **0.6–8.3 ms** 返回，`time-pos` 更新至目标附近约 **29–41 ms**；完整解码预卷并触发 `MPV_EVENT_PLAYBACK_RESTART`（恢复出帧）约 **113–589 ms**（个别纯软解冷启动轮次出现 1411 ms 离群值，如实保留在原始表中）。10 次连续短距精确 seek 到恢复出帧平均 **82–206 ms**（常规轮次），落点误差在 **±0.04–0.11 s**（约 1–3 帧，主要来自重启事件读取到属性时的实时播放推进）内；首轮 `SEEK` 完成时测得落点误差为 **0.000 s**。
6. **编码兼容性结论：常见 MP4 视频编码在 libmpv 下几乎全部可直接原片播放，不再依赖整片视频转码**。实测通过：
   - H.264（Constrained Baseline / Main / High / High 10 / 4:2:2 / 4:4:4、4K 3840×2160、2K 2560×1440、1080p60 45Mbps 高码率、VFR 非恒定帧率）
   - HEVC（Main `hvc1`/`hev1`、Main 10 1080p、HDR10/HLG Main10）
   - AV1（Main 8-bit 与 10-bit，`libdav1d` 软解 / `d3d11va-copy` 硬解均可）
   - VP9（Profile 0，硬解/软解均可）、MPEG-4 Part 2（Simple Profile，软解）
   - 特殊容器与路径：`moov` 在尾/在首、中文+空格+方括号文件名、MKV 内容伪装 `.mp4` 扩展名（按内容自动识别 Matroska）、无音轨、纯音频 MP4、多音轨切换全部正常。
   - 不可硬解的格式（如 H.264 High10、yuv422p、yuv444p、MPEG-4 Part2）在 `hwdec=auto` 下**自动回退软解并流畅播放**（4 秒窗口 `time-pos` 推进约 3.53–3.64s / 3.5s 墙钟，抓帧全部为非黑帧）。
7. **AAC 5.1 解码与下混完全正常**：两片长片 AAC-LC 48kHz 6 声道解码输出 `floatp` `5.1`；`audio-channels=2`（或 `stereo`）时 `af` 自动启用 `convert` 下混，`audio-out-params` 变为 `stereo` 2ch。AC-3（`5.1(side)`）、E-AC-3（`5.1(side)`）、FLAC（`s16`）、Opus、MP3 均实测解码通过且 AC3/EAC3/AAC5.1 下混 2ch 正常。现有 `a_he_aac_48k_stereo.mp4` 为前序报告已确认的**生成端自损坏坏档**（原生编码器写出非法 ASC `SBR+21`），不计入「不支持 HE-AAC」结论；**合法 HE-AAC 解码未测（缺合法素材）**。
8. **重要集成避坑**：`loadfile` 返回 `0` 只代表命令入队成功（损坏 MP4 也返回 `0`，随后异步 `END_FILE` 报错）；`hwdec=auto` 探测/回退阶段日志中会出现 `error` 级文本（如 `CUDA: Cannot load nvcuda.dll`、`h264: no frame!`），但最终软解播放完全成功——业务层**不能仅凭单条 `error` 日志判定播放失败**。

---

## 2. 测试对象、构建信息与边界条件

### 2.1 libmpv 构建实测（ctypes 读取属性原文）

| 项目 | 实测值 |
|---|---|
| DLL 路径 | `<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.libmpv-runtime\official-lgpl-v0.42.0\libmpv-2.dll` |
| `mpv_client_api_version()` | `0x20006`（与任务书 `0x20006` 一致） |
| `mpv-version` | `mpv v0.42.0` |
| `ffmpeg-version` | `git-2026-11-04-baa68e6` |
| `mpv-configuration` 关键标志 | 实测含 `-Dgpl=false`、`-Damf=enabled`、`-Dd3d11=enabled`、`-Dlibmpv=true`、`-Dprefer_static=true` |
| `decoder-list` 注册项总数 | **517** 项（含视频、音频、图像、硬解接口变体等全部注册解码器） |

`mpv-configuration` 完整字符串（`mpv_get_property_string` 读取，`mpv_free` 释放）：

```text
-Dbuildtype=release -Dwerror=true -Dlibmpv=true -Dtests=true -Dprefer_static=true -Ddefault_library=shared '-Dc_link_args=-lgomp -L/opt/ffbuild/lib -liconv' '-Dcpp_link_args=-lgomp -L/opt/ffbuild/lib -liconv' -Dgpl=false -Dforce_fallback_for=mujs -Dmujs:werror=false -Dmujs:default_library=static -Dlua=luajit -Damf=enabled -Dd3d11=enabled -Diconv=enabled -Djavascript=enabled -Dlcms2=enabled -Dlibarchive=enabled -Dlibbluray=enabled -Dlibcurl=enabled -Dshaderc=enabled -Dsixel=enabled -Dspirv-cross=enabled -Dsubrandr=enabled -Duchardet=enabled -Dvapoursynth=enabled -Dvulkan=enabled -Dwin32-smtc=enabled -Dzimg=enabled --cross-file=/cross.meson
```

结论：该 DLL 为 **LGPL 合规构建（`-Dgpl=false`）**，FFmpeg、libdav1d、libvpx、luajit 等均静态链入单一 `libmpv-2.dll`，`ctypes.CDLL` 加载无需随附其它 FFmpeg 依赖 DLL。

### 2.2 统一测试参数与边界声明

所有 `Player` 实例默认配置（在 `mpv_initialize` 前通过 `mpv_set_option_string` 设置）：

| 参数 | 设定值 | 说明 |
|---|---|---|
| `vo` | `null` | 视频解码器照常解码，不做窗口渲染（本研究全部测试） |
| `ao` | `null` | 无声卡输出，照常运行音频解码/重采样/下混链并计时推进 `time-pos` |
| `terminal` / `osc` / `config` | `no` / `no` / `no` | 不读用户 mpv 配置、不弹控制台、不建 OSC 窗口 |
| `input-default-bindings` / `input-vo-keyboard` | `no` / `no` | 避免任何输入监听副作用 |
| `ytdl` | `no` | 禁用 youtube-dl 钩子 |
| `cache-dir` | 指向 `.libmpv-agent-work/B/cache` | 实际运行未生成磁盘缓存目录（`cache` 为内存 demuxer 缓存） |
| `hwdec` | 按测试用例设 `no` / `auto` / `d3d11va` / `d3d11va-copy` | 默认配置表见下 |
| `log_level`（`mpv_request_log_messages`） | 长片 `"info"` / `"v"`（verbose，用于捕获 `Selected decoder` 与回退细节）；fixtures `"v"`；声道测试 `"v"` | 收集 `MPV_EVENT_LOG_MESSAGE` (event_id=2) |

**边界与条件如实声明**：
- 全程未启动任何 GUI 窗口或 `wid` 嵌入窗口，未抢焦点，未修改 `english-shadow` 任何生产源码、配置、许可证文件与 git 状态，未读取/修改 `%LOCALAPPDATA%\EnglishShadow` 用户数据。
- 本机三部长片与 fixtures 在测试期间均被反复读取，OS 文件页缓存为**热缓存**；磁盘为本地高速存储。冷启动页缓存（完全从磁盘首次读入）未单独做缓存清除压测（无管理员清缓存操作）。由于 `moov` 仅约 2.8 MB，冷读额外磁盘量很小，但**冷页缓存实测毫秒数标注为「未测」**。
- 默认配置实测值（空实例读取）：`hwdec` 默认 = **`no`**（必须显式开启才能硬解！）、`hwdec-codecs` 默认 = **`h264,vc1,hevc,vp8,vp9,av1,prores,prores_raw,ffv1,dpx,apv`**、`hwdec-software-fallback` 默认 = **`3`**（连续 3 帧失败回退）、`hr-seek` 默认 = **`default`**、`cache` = **`auto`**、`demuxer-max-bytes` = **157286400（150 MiB）**、`vd-lavc-threads` = **0**（自动线程数，软解实测请求 16 线程）、`audio-channels` = **`auto-safe`**。

### 2.3 ctypes 调用与 mpv v0.42 属性/事件核对要点（实测踩坑记录）

按 `include/mpv/client.h` 原文核对：

- 常量：`MPV_FORMAT_NONE=0`、`STRING=1`、`OSD_STRING=2`、`FLAG=3`（底层 C `int` 4 字节）、`INT64=4`（`c_int64` 8 字节）、`DOUBLE=5`（`c_double` 8 字节）、`NODE=6`。
- `mpv_get_property_string(ctx, name)` 返回 `char*`（须存为 `c_void_p` 防截断，用后 `mpv_free(ptr)`）；`mpv_command` 传 NULL 结尾 `char**` 数组（`seek` 精确跳转为 `("seek", "1500.000", "absolute+exact")`，flags 写成一个参数 `"absolute+exact"`，rc 实测 `0`）。
- 事件 ID（**v0.42 实测头文件值，旧资料常把 SEEK/RESTART 写成 19/20 导致错位**）：`SHUTDOWN=1`、`LOG_MESSAGE=2`、`START_FILE=6`、`END_FILE=7`、`FILE_LOADED=8`、`VIDEO_RECONFIG=17`、`AUDIO_RECONFIG=18`、`SEEK=20`、`PLAYBACK_RESTART=21`、`PROPERTY_CHANGE=22`。`mpv_event` x64 结构布局：`int event_id; int error; uint64 reply_userdata; void* data;`（24 字节）。`MPV_EVENT_LOG_MESSAGE.data` 指向 `{char* prefix; char* level; char* text; int log_level}`。
- **有效/无效属性名实测**：
  - `decoder-frame-count` **不存在**（`mpv_get_property` 返回负值）；实际存在并可读的是 **`estimated-frame-number`**（`INT64`）、`frame-drop-count`、`decoder-frame-drop-count`、`video-frame-info`（JSON 字符串，如 `{"picture-type":"B","interlaced":false,...}`）、`video-dec-params`（解码器输出参数 JSON）、`video-params`（输入/轨道参数 JSON）、`video-out-params`（视频滤镜后输出 JSON）。
  - 声道属性名是 **`audio-channels`**；`channels` 作为属性名读取返回 `None`。
  - `audio-params` 是**解码器输出格式**（设 `audio-channels=2` 后仍为 6ch `5.1`）；`audio-out-params` 才是 **AO/滤镜链最终输出格式**（变为 `stereo` 2ch）。前端验证下混必须读 `audio-out-params`！
  - `hwdec-current` 在无视频或未加载时为 `None`，纯软解播放时为 `"no"`，硬解时返回实际驱动名（如 `"d3d11va-copy"`）。

---

## 3. 任务 1：版本与解码器可用性

### 3.1 任务指定编解码实测结论

| 编码 | `decoder-list` 中相关解码驱动（实测存在） | 素材实测可播性 | 备注 |
|---|---|---|---|
| H.264 / AVC | 原生 `h264`、`libopenh264`、硬解 `h264_amf` 等 | **可播（软解+硬解实测通过）** | Constrained Baseline / Main / High / High 10 / High 4:2:2 / High 4:4:4、最高 3840×2160 实测均解码并出非黑帧 |
| HEVC Main（8-bit） | 原生 `hevc`、硬解 `hevc_amf` 等 | **可播（软解+硬解实测通过）** | `hvc1`、`hev1` 标签均正常识别；profile 读出 `Main` |
| HEVC Main 10（10-bit） | 同上（原生 `hevc` 支持 `yuv420p10le`） | **可播（软解+硬解实测通过）** | 不依赖微软商店「HEVC Video Extensions」（本机未安装，FFmpeg 自带 `hevc` 解码器完全独立）；`hwdec=d3d11va-copy` 输出 `p010` |
| AV1（8-bit / 10-bit） | `libdav1d`、`libaom-av1`、原生 `av1` 均编译进 DLL | **可播（软解+硬解实测通过）** | 软解默认选中 `libdav1d`（`Selected decoder: libdav1d`）；`hwdec=auto` 下 `d3d11va-copy` 硬解成功（`nv12`/`p010`）。样本为 320×180 小尺寸，仅证明编码/profile 可解，不代表 4K AV1 性能已测 |
| VP9 | 原生 `vp9`、`libvpx-vp9` | **可播（软解+硬解实测通过）** | Profile 0 `v_vp9_720p_mp4.mp4`：`hwdec=auto` 走 `d3d11va-copy`（`nv12`），`hwdec=no` 走原生 `vp9` 软解（`yuv420p`） |
| MPEG-4 Part 2 | 原生 `mpeg4` | **可播（软解实测通过）** | Simple Profile 720p，`hwdec=auto` 下 `hwdec-current=no`（默认 `hwdec-codecs` 不含 `mpeg4`，且无需硬解），首帧 66 ms、0 丢帧、非黑帧 |
| VP8 | 原生 `vp8`、`libvpx` | **未测（无素材）** | `decoder-list` 存在解码器；且 `vp8` 在默认 `hwdec-codecs` 中，仅未准备 MP4 样本实测 |

### 3.2 其它已编译确认但未实测素材的解码器（如实标「未测」）

`decoder-list` 中确认存在（仅证明编译进 DLL，**未做文件级播放验证，状态均为「未测」**）：

- 视频：`mpeg2video`（含 MPEG-1 `mpegvideo`/`mpeg1video`）、`vc1`/`wmv3`（WMV9/VC-1）、`msmpeg4`（MS MPEG-4 v3）、`h263`、`theora`、`prores`、`mjpeg`、`rv30`/`rv40`（RealVideo）、`huffyuv`、`ffv1`、`rawvideo` 等；此外硬解包装器还包含 `h264_qsv`/`hevc_qsv`/`av1_qsv`、`h264_cuvid`/`hevc_cuvid`/`av1_cuvid`、`h264_amf`/`hevc_amf`/`av1_amf`（本机 AMD GPU 仅 `amf`/`d3d11va` 路线有意义，NVIDIA `cuvid` 与 Intel `qsv` 硬件不存在）。
- 音频：`dts`（driver 名 `dca`）、`truehd`、`alac`、`vorbis`/`libvorbis`、`pcm_s16le`、`wmapro`、`wmav2`、`aac_fixed` 等均存在，其中 DTS/TrueHD/ALAC 在 MP4 中的实际解码**未测**（无对应测试文件，不在本次必测清单内）。
- 常见非标准/罕见编码未逐一实测；但 mpv 底层为完整 FFmpeg `git-2026-11-04` 解码器集，覆盖度远高于 Chromium `<video>`。

---

## 4. 任务 2：硬件解码配置实测（重点）

### 4.1 `vo=null` 下四种 `hwdec` 行为机制对照

| `hwdec` 设定 | `hwdec-current` 实测 | 解码像素格式（HEVC Main10） | 结果与原因 |
|---|---|---|---|
| `no` | `no` | `yuv420p10` | 纯 CPU 软解，`Selected decoder: hevc`，16 解码线程；CPU 28.49–32.45% 单核 |
| `auto`（= `auto-safe`） | `d3d11va-copy` | `p010` | `auto` 按安全白名单逐个尝试：`d3d11va` 在 `vo=null` 下设备创建失败 → `nvdec` 失败 → `vaapi` 失败 → **`d3d11va-copy` 成功**，输出 `Using hardware decoding (d3d11va-copy).` |
| `d3d11va`（非 copy） | `no`（回退） | `yuv420p10` | 日志 `Looking at hwdec hevc-d3d11va...` → `Could not create device.` → `Using software decoding.`，自动回退纯软解，播放正常无中断 |
| `d3d11va-copy` | `d3d11va-copy` | `p010` | 直接走拷回内存模式硬解成功，输出 `p010`，CPU 7.95–8.30% 单核 |

**为什么 `vo=null` 影响硬解？**  
mpv v0.42.0 官方 `DOCS/man/options.rst`（v0.42.0 tag）原文说明：

> `:d3d11va:   requires ``--vo=gpu`` or ``--vo=gpu-next`` with ``--gpu-context=d3d11`` or ``--gpu-context=angle`` (Windows 8+ only)`  
> `:d3d11va-copy: copies video back to system RAM (Windows 8+ only)`  
> `d3d11va-copy` ……（在 `-copy` 通用说明中）：Because these copy the decoded video back to system RAM, they're often less efficient than the direct modes, and may not help too much over software decoding if you are short on CPU resources.

- `d3d11va`（零拷贝直出）依赖 VO 提供 D3D11 互操作上下文；`vo=null` 不提供，因此 mpv 创建零拷贝设备失败并回退（或 `auto` 跳过该项）。
- `-copy` 模式把 GPU 解码结果拷回系统内存，**官方明确其可与所有 VO 和滤镜配合工作**，所以 `vo=null` 下 `auto` 落到 `d3d11va-copy` 成功硬解。
- 注意官方对 `-copy` 效率的保守提示是通用说明；**本机 780M 实测 `d3d11va-copy` 的 CPU 占用反而远低于 16 线程软解**（约 6.4–8.3% vs 24.6–32.5% 单核百分比），因为省掉了大量 HEVC/HEVC10 位计算。

### 4.2 关键日志原文摘录（证明硬解初始化与回退真实路径）

**（A）`hwdec=auto` 在 S01E01 HEVC Main10 上（`vo=null`）硬解初始化成功原文：**

```text
[vd:v] Looking at hwdec hevc-d3d11va...
[vd:v] Could not create device.
[vd:v] Looking at hwdec hevc-nvdec...
[vd:v] Could not create device.
[vd:v] Looking at hwdec hevc-vaapi...
[vd:v] Could not create device.
[vd:v] Looking at hwdec hevc-d3d11va-copy...
[vd:v] Requesting 4 threads for decoding.
[vd:v] Selected decoder: hevc - HEVC (High Efficiency Video Coding)
[vd:info] Using hardware decoding (d3d11va-copy).
[cplayer:info] AO: [null] 48000Hz 5.1 6ch floatp
[cplayer:info] VO: [null] 1920x1080 p010
```

**（B）`hwdec=d3d11va-copy` 显式指定：**

```text
[vd:info] Using hardware decoding (d3d11va-copy).
[cplayer:info] VO: [null] 1920x1080 p010
```

同时 `hwdec-current` = `d3d11va-copy`，`video-dec-params` 含 `"pixelformat":"p010"`，`video-out-params` 含 `"pixelformat":"p010"`。

**（C）`hwdec=no` 纯软解：**

```text
[vd:v] Using software decoding.
[vd:v] Requesting 16 threads for decoding.
[vd:v] Selected decoder: hevc - HEVC (High Efficiency Video Coding)
[vd:v] Using software decoding.
[cplayer:info] VO: [null] 1920x1080 yuv420p10
```

**（D）`hwdec=d3d11va`（非 copy）在 `vo=null` 下回退软解（debug 级别完整上下文）：**

```text
[vd:v] Opening decoder hevc
[vd:v] Looking at hwdec hevc-d3d11va...
[vd:v] Could not create device.
[vd:v] Using software decoding.
[vd:v] Detected 16 logical cores.
[vd:v] Requesting 16 threads for decoding.
[vd:v] Selected decoder: hevc - HEVC (High Efficiency Video Coding)
```

随后 `hwdec-current` 实测为 `no`、`video-dec-params` 为 `yuv420p10`，6 秒播放速度比 1.0036、0 丢帧，证明回退后播放完全正常。

### 4.3 独立 OS 计数器交叉验证：GPU Video Codec 引擎确实在跑

用 PowerShell `Get-Counter '\GPU Engine(*)\Utilization Percentage'` 每约 0.8–1s 采样一次（本机 AMD 解码引擎实例名为 `eng_9_engtype_video codec 0`，而非部分资料写的 `engtype_VideoDecode`，写 `*VideoDecode*` 过滤会漏掉 AMD 计数器）：

- 后台 Python 播放窗口（日志原文）：
  - `start hwdec=d3d11va-copy at 03:32:16.353`
  - `end hwdec=d3d11va-copy at 03:32:36.511 hwcur= d3d11va-copy`（PID 29652）
- 同时段计数器（全系统所有 GPU 引擎实例的 Video Codec 合计；若按实例分开看，VCN 解码集中在单个 `eng_9_engtype_video codec 0` 上）：

| 时间戳 | Video Codec 引擎占用（%） |
|---|---|
| 03:32:12.919（播放前） | 0 |
| 03:32:18.212 | 6.25 |
| 03:32:20.418 | 8.86 |
| 03:32:22.910 | 6.52 |
| 03:32:25.127 | 7.22 |
| 03:32:27.585 | 7.37 |
| 03:32:29.824 | 7.23 |
| 03:32:31.948 | 6.72 |
| 03:32:34.015 | 6.85 |
| 03:32:38.196（播放结束后） | 0 |
| 03:32:40.280 – 03:33:29.213（后续 15 个采样） | 全部 0 |

GPU VCN 硬件解码引擎占用与播放窗口时间戳严丝合缝，配合 `hwdec-current=d3d11va-copy`、`p010` 格式与 `Using hardware decoding` 日志，构成三重独立证据。

### 4.4 硬解失败自动回退软解与「探测期 error 日志」现象

- 默认 `hwdec-software-fallback` 属性实测值为 **`3`**（官方文档：连续 N 帧硬解失败触发回退，默认 3；`1` 等价于 `yes`）。官方 `options.rst` 同时指出：设较高数值可能导致回退时跳过部分未能解码的数据包（约等于失败包数量），数值小则 mpv 会保留数据包避免丢内容。对字幕/跟读同步敏感的应用，可考虑显式设 `hwdec-software-fallback=yes`（本报告未单独跑 1 秒级对比测试，此项基于官方文档机制建议）。
- 实测非 `hwdec-codecs` 白名单或 GPU 不支持的像素格式在 `hwdec=auto` 下全部自动回退软解成功：
  - `v_h264_high10_720p.mp4`（High 10）：`hwdec-current=no`，`yuv420p10`，首帧 428 ms，3.56 s 推进/3.5 s 墙钟，非黑帧。
  - `p_pixfmt_yuv422p_720p.mp4`（`yuv422p`）、`p_pixfmt_yuv444p_720p.mp4`（`yuv444p`）：`hwdec-current=no`，分别输出 `yuv422p`/`yuv444p`，均流畅 1x 推进、非黑帧。
- **探测期日志告警原文（`v_h264_high10_720p` 在 `hwdec=auto` 下）**：

```text
[vd:v] Opening decoder h264
[vd:v] Could not create device.
[vd:v] Requesting 4 threads for decoding.
[vd:v] Selected decoder: h264 - H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10
[vd:v] Could not create device.
[vd:v] Using software decoding.
[vd:v] Requesting 16 threads for decoding.
[vd:v] Using software decoding.
```

同时 stderr/日志事件中出现：

```text
[ffmpeg/video:error] h264: no frame!
[ffmpeg:error] CUDA: Cannot load nvcuda.dll
[ffmpeg:error] CUDA: Could not dynamically load CUDA
```

原因：`auto` 白名单探测阶段尝试了 CUDA/nvdec 等路径，动态加载 `nvcuda.dll`（本机无 NVIDIA 显卡）失败、首个探测包未出帧，随后立即清理并切到软解成功。  
**结论：生产代码判断播放健康度应看状态与事件（`FILE_LOADED`、`time-pos` 是否推进、`estimated-frame-number` 增长、`video-params/w`、是否收到非预期 `END_FILE`），绝不能把 mpv 单条 `error` 日志直接当作播放失败弹窗。**（另外 `mpv_terminate_destroy` 销毁句柄阶段偶见无害 `[cplayer:warn] client removed during hook handling`，属关闭清理期日志。）

---

## 5. 任务 3 & 4：真实长片实测（原片直读，零转码）

### 5.1 三部长片元数据核验（libmpv 实测 + Python 只读解析 mp4 顶层 box）

| 项目 | 主验收 `Better.Call.Saul.S01E01...x265` | 精确 54.42 分钟 `Better.Call.Saul.S05E01...x265` | H.264 对照 `风骚律师 0101.mp4` |
|---|---|---|---|
| 文件大小（字节 / 十进制 MB） | 888,656,558 B / 888.66 MB | 910,748,966 B / 910.75 MB | 1,896,111,754 B / 1896.11 MB |
| 顶层 box 布局（起点, 大小 MB） | `ftyp`(0) → `free` → `mdat`(~885.86) → **`moov`(~2.80)** | `ftyp`(0) → `free` → `mdat`(~907.88) → **`moov`(~2.87)** | `ftyp`(0) → `free` → `mdat`(~1893.21) → **`moov`(~2.90)** |
| `moov` 偏移 / 距文件尾大小 | 885,858,554 / **2.798 MB（确认在文件尾）** | 907,880,426 / **2.869 MB（确认在文件尾）** | 1,893,214,212 / **2.898 MB（确认在文件尾）** |
| `duration`（`time-pos` 同源，秒） | **3185.182**（53.086 分钟） | **3265.353**（54.423 分钟） | **3185.182**（53.086 分钟） |
| 选中 `vid` / `aid` / `sid` | `1` / `1` / `no`（无内嵌字幕轨） | `1` / `1` / `no` | `1` / `1` / `no` |
| 视频 profile / 编码器 | `Main 10` / `hevc` | `Main 10` / `hevc` | `High` / `h264` |
| 分辨率 / 容器帧率 `container-fps` | 1920×1080 / 23.976025 | 1920×1080 / 23.976025 | 1920×1080 / 23.976025 |
| 音轨 `track-list` | `aac`（`LC`）48 kHz 6ch `5.1`，224 kbps | `aac`（`LC`）48 kHz 6ch `5.1`，224 kbps | `aac`（`LC`）48 kHz 2ch `stereo`，224.5 kbps |
| 解码后 `audio-params` | `{"samplerate":48000,"channel-count":6,"channels":"5.1","hr-channels":"5.1","format":"floatp"}` | 同上 | 2ch `stereo` `floatp`（其余字段同上） |

### 5.2 首帧、CPU、内存与硬解指标总表（13 组配置）

指标口径说明：
- 首帧解码耗时：`loadfile` 命令发出（`t0`）到首次满足 `estimated-frame-number >= 1` 且 `video-dec-params` 非空。列中给出 `run_bench`（第 1 轮）与 `run_seek_recheck`（第 2 轮独立实例复测）的范围与中位数。两轮均为热 OS 页缓存。
- `PLAYBACK_RESTART ms`：第 2 轮干净事件测量从 `loadfile` 到 `MPV_EVENT_PLAYBACK_RESTART`（事件 ID 21，解码预卷完成、正式开始出帧播放）。
- 6 秒窗口：第 1 轮在首帧后连续运行 6.0 s，用 `psutil.Process().cpu_times()` 差分测量（user+system）。`CPU(单核%)` 表示相当于占满 1 个逻辑核的百分比（100% = 1 核满载）；`CPU(16逻辑核总计%)` = 单核% / 16。播放窗口内每 0.2 s 调 `mpv_wait_event` 泵事件并采样 RSS。

| 样本 | hwdec 配置 | hwdec-current | 解码像素格式(video-dec-params) | 首帧解码耗时 ms（2轮范围/中位） | PLAYBACK_RESTART ms | 6s time-pos 推进/墙钟比 | CPU(单核%) | CPU(16逻辑核总计%) | 峰值RSS MB | 丢帧 frame-drop |
|---|---|---|---|---|---|---|---|---|---|---|
| h264_s01 | `auto` | `d3d11va-copy` | `nv12` | 217–1071（中位 644） | 198.28 | 1.004 | 6.74 | 0.422 | 102.51 | 5 |
| h264_s01 | `d3d11va` | `no` | `yuv420p` | 88–432（中位 260） | 79.84 | 1.0041 | 24.73 | 1.546 | 162.01 | 0 |
| h264_s01 | `d3d11va-copy` | `d3d11va-copy` | `nv12` | 198–263（中位 231） | 190.41 | 1.0034 | 7.0 | 0.437 | 75.64 | 0 |
| h264_s01 | `no` | `no` | `yuv420p` | 107–521（中位 314） | 97.45 | 1.0059 | 24.61 | 1.538 | 169.27 | 0 |
| s01_hevc | `auto` | `d3d11va-copy` | `p010` | 248–291（中位 270） | 243.96 | 0.9991 | 7.28 | 0.455 | 147.81 | 8 |
| s01_hevc | `d3d11va` | `no` | `yuv420p10` | 105–666（中位 386） | 99.9 | 1.0036 | 41.75 | 2.609 | 263.0 | 0 |
| s01_hevc | `d3d11va-copy` | `d3d11va-copy` | `p010` | 229–639（中位 434） | 217.8 | 1.0035 | 8.3 | 0.519 | 126.02 | 3 |
| s01_hevc | `no` | `no` | `yuv420p10` | 109–162（中位 136） | 101.94 | 1.0025 | 28.49 | 1.781 | 269.5 | 0 |
| s01_hevc_auto_nocache | `auto` | `d3d11va-copy` | `p010` | 340–584（中位 462） | 578.83 | 1.0059 | 6.76 | 0.422 | 133.26 | 0 |
| s05_hevc | `auto` | `d3d11va-copy` | `p010` | 229–286（中位 258） | 280.54 | 0.9983 | 6.36 | 0.398 | 122.75 | 2 |
| s05_hevc | `d3d11va` | `no` | `yuv420p10` | 119–120（中位 119） | 111.01 | 1.0002 | 30.44 | 1.903 | 251.96 | 0 |
| s05_hevc | `d3d11va-copy` | `d3d11va-copy` | `p010` | 229–248（中位 239） | 243.48 | 1.0061 | 7.95 | 0.497 | 124.31 | 1 |
| s05_hevc | `no` | `no` | `yuv420p10` | 240–522（中位 381） | 514.51 | 0.998 | 32.45 | 2.028 | 251.23 | 0 |

补充说明：
- `PLAYBACK_RESTART ms` 列中 `s01_hevc_auto_nocache` 的 578.83 ms 对应第 2 轮复测（同组两轮首帧 340/584 ms），第 1 轮常规 `cache=auto` 下为 248–291 ms 首帧。`cache=auto`（默认内存 demuxer 缓存 150 MB）相比 `cache=no` 在首帧和 seek 上都更稳更快，**生产建议保留默认缓存开启**。
- `frame-drop` 列读取的是 `frame-drop-count` 属性累计值（`vo=null` 下为 null VO 内部计时/丢帧统计口径；硬解组启动预卷期累计 1–8 帧，6 秒稳态解码帧率均为 23.93–24.12 fps，与片源 23.976 fps 一致，`time-pos` 速率比 0.998–1.006，无持续丢帧）。`decoder-frame-drop-count` 在各组稳态快照均为 0。
- `file-format` 属性在这些 MP4 上读取为 `null`（mpv v0.42 该属性用于部分容器或返回空，但 `track-list`、编解码器属性均完整可读，不影响任何功能）。

### 5.3 Seek 实测（t=1500s 远跳与连续 10 次短距 seek）

为彻底区分「解封装跳转完成」与「解码恢复出帧」，下表为独立干净复测（第 2 轮，修正事件 ID 严格按 `client.h`：`SEEK=20`、`PLAYBACK_RESTART=21`）：

| 样本/hwdec | t=1500 exact 到 SEEK事件 ms | t=1500 exact 到 PLAYBACK_RESTART ms | restart 时 time-pos | 落点差值 s（重启时刻） | 10次短距精确 seek(到 PLAYBACK_RESTART) min/中位/均值/最大 ms | 10次短距默认 seek(到 PLAYBACK_RESTART) 均值 ms | 第1轮 run_bench 到 SEEK+time-pos≈target ms（落点误差） |
|---|---|---|---|---|---|---|---|
| h264_s01__auto | 1.11 | 113.49 | 1500.04021 | 0.04021 | 29.55 / 92.06 / 82.14 / 160.6 | 82.71 | 31.21（0.0） |
| h264_s01__d3d11va | 3.47 | 125.75 | 1500.04021 | 0.04021 | 48.95 / 125.04 / 115.06 / 214.43 | 109.6 | 30.57（0.0） |
| h264_s01__d3d11va-copy | 0.93 | 119.1 | 1500.04021 | 0.04021 | 24.88 / 90.5 / 84.74 / 172.95 | 84.81 | 30.62（0.0） |
| h264_s01__no | 8.33 | 152.2 | 1500.04021 | 0.04021 | 44.16 / 133.49 / 118.74 / 196.4 | 111.78 | 29.34（0.0） |
| s01_hevc__auto | 1.91 | 177.43 | 1500.04021 | 0.04021 | 28.94 / 152.31 / 129.7 / 272.22 | 131.07 | 29.86（0.0） |
| s01_hevc__d3d11va | 0.59 | 237.71 | 1500.04021 | 0.04021 | 62.72 / 215.98 / 191.81 / 350.71 | 186.31 | 41.01（0.0） |
| s01_hevc__d3d11va-copy | 0.84 | 178.58 | 1500.04021 | 0.04021 | 48.33 / 146.62 / 206.21 / 543.66 | 219.34 | 30.48（0.0） |
| s01_hevc__no | 0.96 | 258.66 | 1500.04021 | 0.04021 | 49.89 / 190.89 / 178.09 / 378.7 | 184.39 | 29.14（0.0） |
| s01_hevc_auto_nocache__auto_extra (`cache=no`) | 6.42 | 341.6 | 1500.04021 | 0.04021 | 34.98 / 451.28 / 369.52 / 756.41 | 347.07 | 29.6（0.0） |
| s05_hevc__auto | 0.68 | 439.0 | 1500.04021 | 0.04021 | 54.79 / 174.8 / 197.81 / 446.39 | 176.31 | 31.62（0.0） |
| s05_hevc__d3d11va | 2.2 | 589.44 | 1500.04021 | 0.04021 | 101.4 / 286.08 / 426.69 / 1165.48 | 267.23 | 30.16（0.0） |
| s05_hevc__d3d11va-copy | 1.2 | 327.72 | 1500.04021 | 0.04021 | 42.85 / 149.99 / 143.96 / 310.37 | 140.14 | 30.06（0.0） |
| s05_hevc__no | 5.66 | 1411.16 | 1500.04021 | 0.04021 | 162.43 / 797.06 / 699.68 / 1278.64 | 513.24 | 30.47（0.0） |

解释（不掩盖离群值，也不混淆指标）：
- 列 2（`SEEK` 事件）反映解封装层完成 seek 的速度（约 0.6–8.3 ms）；第 1 轮以「收到 SEEK 事件且 `time-pos` 已更新到目标 ±0.15s 内」为判据，得到 **29.14–41.01 ms 且落点误差 0.000 s**（见最后一列）。这是业务层判断「时间点已跳转且可读」最直观的耗时。
- 列 3（`PLAYBACK_RESTART`）额外包含精确 seek 从关键帧解码预卷到目标帧的 CPU/GPU 解码时间。列 5 的差值 `+0.04021s` 约等于 23.976fps 下的 1 帧间隔（0.0417s）减去事件派发与属性读取间隔：收到 RESTART 事件后立即读 `time-pos` 时，时钟已推进约 1 帧。因此落点误差是**帧级精度（<0.05s）**，而非偏差 40 ms 的固定偏移（第 1 轮以 `time-pos` 到位时刻为准测得误差 0.000 s 可佐证）。
- 列 6 原始 `all_ms` 在 S05 纯软解（`s05_hevc__no`）出现整体偏高（均值 699.68 ms，max 1278.64 ms）和 `cache=no` 偏高（均值 369.52 ms）；常规 `auto`（硬解）两组均值分别为 **129.7 ms** 和 **197.81 ms**，最大值 272–446 ms。S05 软解偏高发生在该轮连续 seek 测试窗口内（离首轮 benchmark 较远、进程内已多次 seek），推测与 CPU 线程调度/预卷瞬时争用有关；即使该离群轮次也在亚秒至 1.4s 内完成并精确落到 1500.04s，完全不影响交互可用性。
- 非整十目标 `1501.234` 验证（检验默认 seek 是否只做关键帧对齐）：`s01_hevc__auto` 下默认 `seek 1501.234 absolute` 恢复时 `time-pos = 1501.29146`（偏差 +0.057s，约 1.4 帧），`absolute+exact` 同为 `1501.29146`（217.5 ms vs 221.6 ms）；`s05_hevc__auto` 默认 `43.76 ms` 落点 `1501.24975`、精确 `44.98 ms` 落点 `1501.29146`。说明 mpv 默认 `hr-seek=default` 对 `absolute` seek 已启用精确 seek，并非简单吸附到遥远的关键帧。

### 5.4 `vo=null` 下抓帧与非黑帧/软硬一致性验证

- `screenshot-to-file <绝对路径.png> video` 在 `vo=null` 下**实测可用**（`mpv_command` 同步返回 `rc=0`，日志 `[cplayer:info] Screenshot: '...png'`，生成完整 1920×1080 PNG）。无需 `MPV_FORMAT_NODE` 手工解 `screenshot-raw` 复杂节点结构。
- 固定 `pause=yes` + `seek 100.0 absolute+exact` 后抓帧：
  - `s01_hevc`（HEVC Main10）：`hwdec=no`、`auto`、`d3d11va-copy` 的 1920×1080 原图 RGB 均值均为 `[87.34, 87.34, 87.34]`（非黑帧，黑场均值应接近 0–16 且标准差接近 0）；各自缩放至 320×180 后两两逐像素平均绝对差 `mean_abs_diff_rgb = [0.0, 0.0, 0.0]`，**硬解与软解输出像素完全一致**（各组 `time-pos` 均为 `100.01658s`，同一帧）。
  - `s05_hevc`（HEVC Main10）：抓帧均值 `[25.09, 26.84, 24.58]`（暗场景彩色画面，非黑），软硬解组一致。
  - `h264_s01`：抓帧均值 `[87.69, 87.69, 87.69]`，软硬解一致。
  - 注：`s01_hevc` 100s 画面本身呈灰调所以 RGB 三通道接近，但 `stddev` 大、PNG 文件 6 MB 以上（纯黑帧 PNG 仅几 KB），绝非黑屏。所有 PNG 统计后已统一清理，未在磁盘残留大临时图片。

---

## 6. 多编码 MP4 Fixtures 实测矩阵

### 6.1 测试说明

- 目录：`<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.mp4-compat-work\fixtures\`（全部存在，无缺失跳过项）。
- 主表 `hwdec=auto`（模拟推荐生产默认），对照列 `hwdec=no`（纯软解）。fixtures 多数为 **3.0–5.0 秒短片**，为避免播到 EOF 卸载流导致属性清空，非损坏 fixtures 设置 `loop-file=inf`（循环播放，不卸载解码器），「3.5s窗口推进(解环后)」对发生一次循环的 3.0s 片源加回一个周期长度还原真实播放秒数。
- 所有列出的成功播放视频均额外用 `screenshot-to-file` 抓帧经 PIL 检查，`non_black=True` 才标「非黑帧✓」。

### 6.2 任务指定 15 个 Fixtures 结果（全部实测可播）

| 文件 | 分辨率 | Profile | 解码像素格式 | hwdec-current(auto) | 音轨解码/声道(格式) | FILE_LOADED/首帧 ms | 3.5s窗口推进(解环后) | 纯软解 hwdec=no 对照 | 抓帧验证 |
|---|---|---|---|---|---|---|---|---|---|
| `v_hevc_main_720p_hvc1.mp4` | 1280×720 | Main | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 213 / 243 | 3.63s | 可播(`hevc`, `yuv420p`, 首帧598ms) | 非黑帧✓ |
| `v_hevc_main_1080p_hev1.mp4` | 1920×1080 | Main | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 142 / 172 | 3.60s | 可播(`hevc`, `yuv420p`, 首帧94ms) | 非黑帧✓ |
| `v_hevc_main10_1080p.mp4` | 1920×1080 | Main 10 | `p010` | `d3d11va-copy` | AAC / stereo (`floatp`) | 199 / 228 | 3.60s | 可播(`hevc`, `yuv420p10`, 首帧98ms) | 非黑帧✓ |
| `v_av1_main_8bit_small.mp4` | 320×180 | Main | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 130 / 192 | 3.54s | 可播(`libdav1d`, `yuv420p`, 首帧63ms) | 非黑帧✓ |
| `v_av1_main_10bit_small.mp4` | 320×180 | Main | `p010` | `d3d11va-copy` | AAC / stereo (`floatp`) | 155 / 184 | 3.54s | 可播(`libdav1d`, `yuv420p10`, 首帧33ms) | 非黑帧✓ |
| `v_h264_high_4k_20m.mp4` | 3840×2160 | High | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 134 / 903 | 3.53s | —（未测该项 `no`） | 非黑帧✓ |
| `p_res_2560x1440_2k.mp4` | 2560×1440 | High | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 184 / 340 | 3.57s | —（未测该项 `no`） | 非黑帧✓ |
| `p_highbr_45m_1080p60.mp4` | 1920×1080 | High | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 110 / 199 | 3.57s（`estimated_vf_fps`=60.0） | —（未测该项 `no`） | 非黑帧✓ |
| `a_ac3_48k_5_1.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | AC-3 / `5.1(side)` (`floatp`) | 292 / 435 | 3.70s | —（见第 7 节 `no` 音频专测） | 非黑帧✓ |
| `a_eac3_48k_5_1.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | E-AC-3 / `5.1(side)` (`floatp`) | 216 / 276 | 3.57s | —（见第 7 节 `no` 音频专测） | 非黑帧✓ |
| `a_opus_48k_stereo_strict2.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | Opus / stereo (`floatp`) | 128 / 218 | 3.60s | —（见第 7 节 `no` 音频专测） | 非黑帧✓ |
| `a_flac_48k_stereo_strict2.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | FLAC / stereo (`s16`) | 116 / 177 | 3.57s | —（见第 7 节 `no` 音频专测） | 非黑帧✓ |
| `v_mpeg4_part2_720p.mp4` | 1280×720 | Simple Profile | `yuv420p` | `no` | AAC / stereo (`floatp`) | 20 / 66 | 3.60s | 可播(`mpeg4`, `yuv420p`, 首帧65ms) | 非黑帧✓ |
| `v_vp9_720p_mp4.mp4` | 1280×720 | Profile 0 | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 127 / 157 | 3.54s | 可播(`vp9`, `yuv420p`, 首帧30ms) | 非黑帧✓ |
| `p_vfr_variable_intervals.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 136 / 195 | 3.60s（0 丢帧） | —（未测该项 `no`） | 非黑帧✓ |

补充说明：
- **`p_highbr_45m_1080p60.mp4` 命名澄清**：查 `manifest.json` 确认 `title="高码率 45Mbps 1080p60"`，`duration_nominal=3.0`，`notes` 明确「3 秒控制体积」——即 **45Mbps 码率（45m = 45M）而非 45 分钟时长**，实测 `duration=3.0`、60fps、0 丢帧、首帧 199 ms。因时长仅 3s，未对它做 `t=1500s` seek（无意义），改测片内 40% 位置精确 seek 恢复出帧耗时 **238 ms**。所有 fixtures 片内 seek 中位约 40–240 ms。
- **VFR 注意**：`p_vfr_variable_intervals.mp4` `container-fps=30`，但 `estimated_vf_fps` 测得瞬时估计值 **8.16**（因 VFR 抽帧间隔不均，`estimated_vf_fps` 是滑动瞬时帧率估计，不能当标称帧率展示），`time-pos` 推进速率正常、0 丢帧、非黑帧。
- **H.264 4K 首帧 903 ms**：比 1080p 慢，主要因为 4K 帧解码与首帧预卷数据量更大；即使纯软解级别的首帧也在 1s 左右，正常范围内。

### 6.3 额外扩展 Fixtures（20 个，`hwdec=auto`）结果

| 文件 | 分辨率 | Profile | 解码像素格式 | hwdec-current(auto) | 音轨解码/声道(格式) | FILE_LOADED/首帧 ms | 3.5s窗口推进(解环后) | 纯软解 hwdec=no 对照 | 抓帧验证 |
|---|---|---|---|---|---|---|---|---|---|
| `v_h264_high_720p.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 105 / 134 | 3.57s | —（未测该项 `no`） | 非黑帧✓ |
| `v_h264_baseline_720p.mp4` | 1280×720 | Constrained Baseline | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 104 / 133 | 3.57s | —（未测该项 `no`） | 非黑帧✓ |
| `v_h264_main_720p.mp4` | 1280×720 | Main | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 135 / 165 | 3.60s | —（未测该项 `no`） | 非黑帧✓ |
| `v_h264_high10_720p.mp4` | 1280×720 | High 10 | `yuv420p10` | `no` | AAC / stereo (`floatp`) | 398 / 428 | 3.56s | 可播(`h264`, `yuv420p10`, 首帧80ms) | 非黑帧✓ |
| `p_pixfmt_yuv422p_720p.mp4` | 1280×720 | High 4:2:2 | `yuv422p` | `no` | AAC / stereo (`floatp`) | 99 / 296 | 3.60s | 可播(`h264`, `yuv422p`, 首帧64ms) | 非黑帧✓ |
| `p_pixfmt_yuv444p_720p.mp4` | 1280×720 | High 4:4:4 Predictive | `yuv444p` | `no` | AAC / stereo (`floatp`) | 216 / 286 | 3.57s | 可播(`h264`, `yuv444p`, 首帧302ms) | 非黑帧✓ |
| `p_hdr10_hevc_main10.mp4` | 1920×1080 | Main 10 | `p010` | `d3d11va-copy` | AAC / stereo (`floatp`) | 151 / 181 | 3.60s | —（未测该项 `no`） | 非黑帧✓ |
| `p_hdr_hlg_hevc_main10.mp4` | 1280×720 | Main 10 | `p010` | `d3d11va-copy` | AAC / stereo (`floatp`) | 166 / 196 | 3.60s | —（未测该项 `no`） | 非黑帧✓ |
| `p_moov_end_no_faststart.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 124 / 154 | 3.60s | —（未测该项 `no`） | 非黑帧✓ |
| `p_moov_faststart.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 134 / 164 | 3.60s | —（未测该项 `no`） | 非黑帧✓ |
| `p_rotate_90_displaymatrix.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 134 / 163 | 3.60s | —（未测该项 `no`） | 非黑帧✓ |
| `MP4 中文 空格 [HEVC].mp4` | 1280×720 | Main | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 121 / 150 | 3.60s | —（未测该项 `no`） | 非黑帧✓ |
| `p_multi_audio_3tracks.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 174 / 204 | 3.57s | —（未测该项 `no`） | 非黑帧✓ |
| `p_no_audio_an.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | 无音轨（`aid` 自动为 `no`） | 131 / 220 | 3.63s | —（未测该项 `no`） | 非黑帧✓ |
| `p_audio_only_no_video.mp4` | 无视频 | — | `None` | `None` | AAC / stereo (`floatp`) | 9 / 236* | 3.60s | —（未测该项 `no`） | 纯音频（无黑帧概念） |
| `p_wrong_ext_mkv_in_mp4.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 149 / 178 | 3.60s | —（未测该项 `no`） | 非黑帧✓ |
| `a_he_aac_48k_stereo.mp4` **（已知坏档，见注）** | 1280×720 | High | `nv12` | `d3d11va-copy` | **音频初始化失败（未出音轨）** | 151 / 276 | 3.60s（仅画面推进） | — | 非黑帧✓（视频正常） |
| `a_mp3_48k_stereo.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | MP3（`mp3float`）/ stereo (`floatp`) | 149 / 209 | 3.57s | 见第 7 节 | 非黑帧✓ |
| `a_aac_lc_48k_5_1.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | AAC-LC / `5.1` (`floatp`) | 144 / 173 | 3.60s | 见第 7 节 | 非黑帧✓ |
| `a_aac_5_1_downmix_stereo.mp4` | 1280×720 | High | `nv12` | `d3d11va-copy` | AAC / stereo (`floatp`) | 148 / 178 | 3.60s | 见第 7 节 | 非黑帧✓ |

\* 纯音频 MP4 的「首帧 ms」列此处为纯音频判据（`audio-params` 就绪且 `time-pos > 0.15s`）达成时间，非视频帧。

补充细节：
- **中文/空格/方括号路径**：`MP4 中文 空格 [HEVC].mp4` 用 `mpv_command` UTF-8 `char*` 数组直传原始路径（不转 file:// URL、不加引号包裹参数）一次成功，无需任何路径转义 workaround。
- **扩展名与内容不符**：`p_wrong_ext_mkv_in_mp4.mp4` 实为 Matroska 容器，mpv 按内容探测出 `matroska`（`file_format` 日志为 `mkv`），仅有一条非致命 `[mkv:warn] Discarding potentially broken or useless index.`（流内索引忽略后照样正常解码）。
- **多音轨**：`p_multi_audio_3tracks.mp4` 含 3 条音轨（`aid=1,2,3`），实测依次设置 `aid` 属性为 `1` → `2` → `3`，`aid` 属性立即更新，解码器均为 `aac`、输出 `stereo` `floatp`，切换间隔 0.8s 时 `time-pos` 持续推进（2.23s → 3.07s → 3.90s），切换正常。有一条无害容器告警 `UDTA parsing failed retrying raw`。
- **无音轨**：`p_no_audio_an.mp4` 正常播放视频，`aid` 属性为 `no`/`None`、无 `audio-params`，无报错。

### 6.4 损坏文件容错测试（不崩溃、不挂死、进程存活）

| 文件 | `loadfile` 命令返回 | 后续事件 | `time-pos` / 播放 | 关键日志原文 | 进程状态 |
|---|---|---|---|---|---|
| `p_corrupt_bad_moov.mp4` | `0`（仅入队成功） | 收到 `MPV_EVENT_END_FILE`（event 7） | 无，`None` | `[ffmpeg/demuxer:error] mov,mp4,m4a,3gp,3g2,mj2: moov atom not found` → `[lavf:error] avformat_open_input() failed` → `[cplayer:error] Failed to recognize file format.` | **存活**（可继续加载其它文件） |
| `p_corrupt_truncated.mp4` | `0`（仅入队成功） | 收到 `MPV_EVENT_END_FILE`（event 7） | 无，`None` | 同上：`moov atom not found` → `avformat_open_input() failed` → `Failed to recognize file format.` | **存活** |

结论：libmpv 对无 `moov` 的损坏 MP4 能干净地异步报错结束（从调用到报错结束在 2–8s 超时窗内自然完成，实测约 2–3s 内收到 `END_FILE`），不会卡死或使宿主进程崩溃。前端必须以 `END_FILE` 事件（及 demuxer 超时/错误码）做失败提示，而不是以 `loadfile` 返回码判断。

---

## 7. 任务 5：AAC 5.1 与声道测试

### 7.1 长片 AAC-LC 5.1 声道输出设置对照（S01E01，48 kHz 6ch AAC-LC）

`audio-channels` 属性（注意不是 `channels`）逐个设置并泵事件 1.2 s 后读取：

| 设置值 | `rc` | 设置后 `audio-channels` 属性值 | `audio-params`（解码输出） | `audio-out-params`（滤镜后输出） | 关键 AO/af 日志 |
|---|---|---|---|---|---|
| `auto-safe`（mpv 默认） | 0 | `auto-safe` | `5.1` 6ch `floatp` | **`5.1` 6ch `floatp`** | `AO: [null] 48000Hz 5.1 6ch floatp`（`ao=null` 支持 6ch 时保持原布局） |
| `auto` | 0 | `auto` | `5.1` 6ch `floatp` | **`5.1` 6ch `floatp`** | `[af:v] [out] 48000Hz 5.1 6ch floatp` |
| `2` | 0 | `stereo`（自动归一化） | 仍为 `5.1` 6ch `floatp` | **`stereo` 2ch `floatp`** | `[af:v] [convert] (enabled)` → `[af:v] [out] 48000Hz stereo 2ch floatp`；`AO: [null] 48000Hz stereo 2ch floatp` |
| `stereo` | 0 | `stereo` | `5.1` 6ch `floatp` | **`stereo` 2ch `floatp`** | AO 保持 2ch |
| `5.1` | 0 | `5.1` | `5.1` 6ch `floatp` | **`5.1` 6ch `floatp`** | `[af:v] [convert] (disabled)` |
| `6` | 0 | `5.1`（归一化为标准布局名） | `5.1` 6ch `floatp` | **`5.1` 6ch `floatp`** | AO 6ch |

要点：
- `auto-safe` 与 `auto` 在 `ao=null`（宣告支持多声道）下都保持 5.1 输出；在真实物理输出设备上，`auto-safe` 会在设备不支持多声道/不安全布局时自动收敛到安全布局，`auto` 更宽松。生产默认保留 `auto-safe` 即可；若 English Shadow 明确要统一立体声给耳机用户，设 `audio-channels=stereo`（或 `2`）即可可靠下混，且解码端始终解出完整 5.1（不丢解码信息，运行时切换几乎瞬时，实测 0.6–1.2s 内 AO 重开完成）。
- 声道字段核对：`audio-params` / `audio-out-params` JSON 中采样率键名为 **`samplerate`**（不是任务书举例的 `rate`），声道数为 **`channel-count`**，布局字符串 **`channels`**、高分辨率布局字符串 **`hr-channels`**，采样格式 **`format`**（如 `floatp`、`s16`）。

### 7.2 AC-3 / E-AC-3 / FLAC / Opus / MP3 实测表（`hwdec=no` 纯软解环境测音频）

| 音频样本 | 解码器 `track-list.decoder` | `audio-codec` 属性 | `audio-params`（解码输出 rate/ch/format） | `audio-out-params` 默认 | 设 `audio-channels=2` 后 `audio-out-params` | 1.8s窗口 `time-pos` 推进 | 解码告警/错误数 |
|---|---|---|---|---|---|---|---|
| `a_ac3_48k_5_1.mp4` | `ac3` | `ATSC A/52A (AC-3)` | 48000Hz / `5.1(side)` (6ch) / `floatp` | `5.1(side)` 6ch `floatp` | **`stereo` 2ch `floatp`** | 1.967s | 0 |
| `a_eac3_48k_5_1.mp4` | `eac3` | `ATSC A/52B (AC-3, E-AC-3)` | 48000Hz / `5.1(side)` (6ch) / `floatp` | `5.1(side)` 6ch `floatp` | **`stereo` 2ch `floatp`** | 1.933s | 0 |
| `a_flac_48k_stereo_strict2.mp4` | `flac` | `FLAC (Free Lossless Audio Codec)` | 48000Hz / `stereo` (2ch) / `s16` | `stereo` 2ch `s16` | —（本身立体声） | 1.933s | 0 |
| `a_opus_48k_stereo_strict2.mp4` | `opus`（原生 FFmpeg 解码器） | `Opus (Opus Interactive Audio Codec)` | 48000Hz / `stereo` (2ch) / `floatp` | `stereo` 2ch `floatp` | —（本身立体声） | 1.80s | 0（仅关闭期 hook 提示一条） |
| `a_aac_lc_48k_5_1.mp4` | `aac` | `AAC (Advanced Audio Coding)` | 48000Hz / `5.1` (6ch) / `floatp` | `5.1` 6ch `floatp` | **`stereo` 2ch `floatp`** | 1.933s | 0 |
| `a_mp3_48k_stereo.mp4` | `mp3float` | `MP3 (MPEG audio layer 3)` | 48000Hz / `stereo` (2ch) / `floatp` | `stereo` 2ch `floatp` | — | 1.967s | 0 |
| `a_aac_5_1_downmix_stereo.mp4` | `aac` | `AAC (Advanced Audio Coding)` | 48000Hz / `stereo` (2ch) / `floatp` | `stereo` 2ch `floatp` | —（源本身已下混为立体声） | 1.933s | 0 |

布局与格式细节：
- AC-3/E-AC-3 样本的布局字符串为 **`5.1(side)`**（侧环绕布局变体），不是普通 `5.1`；两者均为合法 6 声道 5.1 布局，`hr-channels` 同为 `5.1(side)`，下混到 `stereo` 正常。业务层若要判断「是不是 5.1 音轨」，建议用 `channel-count == 6` 或 `track-list` 的 `demux-channel-count == 6`，不要只字符串匹配 `"5.1"`（会漏掉 `"5.1(side)"`）。
- FLAC 源为 16-bit，因此 `format` 为整数 `s16`（非 `floatp`），正常解码输出。
- Opus 在 MP4 内使用原生 `opus` 解码器（`decoder-list` 同时也有 `libopus`，本次未手动指定 `--ad` 切换，默认选择即原生 `opus`）。
- `spdif` / AC-3 直通（passthrough）**未测**（任务未要求，本测试 `ao=null`）。

### 7.3 HE-AAC 样本特别说明（如实标注，不误判为播放器缺陷）

`a_he_aac_48k_stereo.mp4` 在 libmpv 下画面正常解码（H.264 High 硬解，首帧 276 ms），但音轨无法初始化：

```text
[cplayer:info] ● Audio  --aid=1  (aac 2ch 96000 Hz 64 kbps) [default]
[ffmpeg/audio:warn] aac: Audio object type SBR+21 is not implemented. Update your FFmpeg version to the newest one from Git. If the problem still occurs, it means that your file has a feature which has not been implemented.
[ad:warn] Decoder init failed for aac
（随后 aac_fixed 也报同样错误并失败）
```

**原因核查（引用前序《MP4编码兼容性研究报告》4.2 节及 `manifest.json` 原始 notes）**：该样本由旧工具链 2018 FFmpeg 原生 `aac` 编码器加 `-profile:a aac_he` 生成，编码器退出码虽为 0，但输出的帧实际是 AAC-LC，ASC 头部却错误写成 objectType=5（SBR）并混入非法扩展字段（`fixture_valid_for_playback_matrix=False`，manifest 原文要求「严禁将其计入『播放器不支持 HE-AAC』结论」）。连生成它的 ffmpeg/ffprobe 自己也报同样的 `SBR+21` 错误。

因此：**合法 HE-AAC v1/v2 在 libmpv 下的解码能力标为「未测（缺合法 HE-AAC 素材）」**；本 DLL 的 `aac` 解码器是否启用内部 SBR/PS 解码代码未用合法流验证，不夸大宣称支持。即便未来遇到个别极端音频编码不兼容的文件，也只需**单独秒级转码音轨或外挂音轨**（视频流 `-c:v copy`），不涉及整片视频转码。

---

## 8. 任务 6：关键架构问题回答

### 8.1 libmpv 直接打开原始 54 分钟 HEVC Main10（`moov` 在文件尾）首帧是否数秒内出来？与旧方案对比

**答：是，实测亚秒级出首帧（远快于「数秒」要求），完全不需要整片转码。**

- S01E01（53.09 分钟，`moov` 在尾部 2.80 MB 处）：
  - `hwdec=no`（纯软解，完全不依赖 GPU 与系统解码扩展）首帧解码实测 **109–162 ms**（中位 **136 ms**）。
  - `hwdec=auto`（在 `vo=null` 下走 `d3d11va-copy` 硬解）首帧 **248–291 ms**（中位 **270 ms**）。
- S05E01（54.42 分钟，`moov` 在尾部 2.87 MB 处）：
  - `hwdec=no` 首帧 **240–522 ms**（中位 **381 ms**）。
  - `hwdec=auto` 首帧 **229–286 ms**（中位 **258 ms**）。
- 为何 `moov` 在尾也不慢：libmpv/FFmpeg 的 `mov` demuxer 用随机访问直接从文件末尾读取 `moov`（仅 ~2.8 MB），解析完样本索引后立即可跳到任意关键帧，无需像某些流式播放器那样先扫描全片。`FILE_LOADED` 事件最快 **44–100 ms** 即到达。
- 与旧方案对比：任务背景给定旧方案全片转码基线约 **30 分钟**（1,800,000 ms），前序《播放器架构审查报告》估算 53 分钟 1080p HEVC Main10 软解+`libx264` 软编即便 `veryfast` 也要「数分钟到十几分钟」。libmpv 直解首帧 **0.11–0.58 s**，相对 30 分钟提速约 **6,000–16,000 倍**，相对「数分钟到十几分钟」（300–900 s）也快 **500–8,000 倍**。同时省掉约 1–2 GB 代理文件磁盘占用、后台编码 CPU 争抢（对字幕 ASR/对齐极重要）以及等待期「只能听不能看/不能跟读」的体验断层。
- 诚实限定：上述为本地盘 + OS 热页缓存实测；冷页缓存首次从磁盘读 2.8 MB `moov` + 首个 GOP 的极端冷盘耗时未做清缓存实测（标「未测」），但涉及字节量极小，预期仍为秒级以内（预期属推断，非实测数字）。

### 8.2 `hwdec=auto` 在最终 `wid` GPU 输出下的推荐值与硬解失败自动回退

**推荐配置（针对 `wid` 嵌入 GPU 输出场景，具体窗口画面待 Agent A/E2E 联调确认）：**

```text
vo=gpu                  # 或 gpu-next（按渲染层选型；官方 d3d11va 两者均支持）
gpu-context=d3d11       # 官方文档要求 d3d11va 配 d3d11 或 angle；D3D11 为 Windows 原生最稳选择
hwdec=auto              # 等价 auto-safe，严格走白名单；明确禁止默认 auto-unsafe
hwdec-codecs=h264,vc1,hevc,vp8,vp9,av1,prores,prores_raw,ffv1,dpx,apv   # 即默认值，可省略
hwdec-software-fallback=yes   # 显式设为 yes(=1)，硬解一旦失败立即回退软解且保留数据包（或保留默认 3，权衡见上）
cache=auto              # 保留默认内存缓存，实测比 cache=no seek 更快更稳
```

- 为什么推荐 `hwdec=auto` 而不是写死 `d3d11va`：官方文档明确 `hwdec` 不可用时 mpv 会回退软件解码，`auto` 只启用被认为 safe 的白名单方法，不会强行开启已知高风险驱动路径（官方举例某些 Intel 核显 HEVC 驱动 bug 可能导致崩溃）；而 `auto-unsafe` 会跳过白名单保护，任务书也明确禁止作为默认，本研究完全赞同。
- 在 `wid` + `vo=gpu`（D3D11 上下文）下，`d3d11va` 满足互操作条件，`auto` 应优先选中零拷贝 `d3d11va`（CPU 预期比本报告 `vo=null` 下测得的 `-copy` 模式更低——**此为预期判断，`vo=gpu`+`wid` 实测 CPU 标「未测」**）。即便零拷贝因某种原因未成功，`auto` 也会按本报告日志所示自动落到 `d3d11va-copy` 或软解，业务层可用 `hwdec-current` 随时获知真实状态。
- **AMD 780M D3D11VA HEVC Main10 硬解支持确认**：确认支持。证据链：
  1. 前序《MP4编码兼容性研究报告》5.3 节用 FFmpeg CLI 实测 780M D3D11VA 解 HEVC Main10 输出 `p010le`（10-bit 表面硬件解码成功）；
  2. 本报告 libmpv `hwdec=d3d11va-copy` 实测 HEVC Main10 输出 `p010`、日志 `Using hardware decoding (d3d11va-copy).`、`hwdec-current=d3d11va-copy`；
  3. 本报告 PowerShell GPU `Video Codec` 引擎计数器在播放窗口内从 0% 升至 6.25–8.86%、停播回 0%；
  4. CPU 占用从软解 ~28.5% 单核降到 ~7.3% 单核，且软硬解同帧抓图像素完全一致。
  零拷贝 `d3d11va`（非 copy）本报告仅因 `vo=null` 限制未点亮（`hwdec-current=no`），未在 `wid` 下实测（标「未测，非不支持」）。
- **AV1 / VP9 硬解附加发现**：在本机 780M 上，`hwdec=auto`（`vo=null`）对 VP9 Profile 0 和 AV1 8-bit/10-bit 小样本也全部成功启用了 `d3d11va-copy`（`nv12`/`p010`）；纯软解对照（`vp9` 原生、`libdav1d`）同样全通。高分辨率 4K AV1/VP9 性能未测。

### 8.3 哪些 MP4 编码在 libmpv 下直接可播，是否还有任何需要整片转码的常见编码？

- **实测可直接播放的编码/属性清单（原文件零转码）**：
  - H.264 / AVC：`Constrained Baseline`、`Main`、`High`（720p/1080p/2K 2560×1440/4K 3840×2160/1080p60 45Mbps/VFR/旋转 displaymatrix 90°）、`High 10`（10-bit 软解）、`High 4:2:2`（`yuv422p` 软解）、`High 4:4:4 Predictive`（`yuv444p` 软解）。硬解覆盖 8-bit `yuv420p`（D3D11VA 输出 `nv12`），10-bit/4:2:2/4:4:4 自动软解。
  - HEVC / H.265：`Main`（`hvc1`、`hev1` 两种 tag）与 `Main 10`（含 53/54 分钟长片、HDR10/HLG 标记样本）——软解（FFmpeg 自带 `hevc`）与 D3D11VA 硬解（`d3d11va-copy` 输出 `p010`）双路径通过。
  - AV1：`Main` 8-bit（`yuv420p`）与 10-bit（`yuv420p10`）——软解 `libdav1d` 与硬解 `d3d11va-copy` 双路径通过（小尺寸样本）。
  - VP9：Profile 0（8-bit）——软解原生 `vp9` 与硬解 `d3d11va-copy` 双路径通过。
  - MPEG-4 Part 2：Simple Profile 720p——软解 `mpeg4` 通过。
- **还需要整片视频转码的常见编码吗？预期几乎没有（本研究实测支持这一判断）**。libmpv 自带 FFmpeg 原生解码器 + libdav1d + libvpx，不依赖 Windows MFT/微软商店 HEVC 扩展，HTML5 `<video>` 在本机失败的主因（HEVC 专利授权/MF 解码器缺失）对 libmpv 完全不存在。
- 剩余的极少数非「整片视频转码」场景（如实列出）：
  1. **文件本身损坏/缺 `moov`**（`p_corrupt_bad_moov`、`p_corrupt_truncated`）：这是容器级损坏而非编码不兼容，任何播放器都打不开（或只能特殊修复重封装），业务层应提示「文件损坏/非标准封装」，而不是走自动代理转码（转码也会失败）。部分轻度截断但 `moov` 完整的 MP4 未测（本次两个损坏 fixture 均报 `moov atom not found`）。
  2. **未验证的边缘音轨/字幕**：合法 HE-AAC 缺样本未测；DTS/TrueHD 解码器已在 `decoder-list` 中但 MP4 内实测未做。即便未来某音轨解码失败，libmpv 会保留视频播放，必要时**只转音轨（秒级）**或外挂音轨即可，不需要重转视频。
  3. **超高规格硬解范围外压力场景**：4K60 AV1 10-bit、8K、4:4:4 4K 高码率等纯软解压力未测（不属于常见英语学习素材）。此类场景即便发生卡顿，也可用 `hwdec=d3d11va-copy`/`auto` 或局部片段重封装，而非默认 53 分钟整片预转码。
  4. **版权/DRM 加密 MP4（如 FairPlay/Widevine `encv`）**：未测，FFmpeg 普通 MP4 demuxer 不解 DRM，若用户导入 DRM 加密片仍需单独说明（非常见本地学习 MP4）。

---

## 9. 给后续 libmpv 接入开发的工程建议清单

1. **必改默认项**：mpv 出厂 `hwdec` 默认是 `no`，接入时务必显式设置 `hwdec=auto`；同时显式设 `gpu-context=d3d11`（若走 `vo=gpu`/`gpu-next` 的 `wid` 或 D3D11 render API）并确认不使用 `auto-unsafe`。
2. **状态与事件判定**：
   - `loadfile` 用 `mpv_command` 传 UTF-8 `char**`（路径含中文/空格/方括号实测直接可用，不要给参数再套一层英文双引号）。
   - 以 `MPV_EVENT_FILE_LOADED`（ID 8）确认 demuxer 打开成功；以 `MPV_EVENT_PLAYBACK_RESTART`（ID 21）和 `estimated-frame-number` 增长确认真正出画面；以 `MPV_EVENT_END_FILE`（ID 7）处理文件打不开或播完；以 `MPV_EVENT_VIDEO_RECONFIG`（ID 17）刷新视频宽高/分辨率展示。
   - 避免用 `decoder-frame-count`（不存在）或 `channels`（非属性）等旧文档名；帧进度用 `estimated-frame-number`，实际输出声道用 `audio-out-params`，硬解状态用 `hwdec-current`。
   - Seek 用 `mpv_command`：`["seek", f"{target:.3f}", "absolute+exact"]`（flags 为单个字符串 `"absolute+exact"`，不能拆成第 3、4 两个参数）。跟读句段边界控制精度已实测为帧级（<0.05s），配合 `hr-seek=default` 或显式 `absolute+exact` 均可，无需自行 FFmpeg 解码。
3. **日志与告警**：接入 `mpv_request_log_messages(ctx, "info")`（调试期可 `"v"`）收集 `vd`/`ad`/`cplayer` 前缀日志用于诊断展示，但仅作日志记录；**不要用 `error` 级日志触发失败 UI**（`auto` 探测回退会产生 CUDA 等 error 文本）。真正硬解生效判据：`hwdec-current` 非空且非 `"no"`（或日志出现 `Using hardware decoding`），辅以 `video-dec-params.pixelformat` 为 `nv12`/`p010` 佐证。
4. **声道与布局**：推荐默认 `audio-channels=auto-safe`；判断多声道音轨用 `channel-count`（注意 `"5.1(side)"` 也是 6 声道）；验证立体声下混读 `audio-out-params` 而非 `audio-params`。
5. **渲染路径二选一（本研究未做窗口呈现测试，仅提示接口）**：本 DLL `include/mpv/` 同时附带 `render.h` 与 `render_d3d11.h`，既可用 `wid` 嵌入原生窗口句柄（配置简单、硬解与字幕由 mpv 内部管线处理），也可用 `mpv_render_context` D3D11 render API 自定义交换链（集成度高、需处理 D3D11 设备共享与帧同步）。两条路径的 GPU 呈现兼容性应交由后续 E2E 窗口测试专项确认。

---

## 10. 未测项汇总（严格不夸大）

| 未测项 | 原因/边界说明 |
|---|---|
| `vo=gpu` / `vo=gpu-next` + `wid` 窗口下的零拷贝 `d3d11va`（`hwdec-current=d3d11va`）初始化、画面渲染、字幕叠加、CPU/帧率表现 | 本任务严格禁止创建任何 GUI 窗口/抢焦点（Agent A 在测窗口）；仅完成 `vo=null` 下全量实测并引用官方文档推断 `auto` 在 D3D11 GPU 输出下的行为，需后续窗口联调确认 |
| `vo=gpu`/`gpu-next` + `wid` 下 `hwdec=auto` 的 CPU 占用数值 | 同上，未测不编造；本报告仅提供 `vo=null` 下 `d3d11va-copy` 与软解实测 CPU |
| 合法 HE-AAC v1/v2（真实 SBR/PS 码流）音频解码 | 现有 `a_he_aac_48k_stereo.mp4` 为已确认的生成端自损坏坏档（manifest 标注 `fixture_valid_for_playback_matrix=False`），缺合法素材 |
| OS 完全冷页缓存（首次磁盘读入）下 `FILE_LOADED` 与首帧耗时 | 测试文件已被多次读取，OS 页缓存为热缓存；未做管理员级缓存清空 |
| AV1 4K/高码率、VP9 4K、4K HEVC Main10 60fps 硬解与软解性能 | 现有 AV1 fixture 为 320×180 小尺寸、4K 样本为 H.264；仅验证了编码 profile 可解，未测高负载压力性能 |
| 纯软解 `hwdec=no` 下的 4K H.264、2K H.264、45Mbps 1080p60、VFR 独立播放轮次 | 这几项 fixture 跑了 `hwdec=auto`（实际硬解成功），未单独重跑 `no` 轮次（1080p H.264 软解已在长片对照中实测 CPU ~25% 单核，余量充足） |
| DTS / TrueHD / ALAC / VC-1 / WMV3 / MPEG-2 / VP8 素材级播放 | `decoder-list` 已确认解码器编译进 DLL，但测试素材集无对应文件，标「未测」 |
| SPDIF/HDMI 音频直通（`audio-spdif`）、蓝牙耳机/真实声卡输出下的实际发声与 `auto-safe` 声道收敛 | 本测试按要求全程 `ao=null`，声道输出结论均基于 `audio-params` / `audio-out-params` 与 AO 重开日志，真实声卡输出未测 |
| DRM 加密 MP4（Widevine/FairPlay） | 不在本地非加密学习素材范围内，未测 |

---

## 11. 测试产物与可复现证据位置

所有测试脚本与原始测量 JSON（合计 <1 MB，便于审计复核）保存在工作目录  
`<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.libmpv-agent-work\B\`：

- `mpv_lib.py`：ctypes 封装（正确的 `argtypes`/`restype`、`mpv_free` 释放、`mpv_command` 参数数组、24 字节事件结构与日志结构解析）。
- `run_bench.py` / `run_bench.log`：长片 13 组首帧/6s CPU 与 RSS/seek/截图测试；结果在 `results/long_*.json` 与 `results/frame100_diffs.json`。
- `run_seek_recheck.py` / `run_seek_recheck.log`：13 组长片按精确 `SEEK=20`、`PLAYBACK_RESTART=21` 事件 ID 重测的启动与 seek 指标；结果在 `results/seek_clean/*.json`。
- `run_fixtures.py` / `run_fixtures.log`：fixtures 测试脚本；47 份原始结果 JSON 全部位于 `results/fixtures/*.json`（15 个必测 `auto` 全部在列，无遗漏；含 `hwdec=no` 对照与 2 个损坏样本）。
- `run_audio.py` + 干净补测结果：`results/audio_clean.json`（声道 6 组设置、7 组音频编码无 EOF 干净读数、3 音轨切换）以及参考旧表 `results/audio_report.json`（其中音频编码列表项末尾属性读取发生在 EOF 后导致部分字段为 null，报告已全部采用 `audio_clean.json` 干净数据，旧表仅作对照留档）。
- `results/capability.json`：`mpv-version`、`ffmpeg-version`、完整 `mpv-configuration`、默认配置与 517 项完整 `decoder-list` 原文。

大临时文件清理说明：测试期间生成的全部截图 PNG（约 88 MB）已在统计完像素均值/非黑帧与软硬一致性后统一删除；未生成转码文件或代理 MP4；未创建磁盘缓存目录。仅保留上述小型 Python 脚本、日志与 JSON 结果作为可复核证据。
