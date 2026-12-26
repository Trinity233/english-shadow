# 第三方代码与模型清单（THIRD_PARTY_NOTICES）

English Shadow 是一款本地优先的英语影子跟读软件。本文件列出软件实际使用、随包分发或引导用户下载的第三方组件、代码与模型，以及各自的许可证与署名要求。

- 版本：1.2（补充 MKV 内嵌字幕与图像字幕原始提取说明）
- 更新日期：2026-12-26
- 原则：**代码许可证、第三方依赖许可证、模型权重许可证三者分别核查**，不以"代码许可宽松"推定"权重可自由分发"。

---

## 一、随安装包分发的组件

### 1.1 桌面框架与运行时

| 组件 | 版本 | 许可证 | 用途 | 版权方 |
|---|---|---|---|---|
| Tauri | 2.13.1 | MIT OR Apache-2.0 | 桌面应用框架 | Tauri Contributors |
| wry | 0.58.2 | MIT OR Apache-2.0 | WebView 桥接 | Tauri Contributors |
| tao | — | MIT OR Apache-2.0 | 窗口管理 | Tauri Contributors |
| tauri-runtime-wry | — | MIT OR Apache-2.0 | 运行时 | Tauri Contributors |
| tauri-plugin-dialog | 2.9.0 | MIT OR Apache-2.0 | 文件对话框 | Tauri Contributors |
| tauri-plugin-opener | 2.7.3 | MIT OR Apache-2.0 | 系统 Shell 打开 | Tauri Contributors |
| serde / serde_json | 1.0.230 / 1.0.157 | MIT OR Apache-2.0 | 序列化 | Erick Tryzelaar / David Tolnay |
| chrono | 0.4 | MIT OR Apache-2.0 | 时间处理 | Chrono Contributors |
| Microsoft Edge WebView2 | 随系统 | Microsoft 专有（免费分发） | 渲染引擎 | Microsoft Corporation |

### 1.2 前端

| 组件 | 版本 | 许可证 | 用途 | 版权方 |
|---|---|---|---|---|
| React / React DOM | 19.x | MIT | UI | Meta Platforms, Inc. |
| TypeScript | 5.7.x | Apache-2.0 | 类型系统 | Microsoft Corporation |
| Vite | 6.x | MIT | 构建 | Evan You & Vite Contributors |
| Zustand | 5.x | MIT | 状态管理 | Paul Henschel |
| ajv | 8.17.x | MIT | JSON Schema 校验（主题文件） | Evgeny Poberezkin |
| lucide-react | 0.468.x | ISC | 图标 | Lucide Contributors |

### 1.3 媒体处理工具（独立可执行文件，随安装包与便携包分发）

本软件随包在 `ffmpeg/` 目录分发以下**原样、未经修改的第三方静态编译二进制**，通过独立子进程（命令行参数、标准输出进度文本和媒体文件）调用，主程序（Rust / 前端 JavaScript）**不静态或动态链接** FFmpeg 库，也不内嵌其代码。经实测两个二进制来自不同构建批次（异版本组合），版本与哈希如下：

| 文件 | 二进制实际版本 | 来源包装包（npm） | 二进制 SHA-256 | 许可证 | 用途 |
|---|---|---|---|---|---|
| `ffmpeg/ffmpeg.exe` | **FFmpeg `N-92722-gf22fcd4483`**（git `f22fcd4483fca8dda10e035906b8f8bc60f8b69c`，libavcodec 58.42.102） | `@ffmpeg-installer/win32-x64` **4.1.0** | `c8abc49e7be62dde8e12972af373959e0076a7b8dc8040eb45978e0608f8781e` | **GPL-3.0-or-later**（开启 `--enable-gpl --enable-version3`，含 `libx264`/`libx265` 等 GPL 组件） | 音频抽取、按需播放兼容代理转码（H.264/AAC）、视频/音频导出、MKV 文本字幕提取与图像字幕原始包提取 |
| `ffmpeg/ffprobe.exe` | **FFprobe `2023-02-13-git-2296078397`**（gyan.dev essentials，git `22960783978d9e0b6d4a4ed21f503bd24662aa7e`，libavcodec 60.2.100） | `@ffprobe-installer/win32-x64` **5.1.0** | `f28c4751e7367205267025aaf0fcfc921e34d9b7edaa46bd9c8abaf367fc9051` | **GPL-3.0-or-later**（开启 `--enable-gpl --enable-version3`） | 媒体流信息探测、内嵌字幕流属性与包时间戳读取（只读 FFprobe JSON） |

**FFmpeg / FFprobe 许可证与对应源码声明：**

1. 上述 `ffmpeg.exe` 与 `ffprobe.exe` 均为 **GPL-3.0-or-later** 授权的软件，按原样再分发，不修改或去除版权信息；二进制附带**无任何担保**（NO WARRANTY，GPL-3.0 第 15–17 条）。
2. GPL-3.0 完整许可证文本随包提供于 **`licenses/GPL-3.0.txt`**（官方在线文本：https://www.gnu.org/licenses/gpl-3.0.txt ）。
3. 两个二进制的**完整编译配置（configuration）**、精确 commit（40 位完整哈希）、固定源码归档 URL 与 **3 年 Corresponding Source 书面获取承诺**见 **`licenses/FFMPEG-SOURCE-AND-BUILD.txt`**。简述：
   - `ffmpeg.exe` 对应 FFmpeg 提交 `f22fcd4483fca8dda10e035906b8f8bc60f8b69c`：`https://github.com/FFmpeg/FFmpeg/commit/f22fcd4483fca8dda10e035906b8f8bc60f8b69c` ，固定归档 `https://github.com/FFmpeg/FFmpeg/archive/f22fcd4483fca8dda10e035906b8f8bc60f8b69c.tar.gz` 。
   - `ffprobe.exe` 对应 FFmpeg 提交 `22960783978d9e0b6d4a4ed21f503bd24662aa7e`：`https://github.com/FFmpeg/FFmpeg/commit/22960783978d9e0b6d4a4ed21f503bd24662aa7e` ，固定归档 `https://github.com/FFmpeg/FFmpeg/archive/22960783978d9e0b6d4a4ed21f503bd24662aa7e.tar.gz` ，构建脚本参考 `https://github.com/GyanD/codexffmpeg` 。
   - 自本版本发布之日起 **3 年内**，任何持有本软件副本的用户均可通过软件分发渠道公示的联系渠道向发布方请求获取完整 Corresponding Source，发布方将在收到请求后 **30 日内免费提供网络下载方式**（具体联系渠道公示说明见 `licenses/FFMPEG-SOURCE-AND-BUILD.txt` 第四节）。
4. 静态链接的主要第三方库许可证：上游各组件许可证说明见随包 **`licenses/THIRD-PARTY-LIB-LICENSES.txt`**（BSD/MIT/ISC 文本与 LGPL/GPL/FTL/MPL 组合说明）及 `licenses/FFMPEG-SOURCE-AND-BUILD.txt` 中的上游源码精确链接（含 BSD-2/BSD-3/ISC/MIT 许可证文本及 LGPL/GPL/FTL/MPL 组合说明）；LGPLv3/GPL 组件经整体 GPL-3.0 组合分发由 `GPL-3.0.txt` 覆盖。
5. 本应用调用方式仅为**操作系统级独立子进程调用**，不链接、修改或派生 FFmpeg 代码，因此本应用主程序源码不受 GPL 约束；经 FFmpeg 转码/代理生成的用户媒体文件适用源素材自身的权利，**不因使用 GPL 编码器处理而成为 GPL 作品**（GPL-3.0 第 2 条输出条款）。

### 1.4 字体

| 组件 | 许可证 | 说明 |
|---|---|---|
| 系统字体（Segoe UI / 微软雅黑等） | 随系统 | 本应用不随包分发字体文件，仅使用用户系统已安装字体 |

> **安全约束**：主题文件的 `fontFamily` 字段**仅接受本地已安装字体名**，禁止任何远程字体 URL（`http://`、`https://`、`url(`、`@import`、`data:`）。该规则由 `schemas/esh-theme.schema.json` 强制。

### 1.5 字幕解析组件（随包分发，v1.0.5 新增）

| 组件 | 版本 | 许可证 | 版权方 | 分发位置与用途 |
|---|---|---|---|---|
| pysubs2 | 1.9.1 | MIT | Tomas Karabela（Copyright (c) 2014-2026 Tomas Karabela） | 随安装包/便携包复制在 `ai/vendor/pysubs2`（含原包 `LICENSE.txt`），用于外部 SRT / WebVTT / ASS / SSA 字幕解析（纯 Python、无第三方依赖、体积 < 0.2 MB） |

pysubs2 MIT 许可证声明（全文随包保留于 `ai/vendor/pysubs2-1.9.1.dist-info/licenses/LICENSE.txt`）：

> Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions: The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

### 1.6 视频播放引擎 libmpv（随包分发，libmpv 核心架构升级新增）

| 项目 | 内容 |
|---|---|
| 文件 | `libmpv-2.dll`（Windows x64，与 `EnglishShadow.exe` 同级；原包中两个仅用于蓝光 BD-J 菜单的 `libbluray-*.jar` 不分发） |
| 版本与官方来源 | mpv 官方 Release `v0.42.0` 资产 `libmpv-v0.42.0-x86_64-w64-mingw32-lgpl.zip`（GitHub `mpv-player/mpv` Releases），非 GPL 的 **LGPL 构建**（`-Dgpl=false`，CI 容器 `win64-lgpl`） |
| 二进制 SHA-256 | `94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4`（大小 125,790,720 B；ZIP SHA-256 `8e5f77430efc53ef175804ba6618527e3af0448a0dcabf04d3cc72659d1a6fce` 已与 GitHub REST API `digest` 核对一致） |
| 许可证 | 整体二进制按 **`LGPL-3.0-or-later`** 分发（内嵌 FFmpeg `git-2026-11-04-baa68e6` 开启 `--enable-version3`，7 个 `libav*` 库均为 `LGPL version 3 or later`）；mpv 自身源码为 `LGPL-2.1-or-later`。不含 GPL libmpv，不链入 `libx264`/`libx265` 等 GPL 编码器（H.264/HEVC 解码走原生 LGPL 解码器） |
| 用途 | 仅负责**视频画面与播放原声解码/渲染/播放时钟**（`HWND/wid` 专用子窗口 `vo=gpu` + `hwdec=auto`）；通过标准 C Client API 运行时动态加载 |
| 与 `ffmpeg/` 目录 GPL 二进制的区别 | §1.3 的 `ffmpeg.exe`/`ffprobe.exe` 仍是 **独立子进程**负责音频抽取、FFprobe 元数据探测、用户手动确认的兼容代理备用与导出，其 **GPL-3.0 声明全部保留不变**；libmpv 不替代也不链接这两个 exe |

**libmpv 对应源码与随附文本：**
- `licenses/LGPL-3.0.txt`（GNU 官方全文，SHA-256 `e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118`）、`licenses/LGPL-2.1.txt`（上游包内 `LICENSE.LGPL` 原文）与 `licenses/GPL-3.0.txt` 均已随包提供；
- 精确源码归档、构建脚本 URL 与 3 年源码获取说明见 `licenses/LIBMPV-SOURCE-AND-LICENSE.txt`；
- **用户替换权**：本软件运行期不锁定 DLL 哈希，用户可将 `EnglishShadow.exe` 同级的 `libmpv-2.dll` 自行替换为其他兼容 C Client API 的 x64 构建（详见上述文件第 5 节）。

**libmpv 静态包含/内嵌的主要第三方组件许可证（上游公开许可证核对）**：
`libass`（ISC）、`FreeType`（采用 **FTL** 许可分支，非 GPL）、`Fontconfig`（MIT 类）、`HarfBuzz`（MIT）、`FriBidi`（LGPL）、`LuaJIT`（MIT）、`mujs 1.3.8`（ISC）、`libcurl`（MIT/X）、`libarchive`（BSD）、`libbluray 1.5.1`（LGPL-2.1-or-later）、`libplacebo v7.387.0`（LGPL-2.1-or-later）、`lcms2`（MIT）、`zimg`（WTFPL-2）、`shaderc`（Apache-2.0）、`SPIRV-Cross`（Apache-2.0）、`uchardet`（MPL-1.1）、`subrandr`（MPL-2.0）。各组件完整许可证文本包含在其源码归档中，组合整体由 `licenses/LGPL-3.0.txt`（及引用的 `GPL-3.0.txt`）覆盖。

### 1.7 MKV 容器与内嵌/外挂字幕扩展的许可证边界（2026-12-26 核查）

本次 MKV 支持**未新增任何 Rust crate、未新增 npm 前端依赖、未新增 Python 依赖，也未捆绑 MKVToolNix**（不随包分发 `mkvmerge.exe` / `mkvextract.exe`）。所有能力均复用已在包内并完成许可证声明的现有组件：

| 功能环节 | 实际复用组件 | 许可证与分发方式 | 说明 |
|---|---|---|---|
| Matroska EBML 容器元数据只读解析 | English Shadow 自研纯 Rust 只读读取器（仅 `std`） | 项目自有代码（无第三方 crate） | 只读解析 `TrackNumber`、`CodecID`、`CodecPrivate`、语言/标题与 Flag，不修改原 MKV |
| 内嵌字幕流列表、包索引与容器信息 | 随包 `ffmpeg/ffprobe.exe` | GPL-3.0-or-later（§1.3 声明全部适用） | 独立子进程调用，输出 JSON 到标准输出 |
| 文本字幕提取（SRT / ASS / SSA / WebVTT）与 PGS `.sup`、VobSub 原始字幕包提取 | 随包 `ffmpeg/ffmpeg.exe` | GPL-3.0-or-later（§1.3 声明全部适用） | 独立子进程 `-map 0:<stream_index>` 精确选流、不重新编码视频；ASS/SSA 保留原始 CodecPrivate 初始化头，VobSub 重建标准 `.idx + .sub` |
| 提取后文本字幕解析 | 随包 `ai/vendor/pysubs2` 1.9.1 | MIT（§1.5） | 复用现有隔离 Python 子进程 `subtitle_parse.py` |
| MKV 原片解码与图像字幕原生显示 | 随包官方 `libmpv-2.dll` v0.42.0 | LGPL-3.0-or-later（§1.6） | 仅当用户显式选择原生显示图像字幕时设置 mpv `sid`（按 `ff-index` 映射），文本字幕默认由右侧面板展示、`sid=no` |

> **关于 MKVToolNix 的取舍**：MKVToolNix 为 GPL-2.0-or-later 软件（含 Qt6、libEBML、libmatroska 等依赖，最小子集解压约 60–120 MB）。为保持许可链清晰、避免新增 GPL-2.0 源码提供义务与安装包体积膨胀，本项目**不捆绑也不默认调用** MKVToolNix，测试与验收均在无 MKVToolNix 环境下完成。软件不包含从 MKVToolNix 复制的代码。

---

## 二、AI 推理运行时与模型组件（Python 运行时已随包内置；模型权重不随包分发）

本节中的 Python 3.13 运行时与推理 Python 库**已随安装包/便携包内置在 `ai/runtime-python/`**（许可证声明见各包内 `*.dist-info` 目录）；**AI 模型权重不包含在安装包内**，用户在首次使用对应功能时由应用引导下载到本地模型缓存目录，下载前明确告知来源与许可证。

### 2.1 Python 运行时与推理库

| 组件 | 版本 | 许可证 | 用途 | 版权方 |
|---|---|---|---|---|
| Python | 3.13（实测 3.13.14） | PSF-2.0 | AI 独立进程运行时 | Python Software Foundation |
| onnxruntime-directml | 1.24.4 | MIT | 分离模型推理（同一包内置 `DmlExecutionProvider` 与 `CPUExecutionProvider`，**不与 onnxruntime 混装**） | Microsoft Corporation |
| DirectML（系统/随 DML 包） | 随 Windows / 包内置 | Microsoft 专有（免费再分发，随运行库分发） | DirectX 12 机器学习推理加速 | Microsoft Corporation |
| numpy | 2.x | BSD-3-Clause | STFT/ISTFT 与数值计算、纯 Python WAV 读写（`ai/wav_io.py`，未使用 soundfile） | NumPy Developers |
| faster-whisper | 1.2.1 | MIT | 字幕识别推理 | SYSTRAN |
| ctranslate2 | 4.9.4 | MIT | Whisper 推理后端 | OpenNMT / SYSTRAN |
| PyAV (av) | 16.1.0（约束 `>=11,<17`） | BSD-3-Clause（其内嵌 FFmpeg 依构建选项） | 音频解码 | PyAV Contributors |
| huggingface-hub | >=0.24 | Apache-2.0 | 字幕模型按需下载 | Hugging Face |

> 说明：BandIt 推理跑在独立的 Python 子进程（`ai/separation_worker.py`）中，与字幕识别 sidecar 进程隔离；原始混合音频用应用自带 FFmpeg 抽取为 48 kHz 立体声 WAV（只读源视频），分离权重与 ONNX 会话不随安装包分发。

### 2.2 AI 模型权重

| 模型 | 来源 | 许可证 | 用途 | 署名要求 |
|---|---|---|---|---|
| **BandIt v2 Speech（ONNX）** | `gagni/bandit-v2-speech-onnx` → `bandit_v2_speech.onnx`（80,780,627 字节）<br>SHA-256: `33a0c717281c33d582a6d958da12c7e50aa2a91281f0e8e525784b236bf509fb` | **CC BY-SA 4.0** | 对白与背景声分离 | **必须**：见下方 §2.3 |
| faster-whisper 模型（base/small/medium/large-v3 等） | Systran/faster-whisper-* | MIT（模型转换）；**原始 Whisper 权重为 MIT** | 字幕识别 | 保留 OpenAI Whisper 署名 |

### 2.3 BandIt v2 权重署名（CC BY-SA 4.0 强制要求）

```
BandIt v2 — Speech (Dialogue) Head, ONNX export
Model by: Karn N. Watcharasupat, Chih-Wei Wu, Iroro Orife
  - Weights:  https://zenodo.org/records/12701995  (CC BY-SA 4.0)
  - Paper:    https://arxiv.org/abs/2407.07275
ONNX export by: rostrumstudios (https://huggingface.co/rostrumstudios/bandit-v2)
Mirror:        https://huggingface.co/gagni/bandit-v2-speech-onnx
Training data: DnR v3 (Divide and Remaster v3), CC BY-SA 4.0
Code (BandIt): Apache-2.0 — https://github.com/kwatcharasupat/bandit-v2

License: Creative Commons Attribution-ShareAlike 4.0 International
         https://creativecommons.org/licenses/by-sa/4.0/

This model is licensed under CC BY-SA 4.0. If you redistribute it or any
adaptation of it, you must retain this attribution and license it under
CC BY-SA 4.0 as well. The authors additionally ask commercial users to
consider voluntary contributions to music-related non-profit organisations
(a request, not a license term).
```

### 2.4 明确**不采用**的模型及原因

| 模型 | 许可证 | 不采用原因 |
|---|---|---|
| Demucs `htdemucs` / `hdemucs` | **不明确，可能 CC-NC-BY** | Demucs 官方 README 明确声明："The license of the weights is not clear … which likely means CC-NC-BY license is applicable … I won't be able to clarify the situation further"。按保守原则不采用 |
| BandIt 官方 `kwatcharasupat/bandit-ojsp2023-musical64` | **未声明** | 模型卡无 license 字段，不自行推定可用 |
| UVR 各模型（MDX-Net / VR / RoFormer） | 各自独立，需逐个核查 | UVR `LICENSE` 原文："Models are not part of UVR. Each model you download belongs to its authors" |

---

## 三、借鉴但**未复制代码**的项目

以下项目在架构设计、交互或算法上为本应用提供了参考，但**本应用未复制其任何源代码**，因此不产生许可证义务。此处列出仅为说明技术来源。

| 项目 | 许可证 | 借鉴内容 | 本应用的处理 |
|---|---|---|---|
| Shadowing English（`TideSparrow/shadowing-english`） | MIT | 逐词对齐思路：以导入字幕文本为准，仅用 ASR 提供时间；缺失词按字符长度加权填充并**标记为估算** | 以 TypeScript **独立重新实现**，未复制 Dart 源码 |
| Open Video Craft（`Reubencfernandes/Open-Video-Craft`） | ISC | 导出进度解析（`out_time_us`）、取消信号、超时保护、在途进程清理、标准错误输出限长 | 以 Rust **独立重新实现**，未复制 TypeScript 源码 |
| Shadowing Player（`Lidashi1025/shadowing-player`） | MIT | 单槽任务队列（避免同时加载多个大模型）、录音设备缺失时的明确错误提示 | 以 Python **独立重新实现**，未复制源码 |
| Taichi Theme Generator（`BucaaStudio/Taichi-Theme-Generator`） | MIT | 提示词工程：让模型只产出受限的设计令牌，并在提示词内建对比度约束；"AI 基准 + 用户微调"双层模型 | **仅借鉴思路**，主题格式与校验全部自主设计 |
| Pawcast（`mxggle/pawcast`） | MIT | 本地数据持久化的迁移与损坏备份思路 | 部分思路；原子写与校验为本应用自主实现 |
| Ultimate Vocal Remover 6（`Anjok07/ultimatevocalremovergui`） | MIT（仅其自身代码） | `THIRD_PARTY_NOTICES.md` 的组织方式 | **仅借鉴文档结构** |
| audio-separator（`nomadkaraoke/python-audio-separator`） | MIT（须署名 UVR） | 多分离架构统一封装的设计思路 | **仅借鉴思路**，未使用其代码或模型 |
| BandIt / BandIt v2（`kwatcharasupat/bandit`） | Apache-2.0 | STFT 参数（n_fft 2048 / hop 512 / hann / center / normalized）与 ONNX 接口约定 | 按公开论文与配置文件实现推理封装，未复制训练/推理源码 |

### 3.1 明确**未使用**代码的项目（许可证红线）

| 项目 | 许可证 | 说明 |
|---|---|---|
| **LLPlayer**（`gogelabs/llplayer`） | **GPL-3.0** | **未使用其任何代码**。GPL-3.0 的传染性义务与本应用的许可目标不兼容 |
| **SuViPlayer**（`ahmedismailc/SuViPlayer`） | **GPL-3.0** | **未使用其任何代码**。同上 |

---

## 四、许可证义务摘要

1. **保留署名与许可文本**：本文件随安装包分发；模型下载后，对应的许可证文本一并保存到模型缓存目录。
2. **模型权重的相同方式共享义务**：BandIt v2 权重为 CC BY-SA 4.0。本应用**不分发**该权重，仅引导用户从上游下载；用户自行下载的权重文件保留原始许可。本应用的**源代码不派生自该权重**（仅按公开的 STFT/ONNX 接口调用），因此不因调用而受 CC BY-SA 约束。
   > 注意：**以独立进程调用外部组件，并不免除该二进制自身的再分发许可证义务。** 本应用随包分发的 `ffmpeg.exe` 与 `ffprobe.exe` 为 GPL-3.0-or-later 二进制，其 GPL 许可证全文与对应源码获取承诺已在 §1.3 与 `licenses/` 目录提供；独立进程调用保证的是本应用主程序代码不被 GPL 链接传染，而非免除 GPL 二进制的再分发义务。AI 模型权重（BandIt/Whisper）仍按各自模型许可证由用户单独下载，不随安装包分发。
3. **不得声称的授权**：本应用不授予用户对任何第三方组件的额外权利；各组件权利由其各自许可证规定。
4. **变更记录**：更换模型、升级依赖或改变 FFmpeg 构建选项时，须同步更新本文件与 `licenses/` 目录。

---

## 五、许可证文本位置

- 随包分发的开源组件许可证与源码说明：`licenses/`（位于安装根目录或便携包根目录，与 `ffmpeg/`、`THIRD_PARTY_NOTICES.md` 同级），包含：
  - `licenses/GPL-3.0.txt`（GNU GPL v3 全文）
  - `licenses/FFMPEG-SOURCE-AND-BUILD.txt`（精确 commit、SHA-256、完整编译参数、固定归档 URL、第三方库源码说明与 3 年 Corresponding Source 承诺）
  - `licenses/THIRD-PARTY-LIB-LICENSES.txt`（BSD/MIT/ISC 等宽松库许可证文本）
- 字幕解析库许可证：`ai/vendor/pysubs2-1.9.1.dist-info/licenses/LICENSE.txt`（MIT）
- 模型许可证文本：模型下载后保存至 `<模型缓存目录>/<模型名>/LICENSE`
- 本文件：`THIRD_PARTY_NOTICES.md`（应用根目录一份，与 `ffmpeg/`、`licenses/` 同级）

---