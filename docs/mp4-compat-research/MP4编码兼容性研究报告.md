# MP4 编码兼容性研究报告（子代理 B）

- **专题**：English Shadow「MP4 多编码兼容性与媒体播放引擎优化」—— MP4 容器与编码、属性维度、本机 FFmpeg 构建与 Windows WebView2 兼容边界
- **项目基线**：English Shadow v1.0.5（项目根 `<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow`）
- **研究日期**：2026-12-25
- **归属与边界声明**：本文件仅由子代理 B 撰写；研究期间未修改任何业务源码、`Cargo.toml`、`package.json`、schemas、安装脚本或其他代理的报告/脚本，未执行 git commit/tag，未安装/卸载软件，未修改 `%LOCALAPPDATA%\EnglishShadow` 用户数据或模型，未启动任何 GUI 应用。临时测试媒体写入 `%TEMP%\es_agent_b_1798211404_21503\`，完成后已删除全部 96 个临时音视频文件（释放 46.56 MiB），仅保留 44.6 KiB 的 `.log`/`.py` 小型辅助脚本与日志。

### 证据等级标注约定（全文严格遵守）

| 标记 | 含义 |
|---|---|
| **【实测-CLI】** | 本代理使用本机 `.toolchain/ffmpeg/ffmpeg.exe` / `ffprobe.exe`（含输出文件 SHA-256 核对）通过命令行实际编码、封装、探测、解封装、解码，或自写 Python 二进制 MP4 box 解析得到的直接结果。 |
| **【实测-系统】** | 本机注册表只读读取、PowerShell `Get-AppxPackage`（当前用户）、`Get-CimInstance`（Win32_OperatingSystem / Win32_VideoController）、系统目录 `ls` 查询得到的直接结果。 |
| **【代码只读核实】** | 只读打开项目源码文件核实的逻辑（未修改）。 |
| **【交叉引用】** | 引用并行代理工作区报告或代码注释中的 E2E 观察，非本代理独立复测，出处已注明。 |
| **【理论/待 E2E】** | **理论/文档判断，待桌面 E2E 验证**。本研究阶段按边界未启动 WebView2 GUI 实测播放；所有 WebView2 HTMLVideoElement 实际播放结论（包括测试矩阵中的「预期原生可播 / 预期需代理 / 边缘待实测」）均属此类，不得当作已实测结论。 |

---

## 0. 核心结论速览

1. 项目当前原生播放链路是 `<video>` + `convertFileSrc()`（Tauri `assetProtocol`）直接播放原 MP4；后端 `src-tauri/src/media.rs` 用 ffprobe 探测，但仅取**第一条音频流**的 codec/采样率/声道数、`format.duration`、`width/height`（未按旋转交换）、`avg_frame_rate`（优先于 `r_frame_rate`）。【代码只读核实】
2. 随应用分发的 FFmpeg 是 **2018 年 12 月 `N-92722-gf22fcd4483`** 构建（x264 core 157、x265 2.9、libaom 实验性 AV1）。已安装正式版目录 `AppData\Local\Programs\EnglishShadow\ffmpeg\` 与该工具链 **SHA-256 完全一致**；`src-tauri/target/release/ffmpeg/` **不存在**（开发/构建时 `media.rs` 逐级向上回退到 `.toolchain/ffmpeg`）。【实测-CLI / 实测-系统】
3. **本机未安装 Microsoft Store「HEVC Video Extensions」**（`Get-AppxPackage *HEVC*` 为空），System32 无 `mfh265dec.dll`，CLSID 中无 Microsoft HEVC Decoder MFT；但已安装 **AV1 Video Extension 2.0.35.0**、**VP9 Video Extensions 1.2.48.0**、**WebMediaExtensions 2.1.51.0**（manifest 只覆盖 Ogg Vorbis/Theora，非 HEVC/Opus-in-MP4）、**Dolby Digital Plus Decoder OEM 1.2.591.0**（E-AC-3 解码）。CPU 端 AMD Radeon 780M 驱动 DXVA2/D3D11VA 支持 HEVC Main/Main10 纯硬件解码，但不代表 WebView2 `<video>` 一定调用到（理论/待 E2E）。【实测-系统 / 理论/待 E2E】
4. **H.264 8-bit `yuv420p`（Baseline/Main/High，`avc1`）+ AAC-LC（`mp4a`）+ faststart** 是 WebView2 上唯一高置信度的通用原生可播组合（理论/待 E2E）；其它编码/像素格式应按「原生实测探测（真实出帧 + seek 验证）失败再转代理」策略处理，不能靠扩展名或 `canPlayType()` 单独判定。
5. **本 2018 FFmpeg 不能用来制作 HE-AAC v1/v2 测试片**：未编译 `libfdk_aac`，原生 `aac` 编码器 `-profile:a aac_he / aac_he_v2` 虽退出码 0，但写入的 ASC（`29 90 56 e5 00` / `e9 90 56 e5 00`）产生损坏配置，**它自己的 ffprobe/解码器也无法打开音频**（`Audio object type SBR+21 is not implemented`、`0 channels`、伪 `96000 Hz`）。【实测-CLI】
6. **Opus 与 FLAC 写入 `.mp4` 在本构建中均为 experimental**：不加 `-strict -2` 直接报 `Experimental feature` 拒绝封装；`libopus` 编码只接受 8/12/16/24/48 kHz 输入采样率，44.1 kHz 直接报错，必须显式 `-ar 48000` 重采样。Opus 默认 sample entry tag 为**大写 `Opus`**（`dOps` 配置盒），也实测可用 `-tag:a opus` 写成小写。【实测-CLI】
7. **PCM（s16le/s24le）与 ALAC 在本构建中无法封装进 `mp4` muxer**（报 `Could not find tag for codec ... not currently supported in container`，加 `-strict -2`、`-tag:a sowt/twos/ipcm` 均无效）；改用 `-f mov` 可写出 `.mp4` 扩展名、内部 `ftyp` 实测 `major_brand="qt  "`、`compatible_brands="qt  "`（顶层含 QuickTime `wide` 原子）、音频 tag 为 `sowt` 的 PCM 文件——**扩展名 `.mp4` 不等于内部是标准 MP4 编码布局**。【实测-CLI】
8. **HEVC 默认 tag 是 `hev1` 而非 `hvc1`**（需显式 `-tag:v hvc1`）。HDR10 下 `color_primaries/color_transfer/color_space` 可由码流 VUI 被 ffprobe 读到，`+write_colr` 可写出 `colr(nclx)` 原子（BT.2020 primaries `0009`、PQ `0010` / HLG `0012`、matrix `0009`），但 **2018 muxer 完全不写 `mdcv`（Mastering Display）与 `clli`（Content Light Level）容器原子**；HDR10 的 mastering display / max-cll 只以带内 SEI 存在，解码单帧时才在 frame side_data 中出现。x265 开 HDR 还会自动打开 `repeat-headers`（即使 tag 为 `hvc1`）。【实测-CLI】
9. **`-preset ultrafast` 会把 libx264 强制成 Constrained Baseline**（即使指定 `-profile:v main/high`，实测 `profile=Constrained Baseline`、`has_b_frames=0`）；做测试矩阵或代理转码若需 High profile + B 帧，应使用 `-preset veryfast`（或更慢）并显式 `-profile:v`。【实测-CLI】
10. **edit list / `start_time` 对时间轴的影响显著且可复现**（详见 5.10）：禁用 edit list 后 3.0s B 帧视频出现 `stream.start_time=0.066667s`、`format.duration=3.066667s`；音频偏移 `+0.35s` 生成带 `media_time=-1` 空编辑（dwell）的 2 段 `elst`，`format.duration` 变 `3.349229s`；`-i in.mp4 -ss 1.2 -t 2.0 -c copy`（输出侧 `-ss` 流复制）生成首段 800ms 空编辑，`stream.start_time=0.8s`、`format.duration=1.267s`、`elst` 时长之和 2.067s 三者互不一致。【实测-CLI】
11. **对时间映射模型的直接警示**：工作区新增 `src/modules/mediaTimeMap.ts`【代码只读核实】采用「锚点平移 + 按代理/项目时长比例 scale 修正漂移」的仿射映射。若源片存在 `-use_editlist 0` 或 `-ss` 流复制产生的固定 66.7ms / 800ms 起始偏移，用 `duration` 比值求 `scale` 会把固定偏移错误摊成整片速率拉伸（例如 66.7ms/3000ms 会让 2 小时影片累计漂移到分钟级）；**固定偏移只能用纯平移（offset）消除，绝不能用比例 scale 吸收**。【实测-CLI + 分析】

---

## 1. 项目背景与当前媒体链路核实

### 1.1 指定背景文档阅读摘要

已阅读 `docs/English Shadow 外部字幕导入功能开发报告.md` 前 100 行与第 11 节：
- 前 100 行确认当前交付版本 **v1.0.5**（2026-12-25），外部字幕导入已接入字幕系统、多轨体系与 `<video>` 播放时间轴（字幕轨 `offsetMs` ±1 小时校准，`parsed/current` 元数据与原文件分离持久化）。
- 第 11 节已知限制主要涉及字幕版式与**时间校准维度**：当前支持字幕整体平移（`offsetMs`），不支持速率缩放（rate）与平移的复合校准，也不支持自动互相关对齐；另外提及时基/帧率漂移（23.976fps vs 25fps 累计漂移）仍是已知课题。
- 结合本专题：如果视频源文件或兼容代理的 `start_time` / `duration` 因封装差异发生变化，字幕偏移会被动地承受偏差；因此**代理输出必须与项目时间轴（项目起点 = 原片有效时间起点）保持可证明的一一对应**，不能靠字幕偏移去掩盖代理时间轴偏差。

### 1.2 当前播放与探测链路（只读核实，未修改）

| 位置 | 只读核实内容 | 对本专题的影响 |
|---|---|---|
| `src-tauri/tauri.conf.json` | `"assetProtocol": { "enable": true, "scope": [] }` | 源视频通过 Tauri asset 协议（WebView2 下 `http://asset.localhost/...`）提供给 `<video>`。 |
| `src/store.ts`、`src/components/VideoPlayer.tsx` | 使用 `convertFileSrc(absolute)` 设置 `<video>`；切换/删除项目前先卸载 `<video>` 释放 Windows 文件句柄 | 播放完全依赖 WebView2 内建媒体管线（Chromium demuxer + MF/FFmpeg 解码路径）。 |
| `src-tauri/src/media.rs:19-52` | `resolve_tool` 顺序：`ES_FFMPEG_DIR` → 可执行文件逐级向上的 `ffmpeg/` → `ffmpeg.exe` → `.toolchain/ffmpeg/`（最多上溯 6 层） | 开发态 `target/release/english-shadow.exe` 向上找到工作区 `.toolchain/ffmpeg`；安装态用 `Programs\EnglishShadow\ffmpeg\`（二者已验证同哈希）。 |
| `src-tauri/src/media.rs:87-93, 108-183` | ffprobe 参数固定为 `-v error -print_format json -show_format -show_streams`；`duration_sec` 取 `format.duration`（回退视频流 `duration`）；`audio` 用 `.find(codec_type=="audio")` 取**第一条**音频流；`width/height` 直接读流字段；`fps` 取 `avg_frame_rate` 再回退 `r_frame_rate` | 多音轨 default 在第二条时，`audio_codec/channels` 与 `<video>` 实际播放音轨不一致；非零 `start_time` 时 `format.duration` 可能包含起始空档；VFR 时 `fps` 只是均值；旋转时宽高不含方向。 |
| `src/modules/audioEngine.ts`（注释与逻辑摘要） | 分离模式下 `<video>` 始终 `muted=true`，由背景/人声/录音 `<audio>` 轨播放 | 若未来支持多音轨原声切换，WebView2 `<video>` 无标准 `audioTracks` 切换能力（见 5.8），需预混/转封装或独立 `<audio>` 解码路径。 |

**并行代理工作区文件交叉参考（只读，未修改）**：研究过程中工作区出现了 `src/modules/nativePlaybackProbe.ts`、`src/modules/mediaCompatModel.ts`、`src/modules/mediaTimeMap.ts` 以及 `docs/mp4-compat-research/播放器架构审查报告.md`（子代理 A）。其中：
- `nativePlaybackProbe.ts` 注释写明其已在工作区验证的判据：① `loadedmetadata` 无 `video.error` 且 `videoWidth>0 && videoHeight>0`；② `muted play` 后 `getVideoPlaybackQuality().totalVideoFrames` / `requestVideoFrameCallback` 有真实新帧且 `currentTime` 前进；③ 中段 `seek` 后仍能出新帧。其注释还记录了一项工作区观察：**「HEVC Main10 不支持时 Chromium 会只解出音轨，触发 `loadedmetadata` 且 duration 正常但宽高为 0」**【交叉引用，非本代理独立 GUI 实测】。
- `播放器架构审查报告.md` 报告 Tauri asset 协议支持 Range（单次响应约截断至 ~1000 KiB），对非 faststart（`moov` 在尾部）大文件需要尾部 Range 拉取，实测能播放但首开/seek 元数据往返更多【交叉引用】。
- 本报告对 WebView2 的预期矩阵**不把这些交叉引用当成本代理实测结论**，凡涉及浏览器端行为的预期均明确标为「理论/待 E2E」，留待桌面 E2E 统一验证。

---

## 2. 当前 FFmpeg 构建实测与 2018 版本限制

### 2.1 版本、配置与文件哈希核对【实测-CLI】

执行命令：
```bash
<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.toolchain\ffmpeg\ffmpeg.exe -version
sha256sum ffmpeg.exe ffprobe.exe
```

输出关键字段：
- `ffmpeg version N-92722-gf22fcd4483 Copyright (c) 2000-2018 the FFmpeg developers`
- `built with gcc 8.2.1 (GCC) 20181201`
- `configuration: --enable-gpl --enable-version3 --enable-sdl2 --enable-fontconfig --enable-gnutls --enable-iconv --enable-libass --enable-libbluray --enable-libfreetype --enable-libmp3lame --enable-libopencore-amrnb --enable-libopencore-amrwb --enable-libopenjpeg --enable-libopus --enable-libshine --enable-libsnappy --enable-libsoxr --enable-libtheora --enable-libtwolame --enable-libvpx --enable-libwavpack --enable-libwebp --enable-libx264 --enable-libx265 --enable-libxml2 --enable-libzimg --enable-lzma --enable-zlib --enable-gmp --enable-libvidstab --enable-libvorbis --enable-libvo-amrwbenc --enable-libmysofa --enable-libspeex --enable-libxvid --enable-libaom --enable-libmfx --enable-amf --enable-ffnvcodec --enable-cuvid --enable-d3d11va --enable-nvenc --enable-nvdec --enable-dxva2 --enable-avisynth --enable-libopenmpt`
- 库版本：`libavutil 56.24.101`、`libavcodec 58.42.102`、`libavformat 58.24.101`、`libavfilter 7.46.101`、`libswscale 5.4.100`、`libswresample 3.4.100`、`libpostproc 55.4.100`。

**三处二进制 SHA-256 比对结果**：

| 路径 | 存在性 | `ffmpeg.exe` SHA-256 | `ffprobe.exe` SHA-256 |
|---|---|---|---|
| `.toolchain/ffmpeg/` | 存在 | `c8abc49e7be62dde8e12972af373959e0076a7b8dc8040eb45978e0608f8781e` | `f28c4751e7367205267025aaf0fcfc921e34d9b7edaa46bd9c8abaf367fc9051` |
| `english-shadow/src-tauri/target/release/ffmpeg/` | **不存在**（目录 `target/release/` 下只有 `english-shadow.exe` 等，无 `ffmpeg/` 子目录） | — | — |
| `<USERPROFILE>\AppData\Local\Programs\EnglishShadow\ffmpeg\`（已安装正式版，仅只读哈希核对） | 存在 | `c8abc49e...`（与 `.toolchain` 完全相同） | `f28c4751...`（与 `.toolchain` 完全相同） |

结论：当前所有开发态与安装态调用的 FFmpeg/FFprobe 都是**同一个 2018 N-92722 构建**，不存在「正式包用了新版 FFmpeg」的误差。

### 2.2 相关解码器、编码器与硬件加速实测清单【实测-CLI】

执行 `ffmpeg -decoders`、`-encoders`、`-hwaccels`、`-h encoder=...`：

**硬件加速方法（`-hwaccels`）**：`cuda`、`dxva2`、`qsv`、`d3d11va`、`qsv`（重复列出）、`cuvid`。注：列表列出某方法只代表编译进支持代码，本机无 NVIDIA/Intel GPU，实测仅 AMD 可用（见 5.3）。

| 领域 | 解码器（本构建存在） | 编码器（本构建存在） | 缺失/注意事项（已核实） |
|---|---|---|---|
| H.264 | `h264`（原生）、`h264_qsv`、`h264_cuvid` | `libx264`、`libx264rgb`、`h264_amf`、`h264_nvenc`、`h264_qsv`、`nvenc_h264` | `libx264` 默认非 ultrafast 时可产 BP/MP/High/High10/High422/High444；`-preset ultrafast` 覆盖 profile 为 Constrained Baseline。`h264_amf` 本机实测可编码。 |
| H.265 / HEVC | `hevc`（原生，支持 dxva2/d3d11va/cuda hwaccel）、`hevc_qsv`、`hevc_cuvid` | `libx265`、`hevc_amf`、`hevc_nvenc`、`hevc_qsv` | `libx265` 2.9 支持 `yuv420p/yuv422p/yuv444p` 与 `yuv420p10le/yuv422p10le/yuv444p10le`（含 8bit+10bit 库切换）。HEVC 硬编 `hevc_amf` 本机实测可编码。 |
| AV1 | `libaom-av1`（软解，列表中仅见此项 AV1 解码器） | `libaom-av1`（标记 **`exp` 实验性**，需 `-strict -2`） | **无 `dav1d` 解码器**（2018 原生解码器走 libaom，软解速度远逊于现代 dav1d）；**无 `libsvtav1`** 编码器。`libaom-av1` 支持 `yuv420p/yuv422p/yuv444p` 及对应 10le/12le。 |
| MPEG-4 Part 2 | `mpeg4`、`mpeg4_cuvid`、`msmpeg4v1/v2/msmpeg4` | `mpeg4`、`libxvid`、`msmpeg4v2/msmpeg4` | `-c:v mpeg4 -profile:v sp/asp` 字符串解析**报错**（`Unable to parse option value "sp"`）；实测改用数字 `-profile:v 0`（Simple Profile）与 `-profile:v 15`（Advanced Simple Profile）成功；原生 `mpeg4` 编码器只支持 `yuv420p`。`libxvid` 亦可编码 ASP。 |
| VP9 / VP8 | `vp9`、`libvpx-vp9`、`vp9_cuvid`（及 `vp8`） | `libvpx-vp9` | VP9 Profile 0/1/2/3 在本构建均可编码并封装进 `.mp4`（tag `vp09`）。 |
| AAC | `aac`、`aac_fixed`、`aac_latm`（二进制内含 `HE-AAC`/`Parametric Stereo`/`aac_he_v2` 解码侧字符串） | `aac`（原生，仅 AAC-LC 可用；见下） | **无 `libfdk_aac`**（`libfdk_aac` 字符串计数 0）；原生 `aac` 编码器 HE-AAC profile 实测生成**自损坏档**。 |
| MP3 | `mp3float` / `mp3`（codec `mp3`） | `libmp3lame`、`libshine` | `.mp4` 中默认写 `mp4a` sample entry + `esds` OTI `0x6B`（非 `.mp3` tag）。 |
| AC-3 / E-AC-3 | `ac3` / `eac3`（原生） | `ac3`（`ac3`/`ac3_fixed`）/ `eac3`（原生） | 原生编码可用且可直接封装进 `.mp4`（tag `ac-3` / `ec-3`）。 |
| Opus | `opus`（原生）与 `libopus` | `libopus`（稳定标记）；原生 `opus`（**`exp` 实验性**，需 `-strict -2`） | 封装进 `.mp4` 一律需 `-strict -2`（muxer 级 experimental 限制）；`libopus` 输入采样率仅支持 8/12/16/24/48 kHz。 |
| FLAC | `flac` | `flac` | 封装进 `.mp4` 需 `-strict -2`（muxer experimental）；tag `fLaC` + `dfLa`。 |
| PCM | `pcm_s16le/s24le`（及 `be`/planar 等全套） | `pcm_s16le/pcm_s24le`（编码器存在） | **编码器存在 ≠ 能装进 MP4**：`.mp4` muxer 直接拒绝（见 4.8）。 |
| 其它参考 | `alac`、`vorbis` 等解码器存在 | `alac`、`libvorbis` 编码器存在 | `alac` 在 `.m4a`（`ipod` muxer）可写，但在 `.mp4` muxer 下报 `Could not find tag`（2018 `mp4` muxer 标签表限制）。 |

### 2.3 2018 `N-92722` 对本任务的具体限制（实测验证汇总）

1. **AV1**：
   - 编码仅有 `libaom-av1`（2018 版 libaom，`General capabilities: delay exp threads`，所有调用必须 `-strict -2`），无 `libsvtav1`。
   - 解码仅有 `libaom-av1`（无 `dav1d`），4K AV1 软解 CPU 开销大。
   - `libaom-av1` 支持 `-level:v`：实测 `-level:v 4.0` 生成 `av1C` 中 `seq_level_idx = 8`（对应 AV1 Level 4.0）；不传 `-level:v` 时 640×360 默认给出 `seq_level_idx = 1`（Level 2.1）。
   - **MP4 内不存在 libaom / SVT-AV1 编码器 fourcc 标记**：实测 `libaom` 生成的 `av01` MP4 全文不含 `libaom` 字节，`codec_tag_string` 固定为 `av01`，`av1C` 描述 `seq_profile/seq_level_idx/tier/bit_depth`。SVT-AV1 编码的合法 AV1 也是同样的 `av01` + `av1C`；区分编码器来源不能靠容器 tag（如代码按 `codec_tag` 猜测编码器将误判）。
2. **HEVC 新特性**：
   - 原生 `hevc` 解码器在 2018 已能软解 Main、Main10 以及 Range Extensions `Main 4:2:2 10`（`ffprobe` profile 显示为泛称 **`Rext`**，而不是具体的 `Main 4:2:2 10` 名字；`pix_fmt=yuv422p10le` 才是精确判据）。实测上述流全帧解码 `-f null -` 均退出码 0 且无错误。
   - **libx265 不显式给 `-level:v` 时自动 level 可能偏低**（实测 640×360 默认 `hvcC.general_level_idc = 63` = Level 2.1，而非通用 4.0/5.x；`-level:v 5.1` 在 4K60 下 `level_idc=153` 是正确十进制 `30×5.1`）。
   - HDR10 静态元数据 `mdcv`/`clli` 容器盒不写；`write_colr` 在 `-movflags` 帮助中明确标注 `(Experimental, may be renamed or changed, do not use from scripts)`。
   - Dolby Vision（`dvh1`/`dvhe`）本构建无专门支持验证，属高风险黑屏/丢层格式，建议直接列入代理转码。
3. **音频封装**：
   - HE-AAC 编码不可用且坏档（见 4.2）。
   - Opus/FLAC in MP4 被标 experimental，自动化脚本若忘记 `-strict -2` 会 100% 失败，且失败前可能写出无 `moov` 的残破 `.mp4`（本研究多次观察到失败后残留文件 ffprobe 报 `moov atom not found`）——**代理流程必须使用临时文件 + 退出码非 0 或 `moov` 校验失败即删除重试**，绝不能把半成品当成可用代理。
4. **色彩转换与滤镜**：
   - `tonemap`、`zscale`、`colorspace` 滤镜**均已编译可用**（`--enable-libzimg` 生效），实测 `zscale + tonemap` 能把 HDR10 10-bit 正确转成 BT.709 8-bit `yuv420p`。
   - `libplacebo` 不存在（2018 无此滤镜）。

---

## 3. MP4 容器、视频编码与 `codec_tag` 实测研究

### 3.1 `.mp4` 扩展名、品牌（`ftyp`）与内部 `codec_tag` 的关系

**实测观察**：
- `.mp4` 扩展名让操作系统关联器、Tauri asset 协议 MIME 推断等把响应标为 `video/mp4`，并使 FFmpeg 默认选择 `mp4` muxer（相比 `mov`/`ipod` muxer 标签表更窄）。
- 2018 FFmpeg 输出的 `.mp4` 顶层原子顺序（默认非 faststart）为：`ftyp`(offset 0) → `free` → `mdat` → `moov`（在文件末尾）。例如 `t_hevc_l40_hvc1.mp4`（906,266 字节）：`ftyp(0,28)`、`free(28,8)`、`mdat(36,902657)`、`moov(902693,3573)`。
- `major_brand` 实测均为 **`isom`**，`compatible_brands` 为 `['isom','iso2','avc1','mp41']`（仅 H.264 多 `avc1`）；HEVC、AV1、VP9、MPEG-4 Part 2 实测 `compatible_brands` 都只是 `['isom','iso2','mp41']`，**没有** `hvc1`/`heic`/`av01`/`vp09` 品牌名。说明品牌名对这类非 Apple 播放器基本不起识别作用。
- 反证「扩展名决定一切」：用 `-f mov` 把 PCM 写进名为 `.mp4` 的文件（`t_pcm_mov_brand.mp4`），`ffprobe` 显示 `codec_tag_string=sowt`、顶层原子为 `ftyp` → `wide` → `mdat` → `moov`（QuickTime 布局而非 ISO MP4 的 `free`）。WebView2/Chromium 拿到 `video/mp4` 后仍由 demuxer 解析内部 sample entry tag（`avc1`/`hev1`/`hvc1`/`av01`/`mp4v`/`vp09` 等）决定走哪条解码器路径；**扩展名相同、tag 不同，解码器路径完全不同**。反过来把 `.mkv`/`.m4a` 改名为 `.mp4` 也只会变成容器解析错误。

### 3.2 H.264 / AVC（`avc1` 与 `avc3`）【实测-CLI】

生成参数（统一 `-preset veryfast`，避免 ultrafast 改 profile）与 `ffprobe` / `avcC` 实测结果：

| 测试目标 | 编码关键参数 | 实测 `profile` | `pix_fmt` | `codec_tag_string` | `avcC` 前 3 字节 hex（profile/compat/level） | `canPlayType` codecs 参数示例 |
|---|---|---|---|---|---|---|
| Constrained Baseline L3.0 | `-profile:v baseline -level:v 3.0 -pix_fmt yuv420p` | `Constrained Baseline` | `yuv420p` | `avc1` | `42 C0 1E` | `avc1.42C01E`（Baseline 8-bit `42001E`/`42E01F` 也常见） |
| Main L3.0 | `-profile:v main -level:v 3.0 -pix_fmt yuv420p` | `Main` | `yuv420p` | `avc1` | `4D 40 1E` | `avc1.4D401E`（Main L4.0 常见 `4D4028`） |
| High L3.0 | `-profile:v high -level:v 3.0 -pix_fmt yuv420p` | `High`（`has_b_frames=2`） | `yuv420p` | `avc1` | `64 00 1E` | `avc1.64001E`（High L4.1 `640028`、L4.2 `64002A`） |
| High 10 L3.0（10-bit 4:2:0） | `-profile:v high10 -pix_fmt yuv420p10le` | `High 10` | `yuv420p10le` | `avc1`（**仍是 avc1**） | `6E 00 1E`（profile_idc=110） | `avc1.6E001E` |
| High 4:2:2 L3.0 | `-profile:v high422 -pix_fmt yuv422p` | `High 4:2:2` | `yuv422p` | `avc1` | `7A 00 1E`（profile_idc=122） | `avc1.7A001E` |
| High 4:4:4 Predictive | `-profile:v high444 -pix_fmt yuv444p` | `High 4:4:4 Predictive` | `yuv444p` | `avc1` | profile_idc=244（`0xF4`） | `avc1.F4001E` |

要点：
1. **High 10 / High 4:2:2 / High 4:4:4 的 sample entry tag 仍然是 `avc1`**，光看 `codec_tag_string` 或 MIME `avc1...` 前缀无法排除 10-bit / 4:2:2！必须读 `profile` + `pix_fmt`（或 `avcC` 第 1 字节 profile_idc = 110/122/244）。
2. **`avc1` vs `avc3`**：
   - `avc1`（ISO/IEC 14496-15 AVC1）：SPS/PPS 放在 sample entry 的 `avcC` 盒内，码流内一般不重复 SPS/PPS（in-band 参数集规则）。
   - `avc3`：允许码流内带参数集/参数集更新（允许在不重发容器 `avcC` 的情况下换 SPS/PPS，常用于广播/拼接流）。实测 `-tag:v avc3` 成功写出 `codec_tag_string=avc3`，但 `avcC` 盒依然存在（48 字节，profile `42C01E`），文件仍能正常解封装。
   - 对 WebView2（理论/待 E2E）：Chromium `Mp4StreamParser` 与现代 Media Foundation 对 `avc1` 兼容性最好；`avc3` 部分旧版 Windows MF H.264 解码路径或较老 WebView 版本可能不识别（黑屏 `MEDIA_ERR_SRC_NOT_SUPPORTED` 或降级），代理归一化输出统一用 `avc1` 最稳。
3. **WebView2 H.264 兼容边界（理论/待 E2E）**：Windows 上 WebView2 对 H.264 播放主要依赖 Media Foundation H.264 解码器（本机确认 `Microsoft H264 Video Decoder MFT` `{62CE7E72-4C71-4D20-B15D-452831A87D9D}` 位于 `C:\Windows\System32\msmpeg2vdec.dll`）及 GPU DXVA 加速。MF H.264 标准支持 Baseline / Main / High（8-bit `yuv420p`，覆盖常规 Level 3.0–5.2）；**High 10（10-bit `yuv420p10le`）、High 4:2:2（`yuv422p`）、High 4:4:4（`yuv444p`）不在标准 MF H.264 解码器与消费级 GPU H.264 硬解支持范围内**。本机实测也印证 GPU 限制（见 5.3）：AMD 780M DXVA2/D3D11VA 解 H.264 High10 与 High 4:2:2 时均回退为 CPU 软解。因此这三类在 WebView2 上大概率无法原生解出画面（或 Chromium 内置 ffmpeg 软解兜底失败/极慢），应列为**预期需代理**或**边缘待实测**（理论/待 E2E）。

### 3.3 H.265 / HEVC（`hev1` / `hvc1`）与 HDR10/HLG 标签【实测-CLI】

| 测试目标 | 关键参数 | 实测 `profile` | `pix_fmt` | tag（默认/指定） | `hvcC` 实测字节 | 备注 |
|---|---|---|---|---|---|---|
| Main（默认 tag） | `-c:v libx265 -profile:v main`（不指定 tag） | `Main` | `yuv420p` | **`hev1`** | `profile_idc=1`, compat `60000000`, 未指定 `-level:v` 时 `level_idc=63`（Level 2.1） | 2018 mov muxer 默认写 `hev1` |
| Main（指定 hvc1） | 加 `-tag:v hvc1` | `Main` | `yuv420p` | `hvc1` | 同上（`hvcC` 字节完全相同） | 显式 level 4.0 后 `level_idc=120` |
| Main 10 | `-profile:v main10 -pix_fmt yuv420p10le -tag:v hvc1` | `Main 10` | `yuv420p10le` | `hvc1` | `profile_idc=2`, compat `20000000` | 10-bit 4:2:0 |
| Main 4:2:2 10（Range Extensions） | `-profile:v main422-10 -pix_fmt yuv422p10le` | **`Rext`**（泛称） | `yuv422p10le` | `hev1`（本测试未加 tag） | — | 2018 原生 `hevc` 解码器可软解；GPU DXVA2/D3D11VA 均回退软解 |
| HDR10（BT.2020 + PQ） | `-pix_fmt yuv420p10le -color_primaries bt2020 -color_trc smpte2084 -colorspace bt2020nc -x265-params "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,50):max-cll=1000,400"` | `Main 10` | `yuv420p10le` | `hvc1` | `profile_idc=2`；不加 `-movflags +write_colr` 时**无 `colr` 原子** | ffprobe 流字段：`color_space=bt2020nc`, `color_transfer=smpte2084`, `color_primaries=bt2020`（来自码流 VUI）；`side_data_list` 在流级 `show_streams` 为空 |
| HDR10 + `+write_colr`（4K60 L5.1） | 同上 + `-level:v 5.1 -movflags +write_colr` | `Main 10` | `yuv420p10le` | `hvc1` | `level_idc=153`（Level 5.1）；`colr` 原子存在 | `colr` payload：`type=nclx`，primaries `0009`（bt2020）、transfer `0010`（smpte2084 PQ）、matrix `0009`（bt2020nc）、full_range `00`；仍**无 `mdcv`、无 `clli` 盒** |
| HLG（BT.2020 + HLG） | `-color_primaries bt2020 -color_trc arib-std-b67 -colorspace bt2020nc -movflags +write_colr` | `Main 10` | `yuv420p10le` | `hvc1` | `colr` `nclx` primaries `0009`、transfer **`0012`**（`0x12`=18 `arib-std-b67`）、matrix `0009` | ffprobe 流字段 `color_transfer=arib-std-b67` |

**HDR 带内 SEI 与容器盒的精确区分**【实测-CLI】：
用 `ffprobe -show_frames -read_intervals "%+#2"` 读取 `t_hevc_hdr10_4k60_l51.mp4` 解码后的前两帧，帧 `side_data_list` 中确实包含：
- `Mastering display metadata`：`red_x=34000/50000` 等色域坐标、`min_luminance=50/10000`（0.005 nit）、`max_luminance=10000000/10000`（1000 nit）；
- `Content light level metadata`：`max_content=1000`、`max_average=400`。

即：** mastering/clli 信息在码流 SEI 里完整存在且可解码读出，但不在 MP4 `moov` 里**。同时 x265 日志打印 `[warning]: Turning on repeat-headers for HDR compatibility`（即使输出 tag 是 `hvc1`，码流内也会重复 VPS/SPS/PPS）。

**对 WebView2 的影响（理论/待 E2E）**：
- HEVC 在 Chromium/WebView2 属于**平台依赖编解码器**（开源 Chromium 不带 HEVC 专利解码授权）。在 Windows 上 HTMLVideoElement 播 HEVC 主要依赖系统 HEVC 解码能力（Store「HEVC Video Extensions」或 OEM 预装的 HEVC MFT，以及 Chromium 允许走的硬件解码路径）。
- 本机**没有安装 Store HEVC 扩展、System32 没有 `mfh265dec.dll`、CLSID 无 Microsoft HEVC Decoder MFT**【实测-系统】，尽管 AMD 驱动 DXVA2 能硬解 HEVC Main/Main10（见 5.3）。结合并行代理 `nativePlaybackProbe.ts` 注释中「HEVC Main10 只出音轨、宽高为 0」的观察【交叉引用】，本机 WebView2 对 HEVC Main/Main10/HDR10 的 `hev1`/`hvc1` **大概率无法正常出画面，应按「预期需代理」准备**，最终由桌面 E2E 确认（理论/待 E2E）。
- `hev1` vs `hvc1`：Chromium 新版 `Mp4StreamParser` 同时支持 `hev1` 和 `hvc1`（`hev1` 支持是 Chromium 较后期才完善的，旧版内核可能只认 `hvc1`）；若依赖 Media Foundation 管线，`hvc1`（参数集在 `hvcC`）通常更稳妥。但注意 HDR10 流 x265 强开 `repeat-headers` 时，`hvc1` 流里也会带内联参数集，个别严格解码器可能告警。
- 4:2:2 10-bit（`Rext`）和 4:4:4 即使系统有 HEVC 扩展，主流消费级硬解与浏览器管线也不支持，属于**预期需代理**（理论/待 E2E）。

### 3.4 AV1（`av01`）【实测-CLI】

| 测试 | 参数 | 实测 `profile` | `pix_fmt` | `codec_tag_string` | `av1C` 解析结果 | 本构建软解 |
|---|---|---|---|---|---|---|
| Main 8-bit（默认 level） | `-c:v libaom-av1 -strict -2 -cpu-used 8 -profile:v 0 -pix_fmt yuv420p` | `Main` | `yuv420p` | `av01` | `seq_profile=0`, `seq_level_idx=1`（Level 2.1）, `tier=0(M)`, `bit_depth=8` | 全帧解码 OK |
| Main 10-bit 4:2:0 | `-profile:v 0 -pix_fmt yuv420p10le` | `Main`（AV1 Main profile 规范允许 4:2:0 下 8 或 10-bit） | `yuv420p10le` | `av01` | `seq_profile=0`, `seq_level_idx=1`, `tier=0`, `bit_depth=10`（`av1C` byte2 高 4 位 `0x4` vs 8-bit 的 `0x0`） | 全帧解码 OK |
| Profile 2（4:2:2 10-bit，Professional） | `-profile:v 2 -pix_fmt yuv422p10le` | `Professional` | `yuv422p10le` | `av01` | — | 全帧解码 OK |
| Main 8-bit 1080p 指定 L4.0 | `-level:v 4.0 -b:v 2M` | `Main` | `yuv420p` | `av01` | `av1C` hex `81 08 0c 00` -> `seq_level_idx=8`（Level 4.0）、`tier=0`、`bit_depth=8` | 未全帧测（可解同编码器） |

要点：
- AV1 三个 Profile：Profile 0 = Main（8/10-bit，4:2:0 或单色）；Profile 1 = High（8/10-bit，4:4:4）；Profile 2 = Professional（8/10/12-bit 4:2:2/4:4:4 等）。WebView2 通常只支持 AV1 Main 4:2:0（8-bit 为主，10-bit 视解码器配置），4:2:2/4:4:4/12-bit 基本不可原生播放（理论/待 E2E）。
- **libaom / SVT-AV1 标记**：两者输出都是 `av01` 盒，`av1C` 结构完全一致，**容器层无法区分是 libaom 还是 SVT-AV1 编码**（实测 `libaom` 文件中无 `libaom` 字样）。测试矩阵若需覆盖 SVT-AV1 编码流，只能用新版 FFmpeg（`-c:v libsvtav1`）生成不同 bitstream 特征（如 film grain、不同 tiling/CDEF 参数）的样本，再在探测端按统一 AV1 Main `pix_fmt`/位深判定，不要尝试识别编码器品牌。
- WebView2 对 AV1 的解码路径（理论/待 E2E）：Chromium 桌面通常内建 `dav1d` 开源软解器用于 WebM 与 MP4 中的 AV1，因此**即使不安装 Microsoft Store AV1 Video Extension，AV1 Main 8-bit MP4 也有较高概率原生可播**；本机额外已装 `Microsoft.AV1VideoExtension 2.0.35.0`（含 `av1decodermft_store.dll`），若 WebView2 走 Media Foundation/硬件加速路径则可硬解（780M 硬件支持 AV1 解码，系统里也有 AMD `AMDav1Encoder`）。但 AV1 Main 10-bit 在 8-bit 渲染/SDR 路径或部分硬解管线上可能退回不支持；建议 AV1 Main 8-bit 列入「预期原生可播（理论/待 E2E）」，AV1 10-bit 列入「边缘待实测（理论/待 E2E）」。

### 3.5 MPEG-4 Part 2（`mp4v`，ASP/SP）【实测-CLI】

- 实测成功生成：
  - SP：`-c:v mpeg4 -profile:v 0 -pix_fmt yuv420p -q:v 5` → `profile="Simple Profile"`、`codec_tag_string="mp4v"`（`0x7634706d`）。
  - ASP：`-c:v mpeg4 -profile:v 15 -pix_fmt yuv420p -q:v 5 -bf 2` → `profile="Advanced Simple Profile"`、`codec_tag_string="mp4v"`（`has_b_frames=1`）；`esds` OTI = **`0x20`**（MPEG-4 Visual Part 2）。
- 注意 `-c:v mpeg4` 不支持字符串 `-profile:v sp/asp`（报 `Unable to parse option value`），可用数字 `0`/`15`；若用 `-c:v libxvid` 则 profile 选项不同。
- **WebView2 兼容性（理论/待 E2E）**：Chromium 开源 MP4 管线对 `mp4v`（DivX/Xvid 类 MPEG-4 Visual）在 MP4 内基本不支持（Windows Media Foundation 桌面组件对 MPEG-4 Part 2 解码支持有限，且 Chromium `Mp4StreamParser` 默认不支持 `mp4v` video sample entry）。因此 `.mp4` 里装 `mp4v` 视频通常报不支持（`MEDIA_ERR_SRC_NOT_SUPPORTED`）或无声/黑屏，**预期需代理转 H.264**，优先级高（大量老课程/老片源是 `mp4v` + MP3/AAC）。

### 3.6 VP9 在 MP4 内（`vp09`）【实测-CLI】

| VP9 Profile | 生成参数 | 实测 `profile` / `pix_fmt` | tag | `vpcC` 实测字节与解析 |
|---|---|---|---|---|
| Profile 0（8-bit 4:2:0） | `-c:v libvpx-vp9 -profile:v 0 -pix_fmt yuv420p -b:v 1M` | `Profile 0` / `yuv420p` | `vp09` | hex `01 000000 00 15 82 02 02 00 00`：`profile=0`，`level=0x15=21`（VP9 Level 2.1），`bitDepth = byte6 >> 4 = 0x82>>4 = 8`（对比 10-bit 为 `0xa2>>4 = 10`） |
| Profile 1（8-bit 4:4:4；亦允许 4:2:2） | `-profile:v 1 -pix_fmt yuv444p` | `Profile 1` / `yuv444p` | `vp09` | `vp09` 封装成功，4:4:4 色度 |
| Profile 2（10-bit 4:2:0） | `-profile:v 2 -pix_fmt yuv420p10le` | `Profile 2` / `yuv420p10le` | `vp09` | `profile=2`，`byte6=0xa2`（bitDepth=10） |
| Profile 3（10-bit 4:2:2） | `-profile:v 3 -pix_fmt yuv422p10le` | `Profile 3` / `yuv422p10le` | `vp09` | `vp09` 封装成功，4:2:2 10-bit |

- 四种 Profile 在 2018 FFmpeg 中均可写出 `vp09` + `vpcC` 并被本构建软解通过（ffprobe `level` 字段显示 `-99`，因为 VP9 `vpcC.level` 是 10/20/21/40 这种编号，不是 H.264 `level_idc`）。
- **VP9 level 编号与 MIME 字符串的坑**：VP9 MIME `vp09.PP.LL.DD` 中 `PP` 为 profile（`00`/`01`/`02`/`03`）、`LL` 为 `vpcC.level` 的两位十进制值（VP9 Level 1.0=`10`、Level 2.0=`20`、Level 2.1=`21`、Level 4.0=`40`、Level 5.1=`51`），`DD` 为位深（`08`/`10`/`12`）。我们生成的 640×360 VP9 P0 码流 `vpcC.level=21`，对应 `vp09.00.21.08`；若写成常见的示例 `vp09.00.10.08`（Level 1.0）与实际 level 不符。同理 AV1 `av01.0.08M.08` 中 `08` 是 `seq_level_idx`（8=Level 4.0），与 VP9 的 `LL` 编码体系不同！
- **WebView2 对 MP4 内 VP9 的兼容性（理论/待 E2E）**：VP9 解码本身在 Windows 上由 Chromium 内建 `libvpx` 软解支持（本机也有 `MSVP9DEC.dll` 与 Store VP9 扩展 1.2.48.0），但 **VP9 最主流的封装是 WebM/MKV**；MP4 内 `vp09` 在 Chromium `Mp4StreamParser` 中理论支持（MSE/MP4 VP9 早已支持），在 HTML `<video src>` 直接加载本地 MP4 时仍需实测验证（可能走 FFmpeg demuxer 或内建 MP4 parser）。预期：VP9 Profile 0（8-bit 4:2:0）「边缘待实测/较可能原生可播」，VP9 Profile 1/2/3（4:4:4/4:4:4 系、10-bit）「预期需代理或边缘待实测」（均理论/待 E2E）。

---

## 4. 音频编码与轨道属性实测

### 4.1 测试总表（统一与 H.264 视频封装进 `.mp4`）【实测-CLI】

| 音频 | 生成参数 | 封装结果（2018 mp4 muxer） | 音频 `codec_tag_string` | 配置盒 / `esds` OTI | 备注 |
|---|---|---|---|---|---|
| AAC-LC 48k 立体声 | `-c:a aac -b:a 128k -ar 48000 -ac 2` | 成功 | `mp4a` | `esds` DecoderConfig OTI = `0x40`，ASC = `11 90`（obj=2, sr_idx=3 48k, ch=2） | `profile=LC`，`channel_layout=stereo` |
| AAC-LC 44.1k 单声道 | `-c:a aac -b:a 96k -ar 44100 -ac 1` | 成功 | `mp4a` | ASC obj=2, 44.1k | `channel_layout=mono`，`time_base=1/44100` |
| AAC-LC 48k 5.1 | `-c:a aac -b:a 384k -ar 48000 -ac 6 -channel_layout 5.1` | 成功 | `mp4a` | 同上（ch=6） | `channel_layout=5.1`，`channels=6` |
| HE-AAC v1（原生 `aac`） | `-c:a aac -profile:a aac_he -b:a 64k -ar 48000 -ac 2` | **退出码 0 但内容损坏** | `mp4a` | ASC = `29 90 56 e5 00`（obj=5 SBR 但码流是 LC） | ffprobe/ffmpeg 打开音频报错：`Audio object type SBR+21 is not implemented`、`0 channels`、伪 `96000 Hz`、`Could not open codec for input stream 1` |
| HE-AAC v2（原生 `aac`） | `-profile:a aac_he_v2` | **同上坏档** | `mp4a` | ASC = `e9 90 56 e5 00` | 同样解码失败 |
| MP3 48k / 44.1k | `-c:a libmp3lame -b:a 192k/128k` | 成功 | **`mp4a`**（不是 `.mp3`） | `esds` OTI = **`0x6B`**（`04 808080 0d 6b 15 ...`） | `codec_name=mp3`，`duration` 约 2.000s，`elst` 带 `media_time` priming 裁剪 |
| AC-3 48k 立体声 / 5.1 | `-c:a ac3 -b:a 192k` / `448k -ac 6 -channel_layout 5.1` | 成功 | `ac-3` | `ac-3` 盒 | 5.1 实测解码后 `channel_layout` 报 **`5.1(side)`**（非 `5.1`）；`duration=2.010000s`（1536 样本帧粒度补齐，比 2.0s 多 10ms） |
| E-AC-3 48k 立体声 / 5.1 | `-c:a eac3 -b:a 256k` / `640k -ac 6` | 成功 | `ec-3` | `ec-3`（`dec3`）盒 | 5.1 同样报 `channel_layout=5.1(side)`，`duration=2.010000s` |
| Opus `libopus`（不加 `-strict -2`） | `-c:a libopus -ar 48000` | **失败** | — | — | `opus in MP4 support is experimental, add '-strict -2'`；残留无 `moov` 坏文件 |
| Opus `libopus`（加 `-strict -2`） | `-c:a libopus -b:a 128k -ar 48000 -strict -2` | 成功 | **`Opus`**（大写 O） | **`dOps`** 盒（hex `00 0101 0038 0000 bb80 ...`） | `channel_layout=stereo`；5.1（`-ac 6 -channel_layout 5.1`）实测 `channel_layout=5.1` |
| Opus 44.1 kHz | `-c:a libopus -ar 44100` | **失败** | — | — | `Specified sample rate 44100 is not supported`（libopus 只接受 8/12/16/24/48 kHz 输入，不会自动重采样） |
| Opus `-tag:a opus`（小写） | `-c:a libopus -strict -2 -tag:a opus` | 成功 | `opus`（小写） | 同上 | tag 大小写可由封装参数改变 |
| Opus 原生 `opus` 编码器 | `-c:a opus -strict -2` | 成功 | `Opus` | `dOps` | 原生编码器本身也是 experimental |
| FLAC（不加 `-strict -2`） | `-c:a flac` | **失败** | — | — | `flac in MP4 support is experimental, add '-strict -2'` |
| FLAC（加 `-strict -2`） | `-c:a flac -strict -2` | 成功 | `fLaC` | `dfLa` 盒 | 可被本构建 ffprobe/ffmpeg 正常识别 |
| PCM `pcm_s16le` | `-c:a pcm_s16le` | **失败** | — | — | `Could not find tag for codec pcm_s16le ... not currently supported in container`；加 `-strict -2`、`-tag:a sowt`、`-tag:a ipcm` 均失败 |
| PCM `pcm_s24le` | `-c:a pcm_s24le` | **失败** | — | — | 同上 |
| PCM `sowt`（绕过 mp4 muxer） | `-f mov` 输出路径仍命名为 `.mp4` | 成功（QuickTime 布局） | `sowt` | `ftyp` + `wide` 原子 | 证明扩展名 `.mp4` 内部可为 MOV/PCM；浏览器 MP4 demuxer 大概率拒绝或异常（理论/待 E2E） |
| ALAC（附注） | `-c:a alac`（`.mp4` vs `.m4a`） | `.mp4` **失败**；`.m4a` 成功 | `.m4a` 中为 `alac` | `alac` 盒 | 2018 `mp4` muxer 标签表不含 `alac`，`ipod` muxer 含 |

### 4.2 为什么 2018 原生 `aac` 编码器生成的 HE-AAC 连自己都无法解码【实测-CLI + 二进制验证】

`esds` 原始 hex 对比（截取 DecoderConfig 部分）：
- AAC-LC（48k 立体声）：`04 808080 17 | 40 | 15 ... | 05 808080 05 | 11 90 56 e5 00`
  - OTI=`0x40`（AAC）；ASC `11 90`：`audioObjectType=2`（AAC-LC）、`sr_idx=3`（48000Hz）、`channelConfiguration=2`（立体声）；`56 e5` 段是 11-bit `syncExtensionType = 0x2B7`（隐式 SBR 扩展同步标记，后续为 extensionAudioObjectType）。
- 用 `-profile:a aac_he` 生成的文件：`05 ... 05 | 29 90 56 e5 00`：
  - 首字节 `0x29` 把 `audioObjectType` 改成了 `5`（SBR），但编码器实际输出的仍是 AAC-LC 帧（未编译 SBR 编码器），且随后显式/隐式字段组合非法，解码器解析出未实现的扩展类型，报 `Audio object type SBR+21 is not implemented` 并导致 `avformat_find_stream_info` 打开 codec 失败、通道数解析为 0。

**结论与建议**：
1. **本机 FFmpeg 无法生成有效 HE-AAC v1/v2 测试样本**。测试矩阵中 HE-AAC 用例的生成方式必须二选一：
   - 升级测试样本生成端 FFmpeg（使用新版原生 `libfdk_aac` 或新版支持 HE-AAC 的编码器；新版 FFmpeg 原生 `aac` 编码器在新版本中也仍未完整支持 HE-AAC 编码，最可靠仍是 `libfdk_aac` 或商业样本）；
   - 使用现成的合法 HE-AAC v1/v2 MP4 参考样本（如标准测试向量 / 运营商 DVB 样本 / 手机或 Apple 设备录制/导出的 HE-AAC 音轨）。
2. **解码侧**【理论/待 E2E】：2018 `aac` 解码器二进制内包含 `HE-AAC` 与 `Parametric Stereo` 解码模块（SBR/PS 解码存在），因此如果输入文件**本身是合法 HE-AAC**，FFmpeg/ASR 音频提取大概率能解码为 PCM；但 WebView2 `<video>` 对 HE-AAC v1（SBR）的支持在 Windows 上依赖 MF AAC 解码器与 Chromium AAC profile 检查（Chromium 历史上对 `mp4a` 中 HE-AAC 的 `AudioSpecificConfig` profile 判定严格，有时识别为不支持；HE-AAC v2（PS 参数立体声）更常被拒或下混异常）。统一建议：**遇到非 AAC-LC 的 `mp4a`（HE-AAC v1/v2）直接纳入代理转 AAC-LC 48kHz 立体声**，避免 `<video>` 无声或音画不同步（理论/待 E2E）。

### 4.3 各音频编码在 WebView2 `<video>` 的一般边界（理论/待 E2E，全部待桌面验证）

| 编码（MP4 内 tag） | Windows / WebView2 通常支持情况（理论/文档判断） | 本机有利/不利因素【实测-系统】 | 建议预期与处置 |
|---|---|---|---|
| AAC-LC（`mp4a`, OTI 0x40） | WebView2（Edge 内核，带专有编解码许可构建）支持 AAC-LC，Windows 上走 Media Foundation AAC 解码器（本机 System32 可见 `mfAACEnc.dll` AAC 编码器与 `MSAudDecMFT.dll`/`msmpeg2adec.dll` 音频解码 MFT 组件） | H.264 解码 MFT 与 AAC 基础组件齐全 | **预期原生可播**。多声道 5.1 若系统扬声器/渲染通道限制，浏览器通常内部下混立体声（需 E2E 验证 5.1 声道映射）。 |
| HE-AAC v1/v2（`mp4a`） | Chromium/WebView2 对 HE-AAC（尤其 v2 PS）支持不稳定或因 EDS/ASC 解析被拒 | 同上 | **边缘待实测偏需代理**；代理统一转 AAC-LC。 |
| MP3（`mp4a` OTI `0x6B` 或 `.mp3` tag） | MP3 解码开源且 Edge/WebView2 支持 MP3；但 **MP4 内 MP3 的 sample entry 形态**有 `mp4a`+OTI `0x6B` 与 `.mp3` 两种。Chromium `Mp4StreamParser` 对 `mp4a` 盒内非 AAC OTI 的支持曾有限制（部分路径只认 AAC OTI `0x40`，或要求 `.mp3` tag / 直接 FFmpeg demuxer） | 本 2018 构建统一产出 `mp4a` + OTI `0x6B` | **边缘待实测**：若代理原视频音轨本就是 MP3-in-MP4，且视频需转码，转 AAC-LC 一并消除风险；若仅音轨不兼容可用 `-c:v copy -c:a aac` 快速修音轨。 |
| AC-3（`ac-3`） | Edge/WebView2 在 Windows 上支持 AC-3 通常较好（Chromium 的 AC-3 支持在 `proprietary_codecs` 构建 + 平台解码器条件下开启，走 MF Dolby AC-3 解码器） | System32 有 `MSAudDecMFT.dll`，且安装了 `DolbyLaboratories.DolbyDigitalPlusDecoderOEM 1.2.591.0` 与 `DolbyAccess` | **边缘待实测（偏可播，但不得默认可播）**；5.1 `channel_layout=5.1(side)` 映射需核对。若失败转 AAC-LC 立体声。 |
| E-AC-3（`ec-3`） | Windows 10/11 + Dolby Digital Plus 解码包下，Edge/WebView2 对 `ec-3` 通常支持优于纯 Chromium | 本机已装 `DolbyDigitalPlusDecoderOEM 1.2.591.0`（明确的 E-AC-3 MFT 来源） | **边缘待实测（偏可播，仍需实测）**；不保证无 OEM Dolby 包的用户机器可播。 |
| Opus（`Opus` / `opus`） | Chromium 对 Opus 软解是内建开源支持的（WebM/Ogg 原生支持）；MP4 内 Opus 支持取决于 `Mp4StreamParser` 是否接受 `Opus`/`opus` fourcc 与 `dOps` 盒。历史上 Chromium 对 **小写 `opus` 与大写 `Opus` 的 fourcc 匹配存在过差异/版本差异**（ISOBMFF Opus 规范注册 fourcc 为大写 `Opus`，而部分 Chromium 代码早期只认小写 `opus` 或反之） | 本机系统也有 `MSOpusDecoder.dll` | **边缘待实测**（建议大写 `Opus` 与小写 `opus` 两种 tag 都放进测试矩阵）。若不可播，转 AAC-LC（比转成 Opus 兼容性高得多）。 |
| FLAC（`fLaC`） | Chromium 内建 FLAC 解码器（`<audio>` FLAC 支持已久），MP4 内 `fLaC` + `dfLa` 的解析支持较晚加入；MP4 muxer 本身非主流 | 本机 System32 有 `MSFlacDecoder.dll` | **边缘待实测（偏需代理）**。FLAC 无损体积大，作为视频内音轨少见；代理转 AAC-LC 192k（学习用途足够）或保留高质量 AAC 256k。 |
| PCM（`sowt`/`twos`/`ipcm`/`lpcm`） | WAV 内 PCM 浏览器支持，但 **MP4/MOV 内的 PCM fourcc**（`sowt`/`twos`/`lpcm`/`ipcm`）在 Chromium MP4 demuxer 中通常不支持（Chromium 音频解码虽含 PCM 解码器，容器侧常拒绝） | 本 2018 构建默认 `mp4` muxer 根本写不出，只会在 MOV 或外来 MP4 里出现 | **预期需代理**（转 AAC-LC）。 |

### 4.4 采样率、声道布局、码率、语言与 disposition【实测-CLI】

- **采样率**：AAC-LC 44.1k/48k 封装后 `sample_rate` 与 `time_base`（`1/44100`、`1/48000`）一致；Opus 在 MP4 中 `sample_rate` 与 `time_base` 固定为 `48000`/`1/48000`（Opus 规范强制 48k 时基），即使源是 44.1kHz 也必须重采样到 48k。
- **声道布局字段**：`channel_layout` 是 FFmpeg 逻辑布局字符串而非单纯声道数：
  - AAC-LC 5.1 → `channel_layout="5.1"`（6 声道）；
  - AC-3 / E-AC-3 指定 `-channel_layout 5.1` 编码后，ffprobe 解码读出却是 **`channel_layout="5.1(side)"`**（环绕声道位置从 rear 变为 side，这在 FFmpeg AC-3 解码器输出映射中是已知现象）；
  - 若源是 `5.1(side)`，转换/下混时若不核对布局，左右环绕声道位置在矩阵下混中可能有差别。**推荐音频代理直接 `-ac 2`（显式立体声）**，让 FFmpeg 用标准 downmix 矩阵统一处理 5.1 / 5.1(side) → stereo，避免前端/浏览器处理 6 声道布局。
- **码率**：实测 AAC-LC `-b:a 128k` 立体声流 `bit_rate≈87.5k`（lavfi 正弦波简单信号编码器 VBR 行为，测试高码率音频应用噪声源或音乐样本而非纯 sine，否则 `bit_rate` 远低于设定值）；AC-3/E-AC-3 为 CBR，实测 `bit_rate` 精确等于 `192000`/`448000`/`256000`/`640000`。
- **语言标签与 disposition**：
  - `-metadata:s:a:0 language=eng` 写入后 ffprobe `tags.language="eng"`（MP4 `mdhd` 用 ISO 639-2 三字母码，如 `eng`/`jpn`/`zho`/`und`，`zh` 两字母会被规范化为 `zho` 或保留视封装而定）；
  - 多音轨实测 1（`-disposition:a:0 default -disposition:a:1 0`）：第 1 音轨 `disposition.default=1, tags.language="eng"`，第 2 音轨 `default=0, language="jpn"`；
  - 多音轨实测 2（`-c:a:0 ac3 ... -disposition:a:0 0 -metadata:s:a:0 language=eng`，第 2 轨 `-c:a:1 aac -disposition:a:1 default -metadata:s:a:1 language=jpn`）：流 1 为 `ac3, default=0, lang=eng`，流 2 为 `aac, default=1, lang=jpn`。
  - **坑**：`media.rs` 用 `.find(codec_type=="audio")` 取流 1（本例 `ac3`），而 WebView2 `<video>` 播放时会优先选 `default` 音轨（本例流 2 `aac`），若 Chromium 对 `ac-3` 与 `aac` 支持不同，会出现「探测说音轨是 ac3/不支持，实际播的却是 aac」或反过来的错位。**多音轨兼容性判定与代理封装必须遍历 `allAudioStreams`（或 `streams.filter(codec_type==='audio')`），并明确选择 `disposition.default==1` 的音轨（无 default 时取第一条）做 `-map 0:<stream_index>`**。

---

## 5. 属性维度实测与影响分析

### 5.1 分辨率、Level 与帧率组合【实测-CLI】

| 分辨率档位 | 实测尺寸 | 帧率 | 编码与显式 level | `avcC` / `hvcC` 实测 `level_idc` | 说明与代理建议 |
|---|---|---|---|---|---|
| 720p | `1280x720`（AMF 编码测试） | 30 | `h264_amf` / `hevc_amf` | — | `h264_amf` 与 `hevc_amf` 在本机 AMD 780M 驱动上均实测可编码成功（可作高速代理备选，但 AMD AMF 输出兼容性与码控一致性建议先用 libx264 验证） |
| 1080p | `1920x1080` | 30 | libx264 High L4.0 / L4.1、libx265 Main L4.0 | H.264 `40`(0x28)/`41`(0x29)；HEVC `120` | H.264 1080p24/25/30 适配 Level 4.0/4.1；**1080p50/60 需 Level 4.2**（Level 4.1 最大 MB/s 245760，1080p30 为 244800 MB/s 已逼近上限） |
| 2K（QHD） | `2560x1440` | 30 | libx264 High `-level:v 5.0` | `50`（`0x32`） | QHD 30 超出 Level 4.2 宏块速率上限，Level 5.0 起；浏览器硬解通常支持，但码率/解码负载高于 1080p |
| 2K（DCI） | `2048x1080` | 24 | libx264 High `-level:v 4.1` | `41`（`0x29`），`time_base=1/12288` | DCI 2K 电影常见 24fps，宽度 2048 非 16 倍数对齐（2048 是 16 倍数；部分 2048×858 宽银幕 crop 尺寸需注意宏块对齐 `coded_width`） |
| 4K UHD | `3840x2160` | 60 | libx264 High `-level:v 5.2 -b:v 80M` | `52`（`0x34`） | **4K30 需 Level 5.1，4K60 需 Level 5.2**；4K60 H.264 Level 5.2 已超过部分老 GPU 硬解 profile level 上限（理论/待 E2E） |
| 4K HEVC Main10 | `3840x2160` | 60 | libx265 Main10 `-level:v 5.1` | `153`（`0x99`，HEVC Level 5.1 = `5.1×30`） | HEVC `level_idc = 30 × level`（4.0=120, 4.1=123, 5.0=150, 5.1=153, 5.2=156, 6.0=180），与 H.264 的 `level_idc = level×10`（4.0=40, 5.2=52）不同 |

**代理分辨率/帧率建议**：学习场景以看清字幕与口型为目标，代理默认**最长边 ≤1920（或 2560）并限制帧率 ≤30fps（源为 50/60fps 可降帧到 25/30，避免高帧率超 Level 与硬解带宽）**；若保留原分辨率，则按上表给足 H.264 `level`（1080p60 用 `4.2`、4K30 用 `5.1`、4K60 用 `5.2`），同时把 4K60 降帧到 4K30 或 1080p30 更省 CPU。

### 5.2 VFR（可变帧率）、时间基与 `fps`【实测-CLI】

构造测试：60fps 源 `testsrc2=rate=60:duration=4` 经不均匀 `select` 丢帧 + `-vsync vfr` 编码：
- 实测 `r_frame_rate = "60/1"`，`avg_frame_rate = "1600/39"`（≈ `41.0256 fps`），`time_base = "1/15360"`，`duration = "3.900000"`，`start_time = "0.000000"`。
- 帧 `pts_time` 间隔不均匀（有 `0.033333s` 与更大间隔混合），而 `duration_time`（单包 duration 字段）仍是平均 tick（示例首包 `0.016667s`），说明**不能靠单帧 `duration` 字段当固定帧间隔来逐帧步进**。
- `media.rs:163` 取 `avg_frame_rate` 优先：VFR 视频上报给前端的 `fps` 是均值 `41.03` 而非 `60`，前端若用 `1 / fps`（约 24.37ms）做「上一帧/下一帧」步进，在 VFR 上落点会偏离真实帧边界。
- 建议：① UI 的逐帧步进以 `<video>` 实际解码帧回调或关键 PTS 序列（MSE/转 CFR 代理）为准；② 对 VFR 视频生成 CFR 兼容代理（如 `-vf fps=30` 或保留原 VFR 但前端按 `video.currentTime` + `requestVideoFrameCallback` 对齐），若转 CFR 需注意**帧数/总时长是否改变**——单纯改帧间隔而不丢补帧会改变音画同步，正确做法是用 `fps=30` 滤镜重采样时间戳保持 `duration` 不变。

### 5.3 10-bit、4:2:0 / 4:2:2 / 4:4:4 与本机 GPU 硬解实测【实测-CLI】

用 `ffmpeg -hwaccel dxva2 -i ... -f null -`（及 `d3d11va`）解码，观察输出 `wrapped_avframe` 像素格式判断**真硬解还是静默回退 CPU 软解**（`-v error` 会隐藏回退警告，故同时查看输出像素格式）：

| 输入流（`pix_fmt`） | DXVA2 结果 | D3D11VA 结果 | 结论 |
|---|---|---|---|
| H.264 High 8-bit（`yuv420p`） | 输出 `nv12` → **硬件解码成功** | 输出 `nv12` → **硬件解码成功** | 780M 支持 H.264 8-bit 硬解 |
| HEVC Main 8-bit（`yuv420p`） | 输出 `nv12` → **硬件解码成功** | 输出 `nv12` → **硬件解码成功** | GPU 硬解可用，但浏览器 MF HEVC 解码器仍缺失（见 6.3） |
| HEVC Main 10（`yuv420p10le`） | 输出 **`p010le`** → **硬件解码成功（10-bit 表面）** | 输出 `p010le` → **硬件解码成功** | 780M 硬件支持 HEVC Main10 硬解 |
| VP9 Profile 0（`yuv420p`） | 报 `Failed setup for format dxva2_vld` → 输出 `yuv420p`（**回退软解**） | 输出 **`nv12`** → **D3D11VA 硬解成功** | 2018 `dxva2` hwaccel 接口对 VP9 初始化失败，但驱动经 `d3d11va` 可硬解 VP9 8-bit |
| VP9 Profile 2（`yuv420p10le`） | — | 输出 **`p010le`** → **D3D11VA 硬解成功** | 驱动 D3D11VA 支持 VP9 10-bit 硬解 |
| H.264 High 10（`yuv420p10le`） | 输出 `yuv420p10le`（**回退 CPU 软解**） | 输出 `yuv420p10le`（**回退软解**） | GPU H.264 引擎不支持 10-bit 4:2:0，只能软解 |
| H.264 High 4:2:2（`yuv422p`） | 输出 `yuv422p`（**回退 CPU 软解**） | — | 不支持硬解，4K 4:2:2 CPU 软解易卡顿 |
| HEVC Rext 4:2:2 10（`yuv422p10le`） | 输出 `yuv422p10le`（**回退 CPU 软解**） | — | 消费级 GPU 不支持 4:2:2 硬解 |

**对 WebView2 的意义（理论/待 E2E）**：即便 GPU 支持某格式的硬解（如 HEVC Main10），WebView2 的解码器选择器若因系统缺少对应 MF 解码器或 Chromium 平台限制而未走硬件解码，仍可能黑屏（本机 HEVC 即属此类）；反之 10-bit/4:2:2/4:4:4 回退到 CPU 软解时，1080p 4:4:4 或 4K 10-bit 软解在实时 `<video>` 播放中很容易掉帧，代理转 8-bit `yuv420p` 是稳妥方案。

### 5.4 高码率【实测-CLI】

- 生成 4K60 H.264 High L5.2 `-b:v 80M` 测试片：实测 `ffprobe` format `bit_rate = 100,069,776`（≈100.1 Mbps）、视频流 `bit_rate ≈ 100.06 Mbps`，1s 文件 12.5 MB。
- 高码率本身在编码层面合法，但对浏览器 `<video>` 经 Tauri `asset://` 协议加载有两层压力：① 单 Range 请求分块（交叉引用 Agent A：单次约 1000 KiB 截断）频繁往返；② 高码率 + 高 GOP 复杂度导致瞬时解码峰值和缓冲抖动。
- 代理码率建议：1080p 学习视频 CRF 20–23（或上限 `maxrate 12M bufsize 24M`）即可兼顾清晰度与解码流畅度；1080p60 可到 `maxrate 16M`；不建议代理保留 >50Mbps 码率。

### 5.5 旋转元数据（`rotate` display matrix 与宽高交换）【实测-CLI】

| 操作 | ffprobe `width`×`height` | ffprobe `side_data_list` | `tkhd` 实测 | 说明 |
|---|---|---|---|---|
| `-metadata:s:v:0 rotate=90` + `-c copy`（从 2560×1440 片源） | **`2560x1440`（不交换）** | 出现 `{"side_data_type": "Display Matrix", "rotation": 90}` | `tkhd` matrix 非对角（含 ±65536 项），`tkhd` 宽高字段仍为 `2560x1440` | **流复制 + `-metadata:s:v:0 rotate=90` 成功写入 display matrix** |
| `-metadata:s:v:0 rotate=270`（编码路径直接加） | `1920x1080` | **无 Display Matrix side_data** | matrix 仍为单位阵（`rot=0`） | **2018 编码路径下 `-metadata:s:v rotate` 未生效**！要造旋转测试片，用 `-c copy -metadata:s:v:0 rotate=N` 或先造好再 copy 改角度 |

- **宽高交换与 UI 风险（理论/待 E2E）**：MP4 中旋转存在 `tkhd` 变换矩阵里，编码画幅 `width/height` 不变。Chromium `<video>` 通常会应用 display matrix 并把 `videoWidth`/`videoHeight` 交换（如 `1440×2560`），但后端 `media.rs` 从 ffprobe 拿的 `width/height` 是未旋转的 `2560×1440`。若代理转码用滤镜把像素真正旋转（`transpose=1`/`2` 或 `-display_rotation` 新版语法）并清除旋转元数据，则输出像素宽高与显示宽高一致，UI 无需再处理旋转角——这是代理方案的最大优势之一。
- 若代理不重编码视频（仅 `-c:v copy` 修音轨），**必须保留或正确继承 display matrix**（`-c copy` 默认保留原流 side data/矩阵），并确保 `mediaCompatModel.ts` 的 `rotationDeg` 与前端渲染方向一致（工作区 `mediaCompatModel.ts` 已定义 `rotationDeg` 字段【代码只读核实】）。

### 5.6 `moov` 在末尾（非 faststart）vs `+faststart` 与渐进流/asset 加载【实测-CLI】

实测同一 HEVC 文件 `t_hevc_l40_hvc1.mp4` 直接编码 vs `-c copy -movflags +faststart` 重封装：

| 指标 | 默认（moov 在末尾） | `+faststart` 后 |
|---|---|---|
| 文件总大小 | 906,266 B | 906,194 B |
| 顶层原子顺序与偏移 | `ftyp(0,28)` → `free(28,8)` → `mdat(36,902657)` → **`moov(902693,3573)`** | **`ftyp(0,28)` → `moov(28,3501)`** → `free(3529,8)` → `mdat(3537,902657)` |
| `format.duration` / 流 `start_time` | `2.000000` / `0.000000` | `2.000000` / `0.000000`（内容不变） |

另实测 `-movflags +frag_keyframe+empty_moov` 生成的 fragmented MP4（fMP4）：`ftyp` 兼容品牌多 `iso6`，`moov` 位于文件头部（空壳 moov），媒体数据按 `moof+mdat` 分段存放，普通 `ffprobe` 可直接读取。

**对 WebView2 / Tauri asset 加载的影响**：
- 本地磁盘文件或支持完整 Range 的 asset 协议下，播放器通过向后 Range 请求读取文件尾部的 `moov` 即可初始化，因此 **`moov` 在末尾不是「不能播」的根因**（这一点与并行代理 A 在大文件上的实测结论一致【交叉引用】）。
- 但代价是：① 首开 `loadedmetadata` 前必须先发头部请求解析 `ftyp`、再跳尾部拉 `moov`，多一次或多次网络往返，若 Range 单次截断 ~1000 KiB 且 `moov` 很大（长视频/大量字幕轨/多音轨）还要多次续拉；② 播放中 seek 时索引在尾部、数据在中前部，增加跨区域随机读。
- **代理文件必须加 `-movflags +faststart`**，且由于 `+faststart` 是编码完成后第二遍移动 `moov`（需要额外磁盘空间与一次文件重写时间），应在临时文件完成后执行或直接在输出命令中带 `-movflags +faststart` 让 FFmpeg 自己收尾。若需要边转码边流式预览可用 fMP4（`empty_moov+frag_keyframe`），但普通 `<video src>` 播放本地文件**非 fragmented 的 faststart MP4 兼容性最好**。

### 5.7 多音频流【实测-CLI】与 5.8 无音频流【实测-CLI】

- **多音频流**：
  - 构造 `eng` AAC 默认轨 + `jpn` AAC 非默认轨（`a_multi_lang.mp4`）：`ffprobe` 显示流 1 `language=eng, disposition.default=1`，流 2 `language=jpn, disposition.default=0`（无 `default` 键，ffprobe JSON 中默认未开启的 flag 省略）。
  - 构造第 1 轨 `eng/ac3` 非默认 + 第 2 轨 `jpn/aac` 默认（`a_multi_default2nd.mp4`）：ffprobe 正确区分 `default=0`（ac3）与 `default=1`（aac）。
  - **WebView2 多音轨容器行为（理论/待 E2E）**：Chromium/Blink 的 HTML `<video>` 历史上**不实现 `video.audioTracks` API 与音轨切换 UI**（`audioTracks` 主要是 Safari/WebKit 支持），通常只播放容器中被标记为 default 的音轨（无 default 标记时播第一条音轨），其余音轨不解码或忽略。`HTMLMediaElement` 的 `audioTracks` 在非 Safari 环境为 `undefined`。
  - **项目侧应对建议**：① 默认保持 `<video>` 播放默认音轨即可覆盖 95% 场景；② 若产品要支持多音轨切换（如英语原声/日语配音/中配切换），不能依赖 `video.audioTracks`；应在选择某音轨后生成/选择对应的单音轨兼容代理（`-map 0:v:0 -map 0:<选中音频流index>`），或预混为独立 `<audio>` 流（复用 `audioEngine.ts` 多 `<audio>` 思路，但需保证解码成 PCM 后播放——浏览器不支持解码的编码仍须先经 FFmpeg 转成 WAV/PCM 或 AAC）；③ 探测端 `media.rs` 不能只看第一条音频流（见 1.2）。
- **无音频流**（`a_no_audio.mp4`，`-an`）：
  - 实测文件只有 1 条视频流，`format.duration=3.000000`，`audio_codec=None`（`media.rs` 的 `Option<String>` 为 `None`）。
  - `<video>` 播放纯视频 MP4 在 WebView2 上无音频兼容性问题（理论/待 E2E），但学习软件的人声/背景分离、ASR、录音跟读等功能若假定存在音频流，会在提取音频阶段报错（FFmpeg `-map 0:a` 找不到流）。
  - 建议：无音轨视频在播放层**不要**伪造音轨（避免无意义的代理转码），播放直接走原声静音；后端任务层做前置检查给出清晰提示「该视频无音频轨，仅可静音播放/观看」。代理层只对「视频需要代理但原片有音轨」的情况保留音轨转码；若原片无音轨，代理加 `-an` 即可。

### 5.9 复合维度：10-bit + 旋转 + 高码率 + 多音轨的典型真实样本

真实片源（如手机、相机、流媒体转封装）常叠加多项风险：`hvc1` Main10 + HDR10 + `rotate=90` + 双音轨（`ac-3` default 5.1 + `aac` 立体声）+ `moov` 在尾部 + AAC priming edit list。此时单独测每一项的结论不可简单相乘：
- 例如后端 `width/height` 是横向画幅，浏览器 DOM 宽高是纵向；`media.rs` 音轨信息取自 AC-3 流，浏览器实际播放的可能是 default 的 AAC 或反之；HDR10 色彩标签在转码代理时若只加 `-pix_fmt yuv420p` 而不做色域/传递函数转换，会出现 **SDR 下画面发灰、饱和度异常**（10-bit BT.2020 PQ 像素直接截断或错误矩阵转换到 8-bit BT.709）。

---

## 6. `edit list`（`elst`）、`start_time`、负 CTS 对时间轴的影响（重点实测）

### 6.1 `elst` 机制简述与实测二进制解析

MP4 中 `mdhd`/`stts`/`ctts` 定义采样在媒体时间轴上的位置，而轨道 `edts/elst` 定义「从媒体时间轴的哪一段以什么速率映射到影片时间轴」。`elst` 每条记录为 `(segment_duration, media_time, media_rate)`：
- `segment_duration` 的时间基是 **`mvhd` 的 timescale（2018 FFmpeg 实测为 `1000`，即毫秒）**；
- `media_time` 的时间基是**该轨道 `mdhd` 的 timescale（实测视频常为 `15360`/`12800`/`12288`，音频常为 `44100`/`48000`）**，且是**有符号**整数；
- `media_time = -1` 表示**空编辑（empty edit / dwell）**：不播放任何媒体帧，在播放时间轴上插入该段时长的空白（首帧画面冻结/黑屏或静音）；普通正值 `media_time` 表示跳过媒体前 N 个时间单位（用于跳过 B 帧初始延迟或 AAC encoder priming）。

2018 FFmpeg 默认即使无延迟也会写 `elst`（`use_editlist` 默认 `auto`）：带 B 帧的视频常写 1 段 `(seg_dur=2000ms, media_time=1024)`，其中 `1024 / 15360 = 0.066667s` 正好跳过 30fps 下 2 帧的 B 帧重排偏移。

### 6.2 本代理实测的 6 组对照样本【实测-CLI】

| 样本构造 | `elst` 二进制解析结果（`dur` 单位 ms，`media_time` 为轨道时间基单位） | ffprobe 流/格式 `start_pts` / `start_time` / `duration` | 包级 `pts_time`（前几包） | 影响分析 |
|---|---|---|---|---|
| ① 常规 B 帧默认封装（`libx264 -bf 3`，3.0s） | 视频：`[(3000, 1024)]`（`1024/15360=0.06667s`） | 视频 `start_pts=0`, `start_time=0.000000`, `duration=3.000000`；`format.start_time=0`, `duration=3.000000` | 首包 pts=`0.0`、dts=`-0.066667` | **默认 edit list 把负 DTS / B 帧偏移完全归一化到 0**，浏览器从 `0` 开始无缝播放 |
| ② 加 `-movflags negative_cts_offsets` | 视频：`[(3000, 0)]`（`media_time=0`）；音频仍有 `media_time=1024` | 视频 `start_pts=0`, `start_time=0.000000`, `duration=3.0` | 首包 pts=`0.0`、dts=`-0.066667` | 使用负 CTS 偏移时视频不再需要 `media_time=1024` 的 edit 补偿，播放起点仍为 0 |
| ③ 加 `-use_editlist 0`（禁用 edit list） | **无 `elst` 原子** | 视频 `start_pts=1024`（0.06667s）, **`start_time="0.066667"`**, 视频 `duration=3.000000`；音频 `start_time=0`, mdhd `duration` 被补到 `3.066667`；**`format.duration="3.066667"`**（`format.start_time` 因取最小值仍为 `0.000000`） | 首包 pts=`0.066667`、dts=`0.0` | **典型时间轴坑**：视频流第一帧在 0.0667s 才出现，`media.rs` 取 `format.duration` 得到 `3.066667`（比真实视频内容长 66.7ms），末尾多出 66.7ms 尾帧停留/静音尾 |
| ④ 音频延迟 `+0.35s`（`-itsoffset 0.35 -i a.m4a -c copy`） | 视频：`[(3000,1024)]`；**音频 2 段：`[(326, -1), (3024, 0)]`**（首段 `media_time=-1` 空编辑 326ms） | 音频 **`start_pts=14377`, `start_time="0.326009"`**, `duration="3.023220"`；**`format.duration="3.349229"`**，`format.start_time=0` | 音频首包 pts=`0.326009` | 音频比视频晚开始 ~326ms（因 AAC 帧粒度 1024/44100≈23.22ms，350ms 对齐到帧边界后表现为 326ms）；影片总时长被拉长到 `3.349s`，**音画从一开始就有 ~0.33s 固定偏移**，尾部还多出静音 |
| ⑤ 音频提前 `-0.35s`（`-itsoffset -0.35 -i a.m4a -c copy`） | 音频：`[(2650, 16459)]`（`media_time=16459`，`16459/44100=0.37322s`） | 音频 `start_pts=0`, `start_time=0.000000`, **`duration="2.650000"`**；视频 `duration=3.000000`；`format.duration=3.0` | 原始包首包 pts=`-0.373220`（附 `Skip Samples` side data `16459` 样本跳过标记） | edit list 的 `media_time=16459` 让播放器**丢弃前 0.373s 音频样本**（含 AAC priming 与前 ~0.35s 真实人声），音频总有效长度缩为 `2.65s`——**提前音轨会永久切掉开头音频，音频结束时比视频早 0.35s** |
| ⑥ 流复制裁剪 `-i in.mp4 -ss 1.2 -t 2.0 -c copy`（输出侧 `-ss`） | **2 段：`[(800, -1), (1267, 1024)]`**（800ms 空编辑 + 1267ms 媒体段） | 视频 `start_pts=12288`（0.8s）, **`start_time="0.800000"`**, 流 `duration=1.266667`；**`format.duration="1.266667"`**；`mvhd` duration 实测也是 **`1.267s`**（而 `elst` 两段 `segment_duration` 之和为 `800+1267=2067ms`！） | 首包 pts=`0.8`, dts=`0.733333` | **三种时长/起点定义互相不一致**：`stream.start_time=0.8`、`ffprobe format.duration=1.267`、`elst` 累计时长 `2.067s`。浏览器若按 `elst` 执行空编辑，`currentTime` 可能先在 `[0, 0.8]` 区间冻结画面而 `duration` 为 2.067s（理论/待 E2E）；而 `media.rs` 只读 `format.duration`（1.267s），**项目时间轴长度与浏览器实际时间轴长度直接错位 0.8s** |
| ⑦ 对照：输入侧 `-ss 1.2 -i in.mp4 -t 2.0 -c copy` | 视频 `elst` 吸收起始偏移（归一化） | 视频 `start_pts=0`, **`start_time="0.000000"`**, `duration="2.066992"`；`format.duration=2.066992` | 原始解码前包 pts 为 `-1.2` 起，经封装/编辑表归一化到从 0 起 | 输入侧 `-ss` 裁剪到关键帧并靠 edit list 从 `-1.2s` 起跳到 0，起点归 0，但时长比目标 2.0s 多了 0.067s（含关键帧前填充/B 帧尾部余量） |

### 6.3 对播放引擎、时间映射与代理生成的硬性要求

1. **播放引擎不要假设 `currentTime` 初值恒为 0、`duration` 恒等于内容时长**：
   - `loadedmetadata` 时应记录真实锚点 `el.currentTime`（可能为 0，也可能受 `elst` 影响为 `start_time`），并用 `el.duration`（而非仅后端 `format.duration`）校准进度条显示。
   - 项目现有 `nativePlaybackProbe.ts` 要求 `loadedmetadata` 后实测 `seek` 与出帧【代码只读核实】正好能抓到「元数据可加载但起始空编辑/解码异常」的情况。
2. **对 `mediaTimeMap.ts` 的警示（重要）**：工作区该文件第 9–10 行注释写明「按代理可播放跨度与项目时长计算微小比例修正（消除容器封装/AAC priming 带来的毫秒级漂移）」。【代码只读核实】本研究实测证明：
   - AAC priming（如 `1024/48000=21.3ms`）和 B 帧初始偏移（`0.0667s`）属于**固定时间偏移（translation）**，正确消除方式是把锚点 `anchorMediaSec` 精确对齐到「原片时间 0 对应的媒体时间」，即**纯平移**；
   - 若用 `scale = proxySpan / projectSpan` 去修正 66.7ms/3s（2.2% 的误差率！），在 30 分钟的视频上会把字幕同步漂移放大到 **~40 秒**。即使比例只有 0.1%，1 小时影片也会累计 **3.6 秒**漂移。
   - **建议**：代理生成阶段在 FFmpeg 内直接规范化时间戳（重编码 + 正确 `-map` + 不让原片非零 `start_time`/空编辑传进代理，如 `-copyts` **不要**用；必要时 `-vf "setpts=PTS-STARTPTS"`、`-af "asetpts=PTS-STARTPTS"` 配对使用，但注意 `setpts=PTS-STARTPTS` 对含空编辑/首帧延迟的流只是平移而不删帧，适合消除固定偏移）。时间映射层以平移为主，`scale` 仅在实测音频时钟确有硬件级微小比例漂移（通常 `|scale-1|<0.001`）时启用，并限制 `scale` 允许范围（如 `0.999–1.001`），超出范围报错而不是强行拉伸。
3. **代理输出时间轴验收指标**：代理生成后用 ffprobe 验收——`stream.start_time` 接近 0（容差 < 0.05s 或等于首帧一个帧间隔内）、`format.duration` 与源片有效内容时长的偏差在容差内（建议 ±0.1s 或 ±1 帧）、`nb_frames` 或解码帧数与预期一致、音轨首包时间戳与视频首包时间戳对齐（无空编辑把音轨推迟）。

---

## 7. Windows WebView2 实际兼容边界

### 7.1 本机 OS、WebView2、GPU 与编解码扩展实测状态【实测-系统】

| 项目 | 实测值 | 获取方式（只读） |
|---|---|---|
| 操作系统 | `Microsoft Windows 11 家庭版 中文版`，`Build 26300`（`10.0.26300.0`） | `Get-CimInstance Win32_OperatingSystem`、`[Environment]::OSVersion` |
| WebView2 Runtime 版本 | 注册表 `pv=159.0.4402.78`，名称 `Microsoft Edge WebView2 Runtime`；`HKLM\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}` | PowerShell `Get-ItemProperty` 读取注册表 |
| WebView2 安装目录 | `C:\Program Files (x86)\Microsoft\EdgeWebView\Application\` 下有 `159.0.4402.72`、`159.0.4402.78`；`msedgewebview2.exe` FileVersion `159.0.4402.78`；同级有 `WidevineCdm` 目录 | 目录与文件 VersionInfo 只读检查 |
| 桌面 Edge 版本 | `159.0.4402.78`（`C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`） | 文件 VersionInfo |
| 显卡与驱动 | **`AMD Radeon 780M Graphics`**，DriverVersion `32.0.31033.4002`，DriverDate `2026/9/16`，当前分辨率 `1920x1200`（核显，AdapterRAM 报告 2 GiB 共享显存基准值） | `Get-CimInstance Win32_VideoController` |
| GPU 驱动侧硬编/硬解补充 | 系统存在 `AMDh265Encoder`（`amdh265enc64.dll`）、`AMDav1Encoder`（`amdav1enc64.dll`）COM/MFT 注册；`h264_amf`、`hevc_amf` 命令行编码实测成功；GPU DXVA2/D3D11VA 解 HEVC Main10 输出 `p010le`（真硬解） | CLSID `InprocServer32` 注册表 + FFmpeg CLI 实测 |
| **HEVC Video Extensions（微软 H.265 商店解码包）** | **未安装！** `Get-AppxPackage -Name '*HEVC*'` 无任何输出；`C:\Windows\System32` 下无 `mfh265dec.dll`；`HKLM\SOFTWARE\Classes\CLSID` 全量检索无 `HEVC`/`H265`/`AV1` 命名的解码器 MFT COM 默认项（仅有 AMD 编码器类） | `Get-AppxPackage`、System32 `ls`、CLSID 遍历 |
| AV1 Video Extension | **已安装** `Microsoft.AV1VideoExtension` **`2.0.35.0`**（X64, Status Ok），manifest 注册 `videoDecoder` `AV1DecMft`（`x64\av1decodermft_store.dll`） | `Get-AppxPackage` + 直接读取包目录 `AppxManifest.xml`（子目录可读） |
| VP9 Video Extensions | **已安装** `Microsoft.VP9VideoExtensions` **`1.2.48.0`**（含 `msvp9dec_store.dll` 解码与 `msvpxenc.dll` 编码）；此外 System32 也有系统自带 **`MSVP9DEC.dll`** | 同上 |
| WebMediaExtensions | **已安装** `Microsoft.WebMediaExtensions` **`2.1.51.0`**。读取其 `AppxManifest.xml` 确认：只声明 Vorbis 音频 subtype（`8D2FD10B-...`）与 Theora 视频 subtype（`6F656874`），支持文件类型仅 `.ogg/.ogv/.oga/.ogx/.ogm/.opus`、ContentType `audio/ogg`、`video/ogg` | 包 `AppxManifest.xml` 解析 |
| MPEG-2 Video Extension | 已安装 `Microsoft.MPEG2VideoExtension 1.2.32.0`（`msmpeg2vdec_store.dll`，与 MP4 内 H.264 无关） | `Get-AppxPackage` + manifest |
| AVC Encoder Video Extension | 已安装 `Microsoft.AVCEncoderVideoExtension 1.1.57.0`（H.264 编码器扩展，非解码器） | `Get-AppxPackage` |
| Dolby 相关扩展 | 已安装 `DolbyLaboratories.DolbyDigitalPlusDecoderOEM 1.2.591.0`（E-AC-3 解码器）与 `DolbyLaboratories.DolbyAccess 3.27.14810.0`；System32 有 `DolbyDecMFT_redirect.dll`、`MSAudDecMFT.dll` | `Get-AppxPackage` + System32 `ls` |
| HEIF 图像扩展 | 已安装 `Microsoft.HEIFImageExtension 1.2.70.0`（静态 HEIC 图片扩展，**不等于视频 HEVC 解码扩展**） | `Get-AppxPackage` |
| 系统其它媒体 DLL（System32） | 有 `MSFlacDecoder.dll`、`MSOpusDecoder.dll`、`MSAlacDecoder.dll`、`MSAMRNBDecoder.dll`、`msmpeg2adec.dll`（MPEG 音频解码，含 MP3/AC-3 等 MF 解码逻辑）、`msmpeg2vdec.dll`（H.264/MPEG-2 解码，内含 `Microsoft H264 Video Decoder MFT` CLSID `{62CE7E72-4C71-4D20-B15D-452831A87D9D}`）；无 `mfh265dec.dll` | System32 `ls` + CLSID 注册表查询 |
| 查询权限限制说明 | `Get-AppxPackage -AllUsers` 与 `Get-WindowsOptionalFeature` 因非管理员返回「拒绝访问 / 需要提升」，故扩展状态结论基于**当前用户已安装包**（Store 编解码扩展均按用户安装，`Get-AppxPackage` 对当前登录用户是准确的） | PowerShell 返回码与错误文本 |

### 7.2 Chromium / WebView2 媒体管线与编解码许可原理（理论/文档判断）

1. **开源 Chromium vs Google Chrome / Microsoft Edge / WebView2**：
   - 开源 Chromium 构建（`proprietary_codecs=false`）默认不链接/不分发 H.264、AAC 的专有软件解码器（FFmpeg 配置中剥离专有 codec 列表），因此开源 Chromium 官方构建只能保证免费专利/免版税编解码（VP8/VP9/AV1 视频，Opus/Vorbis/FLAC 音频）在自带软解路径上工作。
   - Google Chrome 和 Microsoft Edge 以 `proprietary_codecs=true` 构建，并在 Windows 上结合 Media Foundation（MF）播放 H.264 与 AAC。Microsoft Edge WebView2 Runtime 基于 **Edge 的 Chromium 分支**（本机 `msedgewebview2.exe` 版本号与桌面 Edge `159.0.4402.78` 完全一致），具备与 Edge 相同的专有编解码构建开关；因此在 Windows 上 **H.264（8-bit 4:2:0）和 AAC-LC 通常可播**（理论/待 E2E），但实现路径主要走 **MF 解码器 / D3D11 视频解码器** 而非单纯开源软解，这就引入了「容器标签/Profile 兼容性、MF 解码器是否存在、GPU 硬解 surface 格式支持」三重依赖。
2. **H.264 在 Windows 上是否依赖 Media Foundation**：
   - 在 Edge/WebView2 上，H.264 播放绝大多数情况走 MF / D3D11 解码路径（降低功耗与版权合规），因此支持范围受 Windows MF H.264 解码器约束：Baseline / Main / High（8-bit `yuv420p`）。Level 方面 MF H.264 解码器在支持的硬件上可覆盖到 Level 5.2（4K60），但超出 Level 4.1 后若硬解不支持可能回退软件解码器或性能下降。
   - **High 10 / High 4:2:2 / High 4:4:4**（`profile_idc` 110/122/244）超出 MF H.264 解码器输入格式（MF H.264 输入 subtype 主要是 NV12/YUY2 等 8-bit 格式，不支持 10-bit H.264 或 4:2:2 16 位打包格式）。Chromium 的 FFmpeg 软解兜底在专有路径中即使包含 H.264，也常以 8-bit 4:2:0 输出转换支持，不能指望 10-bit H.264 在 WebView2 可播——**预期需代理**（理论/待 E2E）。
3. **HEVC 是否依赖系统 HEVC 解码器扩展与硬件支持**：
   - HEVC 属于专利池高授权费编码，Chromium 不内建软件 HEVC 解码器；Windows 上播放 HEVC 依赖：① Microsoft Store「HEVC Video Extensions」（或设备 OEM 预装的 HEVC MFT / Windows 特定 SKU 的收件箱支持）；② 硬件 D3D11/DXVA HEVC 解码路径（Chromium `D3D11VideoDecoder` 在部分条件下可直解 HEVC，但 Chromium 的 HEVC 支持判定 `media::IsHevcProfileSupported` 通常会查询平台解码支持/系统配置）。
   - 本机实测状态是**「有 GPU DXVA/D3D11VA 硬解 HEVC Main/Main10 的能力，但没有安装 Store HEVC 扩展、没有 MF HEVC 解码器 MFT」**——这恰好是最容易出现「接口探测含糊、实际 `<video>` 只出声音不出图像（`videoWidth=0`）」的环境。交叉引用 `nativePlaybackProbe.ts` 注释与 `播放器架构审查报告.md` 中关于 HEVC Main10 在本项目环境黑屏/只出音轨的观察【交叉引用】，本机对 HEVC 各 Profile 的原生播放应持**保守预期（预期需代理）**，并用桌面 E2E 做最终裁决。
4. **AV1 是否依赖 AV1 Video Extension**：
   - 不一定。Chromium 桌面内建 `dav1d` 软解器用于 AV1（这是 Chromium 免专利费视频战略的一部分），WebM 中 AV1 一直不依赖 Store 扩展；MP4 内 `av01` 能否直接 `<video>` 播放，取决于 WebView2 的 MP4 demuxer 是否将 `av01` 接入内建 `dav1d`/`libvpx` 解码路径，或转交 Media Foundation（后者会用到本机已安装的 `Microsoft.AV1VideoExtension 2.0.35.0` 和 780M AV1 硬解）。两条路径本机都有一定基础，因此 AV1 Main 8-bit 4:2:0 原生可播希望较大，但**必须 E2E 实测**（理论/待 E2E）。

### 7.3 `canPlayType()` MIME `codecs` 字符串示例与局限

#### 7.3.1 常见字符串逐项解释（结合实测 `avcC`/`hvcC`/`av1C`/`vpcC`）

```js
const v = document.createElement('video');
v.canPlayType('video/mp4; codecs="avc1.640029"');        // H.264 High@4.1：640028/640029 为 hex 的 level_idc 40/41
v.canPlayType('video/mp4; codecs="avc1.42E01E, mp4a.40.2"'); // H.264 Constrained Baseline L3.0 + AAC-LC（40.2 表示 AAC LC objectType 2）
v.canPlayType('video/mp4; codecs="hev1.1.6.L93.B0"');    // HEVC Main（hev1 tag）、profile 1、compat 6、Level 3.1（L93 为十进制 93）
v.canPlayType('video/mp4; codecs="hvc1.1.6.L120.90"');   // HEVC Main（hvc1 tag）、profile 1、Level 4.0（十进制 level_idc=120）
v.canPlayType('video/mp4; codecs="hvc1.2.4.L153.B0"');   // HEVC Main10（profile_idc=2）、Level 5.1（level_idc=153，注意不是 L51）
v.canPlayType('video/mp4; codecs="av01.0.08M.08"');      // AV1 profile 0、seq_level_idx 8（=Level 4.0）、Main tier、8-bit
v.canPlayType('video/mp4; codecs="av01.0.08M.10"');      // AV1 profile 0、Level 4.0、Main tier、10-bit
v.canPlayType('video/mp4; codecs="vp09.00.21.08"');      // VP9 profile 00、level 21（VP9 Level 2.1，实测 vpcC level 字段）、8-bit
v.canPlayType('video/mp4; codecs="vp09.02.40.10"');      // VP9 profile 02、level 40（VP9 Level 4.0）、10-bit
```

- **最容易写错的 4 处**：
  1. **H.264 level 是十六进制**（`1E`=3.0，`28`=4.0，`29`=4.1，`2A`=4.2，`32`=5.0，`34`=5.2）；**HEVC level 是十进制**（`L120`=4.0，`L153`=5.1，`L63` 才是 2.1，写 `L63` 很多人误以为是 Level 6.3 或 L4.x）。
  2. HEVC profile compatibility 字段：实测 `hvcC` 里 4 字节是 `60 00 00 00`（hex `60000000`），但在 MIME 字符串里按 RFC 6381 位反转后是 `6`（即 `hev1.1.6` 中的 `6`），写 `60000000` 反而可能不被识别。
  3. AV1 的 `08` 是 `seq_level_idx`（0 起递增：Level 2.0=`00`、2.1=`01`、4.0=`08`），而 VP9 的 `LL` 是 VP9 level 编号本身（`10`=1.0、`40`=4.0），两套编号体系不同。
  4. `mp4a.40.2` 描述的是 AudioSpecificConfig objectType=2（AAC-LC）；HE-AAC v1 常为 `mp4a.40.5`，HE-AAC v2 为 `mp4a.40.29`——而 `canPlayType` 对 `mp4a.40.5` 返回 `maybe` 也不保证该文件能解码（见 4.2 中同一 `mp4a` tag 下的坏档案例）。

#### 7.3.2 为什么 `canPlayType()` 绝不能单独作为兼容性判据（理论/待 E2E + 实测旁证）

- `canPlayType()` 返回值只有 `""`（空串）、`"maybe"`、`"probably"` 三档，是**同步、静态的字符串匹配/能力表查询**：
  1. 不读取实际文件，因此不检查 `avcC`/`hvcC`/`esds`/`dOps`/`vpcC` 的真实字节、位深、chroma 子采样、`level_idc` 是否超标；
  2. 不保证 Media Foundation 解码器或 GPU 能真正初始化（例如缺 HEVC 扩展时某些 `hev1` MIME 查询与真实 `<video>` 行为不一致）；
  3. 不覆盖多音轨选择、`elst` 空编辑、非零 `start_time`、`rotate` 矩阵、moov 位置、HDR 色彩空间转换、4K60 解码带宽等容器/系统层因素；
  4. 返回 `"maybe"` 在 Chromium 中经常只是「容器 + codec 家族名被识别」的模糊回答；返回 `"probably"` 也不承诺具体 profile/level/像素格式；
  5. 更危险的是**伪支持现象**（交叉引用 `nativePlaybackProbe.ts` 与 Agent A 报告中的观察）：视频轨解码器初始化失败但音频轨可用时，`<video>` 可能正常触发 `loadedmetadata`、`duration` 正常、`play()` 也推进 `currentTime`，但画面恒黑、`videoWidth=0`。任何「只看 `loadedmetadata` 或 `play()` resolve」的判断都会被它欺骗。

因此本项目的正确判定链应当是（与工作区 `nativePlaybackProbe.ts` 的方向一致）：
**`ffprobe` 结构化风险预筛（编码/Profile/pix_fmt/音轨 codec/音轨数等已知高危特征直接标记） → 原生实测探测（`loadedmetadata` 无 error + `videoWidth>0` + `getVideoPlaybackQuality`/rVFC 确认真实新帧 + 一次中段 seek 出新帧） → 通过则原生播放，任一失败则触发代理转码并复核代理输出。**

---

## 8. 代理转码与测试矩阵生成参数建议

### 8.1 基于本 2018 FFmpeg 实测可用的代理输出规范

推荐代理目标规格（最大化 WebView2 原生命中率与 `<video>` 行为一致性）：
- 容器/封装：`.mp4`，`-movflags +faststart`，`-video_track_timescale 30000`（或保留默认 15360/12800 但固定一个整数友好时间基；显式 `-video_track_timescale` 可避免 VFR/变速源出现奇怪的 `12288` 大时间基，注意 24fps 在 `15360` 下每帧 `640` tick 也是整除的，故默认值本身也没问题）。
- 视频：`libx264`（不用 ultrafast），`-preset veryfast`（速度/质量平衡）或 `fast`，`-profile:v high`，`-pix_fmt yuv420p`，`-level:v` 按分辨率/帧率给（720p30→3.1/4.0，1080p30→4.1，1080p60→4.2；若限制代理 ≤1080p30 可统一 `-level:v 4.1`），`-crf 20`（学习视频字幕边缘清晰），`-tag:v avc1`（默认即 avc1，显式更稳），输出 BT.709 标记 `-colorspace bt709 -color_primaries bt709 -color_trc bt709`（HDR/广色域源必须先做 tonemap 再标 bt709，SDR 源若原色域未知保持默认或用 bt709）。
- 音频：仅当源片有音轨时 `-map` 选定的那一条音轨（优先 `disposition.default==1`，否则第一条），`-c:a aac -profile:a aac_low -b:a 160k`（或 192k）`-ar 48000 -ac 2`（强制 AAC-LC、48kHz、立体声，避开 HE-AAC、5.1(side)、Opus 44.1k、AC-3 布局等问题）；若源片无音轨，代理输出加 `-an`。
- 时间轴：默认**不加 `-copyts`**，让 FFmpeg 把起点归零；针对含空编辑/非零 `start_time` 源，必要时显式 `-vf "setpts=PTS-STARTPTS,fps=..."` / `-af "asetpts=PTS-STARTPTS"` 归一化 PTS 起点，并在生成后用 ffprobe 核对 `start_time≈0`、`duration` 与源内容时长的偏差（阈值建议 ±0.1s，超出视为转码失败而非用 affine scale 掩盖）。
- 临时文件：输出到 `proxy_tmp_<id>.mp4.part`（或独立临时目录），退出码为 0 且 ffprobe 能读出 `avc1` 视频流后原子重命名为正式代理文件，防止把 `moov atom not found` 半成品当成代理（2018 muxer 失败会留残档）。

#### 实测验证过的两条代理命令

① **通用代理（非 HDR、常规 H.264/HEVC/AV1 等视频 → H.264 + AAC-LC）**：
```bash
ffmpeg -hide_banner -y -i "input.mp4" \
  -map 0:v:0 -map 0:<选定音轨index> \
  -c:v libx264 -preset veryfast -profile:v high -level:v 4.1 -crf 20 -pix_fmt yuv420p \
  -vf "scale='min(1920,iw)':-2:flags=bicubic" \
  -colorspace bt709 -color_primaries bt709 -color_trc bt709 \
  -c:a aac -profile:a aac_low -b:a 160k -ar 48000 -ac 2 \
  -movflags +faststart "proxy.mp4"
```
（无音轨时去掉第二个 `-map` 并加 `-an`；若需保留旋转后的正确显示方向，对带 `rotate=90/270` 的源加 `-vf "transpose=..."` 或依赖 ffmpeg 默认 `autorotate` 把矩阵旋转烧进像素——本 2018 ffmpeg CLI 默认 `autorotate` 开启，转码后旋转矩阵会被清掉且宽高互换，正好消除 display matrix 差异；建议用 `ffprobe` 确认转码后无 `Display Matrix` side data 且 `width/height` 已交换。）

② **HDR10 / HLG（BT.2020 PQ 或 HLG 10-bit）→ SDR H.264 代理**（本代理已实测 4K60 HDR10 输入成功，命令如下）：
```bash
ffmpeg -hide_banner -y -i "hdr_input.mp4" \
  -map 0:v:0 -map 0:<选定音轨index> \
  -vf "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:p=bt709:r=tv,format=yuv420p" \
  -c:v libx264 -preset veryfast -profile:v high -level:v 4.2 -crf 20 -pix_fmt yuv420p \
  -color_primaries bt709 -color_trc bt709 -colorspace bt709 \
  -c:a aac -profile:a aac_low -b:a 192k -ar 48000 -ac 2 \
  -movflags +faststart "proxy_sdr.mp4"
```
实测结果【实测-CLI】：rc=0，耗时约 **13.61s**（CPU libx265 软解 4K60 10-bit + libx264 veryfast 编码 1 秒 4K60 素材），输出 `profile=High, level=42 (avcC 64002A), pix_fmt=yuv420p, 3840x2160, 60fps`，`color_space/color_transfer/color_primaries` 均为 `bt709`，顶层原子 `ftyp → moov → free → mdat`（faststart 生效），`start_time=0.000000`，`duration=1.000000` 与源完全一致。若机器配置较低，可加 `scale` 将 4K 降到 1920×1080 大幅提升速度并降低播放负载。

---

## 9. 建议桌面 E2E 测试矩阵

### 9.1 说明与列定义

- **预期列的含义与标注**：所有「预期原生可播」「预期需代理」「边缘待实测」均为 **WebView2 播放的理论/文档判断，待桌面 E2E 验证**（下表为简洁起见统一在单元格末尾标 `（理论/待E2E）`）。其中：
  - 「预期原生可播」：按 WebView2/MF/Chromium 文档与解码器原理判断高概率原生通过，但仍须通过 `nativePlaybackProbe` 三条件实测；
  - 「预期需代理」：判断高概率原生失败（黑屏/无声/`videoWidth=0`）或即使能播也不稳定，建议直接走代理路径（同时也跑一遍原生探测验证降级链路确实被触发）；
  - 「边缘待实测」：取决于本机扩展、Chromium demuxer 分支或配置，原生与代理两条分支都应在 E2E 中记录。
- **优先级**：`P0` 最高（用户最常见或当前核心黑屏根因/核心链路）；`P1` 高（常见编码与重要属性维度）；`P2` 中（专业/冷门格式、特殊封装、边界实验）。
- **生成命令通用约定**：以下参数针对 **2018 FFmpeg `N-92722`** 实测可用项给出精确参数；标注「需新版 FFmpeg / 外部样本」的条目请使用带 `libfdk_aac`、`libsvtav1`、`dav1d` 的新版 FFmpeg 单独生成样本（生成脚本仅写测试素材目录，不改项目依赖）。编码通用输入源可用 `testsrc2=size=<W>x<H>:rate=<FPS>:duration=<D>`（带明显色彩块与时钟数字便于肉眼核对方向、帧率与卡顿）+ `sine` 或音频噪声源；注意纯 sine 下 AAC 码率偏低，若需检验码率可用 `anoisesrc` 或 `sine` 混合调制。

### 9.2 视频编码与 Profile / 像素格式 / Level 矩阵（V 系列）

| 用例 ID | 优先级 | 视频 codec / profile / level / pix_fmt / 分辨率 / fps / tag | 音频搭配 | 预期结果（WebView2，全部待桌面 E2E） | 生成参数建议（本构建实测可用，除特别注明） |
|---|---|---|---|---|---|
| V-H264-01 | P0 | H.264 Constrained Baseline L3.1，yuv420p，1280×720，30fps，`avc1` | AAC-LC 48k stereo | 预期原生可播（理论/待E2E） | `-c:v libx264 -preset veryfast -profile:v baseline -level:v 3.1 -pix_fmt yuv420p -tag:v avc1 -c:a aac -profile:a aac_low`（本代理已验证 BP L3.0 出 `avcC 42C01E`） |
| V-H264-02 | P0 | H.264 Main L4.0，yuv420p，1920×1080，30fps，`avc1` | AAC-LC 48k stereo | 预期原生可播（理论/待E2E） | `-c:v libx264 -preset veryfast -profile:v main -level:v 4.0 -pix_fmt yuv420p`（勿用 ultrafast，实测已得 Main `4D40xx`） |
| V-H264-03 | P0 | H.264 High L4.1，yuv420p，1920×1080，30fps（含 B 帧 `has_b_frames=2`），`avc1` | AAC-LC 48k stereo | 预期原生可播（理论/待E2E） | `-c:v libx264 -preset veryfast -profile:v high -level:v 4.1 -pix_fmt yuv420p`（实测 `avcC` `64 00 xx`） |
| V-H264-04 | P1 | H.264 High L4.2，yuv420p，1920×1080，60fps，`avc1` | AAC-LC 48k stereo | 预期原生可播（理论/待E2E） | `-c:v libx264 -preset veryfast -profile:v high -level:v 4.2 -r 60 -pix_fmt yuv420p` |
| V-H264-05 | P1 | H.264 High L5.2，yuv420p，3840×2160（4K），60fps，高码率 ~80–100Mbps，`avc1` | AAC-LC 48k stereo 192k | 边缘待实测（可能硬解超 level 或带宽卡顿；理论/待E2E） | `-c:v libx264 -preset veryfast -profile:v high -level:v 5.2 -b:v 80M -r 60`（本代理实测 `level_idc=52`、format bitrate 100Mbps） |
| V-H264-06 | P0 | **H.264 High 10 L3.0，10-bit `yuv420p10le`**，1280×720，30fps，`avc1`（tag 与 8-bit 相同） | AAC-LC 48k stereo | 预期需代理（理论/待E2E） | `-c:v libx264 -preset veryfast -profile:v high10 -pix_fmt yuv420p10le`（实测 profile `High 10`、`avcC` `6E001E`；GPU 硬解回退软解） |
| V-H264-07 | P1 | **H.264 High 4:2:2，`yuv422p`**，1920×1080，30fps，`avc1` | AAC-LC 48k stereo | 预期需代理（理论/待E2E） | `-c:v libx264 -preset veryfast -profile:v high422 -pix_fmt yuv422p`（实测 profile `High 4:2:2`、`avcC` `7A001E`） |
| V-H264-08 | P1 | **H.264 High 4:4:4 Predictive，`yuv444p`**，1280×720，30fps，`avc1` | AAC-LC 48k stereo | 预期需代理（理论/待E2E） | `-c:v libx264 -preset veryfast -profile:v high444 -pix_fmt yuv444p`（实测 profile `High 4:4:4 Predictive`） |
| V-H264-09 | P1 | H.264 High，`avc3` tag（内联参数集允许），1920×1080，30fps | AAC-LC 48k stereo | 边缘待实测（理论/待E2E） | `-c:v libx264 -preset veryfast -profile:v high -pix_fmt yuv420p -tag:v avc3`（本构建实测可写 `avc3`） |
| V-H264-10 | P2 | H.264 High L4.0 但容器 `compatible_brands` 非标准（可用 `-brand mp42` 或修改 `major_brand`），验证扩展名/brand 与 tag 关系 | AAC-LC | 预期原生可播（理论/待E2E） | `-c:v libx264 -preset veryfast -profile:v high -level:v 4.0 -brand mp42` |

| 用例 ID | 优先级 | 视频编码/Profile/像素/色彩/尺寸/fps/tag | 音频搭配 | 预期结果（理论/待E2E） | 生成参数建议 |
|---|---|---|---|---|---|
| V-HEVC-01 | P0 | HEVC Main L4.0，yuv420p，1080p30，`hev1`（2018 默认 tag） | AAC-LC 48k stereo | 预期需代理（本机无 HEVC 扩展/MFT；理论/待E2E） | `-c:v libx265 -preset veryfast -profile:v main -level:v 4.0 -pix_fmt yuv420p`（不加 tag，实测默认 `hev1`） |
| V-HEVC-02 | P0 | HEVC Main L4.0，yuv420p，1080p30，`hvc1` | AAC-LC 48k stereo | 预期需代理（本机无 HEVC 扩展/MFT；理论/待E2E） | 同上加 `-tag:v hvc1` |
| V-HEVC-03 | P0 | HEVC Main 10 L4.0，10-bit `yuv420p10le`，1080p30，`hvc1`（本机最典型黑屏候选） | AAC-LC 48k stereo | 预期需代理（交叉引用有只出音轨/宽高 0 现象；理论/待E2E） | `-c:v libx265 -preset veryfast -profile:v main10 -level:v 4.0 -pix_fmt yuv420p10le -tag:v hvc1` |
| V-HEVC-04 | P1 | HEVC Main 10（`hev1` tag）与上一条对照，检验 tag 对失败模式影响 | AAC-LC 48k stereo | 预期需代理（理论/待E2E） | 同 V-HEVC-03 改 `-tag:v hev1`（默认 tag） |
| V-HEVC-05 | P1 | HEVC Main 4:2:2 10（Range Ext，`yuv422p10le`），`hev1` | AAC-LC 48k stereo | 预期需代理（理论/待E2E） | `-c:v libx265 -preset veryfast -profile:v main422-10 -pix_fmt yuv422p10le`（注意显式 `-level:v`，本代理未指定时 level_idc=63） |
| V-HEVC-06 | P0 | **HEVC HDR10**：Main10 `yuv420p10le`，BT.2020 + `smpte2084` + `bt2020nc`，含 mastering display/max-cll，4K 或 1080p，`hvc1` | AAC-LC / E-AC-3 二选一 | 预期需代理（SDR tonemap 转换；理论/待E2E） | `-c:v libx265 -preset veryfast -profile:v main10 -pix_fmt yuv420p10le -level:v 4.0 -tag:v hvc1 -color_primaries bt2020 -color_trc smpte2084 -colorspace bt2020nc -x265-params "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,50):max-cll=1000,400"`（可加 `+write_colr` 组对照容器 `colr` 有无） |
| V-HEVC-07 | P1 | **HEVC HLG**：Main10，`color_trc=arib-std-b67`，BT.2020，`colr(nclx)` transfer `0012` | AAC-LC 48k stereo | 预期需代理（HLG 色调映射与普通 SDR 不同；理论/待E2E） | `-c:v libx265 -preset veryfast -profile:v main10 -pix_fmt yuv420p10le -level:v 4.0 -tag:v hvc1 -color_primaries bt2020 -color_trc arib-std-b67 -colorspace bt2020nc -movflags +write_colr` |
| V-HEVC-08 | P1 | HEVC 4K30 Main L5.1（`level_idc=150`）与 4K60 Main L5.1（`level_idc=153`）分辨率/帧率维度 | E-AC-3 或 AAC | 预期需代理（理论/待E2E） | `-c:v libx265 -preset veryfast -profile:v main -level:v 5.1 -tag:v hvc1 -s 3840x2160 -r 30`（或 60） |
| V-AV1-01 | P0 | AV1 Main 8-bit `yuv420p` Profile 0，1080p30，`av01`，Level 4.0（`seq_level_idx=8`） | AAC-LC 48k stereo | 预期原生可播（Chromium 内建 dav1d + 本机 AV1 扩展；理论/待E2E） | `-c:v libaom-av1 -strict -2 -cpu-used 8 -profile:v 0 -pix_fmt yuv420p -b:v 3M -level:v 4.0`（实测 `av1C 81080c00`） |
| V-AV1-02 | P1 | AV1 Main 10-bit `yuv420p10le`（Profile 0，10-bit 4:2:0），1080p30，`av01` | AAC-LC 48k stereo | 边缘待实测（软解 dav1d 支持 10-bit，但渲染/管线需验证；理论/待E2E） | `-c:v libaom-av1 -strict -2 -cpu-used 8 -profile:v 0 -pix_fmt yuv420p10le -b:v 3M -level:v 4.0` |
| V-AV1-03 | P2 | AV1 Profile 2 Professional（4:2:2 10-bit，`yuv422p10le`） | AAC-LC 48k stereo | 预期需代理（4:2:2 色度非浏览器常规支持；理论/待E2E） | `-c:v libaom-av1 -strict -2 -cpu-used 8 -profile:v 2 -pix_fmt yuv422p10le -b:v 3M` |
| V-AV1-04 | P2 | **SVT-AV1 编码**的 AV1 Main 8-bit / 10-bit `av01` MP4（验证非 libaom 编码流兼容性） | AAC-LC 48k stereo | 边缘待实测（与 libaom 编码流同 tag `av01`；理论/待E2E） | **需新版 FFmpeg**（本构建无 libsvtav1）：新版 `ffmpeg -i in.mp4 -c:v libsvtav1 -preset 8 -crf 32 -pix_fmt yuv420p -svtav1-params profile=0 ... out.mp4`（生成后可与本代理 libaom 样本比对 `av1C` 与解码帧） |
| V-MP4V-01 | P1 | MPEG-4 Part 2 **SP**（`mp4v`，Simple Profile），720p30 | MP3（`mp4a` OTI 0x6B） | 预期需代理（理论/待E2E） | `-c:v mpeg4 -profile:v 0 -pix_fmt yuv420p -q:v 4 -c:a libmp3lame -b:a 128k`（profile 必须写数字 `0`） |
| V-MP4V-02 | P0 | MPEG-4 Part 2 **ASP**（`mp4v`，Advanced Simple Profile，DivX/Xvid 类，含 B 帧），1080p25/30 | MP3（`mp4a` OTI 0x6B）或 AAC-LC | 预期需代理（老式片源典型组合；理论/待E2E） | `-c:v mpeg4 -profile:v 15 -pix_fmt yuv420p -q:v 4 -bf 2 -c:a libmp3lame -b:a 192k`（或用 `libxvid` 编码） |
| V-VP9-01 | P1 | VP9 Profile 0（8-bit 4:2:0，`vp09` + `vpcC`），1080p30 | AAC-LC 48k stereo / Opus | 边缘待实测（MP4 内 VP9 支持待确认；理论/待E2E） | `-c:v libvpx-vp9 -profile:v 0 -pix_fmt yuv420p -b:v 2M -c:a aac` |
| V-VP9-02 | P2 | VP9 Profile 1（`yuv444p` 8-bit 4:4:4，`vp09`） | AAC-LC | 预期需代理（4:4:4 色度；理论/待E2E） | `-c:v libvpx-vp9 -profile:v 1 -pix_fmt yuv444p -b:v 3M` |
| V-VP9-03 | P1 | VP9 Profile 2（`yuv420p10le` 10-bit 4:2:0，`vp09`） | Opus（`-strict -2 -ar 48000`）或 AAC | 边缘待实测（理论/待E2E） | `-c:v libvpx-vp9 -profile:v 2 -pix_fmt yuv420p10le -b:v 3M -c:a libopus -strict -2` |
| V-VP9-04 | P2 | VP9 Profile 3（`yuv422p10le` 10-bit 4:2:2，`vp09`） | AAC-LC | 预期需代理（理论/待E2E） | `-c:v libvpx-vp9 -profile:v 3 -pix_fmt yuv422p10le -b:v 3M -c:a aac` |

### 9.3 音频编码与轨道属性矩阵（A 系列）

> 以下用例若音频用例与「必能原生播放的 V-H264-03（H.264 High 1080p30 yuv420p）」组合，可以单独测试「视频画面正常但音轨无声/整元素报错」的音频失败边界——这也是判断代理是否只需转音频（`-c:v copy`）的依据。

| 用例 ID | 优先级 | 视频（基准） | 音频 codec / 采样率 / 声道布局 / 码率 / tag / 语言 / disposition | 预期结果（WebView2，理论/待E2E） | 生成参数建议（2018 构建） |
|---|---|---|---|---|---|
| A-AAC-01 | P0 | H.264 High 720p30 | AAC-LC，48kHz，stereo（`channel_layout=stereo`），128k，`mp4a` | 预期原生可播（理论/待E2E） | `-c:a aac -profile:a aac_low -b:a 128k -ar 48000 -ac 2`（实测 OTI `0x40`、ASC `11 90`） |
| A-AAC-02 | P0 | H.264 High 720p30 | AAC-LC，44.1kHz，mono（`channel_layout=mono`），96k，`mp4a` | 预期原生可播（理论/待E2E） | `-c:a aac -profile:a aac_low -b:a 96k -ar 44100 -ac 1` |
| A-AAC-03 | P1 | H.264 High 1080p30 | AAC-LC，48kHz，5.1（6 声道，`channel_layout=5.1`），384k | 预期原生可播（浏览器下混立体声需核对；理论/待E2E） | 用噪声源生成真实 6 声道（如 `aevalsrc` 六路不同频率正弦叠加/独立声道）+ `-c:a aac -b:a 384k -ar 48000 -ac 6 -channel_layout 5.1`（用单 sine 无法验证声道位置映射！） |
| A-HEAAC-01 | P1 | H.264 High 1080p30 | **HE-AAC v1**，48kHz，stereo，64k，`mp4a`（合法编码） | 边缘待实测（理论/待E2E） | **需外部合法样本或新版带 `libfdk_aac` 的 FFmpeg**：`-c:a libfdk_aac -profile:a aac_he -b:a 64k -ar 48000`。严禁用本构建原生 `-c:a aac -profile:a aac_he`（实测产坏档） |
| A-HEAAC-02 | P1 | H.264 High 1080p30 | **HE-AAC v2**，48kHz，立体声（PS 参数立体声编码），码率 48 kbps，`mp4a`（合法编码） | 边缘待实测（偏需代理；理论/待E2E） | **需外部合法样本或 `libfdk_aac`**：`-c:a libfdk_aac -profile:a aac_he_v2 -b:a 48k -ar 48000` |
| A-MP3-01 | P1 | H.264 High 720p30 | MP3 48kHz stereo 192k（实测为 `mp4a` + `esds` OTI `0x6B`） | 边缘待实测（理论/待E2E） | `-c:a libmp3lame -b:a 192k -ar 48000 -ac 2` |
| A-MP3-02 | P2 | H.264 High 720p30 | MP3 44.1kHz mono 128k（`mp4a` + OTI `0x6B`） | 边缘待实测（理论/待E2E） | `-c:a libmp3lame -b:a 128k -ar 44100 -ac 1` |
| A-AC3-01 | P1 | H.264 High 1080p30 | AC-3 48kHz stereo 192k（tag `ac-3`） | 边缘待实测（偏可播，理论/待E2E） | `-c:a ac3 -b:a 192k -ar 48000 -ac 2` |
| A-AC3-02 | P1 | H.264 High 1080p30 | AC-3 48kHz 5.1（ffprobe 布局 `5.1(side)`）448k | 边缘待实测（理论/待E2E） | `-c:a ac3 -b:a 448k -ar 48000 -ac 6 -channel_layout 5.1`（用多声道独立信号源验证左右环绕） |
| A-EAC3-01 | P1 | H.264 High 1080p30 | E-AC-3 48kHz stereo 256k（tag `ec-3`） | 边缘待实测（本机有 Dolby Digital Plus OEM 解码包；理论/待E2E） | `-c:a eac3 -b:a 256k -ar 48000 -ac 2` |
| A-EAC3-02 | P1 | H.264 High 1080p30 | E-AC-3 48kHz 5.1（`5.1(side)`）640k | 边缘待实测（理论/待E2E） | `-c:a eac3 -b:a 640k -ar 48000 -ac 6 -channel_layout 5.1` |
| A-OPUS-01 | P1 | H.264 High 1080p30 | Opus `libopus` 48kHz stereo 128k，`Opus` 大写 tag + `dOps`（需 `-strict -2`） | 边缘待实测（理论/待E2E） | `-c:a libopus -b:a 128k -ar 48000 -ac 2 -strict -2` |
| A-OPUS-02 | P2 | H.264 High 1080p30 | Opus 同流改小写 `opus` tag | 边缘待实测（验证 Chromium fourcc 大小写敏感性；理论/待E2E） | `-c:a libopus -b:a 128k -ar 48000 -ac 2 -strict -2 -tag:a opus`（本构建实测可写小写 tag） |
| A-OPUS-03 | P2 | H.264 High 1080p30 | Opus 5.1（48k，`channel_layout=5.1`），256k | 边缘待实测（理论/待E2E） | `-c:a libopus -b:a 256k -ar 48000 -ac 6 -channel_layout 5.1 -strict -2`（源 44.1k 时必须加 `-ar 48000` 重采样，否则 libopus 报错） |
| A-FLAC-01 | P2 | H.264 High 1080p30 | FLAC 48kHz stereo（`fLaC` + `dfLa`，需 `-strict -2`） | 预期需代理 / 边缘待实测（理论/待E2E） | `-c:a flac -ar 48000 -ac 2 -strict -2`（无损源生成大体积媒体，注意时长设短 10–15s） |
| A-FLAC-02 | P2 | H.264 High 1080p30 | FLAC 44.1kHz mono（`fLaC`） | 预期需代理 / 边缘待实测（理论/待E2E） | `-c:a flac -ar 44100 -ac 1 -strict -2` |
| A-PCM-01 | P1 | H.264 High 720p30 | **PCM `s16le`** 48k stereo，容器 tag `sowt`（通过 `-f mov` 写入 `.mp4` 扩展名） | 预期需代理（理论/待E2E） | 本构建直接 `.mp4` 拒绝，需加 `-f mov` 输出为 `.mp4` 名：`ffmpeg -i in.mp4 -c:v copy -c:a pcm_s16le -ar 48000 -ac 2 -f mov out_pcm.mp4`（内部 `ftyp` 为 `qt` 系） |
| A-PCM-02 | P2 | H.264 High 720p30 | **PCM `s24le`** 48k stereo 24-bit（`-f mov` 生成） | 预期需代理（理论/待E2E） | `ffmpeg -i in.mp4 -c:v copy -c:a pcm_s24le -ar 48000 -ac 2 -f mov out_pcm24.mp4`（24-bit PCM 在浏览器中更不可能原生支持，理论/待E2E） |

### 9.4 分辨率、帧率、VFR、旋转、moov、音轨数与 edit list 容器/属性矩阵（C 系列）

| 用例 ID | 优先级 | 属性组合（视频 codec 基准除注明外为 H.264 High yuv420p；音频基准 AAC-LC 48k stereo） | 预期结果（WebView2，全部理论/待E2E） | 生成参数建议（本构建实测可用） |
|---|---|---|---|---|
| C-RES-01 | P0 | 720p（1280×720）24fps（电影帧率）+ AAC-LC | 预期原生可播（理论/待E2E） | `-s 1280x720 -r 24 -c:v libx264 -preset veryfast -profile:v high -level:v 4.0`（24fps time_base 实测 `1/12288`） |
| C-RES-02 | P0 | 1080p（1920×1080）25fps（PAL）+ AAC-LC | 预期原生可播（理论/待E2E） | `-r 25`（25fps time_base `1/12800`） |
| C-RES-03 | P1 | **2K QHD**（2560×1440）30fps + AAC-LC | 预期原生可播（理论/待E2E） | `-s 2560x1440 -r 30 -level:v 5.0`（实测 level_idc 50） |
| C-RES-04 | P1 | **2K DCI**（2048×1080）24fps + AAC-LC | 预期原生可播（理论/待E2E） | `-s 2048x1080 -r 24 -level:v 4.1`（实测通过） |
| C-RES-05 | P1 | 4K（3840×2160）30fps H.264 High L5.1 | 边缘待实测（分辨率/码率负载；理论/待E2E） | `-s 3840x2160 -r 30 -level:v 5.1 -crf 22` |
| C-FPS-01 | P1 | 50fps（1080p50，需 L4.2）+ AAC-LC | 预期原生可播（理论/待E2E） | `-r 50 -level:v 4.2` |
| C-FPS-02 | P1 | 60fps（1080p60，L4.2）+ AAC-LC | 预期原生可播（理论/待E2E） | `-r 60 -level:v 4.2` |
| C-VFR-01 | P0 | **VFR**（不均匀抽帧，如 60fps 源按片段 60/20/30fps 混合），检查 `avg_frame_rate`（实测 `1600/39`）vs `r_frame_rate`（`60/1`）以及逐帧步进/字幕对齐 | 边缘待实测（能播但帧步进与时长可能不准；理论/待E2E） | `ffmpeg -f lavfi -i "testsrc2=size=640x360:rate=60:duration=4" -vf "select='lt(n,60)+gte(n,120)*lt(n,180)+not(mod(n,3))'" -vsync vfr -c:v libx264 -preset veryfast ...`（本代理实测 `duration=3.9`、`avg_frame_rate=1600/39`） |
| C-VFR-02 | P1 | VFR 源转 CFR 30fps 代理后的时间映射一致性验证 | 预期代理可播且时长不变（理论/待E2E） | 对 C-VFR-01 源转码：`-vf "fps=30,format=yuv420p"`（不额外拉伸 PTS）并用 ffprobe 对比代理与源 `duration`（应均≈3.9s） |
| C-ROT-01 | P1 | **旋转 90°**：`tkhd` display matrix rotation=90，编码宽高 `1920x1080`（DOM `videoWidth`/`videoHeight` 预期交换，待验证） | 边缘待实测（画面方向与后端 `width/height` 交换问题；理论/待E2E） | `ffmpeg -i base.mp4 -c copy -metadata:s:v:0 rotate=90 out_rot90.mp4`（本构建实测 `-c copy` 写入成功，编码路径直接加 metadata 无效！） |
| C-ROT-02 | P1 | **旋转 180°** | 边缘待实测（理论/待E2E） | `-c copy -metadata:s:v:0 rotate=180` |
| C-ROT-03 | P1 | **旋转 270°** | 边缘待实测（理论/待E2E） | `-c copy -metadata:s:v:0 rotate=270` |
| C-MOOV-01 | P1 | **moov 在文件末尾（无 faststart）** 的大文件（如 300MB+、含大 moov）经 asset 协议首开与片尾 seek | 预期原生可播但首开/seek 慢（交叉引用 Agent A；理论/待E2E） | 不加 `-movflags +faststart`（本构建默认 `moov` 就在末尾，如 `moov offset=902693`）；用 `-b:v 40M` 拉长到 60s 制造大文件 |
| C-MOOV-02 | P0 | **faststart（`moov` 在头部）** 同内容对照 | 预期原生可播且首开更快（理论/待E2E） | `-c copy -movflags +faststart out_fs.mp4`（验证原子顺序 `ftyp → moov → free → mdat`） |
| C-MOOV-03 | P2 | **fMP4 fragmented MP4**（`moov` 空壳在头部，`moof+mdat` 分段）在 `<video src>` 直接播放 | 边缘待实测（理论/待E2E） | `-c:v libx264 -c:a aac -movflags +frag_keyframe+empty_moov out_fmp4.mp4`（本构建实测可生成并解析） |
| C-AUD-01 | P0 | **多音轨且 default 在第 2 轨**：流 1 `eng` AC-3（非默认），流 2 `jpn` AAC-LC（default=1，`language=jpn`） | 边缘待实测（验证播哪条轨、`media.rs` 第一条音轨字段错位；理论/待E2E） | 见 4.4 命令：`-map 0:v -map 1:a -map 2:a -c:a:0 ac3 -disposition:a:0 0 -metadata:s:a:0 language=eng -c:a:1 aac -disposition:a:1 default -metadata:s:a:1 language=jpn`（实测 ffprobe 正确反映两条轨） |
| C-AUD-02 | P1 | **多音轨全部 AAC-LC**（`eng` default + `jpn` 非 default），检查 WebView2 是否只播 default 轨且无法通过 `video.audioTracks` 切换 | 预期原生可播（播默认轨；多轨切换需代理；理论/待E2E） | `-c:a aac -metadata:s:a:0 language=eng -disposition:a:0 default -metadata:s:a:1 language=jpn -disposition:a:1 0`（本代理已生成验证 `a_multi_lang.mp4`） |
| C-AUD-03 | P1 | **多音轨第 1 轨为不支持格式（如 `fLaC` 或 `ec-3`）、第 2 轨为 AAC-LC default** | 边缘待实测（验证 `<video>` 是否跳过坏首轨播默认轨；理论/待E2E） | 用 `-map` 指定流顺序，确保 ffprobe `disposition.default` 落在你想测的那条轨上（注意 `media.rs` 仍报第 1 轨 codec） |
| C-NOAUD-01 | P0 | **无音频流**（`-an` 纯视频 MP4，H.264 High yuv420p） | 预期原生可播（静音播放；后端/分离任务判空；理论/待E2E） | `ffmpeg -i in.mp4 -c copy -an out_noaudio.mp4`（实测 `media.rs` `audio_codec` 将为 `None`） |
| C-ELST-01 | P1 | **B 帧 + 默认 edit list**（`elst` `media_time=1024` 跳过 B 帧延迟，`start_time=0`） | 预期原生可播且首帧对齐 0（理论/待E2E） | `-c:v libx264 -preset veryfast -bf 3`（默认 `use_editlist=auto`） |
| C-ELST-02 | P1 | **`-movflags negative_cts_offsets`**（负 CTS 偏移写 `ctts`，video `elst` `media_time=0`） | 预期原生可播（理论/待E2E） | `-c:v libx264 -bf 3 -movflags negative_cts_offsets`（本代理实测 `start_time=0.0`） |
| C-ELST-03 | P1 | **禁用 edit list `-use_editlist 0`**：实测 `stream.start_time=0.066667`、`format.duration=3.066667`（视频内容 3.0s） | 边缘待实测（片头 66.7ms 偏移与尾部多 66.7ms；理论/待E2E） | `ffmpeg -f lavfi -i "testsrc2=rate=30:duration=3" -f lavfi -i "sine=d=3" -map 0:v -map 1:a -c:v libx264 -bf 3 -c:a aac -use_editlist 0 out.mp4` |
| C-ELST-04 | P0 | **音轨正偏移 `+0.35s` 含 `media_time=-1` 空编辑（dwell）**：音频 `start_time=0.326009`、`format.duration=3.349229` | 边缘待实测（`video.duration` 与音画偏移；理论/待E2E） | `ffmpeg -i base_v.mp4 -itsoffset 0.35 -i base_a.m4a -map 0:v -map 1:a -c copy out_delay.mp4`（实测生成 2 段 `elst` `[(326,-1),(3024,0)]`） |
| C-ELST-05 | P1 | **音轨负偏移 `-0.35s`**：edit list 裁掉前 0.373s 音频样本，音频 `duration=2.65s` | 边缘待实测（开头音频被切、片尾音轨早结束；理论/待E2E） | `ffmpeg -i base_v.mp4 -itsoffset -0.35 -i base_a.m4a -map 0:v -map 1:a -c copy out_adv.mp4`（实测 `elst` `[(2650,16459)]` + `Skip Samples`） |
| C-ELST-06 | P0 | **`-ss` 输出侧 `-c copy` 裁剪产生 `start_time=0.8` 与三处时长不一致**（`format.duration=1.267` vs `elst` 段长和 `2.067s` vs `stream.start_time=0.8`） | 边缘待实测（极易导致项目时长与 `<video>` duration 错位；理论/待E2E） | 先生成 `-g 60` 的 6s H.264，再 `ffmpeg -i in.mp4 -ss 1.2 -t 2.0 -c copy out_cut.mp4`（本代理实测完整复现） |
| C-ELST-07 | P0 | **代理转码对 C-ELST-04/05/06 源的时间归一化验证**：确认代理 `start_time≈0`、`duration` 与有效内容对齐、`mediaTimeMap` 不发生错误比例拉伸 | 预期代理可播且时间映射误差 < 50ms（理论/待E2E） | 用 8.1 通用代理命令（可加 `-vf "setpts=PTS-STARTPTS"`、`-af "asetpts=PTS-STARTPTS"` 归一化起点），代理后用 ffprobe 核对 `elst`、`start_time`、`duration` 与解码帧数，并用 E2E 检查 1min/5min 处字幕漂移（排除 scale 拉伸漂移） |

### 9.5 矩阵执行优先级建议

1. **第一批（P0，约 18 项）**：先跑 V-H264-01/02/03（基准确认 WebView2 正常）、V-HEVC-01/02/03/06（验证本机无 HEVC 扩展下的真实黑屏/有声无画表现）、V-AV1-01、V-MP4V-02、A-AAC-01/02、C-VFR-01、C-MOOV-02、C-AUD-01、C-NOAUD-01、C-ELST-04/06/07（时间轴映射压力测试）。
2. **第二批（P1）**：10-bit/4:2:2/4:4:4/HE-AAC（需外部样本）/MP3/AC-3/E-AC-3/VP9/avc3/旋转/faststart 对照/多音轨/负 CTS 与 `-use_editlist 0`。
3. **第三批（P2）**：SVT-AV1 对照、VP9 Profile 1/3、FLAC、PCM 24-bit、HEVC HLG/fMP4 等低频项。
4. 每项 E2E 记录统一字段（与工作区 `nativePlaybackProbe.ts` 对齐）：`canPlayType` 返回值（记录但不作为判据）、`loadedmetadata` 是否触发、`video.error.code`、`el.duration` vs 后端 `format.duration`、初始与 seek 后 `el.currentTime`、`videoWidth`/`videoHeight`、`totalVideoFrames` 增量、`audioTracks` 是否存在、实际发声轨语言/内容、`moov` 加载耗时与 Range 请求次数、最终代理触发原因与代理后校验指标。

---

## 10. 关键实测命令与证据附录（节选）

### 10.1 二进制编码器与系统查询原始输出要点（已在上文核对）

- `ffmpeg -version`：`N-92722-gf22fcd4483`，`built with gcc 8.2.1 (GCC) 20181201`；`libavcodec 58.42.102`，`libavformat 58.24.101`。
- `libx264` 版本横幅（编码日志实测）：`264 - core 157 r2935 545de2f`；`libx265`：`HEVC encoder version 2.9+9-f74003e88622`，`build info [Windows][GCC 8.2.1][64 bit] 8bit+10bit`（10-bit 流日志显示 `10bit` 库构建）。
- `ffmpeg -encoders` 中实验标记实测：`V..X.. libaom-av1`（X = experimental）、`A..X.. opus`（X = experimental）；`libx264`、`libx265`、`libvpx-vp9`、`mpeg4`、`libmp3lame`、`aac`、`ac3`、`eac3`、`flac`、`libopus` 无 X 标记（但 `flac`/`opus` 在 **MP4 muxer 层**另加 experimental 限制）。
- WebView2 注册表键：`HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}`，`name=Microsoft Edge WebView2 Runtime`，`pv=159.0.4402.78`。
- H.264 MFT 解码器：`HKLM:\SOFTWARE\Classes\CLSID\{62CE7E72-4C71-4D20-B15D-452831A87D9D}\InprocServer32` → `C:\Windows\System32\msmpeg2vdec.dll`，默认名称 `Microsoft H264 Video Decoder MFT`。

### 10.2 本报告解析工具方法说明

为精确核实 MP4 内部结构，本代理在 `%TEMP%\es_agent_b_1798211404_21503\` 编写了两个临时 Python 脚本（非项目文件，未写入仓库）：
1. `probe_summary.py`：调用本构建 `ffprobe -v error -show_format -show_streams -of json` 汇总 `profile/codec_tag_string/pix_fmt/level/r_frame_rate/avg_frame_rate/time_base/start_pts/start_time/duration/bit_rate/sample_rate/channels/channel_layout/color_*/disposition/tags/side_data_list`。
2. `atoms2.py`：纯 Python `struct` 按大端解析顶层 box（定位 `ftyp/moov/mdat` 精确偏移与大小）、`avcC`（profile_idc/compat/level_idc）、`hvcC`（`general_profile_idc`、compat 4 字节、`general_level_idc` 第 12 字节）、`av1C`（`seq_profile`、`seq_level_idx`、`tier`、bit depth 位域）、`vpcC`（profile、level、`byte6>>4` 得 bitDepth）、`esds`（递归 descriptor 长度域含 `0x808080` 四字节长度解析，提取 OTI 与 ASC hex）、`colr`（`nclx` 与 primaries/transfer/matrix 码值）、`mdcv`/`clli`（存在性搜索，结果 2018 muxer 均未写出）、`tkhd`（矩阵位置偏移 payload 40/52 字节处，验证 `w/h` 与旋转矩阵）、`elst`（version/count/有符号 `media_time` 与 `segment_duration`）。

### 10.3 边界与清理确认

- 业务代码、`Cargo.toml`、`package.json`、schemas、脚本、安装目录 `%LOCALAPPDATA%\EnglishShadow`（仅只读访问了 `AppData\Local\Programs\EnglishShadow\ffmpeg\` 哈希）均未改动。
- 临时目录中的 96 个 `.mp4/.m4a/.wav` 测试媒体已全部删除（共 46.56 MiB），仅保留小文本日志与 Python 脚本（44.6 KiB），未残留任何运行中的 ffmpeg/python 进程或 GUI 窗口。
