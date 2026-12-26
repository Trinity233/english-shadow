# English Shadow MP4 播放兼容：FFmpeg 兼容处理、媒体引擎优化与软件打包审查报告

- 子代理：**D（FFmpeg 兼容处理与软件打包审查）**
- 项目版本：v1.0.5（`HEAD = 5737516d7525360da4c86aed85802d3e9b927fac`）
- 测试日期：2026-12-25
- 测试边界：仅只读业务代码/构建脚本/NSIS 脚本/许可证文档并修改本报告；所有命令行测试在 `$TEMP/es_agent_d_ffmpeg01/` 完成，未启动 GUI 应用、未运行安装器、未改动 `%LOCALAPPDATA%\EnglishShadow` 用户数据；测试结束后已清理临时大文件（约 142 MB 测试媒体文件全部删除，仅保留数 KB 级 JSON/脚本记录供复核）。

---

## 0. 核心结论（先读这一节）

**核心问题：能否在保持软件轻量化的前提下，使用现有 FFmpeg 建立兼容播放机制？**

> **可以。建议「原生优先（WebView2 `<video>` 直接播放）+ 失败/不支持时按需生成 H.264 代理（复用现有随包 `ffmpeg.exe` 独立子进程）」，本轮不新增第二套媒体框架、不更换或升级 FFmpeg 二进制。**

- **体积零增量**：现有 NSIS 安装包（121.74 MB）与便携 zip（约 174 MB）已经打包了 `ffmpeg/ffmpeg.exe` 和 `ffmpeg/ffprobe.exe`（两个文件解压后共约 139 MB）。代理功能直接复用 `media::resolve_tool("ffmpeg")` 调用 `ffmpeg.exe`，安装包与便携包**新增体积为 0 字节**。
- **本轮不动 FFmpeg 二进制更稳妥**：现有 `ffmpeg.exe`（2018 Zeranoe 构建）能解码 HEVC（含 Main10、Main 4:2:2 10）、H.264（含 High 10）、VP9、AV1（经 `libaom-av1`）、MPEG-4、AC-3/E-AC-3/DTS/TrueHD/FLAC/Opus 等，配合 `libx264` 能产出完全符合 WebView2 `<video>` 要求的 H.264 `avc1` + AAC MP4。升级 FFmpeg 会增大安装包压缩体积约 30–70 MB、扩大静态库清单重审面并带来既有导出/字幕烧录回归风险，非本轮必需。
- **但有 3 个必须先处理的硬性问题**：
  1. **许可证声明严重失实（既有问题，非本次代理引入，但必须在公开分发前修复）**：随包的 `ffmpeg.exe` 和 `ffprobe.exe` **两者都是 `--enable-gpl --enable-version3`（整体 GPL-3.0-or-later）静态构建且含 `libx264`/`libx265`**，但 `THIRD_PARTY_NOTICES.md` §1.3 写成「FFmpeg 4.1（LGPL/GPL，取决于构建选项）」「FFprobe 5.1」「若未来更换为含 `--enable-gpl` 的构建须更新」「仅在烧录字幕时才重编码以避免引入 GPL」，§四.2 甚至写「对 FFmpeg 采用**不随包分发**的策略」，§五提到的 `licenses/` 目录**在工程、便携 staging 和本机安装目录中均不存在**。npm 原始包 `package.json` 自己就标明 `"license": "GPLv3"` / `"GPL-3.0"`。随包分发这两个二进制本身即负有 **GPL-3.0 许可证文本提供义务 + 对应源码（Corresponding Source）获取义务**，与是否生成代理无关。
  2. **任务建议命令中的 `-level:v auto` 在随包 2018 libx264 下实测直接失败**：报错 `Error parsing option 'level' with value 'auto'`。应**省略 `-level:v`**（默认即自动选最小级别：1080p30→4.0、4K30→5.1）或写数字级别（如 `4.1`/`5.1`）。
  3. **HDR10 与缓存目录策略需要谨慎设计**：
     - HDR10 只做 `-pix_fmt yuv420p` 不做 tone-map 会产生灰片/色彩失真且输出色彩标签丢失；做 `zscale+tonemap` 画质正确但 4K 原尺寸极慢（3 秒 4K 视频耗时 **14.8s**，约 0.2x 实时），**先降采样到 1080p 再做 tonemap** 可将 2 秒 4K HDR10 耗时压到 **4.6s**（按每秒源素材处理耗时 4.94s→2.30s 归一化，**处理吞吐提升约 2.15 倍**），同时代理体积缩小约 4–5 倍。
     - 代理缓存**强烈建议放在应用缓存目录 `%LOCALAPPDATA%\EnglishShadow\cache\playback_proxy\<projectId>\`** 而非项目文件夹内：启动时已对 `paths.cache_dir` 授予 `asset_protocol_scope().allow_directory(..., true)`（`src-tauri/src/main.rs:1951`），可直接用 `convertFileSrc` 播放；且避免项目改名（`rename_project`）被播放句柄卡死、删除项目送回收站（`delete_project`）时 GB 级代理撑爆回收站配额导致删除失败。同时注意 `paths.cache_dir` 固定在系统盘（C 盘当前可用约 36.8 GB），必须配容量上限/LRU 清理和磁盘空间预检。

---

## 1. FFmpeg / FFprobe 副本盘点、哈希、版本与路径解析

### 1.1 所有副本位置、大小与 SHA-256

注意：仓库 Git 根目录与工作区根目录是 `<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\`（含 `.git`、`.toolchain`、`.build-portable`），`english-shadow` 是其子目录。任务书中写的 `.toolchain/ffmpeg/` 与 `.build-portable/staging/...` 均位于**工作区根目录下**，不在 `english-shadow/` 子目录下。

| # | 路径 | 存在性 | `ffmpeg.exe` 大小 / SHA-256 | `ffprobe.exe` 大小 / SHA-256 | 是否与其他副本一致 |
|---|---|---|---|---|---|
| 1 | 工作区 `.toolchain/ffmpeg/` | 存在（源工具链目录） | 64,458,752 B<br>`c8abc49e7be62dde8e12972af373959e0076a7b8dc8040eb45978e0608f8781e` | 80,995,328 B<br>`f28c4751e7367205267025aaf0fcfc921e34d9b7edaa46bd9c8abaf367fc9051` | 基准（全部相同） |
| 2 | 工作区 `.toolchain/dl/package/`（由 `ff.tgz`/`fp.tgz` 解出） | 存在 | 同上 | 同上 | 完全相同 |
| 3 | `english-shadow/src-tauri/target/release/ffmpeg/` | **不存在** | — | — | release 目录仅有 `english-shadow.exe` 等编译产物，不内嵌 ffmpeg |
| 4 | 工作区 `.build-portable/staging/EnglishShadow/ffmpeg/` | 存在 | 同上 | 同上 | 完全相同 |
| 5 | 本机安装目录 `<USERPROFILE>\AppData\Local\Programs\EnglishShadow\ffmpeg\`（只读核查） | 存在 | 同上 | 同上 | 完全相同 |
| 6 | 额外发现：`D:\Program Files\EnglishShadow\ffmpeg\`（历史安装目录） | 存在 | 同上 | 同上 | 完全相同 |
| 7 | 额外发现：`research/repos/pawcast/node_modules/@ffmpeg-installer/win32-x64/ffmpeg.exe` 与 `@ffprobe-installer/win32-x64/ffprobe.exe` | 存在 | 同上 | 同上 | 完全相同（外部参考仓库 node_modules 内也是同一组二进制） |

打包压缩体积参考：`.toolchain/dl/ff.tgz` = 22,202,240 B，`fp.tgz` = 28,822,426 B，gzip 合计约 **48.7 MiB**（51.0 MB）。

### 1.2 重大发现：两个二进制版本并不一致（异版本混装）

虽然 `THIRD_PARTY_NOTICES.md` 把它们写成「FFmpeg 4.1 / FFprobe 5.1」，实测 `-version` 输出为：

| 二进制 | 实测 `-version` 首行 | 构建者/来源（结合 npm 包元数据） | 核心库版本 |
|---|---|---|---|
| **`ffmpeg.exe`** | `ffmpeg version N-92722-gf22fcd4483 Copyright (c) 2000-2018 the FFmpeg developers`<br>`built with gcc 8.2.1 (GCC) 20181201` | 2018-12-17 Zeranoe 静态构建（`ffmpeg.zeranoe.com`），经 npm `@ffmpeg-installer/win32-x64@4.1.0` 分发；该包 `package.json`：`"ffmpeg": "20181217-f22fcd4"`、`"license": "GPLv3"`、`homepage: https://ffmpeg.zeranoe.com/builds/win64/static/` | libavutil 56.24.101<br>libavcodec 58.42.102<br>libavformat 58.24.101<br>（约等于 FFmpeg 4.1 开发期 master） |
| **`ffprobe.exe`** | `ffprobe version 2023-02-13-git-2296078397-essentials_build-www.gyan.dev Copyright (c) 2007-2023`<br>`built with gcc 12.2.0 (Rev10, Built by MSYS2 project)` | 2023-02-13 gyan.dev essentials 构建，经 npm `@ffprobe-installer/win32-x64@5.1.0` 分发；该包 `package.json`：`"ffprobe": "20230213-2296078"`、`"license": "GPL-3.0"`、`homepage: https://www.gyan.dev/ffmpeg/builds/` | libavutil 58.1.100<br>libavcodec 60.2.100<br>libavformat 60.2.100<br>（FFmpeg 6.0 前夕 master，比 `ffmpeg.exe` 晚 **4 年多**） |

**为什么 `THIRD_PARTY_NOTICES.md` 会写 4.1 / 5.1**：作者把 npm 包装包的版本号 `4.1.0` / `5.1.0` 当成了 FFmpeg 版本号。实际 `ffprobe.exe` 不是 4.1 也不是 5.1，而是 2023-02-13 的 git master（libavcodec 60 对应 6.0 代）。

**异版本混装的实际影响（必须告知主 Agent）**：
1. **`ffprobe` 能探测成功 ≠ `ffmpeg.exe` 能解码或转封装成功**：2023 版 `ffprobe.exe` 原生认识较新的容器标签/编解码参数，而 2018 版 `ffmpeg.exe` 的 mov 封装器连 MP4 内 Opus/FLAC 默认标签都拒绝（见 §2.4 实测）。`media::probe` 只用 `ffprobe.exe`（`media.rs:108`），若仅凭 `probe` 成功判断兼容性会漏判。
2. **探测结果不含像素格式/Profile/HDR 信息**：`media.rs:6-15` 的 `ProbeResult` 只有 `duration_sec/width/height/fps/video_codec/audio_codec/audio_sample_rate/audio_channels`，**没有 `pix_fmt`、`profile`、`color_space`、`color_transfer`、`color_primaries`**。判断「是否需要代理（如 10-bit 转 8-bit、HDR10、特殊音频编码）」时，需扩展 ffprobe 探测字段（或直接查 `-show_entries stream=codec_name,profile,pix_fmt,color_space,color_transfer,codec_tag_string:stream_disposition=attached_pic`）。
3. **流选择不含封面图过滤**：`media.rs:138` 直接 `find(codec_type == "video")` 第一条视频流，未排除 `disposition.attached_pic=1` 的封面图流（正常 MP4 muxer 会把封面图放后面，但第三方 MP4 不一定）。代理显式用 `-map 0:V:0` 可规避（实测支持，见 §3.5）。
4. **第三套 FFmpeg 存在于 Python `av`**：sidecar 的 PyAV（`av` 16.1.0，`THIRD_PARTY_NOTICES.md` §2.1）内嵌了另一套新版 FFmpeg 动态库，跑在独立 Python 子进程里。**代理转码必须走 Rust 直接 spawn 外部 `ffmpeg.exe` 独立进程**，不要为了图方便把代理逻辑塞进 Python sidecar 用 PyAV 转码（否则引入 Python sidecar 长进程生命周期耦合、额外内存与许可证边界解释成本）。

### 1.3 `resolve_tool` 路径解析优先级与代码位置

所有外部 `ffmpeg.exe` / `ffprobe.exe` 调用统一走 `crate::media::resolve_tool`（`src-tauri/src/media.rs:19-53`）：

**优先级顺序**：
1. 环境变量 `ES_FFMPEG_DIR`：取 `<ES_FFMPEG_DIR>\<name>.exe`（加入候选列表首位）。
2. 从 `std::env::current_exe()` 所在目录开始逐级向上（`depth = 0..=6`，最多 7 层目录），每层依次检查 3 个位置：
   - `<dir>\ffmpeg\<name>.exe`
   - `<dir>\<name>.exe`
   - `<dir>\.toolchain\ffmpeg\<name>.exe`
3. 相对当前工作目录（CWD）的 `.`、`..`、`../..`、`../../..` 拼接 `.toolchain\ffmpeg\<name>.exe`。
4. 取**第一个 `is_file()` 为真**的候选返回；仅检查文件存在，**不检查文件哈希、版本、是否可执行**。

调用点核查：
- `src-tauri/src/media.rs:108`：`ffprobe`（`probe_with_retry` 在 `main.rs:480` 导入视频时调用）。
- `src-tauri/src/export7.rs:1062`：`ffmpeg`（导出/字幕烧录重编码）；`export7.rs:1579`：`ffprobe`（导出时长校验）。
- `src-tauri/src/separation.rs:207`：`ffmpeg`（抽取 48k 立体声 WAV 供分离）。
- `src-tauri/src/clips.rs:1571`：`ffmpeg`（片段音频导出）。
- `src-tauri/src/main.rs:1135`：`ffmpeg`（ASR 音频抽取，`kill_ffmpeg_tree` 用 `taskkill /PID <pid> /T /F` + `child.kill()`）；`main.rs:257`：`ffprobe` 路径上报前端。
- `src-tauri/src/waveform.rs` 与 `src-tauri/src/subtitle.rs`：**未发现直接 spawn `ffmpeg`/`ffprobe`**（波形读缓存 peaks，字幕烧录由 `export7.rs` 的 `subtitles` 滤镜完成）。

**各安装形态命中路径验证（静态逻辑核对 + 既有 E2E 证据）**：
- **NSIS 安装版**：exe 位于 `%LOCALAPPDATA%\Programs\EnglishShadow\EnglishShadow.exe`（或用户自定义 `D:\...`），`depth=0` 即命中 `<exe_dir>\ffmpeg\ffmpeg.exe`。
- **便携版 / 隔离临时目录**：exe 位于 `EnglishShadow\EnglishShadow.exe`，同样 `depth=0` 命中自带 `ffmpeg\`；`build_portable_package.py` 的 `verify_app` 与 `scripts/verify_installer.py` 均在清除 `ES_FFMPEG_DIR` 的干净环境中验证过 `ffprobe` 命中安装目录内路径（报告第 9.3 节亦记载通过）。
- **本机开发版**：`src-tauri/target/release/english-shadow.exe` 自身目录无 `ffmpeg/`，向上找到工作区根目录 `.toolchain/ffmpeg/`（`target/release` → `target` → `src-tauri` → `english-shadow` → 工作区根，第 4 层 `depth=3` 命中 `<ws>\.toolchain\ffmpeg\ffmpeg.exe`）。
- **风险点**：
  - 若用户/其他软件设置了 `ES_FFMPEG_DIR`，它会**无条件覆盖随包 FFmpeg**；若指向不含 ffmpeg 的目录或错误版本二进制，`resolve_tool` 返回 `None` 或执行失败，不会自动回退到自带目录（因为候选数组把环境变量路径放在最前，`find(is_file)` 若文件存在但版本不对就会直接用错版本）。**代理引擎建议优先用随包路径或在使用前做 `ffmpeg -version` 自检**。
  - `run_ffprobe`（`media.rs:81-98`）特意在独立线程执行并设置 `cmd.current_dir(exe.parent())` 以规避文件对话框导致的退出码 5 问题（代码注释记录）。新增代理 spawn `ffmpeg.exe` 时**应沿用这一模式**（新线程 spawn、显式 `current_dir(exe.parent())`、`-nostdin`、stdout/stderr 双管道异步消费防死锁）。

---

## 2. FFmpeg 编译参数与实测能力矩阵

### 2.1 完整编译配置（实测 `ffmpeg.exe -version`）

```text
configuration: --enable-gpl --enable-version3 --enable-sdl2 --enable-fontconfig --enable-gnutls --enable-iconv --enable-libass --enable-libbluray --enable-libfreetype --enable-libmp3lame --enable-libopencore-amrnb --enable-libopencore-amrwb --enable-libopenjpeg --enable-libopus --enable-libshine --enable-libsnappy --enable-libsoxr --enable-libtheora --enable-libtwolame --enable-libvpx --enable-libwavpack --enable-libwebp --enable-libx264 --enable-libx265 --enable-libxml2 --enable-libzimg --enable-lzma --enable-zlib --enable-gmp --enable-libvidstab --enable-libvorbis --enable-libvo-amrwbenc --enable-libmysofa --enable-libspeex --enable-libxvid --enable-libaom --enable-libmfx --enable-amf --enable-ffnvcodec --enable-cuvid --enable-d3d11va --enable-nvenc --enable-nvdec --enable-dxva2 --enable-avisynth --enable-libopenmpt
```

关键确认：
- 确认是 **2018 年 `N-92722-gf22fcd4483`** 构建，且 `--enable-gpl --enable-version3`（整体 **GPL-3.0-or-later**），含 `--enable-libx264`、`--enable-libx265`、`--enable-libass`、`--enable-gnutls`（**未启用 OpenSSL**，无 OpenSSL 与 GPL 冲突问题）。
- `ffprobe.exe`（2023 gyan essentials）同样 `--enable-gpl --enable-version3`，含 `libx264`/`libx265`/`librubberband`(GPL)/`libsrt`(MPL-2.0)/`libssh`(LGPL-2.1)/`libzmq`(MPL-2.0) 等。

### 2.2 解码器（`-decoders` 实测 + 部分实际转码验证）

| 编解码 | 解码器名称与标志 | 实测/说明 |
|---|---|---|
| H.264 | `h264` (`VFS..D`) | 支持 8-bit Baseline/Main/High，**实测 High 10 (`high10`, `yuv420p10le`) 也能解码成功** |
| HEVC | `hevc` (`VFS..D`) | 实测 Main10 (`yuv420p10le`) 1080p/4K 解码正常；**Main 4:2:2 10 (`main422-10`) 编码后实测解码成功 (rc=0)**；硬件设备支持 `dxva2 / d3d11va / cuda`（`-h decoder=hevc`） |
| AV1 | **无 native `av1` 解码器**；仅有 `libaom-av1` (`V....D`) | 2018 版原生 AV1 解码器尚未合入（原生 `av1` 解码器 2020 年才进 FFmpeg）。实测 `libaom-av1` 解码 AV1 MP4 **成功（无需 `-strict`）**；**显式 `-c:v av1` 会失败**（无此解码器）。另 `ffprobe.exe`（2023 版）有 native `av1` 解码器，注意两者不同 |
| MPEG-4 / VP9 / VP8 | `mpeg4` / `vp9` / `vp8` | 均原生支持解码 |
| AAC / MP3 / MP2 | `aac` / `mp3` / `mp2` | 原生支持 |
| AC-3 / E-AC-3 | `ac3` / `eac3` | 原生支持解码 |
| DTS / TrueHD / MLP | `dca`（解码器列显示 `dca`，codec `dts`）/ `truehd` / `mlp` | **均支持解码**（对 Dolby/DTS 蓝光音频 MP4 转立体声代理非常有用） |
| Opus / FLAC / Vorbis / ALAC | `opus` / `flac` / `vorbis` / `alac` | 均支持解码 |
| PCM | `pcm_s16le` / `pcm_s24le` 等 | 支持解码（**封装进 MP4 不支持**，见 §2.4） |

### 2.3 编码器与像素格式（`-encoders` + 转码实测）

| 编码器 | 实测结果 | 备注 |
|---|---|---|
| `libx264` | **完全可用** | `yuv420p` + `profile:v high` + `-tag:v avc1` 实测输出 `codec_tag=0x31637661`（即 ASCII `avc1`）。`-profile:v baseline/main/high` 均可编码；`baseline` 实际输出 `Constrained Baseline`（对兼容性更好）。注意：若预设 `ultrafast` 或源过于简单导致未使用 CABAC/8x8 特征，x264 会自适应降为 `Constrained Baseline`，属正常现象 |
| `libx264` level | **`-level:v auto` 报错**；`-level:v 4.1`/`5.1` 或省略正常 | 实测 `-level:v auto` 报 `Error parsing option 'level' with value 'auto'`。省略时自动选级：1080p30 → `level 40`，4K30 → `level 51` |
| 原生 `aac` | **完全可用** | 输出 AAC-LC（无 `libfdk_aac` 编码器），`-b:a 160k -ac 2 -ar 48000` 实测通过 |
| `libx265` | 可用（仅用于测试素材生成） | 可生成 Main10 HDR10 / 4:2:2 10 测试源 |
| `libaom-av1` | **实验性编码器（`A..X..` / `V..X..` 含 `X` 标记），必须加 `-strict -2`** | 2018 版编码极慢：实测 1080p 3 秒测试源跑了 5 分钟以上仍未完成（主动中止）；**绝不可用于代理编码**。仅 AV1 解码可用 |
| `libvpx` / `libvpx-vp9` | 可用（仅用于测试素材） | 注意 VP9 `libvpx` 对奇数分辨率会静默向下取偶（实测 853x481 crop 经 VP9 输出变 852x480） |

### 2.4 MP4 封装器（`mp4` muxer）对音频/字幕标签的实测结果

这是决定「原 MP4 在哪些组合下容器内封装合法 / 能否简单 `-c copy` 修补」的关键实测。测试输入：48 kHz 5.1 声道 3 秒 WAV 转码进 `.mp4`（以及 MKV 转封装 `-c copy` 进 `.mp4`）：

| 源音频编码 | 2018 `ffmpeg.exe` 封装进 `.mp4` 结果 | 输出 `codec_tag` | 容器层说明与对 WebView2 的意义 |
|---|---|---|---|
| `aac` | **成功 (rc=0)** | `mp4a` (`0x6134706d`) | 最稳妥目标，代理音频统一转 AAC |
| `mp3` | **成功 (rc=0)** | `mp4a` | 容器可写；但 MP3-in-MP4 非所有平台最佳支持，重编码 AAC 成本低 |
| `ac3` | **成功 (rc=0)** | `ac-3` (`0x332d6361`) | 容器合法；WebView2/Edge 对 AC-3 播放依赖系统/Edge Dolby 解码支持，不保证所有机器可播 |
| `eac3` | **成功 (rc=0)** | `ec-3` (`0x332d6365`) | 同上（Dolby Digital Plus），不保证所有机器可播 |
| `opus` | **默认失败 (rc=1)** | — | 报错：`opus in MP4 support is experimental, add '-strict -2' if you want to use it`。即使加 `-strict -2` 写入 `Opus` tag，Chromium/WebView2 对 Opus-in-MP4 支持也不稳定。**含 Opus 音轨的 MP4 若要修容器必须转码 AAC，不能 `-c copy`** |
| `flac` | **默认失败 (rc=1)** | — | 报错：`flac in MP4 support is experimental, add '-strict -2'...`。同样应转 AAC |
| `pcm_s16le` / `pcm_s24le` | **失败 (rc=1)** | — | 报错：`Could not find tag for codec pcm_s16le in stream #0, codec not currently supported in container`。即使源 MP4 里有非标准 PCM 音轨，也不能直接 copy 修补，必须转 AAC |
| `alac` | **失败 (rc=1)** | — | 报错：`Could not find tag for codec alac`（2018 `mp4` muxer tag 表未收录 alac，`mov` muxer 才支持）。ALAC 音轨若需代理必须转 AAC |
| `vorbis` | **竟然成功 (rc=0)，但 tag 写成 `mp4a`** | `mp4a` | 非标准封装（`mp4a` 标签下塞 Vorbis payload），**高度疑似在 WebView2 中无法解码**，说明「封装成功 ≠ 播放兼容」，**代理不要对未知编码音频做 stream copy，统一转 AAC** |
| `subrip` (SRT 字幕流) | **失败 (rc=1)** | — | 报错：`Could not find tag for codec subrip in stream #0, codec not currently supported in container`（2018 MP4 muxer 只收 `mov_text` 字幕）。`mov_text` 可封装，但默认映射不会自动选中它 |

**结论**：源 MP4 内部音频编码组合五花八门（AAC、MP3、AC-3、E-AC-3、TrueHD、DTS、Opus、FLAC、PCM、ALAC、Vorbis 等），**「只重封装 `-c copy` 视频 + 尝试 copy 音频」在大量组合下会直接失败或产出让 WebView2 静默无声的容器。代理方案统一重编码音频为 AAC-LC（或直接保留 AAC 流 `-c:a copy` 以省 CPU——若源已是 AAC-LC 且采样率/声道兼容，copy 音频也可行，但为规避多声道 AAC 下混问题统一 AAC 编码最稳）**。

### 2.5 硬件加速与本机 GPU 实测

**本机硬件环境**（`Get-CimInstance` 实测）：
- GPU：**AMD Radeon 780M Graphics**（驱动 32.0.31033.4002，核显 RDNA3，仅 1 块显卡，无 NVIDIA 独显、无 Intel 核显）。
- CPU：**AMD Ryzen 7 8745HS**（8 物理核 / 16 逻辑核）。
- `-hwaccels` 实测输出（注意有重复项）：
  ```text
  cuda
  dxva2
  qsv
  d3d11va
  qsv
  cuvid
  ```
  无 `amf` hwaccel（AMD AMF 在本构建中只有编码器 `h264_amf`/`hevc_amf`，解码走 D3D11VA/DXVA2）。

**硬件编码器运行时实测（`-encoders` 列表里有 ≠ 运行时可用）**：

| 编码器 | 运行时测试结果 | 报错原文 / 输出参数 | 耗时（1080p 3s 测试源） |
|---|---|---|---|
| `h264_nvenc` | **失败 (rc=1)** | `[h264_nvenc] Cannot load nvcuda.dll`（无 N 卡驱动） | 0.11s 失败 |
| `h264_qsv` | **失败 (rc=1)** | `[h264_qsv] Error initializing an internal MFX session: unsupported (-3)`（无 Intel GPU） | 0.76–0.95s 初始化后才失败 |
| `h264_amf`（默认参数） | **成功 (rc=0)** | 默认输出 **`profile=Main`, `level=42`**, `pix_fmt=yuv420p`, tag `avc1`（默认未开 High profile！） | 2.01s（含 AMF 初始化开销） |
| `h264_amf`（`-profile:v high -level:v 4.1 -b:v 8M -g 60`） | **成功 (rc=0)** | 输出 **`profile=High`, `level=41`**, `yuv420p`, tag `avc1` | 1.11s（约 86 fps） |
| `h264_amf`（真实 HEVC Main10 源 + AAC 音轨） | **成功 (rc=0)** | `fps=86`, `speed=2.85x`，输出 High Profile MP4 正常 | 1.205s |

硬件编码结论与注意点：
- **`h264_nvenc` 和 `h264_qsv` 在本机初始化失败，证明硬编必须先做「真实试编码自检 + 失败回退 libx264」**，绝不能只看 `-encoders` 列表。自检可用 0.1 秒 lavfi 空跑或直接捕获首轮转码 stderr 含 `Error initializing output stream` 后回退。
- **`h264_amf` 在本机可用**，但注意：AMF 默认输出 **Main profile**（需显式 `-profile:v high`）；AMF 没有 x264 那样的 CRF 质量模式（需要 `-b:v` 目标码率控制，4K 需按分辨率给足码率）；小文件转码时 AMF 初始化开销明显，3 秒素材总耗时（1.1–2.0s）与 `libx264 -preset veryfast`（0.90s）相差无几。**建议默认用 `libx264`（CRF 画质稳定、码率更省、行为可预期），把 AMF 留作可选加速项，不作为默认。**

**硬件解码实测（对 `-hwaccel` 陷阱的关键验证）**：

| 测试命令组合（输入均为 1080p HEVC Main10） | 结果 | 说明 / 耗时 |
|---|---|---|
| **纯软件解码（不加 `-hwaccel`）** + libx264 veryfast | **rc=0，0.83s** | **最快、最稳**，输出 `yuv420p` 与源亮度均值完全一致 |
| `-hwaccel d3d11va`（默认，不指定 output_format）+ `-vf format=yuv420p` | rc=0，但 **2.02s（比软件解码慢 2.4 倍）** | 自动插入下载/转换滤镜，兼容但不提速 |
| `-hwaccel dxva2`（默认）+ `-vf format=yuv420p` | rc=0，但 **1.61s（慢于软件解码）** | 同上 |
| `-hwaccel d3d11va -hwaccel_output_format d3d11` + `-vf hwdownload,format=yuv420p` | **失败 rc=1** | `Failed to configure output pad on Parsed_hwdownload_0`，`Invalid argument`（10-bit 源硬件表面是 P010，不支持直接 download 成 `yuv420p`） |
| `-hwaccel d3d11va -hwaccel_output_format d3d11` + `-vf hwdownload,format=nv12` | **失败 rc=1** | 同上（位深不匹配，10-bit 表面不能下载成 8-bit `nv12`） |
| `-hwaccel d3d11va -hwaccel_output_format d3d11` + `-vf hwdownload,format=p010le,format=yuv420p` | **成功 rc=0**（wall 1.28s） | 必须按位深匹配 `format=p010le`（8-bit 源则用 `nv12`），对固定滤镜模板很不友好 |
| `-hwaccel d3d11va`（默认）+ `-vf hwdownload,format=yuv420p` | **失败 rc=1** | `Failed to inject frame ... Function not implemented`（默认模式帧已是软件帧，不能再 `hwdownload`） |
| `-hwaccel d3d11va`（默认）+ 4K HDR10 `zscale+tonemap` | rc=0，wall **17.12s**（慢于纯软件 14.8s） | 硬解加速被 CPU 单线程 tonemap 瓶颈完全抵消 |
| `-hwaccel d3d11va -hwaccel_output_format d3d11` + `hwdownload,format=p010le,zscale...`（4K HDR） | **失败 rc=1** | `Impossible to convert between the formats supported by the filter ... auto_scaler_0`，`Function not implemented` |
| `-hwaccel cuda` | **失败 rc=1** | `Cannot load nvcuda.dll`，`Device creation failed` |

**硬件解码结论**：在本机（AMD 780M）上，无论 D3D11VA 还是 DXVA2，用于「代理离线转码 + 像素格式转换」**都比纯 CPU 解码更慢，且显式 `hwdownload` 滤镜在 10-bit/8-bit 切换和复杂色彩滤镜链前极易协商失败**。因此代理引擎**默认必须走纯软件解码（不要传 `-hwaccel`）**，软件回退就是默认路径，无需承担硬件解码回退复杂度。

---

## 3. 代理转码质量、时间轴保真与进程控制实测

### 3.1 推荐代理参数（实测通过版）

以下命令均在 `$TEMP` 用 3 秒 HEVC Main10 素材实测通过（rc=0，ffprobe 校验视频 `h264` / `High` / `yuv420p` / `tag=avc1`，音频 `aac` / `LC` / 48000 Hz / stereo，`start_time=0.000000`）。

**(A) SDR（BT.709 / 常规色彩空间）源 → 1080p 内 H.264 代理**：

```bash
ffmpeg.exe -y -hide_banner -nostdin \
  -i "<source.mp4>" \
  -map 0:V:0 -map 0:a:0? -sn -dn \
  -vf "scale='min(1920,trunc(iw/2)*2)':'min(1080,trunc(ih/2)*2)':force_original_aspect_ratio=decrease:flags=lanczos+accurate_rnd:out_color_matrix=bt709:out_range=tv,pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p" \
  -c:v libx264 -preset veryfast -crf 20 -pix_fmt yuv420p -profile:v high -tag:v avc1 \
  -colorspace bt709 -color_primaries bt709 -color_trc bt709 \
  -c:a aac -b:a 160k -ac 2 -ar 48000 \
  -movflags +faststart -progress pipe:1 -nostats \
  "<proxy>.part.mp4"
```

> 注意：上面给出的缩放表达式含 `force_original_aspect_ratio=decrease` 后的二次偶数 `pad`，建议主 Agent 实现时先计算整数目标宽高 `(tw, th)`（在 Rust 侧按源宽高比算好不超过 1920x1080 的偶数 `tw/th`，直接传 `scale=tw:th`）——**Rust 侧算整数偶数宽高比用字符串表达式更可靠、更易测试**（见 §3.2 奇数宽高分析）。核心编码参数为：
> `-c:v libx264 -preset veryfast -crf 20 -pix_fmt yuv420p -profile:v high -tag:v avc1`（**去掉 `-level:v auto`**）+ 输出色彩标记 `-colorspace bt709 -color_primaries bt709 -color_trc bt709`（实测可正确写入 `color_space/color_transfer/color_primaries=bt709`，避免未标记时播放器猜错矩阵）。

**(B) HDR10（BT.2020 / `smpte2084` PQ）源 → 1080p H.264 SDR 代理**：

- **已带色彩标签的 HDR10**（实测 `proxy_hdr_tonemap_hable` rc=0）：
  若保留 4K 原尺寸，滤镜链为 `zscale=t=linear:npl=100,tonemap=hable:desat=0,zscale=t=bt709:p=bt709:m=bt709:r=tv,format=yuv420p`，但极慢（见 §3.3）。**推荐先降采样到 1080p 再 tone-map**（实测 rc=0，大幅提速）：
  ```text
  scale=1920:1080:flags=bicubic:out_color_matrix=bt2020nc:out_range=tv,format=yuv420p10le,zscale=t=linear:npl=100,tonemap=hable:desat=0,zscale=t=bt709:p=bt709:m=bt709:r=tv,format=yuv420p
  ```
  （具体宽高由 Rust 按偶数算好后替换 `1920:1080`；输出同样加 `-colorspace bt709 -color_primaries bt709 -color_trc bt709`。）
- **色彩标签缺失（unspecified）的 HDR10（例如部分手机/相机编码或流被剥离 `colr` 标签）——重要实测坑**：
  - 裸跑 `zscale=t=linear...` 直接报错 **`code 3074: no path between colorspaces`**，整个转码中止。
  - 只在 `zscale` 上补 `tin=smpte2084:pin=bt2020:min=bt2020nc:rin=tv` **依然报 `3074: no path between colorspaces`**（实测失败）！因为 2018 版 zscale 严格依赖 AVFrame 上的色彩属性而非仅看自身覆盖参数。
  - **实测可用的修复写法**：在 `zscale` 前插入 **`setparams`** 滤镜强制给帧打标签：
    ```text
    setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=limited,zscale=t=linear:npl=100,tonemap=hable:desat=0,zscale=t=bt709:p=bt709:m=bt709:r=tv,format=yuv420p
    ```
    实测在未打标签的 HDR10 输入上 rc=0 成功输出（验证文件大小 757 KB，正常解码）。
  - 因此主 Agent 在实现 HDR 分支时应先读 `ffprobe` 的 `color_transfer`（`smpte2084` 为 HDR10 PQ，`arib-std-b67` 为 HLG）与 `color_space`：若 `color_transfer` 为 `smpte2084` 而 `color_space` 缺失/异常，用 `setparams` 补齐；若三者齐全则直接 `zscale`（加 `setparams` 也是幂等安全的，统一加 `setparams` 模板更简单，只要输入参数来自 ffprobe 实际探测值，未知值回退到 bt709）。

### 3.2 分辨率/帧率上限与奇数宽高实测（重点坑）

- **libx264 分辨率与帧率能力**：在本机无硬编码 4K 限制问题，软件编码支持 1080p、4K（3840x2160@30 自动选 Level 5.1）甚至更高分辨率。但 **WebView2 软解 H.264 4K 较吃 CPU、硬解 4K 需要显卡解码支持，且代理目的是降低解码压力，建议将代理上限设为 1920x1080**（除非用户明确需要 4K 剪辑查看细节）。帧率保持源帧率（不额外加 `-r`，避免重采样改变音画同步；`avg_frame_rate` 实测保持 30/1 与原一致）。若源是 120/240 fps 高帧率素材，可考虑代理上限 60 fps（需评估播放同步），本轮常规 24/25/30/60 fps 直接保留即可。
- **奇数分辨率实测（853x481，真实奇数帧源用 `gbrp` 编码避免 crop 在 yuv420p 上自动取偶）**：

| 滤镜处理 | 退出码 | 输出宽高 / 报错 |
|---|---|---|
| 不加 scale（仅 `-pix_fmt yuv420p`） | **rc=1 失败** | `[libx264] width not divisible by 2 (853x481)` |
| 仅加 `-vf format=yuv420p` | **rc=1 失败** | 同样报 `width not divisible by 2 (853x481)`（`format` 不改尺寸） |
| `scale=trunc(iw/2)*2:trunc(ih/2)*2` | rc=0 | 输出 **852x480**（每边最多裁掉 1 像素） |
| `pad=ceil(iw/2)*2:ceil(ih/2)*2` | rc=0 | 输出 **854x482**（右侧/下侧各补 1 像素黑边，不丢画面内容） |

- **结论**：`yuv420p` 要求宽高均为偶数，**必须把偶数处理写进代理滤镜链**，否则遇到 853x481、1919x1079、720x405（例如部分 720p 片源高度为 405？405 是奇数！720x405 画面经 x264 yuv420p 必失败）等视频必崩。推荐 Rust 侧先算目标整数宽高（`tw = floor(w * scale / 2) * 2` 或 `ceil`），用 `pad=ceil(iw/2)*2:ceil(ih/2)*2` 保底奇数边界，同时显式保证 `scale` 输出偶数。

### 3.3 转码速度与画质实测数据（本机 Ryzen 7 8745HS，纯软件）

3 秒测试源（HEVC Main10，CRF 20，`veryfast`，输出 H.264）实测：

| 场景 | 输入规格 | 滤镜/转换方式 | 输出参数 | 实测墙钟耗时 | 等效实时倍速 / fps | 输出码率与大小特征 |
|---|---|---|---|---|---|---|
| SDR 1080p（`proxy_sdr_default_vf`） | 1920x1080 30fps Main10，bt709 | 默认自动转换（与显式 `scale...out_color_matrix=bt709,format=yuv420p` 完全一致，YAVG 均 125.94） | H.264 High@4.0 + AAC 160k 立体声 | **0.90s**（编码器有效 fps ≈115） | **3.33x–4.8x**（进程含启动开销 wall 0.9s，纯编码 `speed=4.81x`） | 视频约 4.48 Mbps（约 1.6 GB/小时；`veryfast` CRF 20 下偏高，长片可按 CRF 21–23 调整） |
| HDR10 4K 仅格式转换（不做 tone-map） | 3840x2160 30fps Main10，bt2020nc / smpte2084 | `-pix_fmt yuv420p`（自动 scale） | H.264 High@5.1，4K 输出，未标色彩空间 | **3.23s**（`speed=0.763x`，约 23 fps） | 0.76x | 视频约 21.5 Mbps（**约 9.6 GB/小时，体积巨大**），且 **PQ 曲线被直接压成 8-bit 造成发灰/对比度失真** |
| HDR10 4K 全分辨率 tone-map | 同上 | `zscale(t=linear)→tonemap(hable)→zscale(bt709)→format` | H.264 High@5.1，4K | **14.82s** | **0.20x（约 6 fps）** | 亮度 YAVG 从 126.4 提升到 **144.03**（色调映射恢复正常 SDR 亮度对比），但长片代理时间不可接受 |
| HDR10 4K **先降采样 1080p 再 tone-map** | 同上（2 秒源） | `scale(1920x1080,bt2020nc)→zscale→tonemap→zscale→format` | H.264 High@4.0，1080p | **4.60s（2 秒片，每秒源素材折合 2.30s）** | **约 0.43x（端到端约 13 fps）** | 按每秒源素材处理耗时对比，**比 4K 原尺寸 tonemap 快约 2.15 倍（4.94s/s → 2.30s/s）**，且 1080p 代理体积比 4K 缩小约 4–5 倍；建议所有 >1080p 代理默认先降采样 |

- 为什么 `zscale`/`tonemap` 这么慢：`-filters` 标志列显示 `tonemap` 为 `...`（**不支持 slice threading**），`zscale` 为 `..C`（**也不支持 slice threading**），只能单线程逐帧做浮点线性变换；`-filter_threads` 选项在 2018 版本存在，但对非线程化滤镜不起并行作用。这是老版本 FFmpeg 做 4K HDR 转码的固有短板。
- 输出未显式加 `-colorspace bt709` 时，实测 ffprobe 输出流里**不含 `color_space`/`color_transfer`/`color_primaries` 字段**（未写入 `colr` atom）。SDR BT.709 播放器默认猜 bt709 影响不大，但 HDR 转 SDR 后若不写 bt709 标签，WebView2 若按 HDR/广色域误解释就会再次偏色，**所以输出色彩标签参数强烈建议加上**。

### 3.4 音频下混、无音轨与 AAC priming/edit list 实测

1. **5.1 下混立体声**：`-ac 2 -ar 48000` 实测将 6 声道 5.1 输入正确转为 `channels=2, channel_layout=stereo, sample_rate=48000` AAC-LC，无需额外写 `pan` 系数（FFmpeg 内置 5.1→stereo 标准下混矩阵）。若用户源为 7.1 同理自动下混。
2. **无音轨源**：输入仅有视频流时，命令中即使带 `-c:a aac -b:a 160k`，**只要配合 `-map 0:V:0 -map 0:a:0?`（`?` 表示音频流可选）或不加 `-map` 让 ffmpeg 自动选择音轨，输出就不会强行生成静默音轨**（实测 `proxy_noaud` rc=0，仅含 1 条视频流，时长精确 3.000s）。这符合任务要求「保持无音轨，不强行加静默音轨」。
   - **代码陷阱**：**不能直接复用 `export7.rs:1635` 的 `validate_exported_file` 来验收代理**！该函数第 1644–1646 行强制要求 `audio_codec.is_some()`（否则报「导出文件缺少音频流」），第 1662–1666 行强制要求音频流时长；无音轨视频生成代理后会被误判失败。代理需写自己的轻量校验（视频流存在、codec_name=`h264`、pix_fmt=`yuv420p`、时长匹配；有源音轨时再校验代理音轨）。
3. **AAC 编码延迟 priming 与 edit list（`ffprobe` 实测）**：
   - 3.0s 48kHz 5.1 WAV → AAC 160k MP4（`+faststart`，不带 `-shortest`）：
     - 首个音频包 `pts_time = -0.021333`（即 -1024 samples 编码器 priming，`flags=KD_` discard 标记）；
     - MP4 muxer 写入 **`elst` edit list**，因此用随包 `ffprobe.exe` 读取：`stream.start_time = 0.000000`，`stream.duration = 3.000000`，`format.duration = 3.000000`；末尾包被 edit list 精确截断（最后包 `duration_time=0.013333`）。
     - 加 `-t 3` 与不加 `-t` 结果完全一致。
   - **结论**：MP4 edit list 机制已正确处理原生 AAC 编码器 priming，**WebView2 `<video>` 支持 MP4 edit list**，不会因为 priming 产生 21ms 的起始偏移或时长多 21ms 的问题。
   - **时间轴校验容差**：源 `project.source.video.duration_sec` 来自 ffprobe `format.duration`（`media.rs:144`）。代理验收建议以**视频流时长和 format 时长**为准，容差取 `max(0.2s, expected * 0.002)`（比 `export7.rs:439` 的 `2.5s` 宽放更严格，适合跟读逐句同步；0.2s 足以吸收 AAC 帧长 21.3ms 与最后一帧舍入）。另外不要对视频加 `-shortest`（当音轨略短时 `-shortest` 会把视频最后一帧切短，如前文 `hevc_sdr_a.mp4` 音轨被 `-shortest` 截成 2.922s 而视频 3.0s 的不一致现象）。

### 3.5 流映射（`-map`）与多流容器陷阱

实测：
- 当 MP4 含 `attached_pic=1` 封面图流（如音频转封装或某些下载器产出的 MP4）时，`-map 0:V:0`（大写 `V`）在 2018 版 ffmpeg 中**可用且正确选中非封面视频流**（测试选中 640x360 主视频）。
- `-map 0:a:0?` 处理无音轨源不会报错；若源有多个音轨（例如外语轨 + 中文轨），`0:a:0?` 选第一条音轨（也可按 `project` 需要改为选默认 disposition 音轨，需在 ffprobe 里读 `disposition.default`）。默认不加 `-map` 时 ffmpeg 自动选「最佳」音轨（通常声道数最多的，如 5.1 AC-3 而非立体声 AAC），行为不可控，建议显式 `-map`。
- `-sn -dn` 显式丢弃字幕流与 data/timecode 流，避免将 `subrip`/`ass`/`bin_data` 带入 MP4 封装失败。注意 `-map` 与 `-sn` 一起写时显式 map 优先，语法兼容无冲突（已实测 `-map 0:V:0 -map 0:a:0? -sn -dn` rc=0）。

### 3.6 老版本 `-progress pipe:1 -nostats` 输出格式与进度/ETA 计算

实测（`hw_amf_real` 与软件编码）：**2018 版完全支持 `-progress pipe:1 -nostats`**，输出 `key=value` 文本块，键集合固定为：
`frame, fps, stream_0_0_q, bitrate, total_size, out_time_us, out_time_ms, out_time, dup_frames, drop_frames, speed, progress`。

样本：
```text
frame=88
fps=86.23
...
out_time_us=2880000
out_time_ms=2880000
out_time=00:00:02.880000
speed=2.82x
progress=continue
```
结束块最后一行是 `progress=end`。

**关键坑与解析规则**：
1. **`out_time_ms` 名字骗人**：实测 `out_time_ms=2880000` 对应 `out_time=00:00:02.880000`，即 **`out_time_ms` 的单位是微秒（µs），不是毫秒**（`out_time_us` 与它数值完全相同，本构建两个键都会输出）。
2. 本工程 `export7.rs:1341-1364` **已经写对了**：优先解析 `out_time_us`，回退 `out_time_ms` 时同样除以 `1_000_000.0`（µs → s），再回退解析 `HH:MM:SS.ffffff` 的 `out_time`，并在收到 `progress=` 行时结算一个统计块（节流 250ms 发一次前端事件，`progress=end` 强制结算）。**代理功能直接复用这套解析逻辑和 `compute_eta_rust`（`export7.rs:443`）即可**，无需重复造轮子。
3. `speed` 早期块可能是 `0.00x` 或 `-0.0`，ETA 计算必须等 `elapsed >= 0.5s && processed > dur*0.02 && speed > 0`（`compute_eta_rust` 已有这些保护）。
4. **不要用 `speed` 直接算百分比**，百分比用 `processed_sec / source_duration_sec` 并 clamp 到 `[0, 99.8]`（完成后置 100），避免 CRF 不同段落波动导致进度条倒退（参考 `export7.rs:1374` 的 `processed.max` 单调递增处理）。

### 3.7 取消子进程 `kill`、`.part` 文件清理与退出钩子实测

实测（Python `subprocess.Popen` 模拟 Rust `Child` 的 Windows `TerminateProcess` 行为）：
- 正在编码 4K 视频的 `ffmpeg` 进程，调用 `kill()` 后：
  - `kill()` → `wait()` 完成耗时 **0.125s**，返回码为 1（非 0）。
  - 进程退出后**立即 `os.remove` 删除临时文件成功**，无文件句柄残留（Windows 下只要 `kill` 后调用 `child.wait()` 回收并确认子进程退出，句柄就会释放；不要在 `kill` 后未 `wait` 就去删文件）。
  - 被杀掉后残留的 MP4 文件用 ffprobe 读取报错 **`moov atom not found`（Invalid data found when processing input）**，**完全不可播放**（即便加了 `+faststart`，faststart 也是编码全部完成后做第二遍移动 moov，中途杀掉照样没有完整 moov）。所以**绝不能把未完成的 `.part` 路径喂给 `<video>`**。
- **临时文件命名陷阱**：实测输出路径写成 `xxx.mp4.part` 而不传 `-f mp4` 时，ffmpeg 2018 直接报错退出（rc=1）：`Unable to find a suitable output format for '...test.mp4.part'`。必须：
  - 沿用 `export7.rs:427` 的 `part_path_for` 约定，命名为 **`{stem}.part.mp4`**（以 `.mp4` 结尾自动推断 mp4 muxer），或者额外传 `-f mp4`（建议两者都做，双保险）。
  - 建议临时名带 PID/随机序号（如 `{stem}.part-{pid}-{seq}.mp4`，与 `store.rs:100-105` 原子写临时文件防并发冲突的做法一致），避免多实例同时生成同一代理互相覆盖 `.part`。
- **退出清理**：主程序退出时已有 `export7::kill_running_export_on_app_exit()`（在 `main.rs:2087` 调用），代理转码也**必须接入同样的应用退出 kill 钩子**，否则用户关掉 English Shadow 后后台 `ffmpeg.exe` 还会继续跑几十分钟做无头代理转码，占满 CPU 并持有缓存文件锁。同时注册到 `state.tasks`（参考 `separation.rs:564` `state.tasks.create` / `try_start` / `commit_if_not_cancelled`）可自动获得统一取消与「任务运行中禁止删除项目」保护（`main.rs:353` 检查了 `t.status.is_terminal()`）。

### 3.8 Windows 磁盘空间不足预检与模拟

- **不新增 crate 即可实现**：
  - `Cargo.toml` 当前没有 `fs2`；`Cargo.lock` 中有传递依赖 `sha2`/`libc`，但非 `fs2`（且非直接依赖不可直接 `use`）。
  - `Cargo.toml` 已直接启用 `windows = { version = "0.62.2", features = [ ..., "Win32_Storage_FileSystem", ... ] }`。核查本地 cargo registry 中 `windows-0.62.2` 源码：`GetDiskFreeSpaceExW`（`Storage/FileSystem/mod.rs:996`）**只要求 `Win32_Storage_FileSystem` 一个 feature（已开启）**，可直接调用 `GetDiskFreeSpaceExW` 获取调用者可用的磁盘剩余字节数，无需改 `Cargo.toml`。
  - `rustc` 版本实测为 **1.100.1**：标准库 `std::io::ErrorKind::StorageFull` 早已稳定（Rust 1.83 起 stable），可在捕获 ffmpeg 写盘失败或 `fs::rename` 失败时识别磁盘满错误并给出友好中文提示。Windows 磁盘满原生错误码为 `ERROR_DISK_FULL = 112`（0x70），对应 Win32 `os error 112`（ffmpeg stderr 常显示 `No space left on device`）。
- **磁盘剩余实测（`GetDiskFreeSpaceExW` via ctypes 调用）**：C 盘可用 **36.83 GB**（总 300 GB），D 盘可用 **47.49 GB**，E 盘可用 **941.35 GB**。说明系统盘剩余空间相对有限，大代理缓存必须有预算。
- **诚实边界说明**：本测试**没有做真实写满物理磁盘的破坏性模拟**（C 盘仅剩 36 GB，强行写满会影响系统与其他代理工作），改为验证 `GetDiskFreeSpaceExW` 接口可用性、错误码映射路径和 `.part` 异常清理逻辑。
- **预检建议策略**：
  1. 开始转码前：根据源时长与预估码率（1080p CRF 20 经验约 2–4 Mbps 均值，按 **8 Mbps 上限保守估算**：`expected_bytes ≈ duration_sec * 8_000_000 / 8`，再加音频 `160kbps` 和 20% 余量，且不低于 256 MB）检查代理缓存所在盘 `GetDiskFreeSpaceExW` 剩余空间；不足时返回明确错误（提示剩余空间、需要空间、缓存目录位置），或清理过期 LRU 代理后重试一次。
  2. 转码过程中监控：stderr 尾部缓冲（沿用 `export7.rs` 的 50 行 `VecDeque` 模式）捕获 `No space left on device` / `write error`，退出码非 0 时清理 `.part.mp4` 并返回 `StorageFull` 友好文案。
  3. 注意 `+faststart` 的额外峰值磁盘占用：faststart 第二遍在 `.part.mp4` 所在目录生成一个临时文件（同目录下临时文件，大小接近完整 moov 重排文件——实际上 FFmpeg 的 `faststart` 是在内存/临时缓冲移动 moov 后**重写整个文件到临时文件再替换**，峰值磁盘占用可能接近 **2 倍代理文件大小**！）——为稳妥，预检空间按 **`1.5–2 倍估算代理大小`** 预留更安全，或缓存盘空间极紧时去掉 `+faststart`（代理走本地 `asset:` 协议播放，moov 在尾部对本地流式读取影响很小，但保留 `+faststart` 对本地 `<video>` 立即起播更友好，保留并留足 2 倍峰值空间更佳）。

---

## 4. 代理缓存与目录策略审查

### 4.1 现有目录结构（按代码实际值，纠正命名假设）

| 类别 | 实际路径约定 | 代码依据 |
|---|---|---|
| 应用数据根 `app_data` | `%LOCALAPPDATA%\EnglishShadow`（若环境变量 `LOCALAPPDATA` 存在） | `store.rs:29-34` |
| 资料库根 `library` | 默认 `app_data\Library`，可被 `settings.library_root` 改到别的盘/目录 | `store.rs:39-44` |
| 项目文件夹 | `<library>\<folder_name>\`（含 `project.json`） | `store.rs` / `main.rs:144` |
| 源视频 | `<项目>\source\original_video.<ext>`（导入时 `fs::copy` 复制进项目，不是引用原路径） | `main.rs:457-475` |
| 录音 | `<项目>\recordings\...` | `recycle.rs:36` |
| 字幕 | `<项目>\subtitles\` | `storage5.rs:358` |
| 音源分离与波形缓存 | `<项目>\audio\original_mix.wav`、`<项目>\audio\separations\sep_<hex>`（暂存 `<out_dir>.tmp`）、`<项目>\audio\peaks\` | `storage5.rs:16,159-161,362` |
| 应用缓存 `cache_dir` | **`%LOCALAPPDATA%\EnglishShadow\cache`**（固定跟着 `app_data` 走，**不随 `library_root` 移动**） | `store.rs:48` |
| 导出工作目录 | `cache_dir\export_work\<taskId>`；最终导出文件写到用户指定输出目录（非项目内固定 `exports/` 目录） | `export7.rs:1064-1068` |

### 4.2 代理放「项目内 `cache/playback_proxy/`」还是「应用缓存目录」？——对比与建议

**推荐方案：放在应用缓存目录 `%LOCALAPPDATA%\EnglishShadow\cache\playback_proxy\<projectId>\`**（或 `cache\playback_proxy\<源指纹哈希>\`，以 `projectId` 为主目录便于按项目清理）。

对比表：

| 维度 | 项目内 `<项目>\cache\playback_proxy\` | 应用缓存 `cache\playback_proxy\<projectId>\`（推荐） |
|---|---|---|
| asset 协议播放权限 | 已授权 `paths.library`（`main.rs:1941`），可直接 `convertFileSrc` | **已授权 `paths.cache_dir`**（`main.rs:1951-1953` 专门为 cache 下 `<audio>` 授权过），**同样直接可播，零新增 scope 代码** |
| 项目重命名 `rename_project`（`main.rs:717`） | 直接对项目目录 `fs::rename`（注释自己写明「若当前项目视频仍在播放占用会失败」）；若 `<video>` 正在读项目内代理，Windows 下目录改名易触发占用失败 | 代理在项目目录之外，不会增加项目内文件被 `<video>` 打开导致改名失败的额外概率（源视频本身仍占用问题由播放器层处理） |
| 删除项目 `delete_project`（`main.rs:385`） | 整个项目文件夹送 **Windows 回收站**（`recycle::move_path_to_windows_recycle_bin`）。GB 级代理会撑爆回收站配额导致回收站移动失败（现有逻辑重试 3 次后整个 `delete_project` 报错失败！） | 项目进回收站体积不变、不触发配额问题；**代理目录由后端在回收成功后顺手 `fs::remove_dir_all` 删除**（不进回收站，直接物理清缓存），并在启动对账时清理索引中已不存在 `projectId` 的孤儿代理目录 |
| 资料库切换/搬家（`storage5.rs:434`） | 非破坏性切换库位置（不搬文件），或用户手动拷贝项目文件夹时代理跟着走（冗余但便携） | 不受库位置切换影响；缓存 key 绑定 `源 canonical path + size + mtime` 自动判断是否失效 |
| 存储空间统计可见性（`storage5.rs:340-403`） | `storage5` 统计只算 `source`/`recordings`/`subtitles`/`audio`（去掉 peaks）/`cache_dir`，**项目内新增的 `cache/` 子目录不被任何字段统计，成为隐形占盘黑洞** | `storage5.rs:387` `cache_bytes = dir_size_bytes(&paths.cache_dir)` **自动把所有 `cache/playback_proxy` 计入 `cacheBytes`**，用户在存储设置页能直接看到占了多少空间 |
| 清理接口 `clean_temp_caches`（`storage5.rs:162-275`） | **不在清理白名单内**，永远不会被清理；但若用户手动复制/分享项目文件夹会带出大缓存 | 默认同样不在 `clean_temp_caches_in` 白名单内（所以不会被后台清理误删正在播放的代理——好事！），可显式新增独立清理命令「清理播放代理缓存」或在存储清理 UI 中增加专门按钮；`storage5.rs:724` 有 `clean_temp_caches_only_removes_whitelist` 单测，若改白名单必须同步改测试 |
| NSIS 卸载 | 项目文件夹在用户资料库，卸载保留 | 在 `%LOCALAPPDATA%\EnglishShadow` 下，NSIS 卸载按设计保留（`EnglishShadow.nsi` 注释明确保留用户数据与缓存）——**需在卸载说明/文档中注明代理缓存也保留，用户可手动删除或卸载前在设置里清理** |

### 4.3 缓存失效、并发锁与原子发布设计建议

- **缓存目录与文件命名**：
  - 路径：`cache/playback_proxy/<project_id>/<cache_key>.mp4`，其中 `cache_key` 由 `源视频 canonical path + size_bytes + mtime（Unix ms）+ 代理编码配置版本号（如 PROXY_PROFILE_VERSION = 1）` 计算稳定摘要得到（`std` 自带的 `DefaultHasher` 做文件名摘要足够防冲突碰撞场景下再用完整元数据 manifest 校验即可，不必为此给 `Cargo.toml` 新增 `sha2` 直接依赖）。
  - 同级写一个 `<cache_key>.json`（用现成的 `store::write_json_atomic` 写）记录完整源路径、大小、mtime、源时长、代理参数版本、实际生成时间。命中条件：目标 `.mp4` 存在 + manifest 存在 + 元数据逐项匹配 + 快速 `ffprobe` 校验文件可读。单纯 mtime+size 已足够（源视频在项目内是导入时复制的只读副本，几乎没有原地修改场景）。
- **多实例并发与防重入锁（不新增 crate、不改 Cargo features）**：
  - 进程内：在 Rust `static` 全局维护 `HashMap<String, Arc<...>>` 缓存进行中的生成任务（同一 `cache_key` 并发打开时订阅/等待同一个任务结果，避免开两个 ffmpeg 写同一目标）。
  - 跨进程（如便携版与安装版同时运行、共享同一 `LOCALAPPDATA`）：用 **独占打开锁文件** 实现——`OpenOptions::new().write(true).create(true)` 配合 `std::os::windows::fs::OpenOptionsExt::share_mode(0)` 打开 `<cache_key>.lock`。`share_mode(0)` 是 std 原生 Windows API 封装，**不需要 `LockFileEx`（它需要 `Win32_System_IO` feature，当前 Cargo.toml 未显式声明）**，且进程崩溃或被杀时 Windows 内核自动释放句柄锁，不会留死锁文件。获取不到独占打开（`ERROR_SHARING_VIOLATION` 32）说明另一进程正在生成，则轮询等待目标文件出现或超时后重试/报错。
- **原子发布**：写入 `<cache_key>.part-<pid>.mp4` → 子进程退出码 0 → `ffprobe` 校验视频编码/时长通过 → `fs::rename` 到最终 `<cache_key>.mp4`（因文件名含内容指纹，目标一般不存在，规避 Windows `rename` 不覆盖已存在文件的问题；若目标已存在且有效则直接删临时文件复用现有文件）→ 写 `.json` manifest。任何失败/取消路径都 `remove_file` 清理 `.part-*.mp4` 与临时 sidecar。
- **容量预算与 LRU 清理**：建议默认给播放代理设容量上限（例如 **10 GB** 或缓存盘可用空间的 10%，可在设置中调整）。启动或每次新代理完成后，扫描 `cache/playback_proxy/*/*.mp4` 的 `last_access`（可用 manifest 里维护或 `metadata.accessed()`），超限时从最久未用且**非当前 `<video>` 正在播放的路径**开始清理（清理前检查当前打开项目的代理路径，避免播放中断）。当前正在播放的代理文件 Windows 下删除可能被 `<video>` 打开句柄拒绝，清理失败直接跳过即可（不要报错阻塞）。

---

## 5. 打包、路径命中与依赖审查

### 5.1 打包机制确认（Tauri bundler 未启用，自定义 Python + NSIS 打包）

- `src-tauri/tauri.conf.json`：`"bundle": { "active": false, ... }`，**没有 `resources` 也没有 `externalBin` 配置**。Tauri 自带 bundler 不参与发布。
- 实际打包链路：
  1. `scripts/build_portable_package.py`：
     - `FF_DIR = <工作区根>/.toolchain/ffmpeg`（脚本第 33 行），`copy_runtime_files_and_ai()` 将 `ffmpeg.exe`、`ffprobe.exe` 复制到 `<staging>/EnglishShadow/ffmpeg/`（第 117–124 行）；
     - 复制 `THIRD_PARTY_NOTICES.md` 与 `README.md` 到包根目录（第 149 行附近）；
     - 生成 `README-便携版说明.txt`（**其中已经明确写了 GPL 风险提示**：
       > 「随附 FFmpeg 静态构建若包含 GPL 组件（如 libx264 编码器），再分发二进制须履行 GPL 对应源代码与许可证提供义务；本便携包仅建议在本机或个人内网环境测试分发，公开分发前请单独核查 FFmpeg 构建许可与模型许可证。」
       说明作者知道 GPL 风险，但 `THIRD_PARTY_NOTICES.md` 正文没改对，且 NSIS 安装包也直接把这份「便携运行包」说明和未合规的 notices 一起打包了）。
  2. `scripts/build_installer.py`：直接调用 `makensis` 编译 `scripts/installer/EnglishShadow.nsi`，输入 `STAGE_DIR = .build-portable/staging/EnglishShadow`（与便携包**完全同一个 staging 目录**），产物在 `dist-release/EnglishShadow-Setup-<ver>-win64.exe`。
  3. `EnglishShadow.nsi`：
     - `Section` 中执行 `File /r "${STAGE_DIR}\*"` 把 staging 下全部内容（含 `ffmpeg/` 与 `THIRD_PARTY_NOTICES.md`）打进安装包；`SetCompressor /SOLID lzma`。
     - 升级前 `CleanLegacyProgramFiles` 删除 `EnglishShadow.exe`、`README*`、`THIRD_PARTY_NOTICES.md`，并 `RMDir /r "$INSTDIR\ai"`、`RMDir /r "$INSTDIR\ffmpeg"` 后重新写入——**升级不会残留旧版 `ffmpeg/` 二进制**。
     - 若新增 `licenses/` 目录随包分发：`File /r` 会自动复制；卸载段 `RMDir /r "$INSTDIR"` 会自动删除 `licenses/`；**但升级清理函数 `CleanLegacyProgramFiles` 不会删除旧 `licenses/` 里已改名的历史残留文件，建议主 Agent 在该函数补一行 `RMDir /r "$INSTDIR\licenses"`**（一行 NSIS 改动，无风险）。
     - 安装/卸载时的 `CloseInstalledProcesses` 按 `ExecutablePath.StartsWith($INSTDIR)` 杀进程，代理 `ffmpeg.exe` 位于 `$INSTDIR\ffmpeg\` 下，**会被精确捕获并终止**，不会阻塞覆盖安装。
- 包体尺寸核查（来自 `docs/stage7-evidence/installer-package-info.json` 与磁盘实测）：
  - v1.0.5 安装包：**127,651,519 B（121.74 MB）**，SHA-256 `be9e71dd009715a7fff7328e19fa5e4e94ba4d1c9ec1f13f93969a2c31e6e39e`。
  - 便携 zip：`dist-portable/EnglishShadow-portable-win64.zip` 约 **174 MB**。
  - staging 总大小约 531 MB（exe 14 MB + `ai/` 364 MB + `ffmpeg/` 139 MB）；`ffmpeg/` 两个 exe 解压后 139 MB，占 staging 解压体积约 26%，压缩后估计占安装包约 45–50 MB。
  - **结论：复用现有 FFmpeg 做代理，安装包/便携包体积增加 0 字节，也不需要新增第二套播放/转码框架。**

### 5.2 运行时查找在绿色/隔离安装下能否命中

- 命中链路已核对（见 §1.3）：安装版和便携版的 `EnglishShadow.exe` 同级都有 `ffmpeg/ffmpeg.exe` 与 `ffmpeg/ffprobe.exe`，`resolve_tool` 在 `depth=0` 第一条即返回 `<exe_dir>/ffmpeg/<name>.exe`。
- `build_portable_package.py` 的 `--verify-app` 和 `scripts/verify_installer.py` 目前断言的是日志里 **`ffprobe=` 路径在安装目录内**（`init ok ... ffprobe=...`），**没有单独断言 `ffmpeg.exe` 的实际解析路径与可执行性**。
- 给主 Agent 的验收加固建议（只改测试脚本，不动打包结构）：在 `app_init` 返回或日志中已有/补充 `ffmpegPath`（当前 `AppInit` 在 `main.rs:101` 只有 `ffprobe_path` 字段），或代理接口内部返回解析到的 `ffmpeg.exe` 路径；在 `verify_installer.py` 与 `build_portable_package.py --verify-app` 的干净隔离环境断言里同时检查 `ffmpegPath` 位于安装/便携目录内且实际运行 `-version` 退出码 0。另外提醒：**若 `ES_FFMPEG_DIR` 被外部设置指向旧版或残缺 ffmpeg，`resolve_tool` 会优先用它**，代理功能上线时建议记录一次启动日志打印 `resolve_tool("ffmpeg")` 结果便于排查。

---

## 6. 许可证核查与合规方案（重点、严谨）

### 6.1 现有 `THIRD_PARTY_NOTICES.md` 与客观事实的冲突清单

当前文件版本 1.1（2026-12-24），SHA 对应 v1.0.5 提交内容。逐项核查结果：

| 位置 | 现有文字（摘要） | 客观事实 / 风险 |
|---|---|---|
| §1.3 表格 | FFmpeg **4.1**（npm `@ffmpeg-installer/win32-x64`），许可证「**LGPL/GPL，取决于具体构建选项**」 | 4.1.0 是 npm 包版本；二进制是 `N-92722-gf22fcd4483`，**明确 `--enable-gpl --enable-version3`（GPL-3.0-or-later）且含 `libx264`/`libx265`/`libvidstab`**，没有任何 LGPL 可能 |
| §1.3 表格 | FFprobe **5.1**（npm `@ffprobe-installer/win32-x64`），「同上」 | 5.1.0 是 npm 包版本；二进制是 `2023-02-13-git-2296078397`（libavcodec 60.2），**同样是 `--enable-gpl --enable-version3`（GPL-3.0-or-later）** |
| §1.3 引用块 | 「不修改、不静态链接、不再分发其衍生版本。**若未来更换为含 `--enable-gpl`（如 libx264）的构建，须同步更新本清单。**」「默认视频流直接复制 + AAC 音频……以尽量避免引入 GPL 组件」 | **当前随包分发的就已经是含 libx264 的 `--enable-gpl` 构建**，「未来更换须更新」的前提早已发生；且「视频流直接复制」并不会改变随包二进制本身是 GPL 的事实。另外「不再分发其衍生版本」措辞有误——如果指不分发改版 FFmpeg 则无碍，但**本应用确实在随包再分发未经修改的 GPL FFmpeg 二进制**（unmodified redistribution 同样受 GPL §4/§6 约束，不是只有修改版才有源码义务！） |
| §四.2 注意块 | 「本应用对 FFmpeg 与 AI 权重均采用『**不随包分发** / 独立进程调用 + 明确告知』的保守策略」 | **严重自相矛盾且与事实不符**：`ffmpeg/` 已打进便携包和安装包并安装到用户机器上。独立进程调用只说明主程序不受 GPL 链接传染，**完全不免除随包分发 GPL 二进制的 GPL 再分发义务** |
| §五 标题/内容 | 「随包分发的开源组件许可证文本：`licenses/`（安装后位于应用根目录）」 | **`licenses/` 目录不存在**：`english-shadow/`、`english-shadow/src-tauri/`、`.build-portable/staging/EnglishShadow/`、`<USERPROFILE>\AppData\Local\Programs\EnglishShadow\` 和 `D:\Program Files\EnglishShadow\` 下**均没有 `licenses/` 目录**；`build_portable_package.py` 也不复制任何 `licenses/`。同时 npm 包 `ff.tgz`/`fp.tgz` 内部也**只含 exe、package.json、README.md，未附带 GPL 许可证文本**——即当前 GPL 二进制分发**既没有 GPL-3.0 全文文本，也没有 Corresponding Source 获取说明/书面要约**。 |

### 6.2 许可证法律/合规分析要点

1. **随包两个二进制的整体许可证是 GPL-3.0-or-later**：
   - `ffmpeg.exe` 和 `ffprobe.exe` 的 configure 都带 `--enable-gpl --enable-version3`。FFmpeg 官方规则：开启 `--enable-gpl` 允许链接 GPL 组件，开启 `--enable-version3` 将 LGPLv2.1+/GPLv2+ 组件升级/组合到 version 3，最终发布的可执行文件整体以 **GPL-3.0-or-later** 授权（`libx264` GPL-2.0-or-later、`libx265` GPL-2.0-or-later、`libvidstab` GPL-2.0+ 与 GPLv3 兼容；`libgnutls` LGPL-3.0-or-later 和 `libmp3lame`/`libsoxr` 等 LGPL 组件通过 LGPLv3 §4 组合或 `--enable-version3` 纳入 GPL-3.0 组合作品）。
   - `configuration` 中**没有 `--enable-openssl` / `--enable-nonfree`**，使用的是 `--enable-gnutls`，**不存在 OpenSSL-GPL 许可证冲突**。GnuTLS (LGPLv3) 和 GMP (LGPLv3/GPLv2+ 双许可) 在 GPL-3.0 整体分发下是兼容的。
   - `libass`（ISC）、`libopus`（BSD-3）、`libvpx`/`libaom`（BSD-2/BSD-3 类含专利授权）、`libmp3lame`（LGPL-2.0+）、`libfreetype`（FTL 或 GPLv2 双许可，二进制随 GPL-3.0 组合分发兼容，但建议保留 FreeType 署名文本）、`libxml2`（MIT）、`zlib`/`lzma` 等宽松许可证在 GPL-3.0 二进制内被覆盖，但按各自许可证仍建议保留版权/许可声明。
2. **「独立进程调用 ffmpeg 生成代理文件」不改变 Rust 主程序链接许可证**：
   - 主程序通过 `std::process::Command` 启动独立的 `ffmpeg.exe` 可执行文件，双方是分离进程，通过命令行参数、管道（`-progress`）和文件系统交互，没有 `dlopen`/`LoadLibrary` 链接 FFmpeg 的 `.lib`/`.dll`，不链接 libavcodec/libx264。
   - 因此 Rust 主程序（以及前端 JS）**不因调用 `ffmpeg.exe` 而变成 GPL 衍生作品**，无需对主程序源码适用 GPL。
   - FFmpeg 输出的代理 MP4 文件是程序运行输出，根据 GPL-3.0 第 2 条（输出适用其输入数据本身的许可证），用户自己的视频转成代理后**代理文件不继承 GPL**。
   - **注意措辞**：第三方文档（如 `THIRD_PARTY_NOTICES`）可以准确写「本应用仅以独立子进程调用未修改的 ffmpeg.exe/ffprobe.exe，主程序不链接 FFmpeg 代码」，但**不要写「不分发 FFmpeg」或「不复制/再分发其衍生版本（暗含原版随便分发无义务）」**——`ffmpeg.exe` 是独立外部程序，但**随安装包/便携包复制分发 `ffmpeg.exe` 这个动作本身就是 GPL §4 意义上的「convey object code」**，无论你是否修改过它，都必须履行对应义务。
3. **GPL-3.0 对再分发二进制（`ffmpeg.exe` + `ffprobe.exe`）的具体义务**（GPL-3.0 §4、§5、§6）：
   - **§4 / §1 许可证文本与声明**：随二进制提供 **GNU GPL v3 许可证全文副本**（建议放在 `licenses/GPL-3.0.txt`），并在 `THIRD_PARTY_NOTICES.md` 中清晰声明这些二进制为 GPL-3.0-or-later、无担保（no warranty）、给出上游版权与构建配置；保留二进制内嵌的版权信息（不要 strip 版权字符串）。
   - **§6 Corresponding Source（对应源码）提供义务**：向接收二进制的人提供「Corresponding Source」——不仅是 FFmpeg C 源码，还包括**用于构建该二进制的构建脚本、配置参数，以及链接进静态二进制的第三方库源码的获取方式**（GPL §1 对 Corresponding Source 的定义包含编译、安装、运行该目标码所需全部源码与构建脚本，排除系统通用工具链如 GCC/Windows SDK）。
     - 合法满足方式（GPL §6 非物理介质/网络分发常用路径）：
       - **§6(a) / §6(d) 网络等效获取**：如果安装包/便携包通过网页或文件服务器提供下载，**在同一个下载页面/同一位置附带提供 Corresponding Source 下载链接（无需额外付费、无需强制登录门槛）**，使用户下载二进制时清楚看到源码入口；
       - 或 **§6(b) 随附书面要约（Written Offer）**：在随包的源码说明文件（如 `licenses/FFMPEG-CORRESPONDING-SOURCE.txt`）中附**有效期至少 3 年**的书面承诺：任何持有该软件副本的人提出请求，提供方即邮寄/提供完整 Corresponding Source 副本（成本不超过合理介质复制费用，或免费网络下载链接长期有效）。对于个人/小团队开源性质工具，**最省事可靠的是「固定长期有效的精确源码归档链接（最好是自己托管或 GitHub Release 附件）+ 精确 commit 哈希 + 完整 configure 命令 + 构建脚本说明」，并建议同时承诺 3 年源码提供书面要约作为兜底**。
     - **仅写「源码见 https://ffmpeg.org/download.html」或 `ffmpeg.zeranoe.com` 首页是不够的**：Zeranoe 站点早已关停（2020 年关闭），必须给出能定位到**精确版本源码**的可用地址：
       - `ffmpeg.exe` 对应源码：FFmpeg git 提交前缀 **`f22fcd4483`**（`N-92722-gf22fcd4483`，git 描述号 N-92722）。源码获取位置：
         - 提交查看：`https://github.com/FFmpeg/FFmpeg/commit/f22fcd4483`（或官方仓库 `https://git.ffmpeg.org/?p=ffmpeg.git;a=commit;h=f22fcd4483`）；
         - 源码快照归档：`https://github.com/FFmpeg/FFmpeg/archive/f22fcd4483.tar.gz`（建议发布方下载该快照并核对 commit 完整 40 位哈希后，**作为自己 Release/网盘的固定源码包长期托管**，避免依赖第三方短哈希归档长期可用性）。
         - 对应构建配置：本报告 §2.1 记录的完整 `configuration:` 字符串（含 Zeranoe 当时用的外部库版本，由于外部静态库版本由 Zeranoe 2018-12-17 构建环境决定，严谨做法是附上 Zeranoe 当时的 build 脚本/MSYS2 依赖版本清单说明，并提供书面要约承诺提供完整可对应源码包）。
       - `ffprobe.exe` 对应源码：FFmpeg git 提交前缀 **`2296078397`**（`2023-02-13-git-2296078397-essentials_build-www.gyan.dev`）。源码位置：
         - `https://github.com/FFmpeg/FFmpeg/commit/2296078397` 与 `https://github.com/FFmpeg/FFmpeg/archive/2296078397.tar.gz`；
         - gyan.dev 构建脚本仓库：`https://github.com/GyanD/codexffmpeg`（gyan 在 `https://www.gyan.dev/ffmpeg/builds/` 公开其打包脚本以复现其构建，附上该仓库 URL 及对应日期/标签说明可显著提高 Corresponding Source 可复现性）；
         - 其完整 `configuration:` 字符串（用 `"<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.toolchain\ffmpeg\ffprobe.exe" -version` 获取全文，已列于本报告 §2.1 下方的 §6.5 材料清单中）。
   - **附带建议**：为了完全消除「外部静态库源码是否齐」的灰色争议，最稳妥做法是由主 Agent/发布者在托管源码包时放一个 `SOURCE-OFFER.md` 写明精确 FFmpeg commit、构建配置、外部库版本获取链接（GnuTLS/GMP/libx264/x265 等上游官方仓库），并承诺「若任何人要求提供与该二进制精确对应的完整第三方静态库源码快照，提供方将在 30 日内通过公开网盘/邮件免费提供，承诺有效期自本版本发布起不少于 3 年」。这既符合 GPL-3.0 §6(b)/(c) 精神，又不需要把几百 MB 第三方库源码直接塞进安装包（保持安装包轻量化！）。

### 6.3 需要写入 `THIRD_PARTY_NOTICES.md` 的建议精确文本（供主 Agent 统一落盘）

> 以下文本建议替换现有 §1.3，并同步修改 §四.2 和 §五。文本中的 `licenses/...` 文件需按 §6.4 清单实际创建并复制进包，否则不要保留指向不存在文件的承诺。

**替换 §1.3 全文：**

```markdown
### 1.3 媒体处理工具（独立可执行文件，随安装包与便携包分发）

本软件随包在 `ffmpeg/` 目录分发以下**未经修改的官方/上游第三方静态编译二进制**，通过独立子进程（命令行）调用，主程序（Rust / 前端 JavaScript）**不静态或动态链接** FFmpeg 库，也不内嵌其代码：

| 文件 | 二进制实际版本 | 来源包装包（npm） | 二进制 SHA-256 | 许可证 | 用途 |
|---|---|---|---|---|---|
| `ffmpeg/ffmpeg.exe` | **FFmpeg `N-92722-gf22fcd4483`**（2018-12-17 构建，git `f22fcd4483`，libavcodec 58.42.102） | `@ffmpeg-installer/win32-x64` **4.1.0**（该包内 `"ffmpeg": "20181217-f22fcd4"`） | `c8abc49e7be62dde8e12972af373959e0076a7b8dc8040eb45978e0608f8781e` | **GPL-3.0-or-later**（编译开启 `--enable-gpl --enable-version3`，包含 `libx264`/`libx265`/`libvidstab` 等 GPL 组件） | 音频抽取、按需播放代理转码（H.264 + AAC）、视频/音频导出 |
| `ffmpeg/ffprobe.exe` | **FFprobe `2023-02-13-git-2296078397`**（gyan.dev essentials 构建，libavcodec 60.2.100） | `@ffprobe-installer/win32-x64` **5.1.0**（该包内 `"ffprobe": "20230213-2296078"`） | `f28c4751e7367205267025aaf0fcfc921e34d9b7edaa46bd9c8abaf367fc9051` | **GPL-3.0-or-later**（编译开启 `--enable-gpl --enable-version3`） | 媒体流信息探测（只读） |

**FFmpeg / FFprobe 许可证与对应源码声明：**

1. 上述 `ffmpeg.exe` 与 `ffprobe.exe` 均为 **GNU General Public License v3.0 或更高版本（GPL-3.0-or-later）** 授权的软件。它们以**原样、未经修改**的形式再分发，不对其作任何版权去除或修改；二进制附带**无任何担保**（NO WARRANTY，详见 GPL-3.0 第 15–17 条）。
2. GPL-3.0 完整许可证文本随包提供于 **`licenses/GPL-3.0.txt`**（在线文本：https://www.gnu.org/licenses/gpl-3.0.txt ）。
3. 两个二进制的**完整编译配置（configuration）**与**对应源码（Corresponding Source）获取方式**见 **`licenses/FFMPEG-SOURCE-AND-BUILD.txt`**。简述如下：
   - `ffmpeg.exe` 对应 FFmpeg 源码提交：`f22fcd4483`（版本描述 `N-92722-gf22fcd4483`），上游源码提交页：`https://github.com/FFmpeg/FFmpeg/commit/f22fcd4483` 。
   - `ffprobe.exe` 对应 FFmpeg 源码提交：`2296078397`（gyan.dev `2023-02-13-git-2296078397` essentials 构建），上游源码提交页：`https://github.com/FFmpeg/FFmpeg/commit/2296078397` ，构建脚本参考 `https://github.com/GyanD/codexffmpeg` 。
   - 发布方承诺：自本版本发布之日起 **3 年内**，任何持有本软件副本的用户均可向发布方请求获取与上述二进制对应的完整 Corresponding Source（含构建脚本与外部依赖版本说明），发布方将免费提供网络下载方式（不收取超出合理复制介质成本的费用）。具体请求方式与固定归档下载地址见 `licenses/FFMPEG-SOURCE-AND-BUILD.txt`。
4. 二进制内静态链接的主要第三方库及其许可证包括（完整配置见上述构建说明文件）：
   - `libx264`（GPL-2.0-or-later）、`libx265`（GPL-2.0-or-later）、`libvidstab`（GPL-2.0-or-later）、`librubberband`（ffprobe 侧，GPL-2.0-or-later）——与整体 GPL-3.0 组合兼容；
   - `GnuTLS`（LGPL-3.0-or-later）、`GMP`（LGPL-3.0-or-later 或 GPL-2.0-or-later）、`libmp3lame`（LGPL-2.1-or-later）、`libsoxr`（LGPL-2.1-or-later）、`libssh`/`libfribidi`（LGPL-2.1-or-later，ffprobe 侧）、`libsrt`/`libzmq`（MPL-2.0，ffprobe 侧）——通过 LGPLv3 / 版本升级条款在整体 GPL-3.0 下分发；
   - `libass`（ISC）、`libopus`（BSD-3-Clause）、`libvpx`（BSD-3-Clause）、`libaom`（BSD-2-Clause）、`libvorbis`/`libtheora`/`libwebp`/`libwavpack`（BSD 类）、`libfreetype`（FreeType License FTL / GPL-2.0 双许可）、`libopenjpeg`（BSD-2-Clause）、`libxml2`（MIT）、`zlib`/`lzma`（宽松开源许可）等；各组件版权归其各自作者所有，其原始版权与许可证声明见上游源码与 `licenses/` 中附带的文本。
5. 本应用调用 FFmpeg 的方式仅为**操作系统级独立子进程调用**（通过命令行参数、标准输出进度文本和媒体文件交互），不以任何形式链接、修改或派生 `ffmpeg.exe`/`ffprobe.exe` 的代码；本应用主程序源码不受 GPL 约束。同时，用户视频经 FFmpeg 转码/代理生成的媒体文件适用其源素材本身的权利，**不因使用 GPL 编码器处理而成为 GPL 作品**（GPL-3.0 第 2 条输出条款）。
```

**同步修改 §四.2 末尾的「注意」引用块为：**

```markdown
   > 注意：**以独立进程调用外部组件，并不免除该二进制自身的再分发许可证义务。** 本应用随包分发的 `ffmpeg.exe` 与 `ffprobe.exe` 为 GPL-3.0-or-later 二进制，其 GPL 许可证全文与对应源码（Corresponding Source）获取承诺已在 §1.3 与 `licenses/` 目录提供；独立进程调用保证的是本应用主程序代码不被 GPL 链接传染，而非免除 GPL 二进制的再分发义务。
```

**同步修改 §五 为（确保 `licenses/` 真实随包存在后）：**

```markdown
## 五、许可证文本位置

- 随包分发的开源组件许可证文本：`licenses/`（位于程序安装根目录或便携包根目录，含 `GPL-3.0.txt`、`FFMPEG-SOURCE-AND-BUILD.txt` 及 `licenses/bundled-libraries/` 下适用的宽松库许可证文本）。
- 模型许可证文本：模型下载后保存至 `<模型缓存目录>/<模型名>/LICENSE`。
- 本文件：`THIRD_PARTY_NOTICES.md`（应用根目录一份，与 `ffmpeg/`、`licenses/` 同级）。
```

### 6.4 随包材料清单与打包脚本需配合落盘的材料（主 Agent 统一执行）

为履行上述声明且不增加安装包明显体积，建议新增并随包分发（纯文本，总计 < 200 KB，对安装包体积影响约 0.1 MB）：

| 文件（仓库内建议放在 `english-shadow/licenses/`，复制到 staging 根目录 `licenses/`） | 内容 | 必须性 |
|---|---|---|
| `licenses/GPL-3.0.txt` | GNU GPL Version 3 英文全文（可从 https://www.gnu.org/licenses/gpl-3.0.txt 或 FFmpeg 源码仓库 `COPYING.GPLv3` 原样复制） | **必须**（GPL §4 明确要求） |
| `licenses/FFMPEG-SOURCE-AND-BUILD.txt` | 1) 两个 exe 的 SHA-256 与 `-version` 全文（含完整 `configuration:` 行和库版本号）；2) 精确 git 提交号 `f22fcd4483` 与 `2296078397` 的源码归档 URL、固定托管源码 zip/tar.gz 的 URL 与 SHA-256（若发布者上传了自己托管的源码快照，务必填这个真实有效链接）；3) Zeranoe 与 gyan 构建脚本获取说明（gyan 的 `https://github.com/GyanD/codexffmpeg`，Zeranoe 历史构建基于 MSYS2 静态编译脚本，列出完整 configure 命令）；4) 3 年有效期的 Corresponding Source 书面获取承诺及联系渠道（项目 Issue 页或邮箱，须填项目真实联系方式） | **必须**（GPL §6 对应源码获取义务） |
| `licenses/THIRD-PARTY-LIB-LICENSES.txt`（或 `licenses/bundled-libraries/*.txt`） | 主要宽松许可证（MIT/BSD/ISC/FTL/MPL-2.0）文本副本（如 FreeType FTL 文本、libass ISC、libvpx/libaom BSD 等）。对于 LGPLv3/GPLv3 组件因已整体按 GPL-3.0 分发，GPL-3.0.txt 已覆盖 | 强烈建议（满足 BSD-2/BSD-3/ISC/FTL「二进制再分发须保留版权与许可声明」条款） |

**打包与安装脚本配合点（提醒主 Agent，本报告未修改这些文件）**：
1. `scripts/build_portable_package.py` 的 `copy_runtime_files_and_ai()`：把 `APP_ROOT/licenses` 整目录复制到 `PKG_DIR/licenses`（与现有复制 `THIRD_PARTY_NOTICES.md` 同一处）。便携 zip 由 `make_zip()` 遍历 `PKG_DIR` 自动包含 `licenses/`。
2. `scripts/installer/EnglishShadow.nsi`：
   - 安装 `File /r "${STAGE_DIR}\*"` 自动把 `licenses/` 装到 `$INSTDIR\licenses`；卸载 `RMDir /r "$INSTDIR"` 自动删除；
   - 在 `CleanLegacyProgramFiles` 函数中追加一行 `RMDir /r "$INSTDIR\licenses"`，保证升级时旧许可证文本不会残留陈旧文件。
3. `README-便携版说明.txt`（由 `build_portable_package.py` 生成）：把「本便携包仅建议在本机或个人内网环境测试分发……」更新为已履行 GPL 文本与源码承诺后的正式说明（并避免在 NSIS 安装目录里放措辞只针对「便携包」的混淆文件，或让说明同时涵盖安装版与便携版）。
4. `scripts/verify_installer.py`：在 `files` 字典中增加 `thirdPartyNotices`、`gpl3LicenseText`（`licenses/GPL-3.0.txt`）、`ffmpegExe` 的存在性断言，确保未来发布不会再出现「声称附带许可证但文件缺失」的问题。

### 6.5 附：两个二进制的完整 `-version` 输出（可直接存入 `licenses/FFMPEG-SOURCE-AND-BUILD.txt`）

**`ffmpeg.exe -version`**（`SHA-256 = c8abc49e7be62dde8e12972af373959e0076a7b8dc8040eb45978e0608f8781e`）：
```text
ffmpeg version N-92722-gf22fcd4483 Copyright (c) 2000-2018 the FFmpeg developers
built with gcc 8.2.1 (GCC) 20181201
configuration: --enable-gpl --enable-version3 --enable-sdl2 --enable-fontconfig --enable-gnutls --enable-iconv --enable-libass --enable-libbluray --enable-libfreetype --enable-libmp3lame --enable-libopencore-amrnb --enable-libopencore-amrwb --enable-libopenjpeg --enable-libopus --enable-libshine --enable-libsnappy --enable-libsoxr --enable-libtheora --enable-libtwolame --enable-libvpx --enable-libwavpack --enable-libwebp --enable-libx264 --enable-libx265 --enable-libxml2 --enable-libzimg --enable-lzma --enable-zlib --enable-gmp --enable-libvidstab --enable-libvorbis --enable-libvo-amrwbenc --enable-libmysofa --enable-libspeex --enable-libxvid --enable-libaom --enable-libmfx --enable-amf --enable-ffnvcodec --enable-cuvid --enable-d3d11va --enable-nvenc --enable-nvdec --enable-dxva2 --enable-avisynth --enable-libopenmpt
libavutil      56. 24.101 / 56. 24.101
libavcodec     58. 42.102 / 58. 42.102
libavformat    58. 24.101 / 58. 24.101
libavdevice    58.  6.101 / 58.  6.101
libavfilter     7. 46.101 /  7. 46.101
libswscale      5.  4.100 /  5.  4.100
libswresample   3.  4.100 /  3.  4.100
libpostproc    55.  4.100 /  55.  4.100
```

**`ffprobe.exe -version`**（`SHA-256 = f28c4751e7367205267025aaf0fcfc921e34d9b7edaa46bd9c8abaf367fc9051`）：
```text
ffprobe version 2023-02-13-git-2296078397-essentials_build-www.gyan.dev Copyright (c) 2007-2023 the FFmpeg developers
built with gcc 12.2.0 (Rev10, Built by MSYS2 project)
configuration: --enable-gpl --enable-version3 --enable-static --disable-w32threads --disable-autodetect --enable-fontconfig --enable-iconv --enable-gnutls --enable-libxml2 --enable-gmp --enable-bzlib --enable-lzma --enable-zlib --enable-libsrt --enable-libssh --enable-libzmq --enable-avisynth --enable-sdl2 --enable-libwebp --enable-libx264 --enable-libx265 --enable-libxvid --enable-libaom --enable-libopenjpeg --enable-libvpx --enable-mediafoundation --enable-libass --enable-libfreetype --enable-libfribidi --enable-libvidstab --enable-libvmaf --enable-libzimg --enable-amf --enable-cuda-llvm --enable-cuvid --enable-ffnvcodec --enable-nvdec --enable-nvenc --enable-d3d11va --enable-dxva2 --enable-libvpl --enable-libgme --enable-libopenmpt --enable-libopencore-amrwb --enable-libmp3lame --enable-libtheora --enable-libvo-amrwbenc --enable-libgsm --enable-libopencore-amrnb --enable-libopus --enable-libspeex --enable-libvorbis --enable-librubberband
libavutil      58.  1.100 / 58.  1.100
libavcodec     60.  2.100 / 60.  2.100
libavformat    60.  2.100 / 60.  2.100
libavdevice    60.  0.100 / 60.  0.100
libavfilter     9.  1.100 /  9.  1.100
libswscale      7.  0.100 /  7.  0.100
libswresample   4.  9.100 /  4.  9.100
libpostproc    57.  0.100 /  57.  0.100
```
（注：gyan 2023 配置里的 `--disable-w32threads` 表示使用 Windows 原生线程 `w32threads` 相关线程模型处理，属官方正常构建参数；其中 `--enable-libvmaf` 为 BSD-2-Clause + 专利授权，`--enable-libgsm` 为 GSM 宽松许可，`--enable-libgme`/`libopenmpt` 为 LGPL-2.1/MPL-2.0，均已在 GPL-3.0 整体授权下兼容。若要把所有 ffprobe 库名精确对应到许可证，建议主 Agent 直接参考 gyan `codexffmpeg` 仓库对应 2023-02-13 essentials 的 packages 清单核对一次。）

---

## 7. 升级 FFmpeg 版本评估与最终建议

| 方案 | 体积影响（安装包/便携包） | 技术与兼容性收益 | 许可证与维护成本 | 结论 |
|---|---|---|---|---|
| **A. 复用现有 FFmpeg（本轮推荐）** | **+0 字节**（已在包内，139 MB 解压 / ~50 MB 压缩已在包中） | HEVC Main10/4:2:2-10、H.264 High10、AV1(libaom)、VP9、DTS/TrueHD/EAC3 均能解码并转 H.264+AAC 代理；libx264 速度快、参数稳定，既有 20+ 套 E2E 已验证 | 二进制本身 GPL-3.0 **没有任何新增变化**；只需**修正既有 `THIRD_PARTY_NOTICES.md` 错误并补齐 `licenses/GPL-3.0.txt` 与源码获取说明**（这是无论如何都欠的合规债） | **推荐本轮采用** |
| B. 升级 FFmpeg 到现代版本（如 7.1 / 8.x GPL 静态构建，成对替换 `ffmpeg.exe` + `ffprobe.exe`） | 现代 full/gpl 静态构建单 exe 通常 100–170 MB，**成对替换后安装包预计增大 ~30–70 MB**（压缩后），便携包也同步变大 | 获得原生 `av1` 解码器或内置 `libdav1d`（AV1 软解比 2018 libaom 快数倍）、更新的 HEVC 解码器与滤镜、多线程滤镜改进、更新 mp4 muxer（Opus/FLAC tag 非实验性） | 整体若仍选 `--enable-gpl --enable-version3` **许可证家族不变（仍 GPL-3.0-or-later）**，但新增/变更的静态库（如 `libdav1d`/`libsvtav1`/`libvmaf`/`libx265` 新版本等）与 configure 列表必须重新审计并更新源码获取说明；且现有字幕烧录字体/libass 行为、导出时长校验、Python PyAV 与 CLI 行为差异需全部重跑 E2E；若只换 `ffmpeg.exe` 不换 `ffprobe.exe` 还会让当前异版本混装更严重 | **本轮不建议**；可作为后续独立迭代专项做（若用户反馈 AV1 代理生成慢或复杂 HDR 转换慢再评估） |

**补充播放策略层面的轻量优化（无需升级 FFmpeg）**：
1. **原生优先、按需代理**：WebView2（Chromium 内核 + Windows Media Foundation）本身支持 H.264、VP9、AV1（Chromium 内置软解 dav1d）以及系统支持时的 HEVC（很多 Win10/11 机器自带或已装 HEVC Video Extensions，且本机有 AMD 780M 硬解 HEVC）。因此**不要对所有导入视频无条件预生成代理**（那会把 4K 转码的 CPU 和时间成本强加给本来能直接播放的 95% 用户）。建议：
   - 先用原视频 `convertFileSrc` 播放；
   - 监听 `<video>` 的 `onError`（`video.error.code`：`MEDIA_ERR_DECODE = 3` 或 `MEDIA_ERR_SRC_NOT_SUPPORTED = 4`）与「有音轨但播放无声/音频解码报错」情况，或基于 ffprobe 探测到 WebView2 明确高风险组合（如音轨为 TrueHD/DTS/PCM/Vorbis/FLAC-in-MP4，或视频为 H.264 High10 / MPEG-4 Part2 等 Chromium 高概率不支持格式）时，提示或自动在后台生成代理并切换 `videoUrl`（保持当前 `currentTime` 位置恢复播放）。
2. **代理参数回归验证清单**（供主 Agent 编码时对照）：
   - 用 `media::resolve_tool("ffmpeg")` + 独立新线程 spawn + `current_dir(exe.parent())` + `-nostdin` + `CREATE_NO_WINDOW`（0x08000000，建议再加 `BELOW_NORMAL_PRIORITY_CLASS` 0x00004000，即 `creation_flags(0x0800_4000)`，避免代理转码抢占主界面/播放 CPU）；
   - 参数：` -y -v error -i <src> -map 0:V:0 -map 0:a:0? -sn -dn`；
   - 偶数宽高 + 1080p 上限 + `format=yuv420p`（HDR10 走 tonemap 链或 `setparams` 补齐色彩标签）；
   - `libx264 -preset veryfast -crf 20 -profile:v high -tag:v avc1`（**绝不写 `-level:v auto`**）+ `-colorspace bt709 -color_primaries bt709 -color_trc bt709` + `-c:a aac -b:a 160k -ac 2 -ar 48000` + `-movflags +faststart`；
   - `-threads` 限制（例如 `-threads 8`）：本机 16 逻辑核下 libx264 默认 `threads=24`，容易在代理后台跑满 CPU 影响 `<video>` 播放与其他任务，限制为 6–8 线程配合低优先级类更稳（本轮 1080p 3s 编码仅用 0.9s，限 8 线程也依然很快）；
   - 输出到 `<final>.part-<pid>.mp4`（或加 `-f mp4`），解析 `stdout` 的 `-progress pipe:1`（`out_time_ms` 当微秒处理，直接复用 `export7.rs` 解析逻辑），`stderr` 线程限长读尾 50 行防管道写满死锁；
   - 成功退出 → 独立 `ffprobe` 校验（视频存在、时长容差 `max(0.2, dur*0.002)`、不强制要求音轨存在）→ 原子 `rename` → 清理临时文件；取消/失败/应用退出 → `kill()` + `wait()` 后再删 `.part`；
   - 缓存目录放 `paths.cache_dir/playback_proxy/<project_id>/`（asset scope 已默认开放），加 LRU 容量上限与 `GetDiskFreeSpaceExW` 空间预检。

---

## 附录：实测证据摘要索引

所有临时测试源与结果 JSON 位于测试期目录 `%TEMP%\es_agent_d_ffmpeg01\`（测试媒体文件已清理释放约 142 MB 空间，保留 `results_part1.json`–`results_part4.json` 及测试脚本 `run_tests*.py` 供核对，约数十 KB；如需也可一并删除）。所有数值均来自本机命令行实跑，未做任何推测性编造。
