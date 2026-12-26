# English Shadow MKV 播放与内嵌字幕管理开发报告

- 版本：V1.0（对应任务书《MKV 视频支持与内嵌字幕自动识别、提取和导入》V1.0）
- 完成日期：2026-12-26
- 项目基线：English Shadow `1.1.0`（libmpv 已集成版本，标签 `v1.1.0-libmpv` 之后的 `main` 分支）
- 开发环境：Windows 10/11（Windows x64 MSVC 构建），Tauri 2 + React 19 + TypeScript 5.7 + Rust + Python 3.13
- 多代理方式：研究阶段 5 个专项子代理 + 实现阶段 3 个编码子代理严格按「文件所有权互不重叠」并行推进，主 Agent 统一汇总方案、集成与验收

---

## 执行结论（一页速览）

本次 MKV 功能已**真实实现并通过完整桌面 E2E 验收**，不是只加了文件导入按钮：

> 用户导入 MKV → libmpv 原片直放（默认 `sid=no` 不烧内嵌字幕）→ 只读 EBML + FFprobe 自动扫描内嵌字幕与音频/附件信息 → 自动弹出字幕选择窗口（含同名外挂字幕列表）→ 用户单选/多选/全选或稍后提取 → 文本字幕提取并注册为现有 `SubtitleTrack`（右侧统一 20px 展示、搜索、编辑、切轨、双语、偏移、导出）→ PGS/VobSub 识别为图像轨并可提取原始 `.sup` / `.idx+.sub` 及通过 libmpv `sid` 原生上屏 → 自动落盘、重启恢复、非破坏删除与撤销 → 学习片段跟读与片段/全片导出全部实测通过。

**最终验收结果：**
- 开发模式全量桌面 E2E（`e2e_mkv_subtitles.py`）：**39 / 39 通过（`allPassed: true`）**。
- 便携包 staging 模式全量桌面 E2E（`--packaged`，**不注入** `ES_FFMPEG_DIR / ES_AI_DIR / ES_LIBMPV_DLL` 开发环境变量）：**39 / 39 通过（`allPassed: true`）**，并经隔离日志确认实际加载的是包内 `ai/runtime-python/python.exe` 与包内 `ffmpeg/ffprobe.exe`。
- Rust 单元测试：**84 / 84 通过**（基线 68 + 本次新增 16），release 编译 **0 警告**。
- 前端 `tsc --noEmit`：**0 错误**；Vitest：**115 / 115 通过**（基线 101 + 新增 14）。
- Python 单元测试：`test_subtitle_parse`（8 项）+ `test_theme_llm_client`（6 项）共 **14 / 14 通过**（开发前基线连同 `test_model_download` 共 22/22 通过）。
- JSON Schema：两套 E2E 重启前后全部 `project.json` 均通过 AJV（2020-12）严格校验。
- 未引入 MKVToolNix，未新增任何 Rust crate、npm 包或 Python 依赖；原始 MKV 与原始提取字幕文件 SHA-256 全程未变。

---

## 前置核查：交接文档与实际代码差异记录

任务书要求「当前代码及运行结果才是实际实现状态的最终依据；如果交接文档与当前代码存在差异，以当前实际代码为准并记录差异」。开发前逐项核对 `docs/handover/ENGLISH_SHADOW_HANDOFF.md` 与实际仓库，差异如下：

| # | 交接文档表述 | 开发前实际代码 / 实测结果 | 本次处理依据 |
|---|---|---|---|
| 1 | 当前 HEAD 为 `2e0ab23`（§0 速查表） | 开发前 `git log` HEAD 为 **`5d403bb`**（`docs(handover): 基于实际代码与测试证据生成完整技术交接文档`）；标签 `v1.1.0-libmpv` 仍指 `2e0ab23`。工作区已有 3 个未跟踪文件（`01.miora`、`test-E-live-progress.json`、`after-D-multiple-recordings.miora`），无已跟踪文件改动。 | 以 `5d403bb` 为开发基线；3 个既有未跟踪文件全程未动、未纳入提交。 |
| 2 | `media.rs` 未被 `mod` 引入，属历史文件（§2.3） | `main.rs` 实际有 `pub(crate) mod media;`，且 `import_video` 生产链路直接调用 `media::probe_with_retry(&dest, 5)` 探测副本（`src-tauri/src/media.rs` 实现了 `resolve_tool` 与 ffprobe 探测）。 | 按实际代码复用 `media::resolve_tool` 与 ffprobe 子进程机制。 |
| 3 | MKV 等容器「尚未验证，无专门实现变更」（§4/§8.3） | 基础文件导入对 MKV 已有一半现成支持：`pick_video_file` 过滤器已含 `"mkv"`，`import_video` 已按扩展名复制为 `source/original_video.mkv` 并用 ffprobe 读取时长/分辨率/fps/音频编码，前端 `openProject` 用 `source.video.relPath` 拼路径。 | 未重写导入链路，在其上扩展「内嵌扫描 → 选择 → 提取 → 入轨」和原生字幕防重叠控制。 |
| 4 | 未提及 `sub-auto=no` 对内嵌字幕的实际效果 | libmpv 初始化只设了 `sub-auto="no"`，**未设 `sid`**。子代理 B 在官方 v0.42.0 DLL 实测：MKV 内嵌默认字幕在 `sub-auto=no` 下仍会被自动选中（`sid` 变成 `"2"`，`sub-visibility` 为 `yes`），即默认把内嵌字幕烧到画面上。 | 新增 `("sid", "no")` 初始化选项，并在 `mpv_load_file` 的 `FILE_LOADED` 后与放开播放前两次强制 `sid="no"`。 |
| 5 | 「不要启动 MKV 开发，除非用户明确下达新任务」（§8.5） | 用户本次明确下达了 MKV 播放与内嵌字幕完整开发任务。 | 满足前提条件，正式启动开发。 |

开发前基线测试也先跑通作为对照：前端 Vitest 101/101、Rust 68/68、Python 22/22。基线 `npm run build` 中 `tsc` 与 Vite 编译转换通过，但 Vite 清空已有 `dist` 时触发宿主沙箱 `genie-trash`（回收站清理器）超时——属于沙箱环境对删除目录的拦截而非代码问题；本次构建统一采用「不删除 `dist`，以 `emptyOutDir:false` 写入新哈希资源并更新 `dist/index.html`」后执行 `cargo build --release --features tauri/custom-protocol`，产物完整可用（开发模式与便携包模式各 39/39 已证明内嵌前端为最新构建）。

---

## 1. MKV 播放支持情况

**已完成并实测通过。**

- **导入方式**：
  - 文件选择对话框（已支持 `.mkv`，本次沿用并实测真实 Win32 文件对话框提交）；
  - CLI 参数导入（`parse_cli_import` → `importVideo`，沿用既有机制）；
  - **拖拽导入**：当前 Tauri 配置 `dragDropEnabled=false` 且既有视频导入原本就没有 OS 拖拽实现（只有右侧字幕面板支持拖入字幕文件）。按任务书「支持拖拽导入（如果现有架构已支持）」原则，未改变窗口拖拽配置，保持与现有视频导入一致。
- **项目建立与原文件保护**：导入 MKV 建立独立 `Video_xxx` 项目，默认复制原文件到 `source/original_video.mkv`（复制后逐字节大小校验，源文件永不移动/修改）。E2E 全程记录外部源 MKV 的 SHA-256，测试结束全部一致（`SEC1 PASS`）。
- **媒体元数据**：`media::probe_with_retry`（ffprobe）读取时长、宽、高、平均帧率、视频编码、首音轨编码/采样率/声道数；扩展扫描 API 还返回全部音轨列表（`streamIndex`、`codecName`、语言、标题、声道数、采样率、`defaultFlag` 等）和章节外的流级信息。A2 实测 10.023s / 640×360 / 25.0fps / h264 / aac；B2 实测 `videoCodec=hevc`。
- **播放链路**：复用现有唯一 libmpv 播放架构（`USE_LIBMPV_ENGINE=true`，`libmpvSession.openFile` → `mpv_load_file` → `loadfile` 原片绝对路径），**没有为 MKV 新建独立播放器、没有转 MP4 代理、没有为提取字幕重编码视频**。A3 实测 `currentFilePath` 为项目内 `original_video.mkv`，播放时钟正常推进、暂停和 `absolute+exact` seek（目标 4.25s 实测 4.263s）正常，`sid` 始终为 `"no"`。
- **多音轨**：C6 实测 2 音轨 MKV 切音轨 `aid: 1 → 2 → 1` 不重载文件（`fileLoadedCount` 不变）、时间位置不重置（4.223s 保持不变）、不误开字幕轨（`sid` 保持 `"no"`）。

## 2. libmpv 实际集成情况

**核查结论：libmpv 在本任务开始前已经完成完整集成，本次直接复用并补强了字幕轨控制。**

- 运行时库：官方 `libmpv-2.dll` v0.42.0 非 GPL LGPL 构建（SHA-256 `94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4`，大小 125,790,720 B）。打包脚本构建期强制校验此固定哈希；运行期不锁哈希以符合 LGPL 用户替换权。
- 集成方式：`mpv_ffi.rs` 运行时 `LoadLibraryExW` 加载 C Client API，`mpv_player.rs` 的 `MpvPlayerService` 使用专用 `WS_CHILD` 子 HWND（`vo=gpu`、`hwdec=auto`、`hwdec-software-fallback=yes`），`mpv://clock`（`time-pos`）为唯一主时钟，`VideoPlayer.tsx` 不渲染 HTML `<video>`。本次未改动这些核心架构与音轨互斥路由。
- 本次补强（`mpv_player.rs` + `libmpvClient.ts`，零新增 FFI 导出函数指针）：
  - `MpvTrackInfo` 增加 `codec`（`track-list/N/codec`）和 `image`（`track-list/N/image`），与既有 `id, kind, ffIndex, lang, title` 一起通过 `mpv_get_state` / `mpv://state` 下发；
  - `MpvStateSnapshot` 增加 `sid`（实时读 mpv `sid` 属性）和 `subVisibility`；
  - 初始化 opts 增加 `("sid", "no")`；`mpv_load_file` 在 `FILE_LOADED` 后与首次解除暂停前两次显式 `sid="no"`；
  - 新增 2 个 Tauri 命令（`mpv_*` 命令由 21 个增至 23 个）：
    - `mpv_set_sid_by_ffindex(app, state, stream_index: Option<i64>) -> Result<String, String>`：通过 `track-list` 中 `kind=="sub" && ff_index == stream_index` 查找 mpv 轨道 `id` 后设置 `sid`；找不到或 `None` 时回退 **`"no"`**（绝不回退 `"auto"`），开启数字 sid 时确保 `sub-visibility=true`。只触碰 `sid` 与 `sub-visibility`，不碰 `pause/time-pos/aid/mute/volume/speed`。
    - `mpv_set_sub_visibility(state, visible: bool) -> Result<(), String>`：辅助开关（主开关仍统一用 `sid`）。
  - 原生图像字幕开启后右侧显示 `#es-native-sub-banner` 状态条（明确提示正在原生显示画面字幕、不占用右侧文本轨），带 `#es-btn-close-native-sub` 一键恢复 `sid=no`。

## 3. 内部字幕扫描机制

采用 **「只读 EBML 元数据解析 + FFprobe 流探测」双源融合 + 显式编号映射** 机制（`src-tauri/src/ebml.rs` + `src-tauri/src/mkv.rs`），不依赖文件扩展名臆测、不调用常驻 sidecar 忙等队列、不依赖未安装的 MKVToolNix：

1. **只读流式 EBML 解析器（自研纯 `std`，`ebml.rs`）**：`File + Seek` 流式扫描 Segment → Info / Tracks / Attachments，Cluster 和 `FileData` 大二进制只 seek 跳过不读进内存（VINT size 支持 1–8 字节宽度，含 8 字节 debug 移位溢出修复；unknown size 元素按父边界处理；最大嵌套深度 8；截断/越界返回结构化 `Err` 不 panic）。读取字段：
   - `TrackNumber`（0xD7）、`TrackUID`（0x73C5）、`TrackType`（0x83，17=字幕）、`FlagDefault`（0x88，缺省遵循规范为 true）、`FlagForced`（0x55AA）、`FlagHearingImpaired`（0x55AB）、`Language`（0x22B59C）/ `LanguageIETF`（0x22B59D 优先）、`Name`（0x258688）、`CodecID`（0x86）、`CodecPrivate`（0x63A2，完整保留字节用于 ASS 头与 VobSub 调色板）、`CodecDelay`（0x56AA）。
   - 附件：`FileName / FileMimeType / FileData 大小（只记 size 不读字节）/ FileUID`，在扫描结果 `attachments` 中返回并在弹窗「内嵌附件/字体」折叠区展示。MKV 内嵌字体的实际渲染由 libmpv demuxer 自身读取附件完成。
2. **FFprobe 探测**：`-v error -print_format json -show_format -show_streams` 取 `stream.index`（绝对流索引）、`codec_name`、`tags.language/title`、`disposition.{default,forced,hearing_impaired}`、音频参数和容器 `format_name`。`defaultFlag/forcedFlag/hearingImpairedFlag` 优先采用 ffprobe `disposition` 值（与 ffmpeg 读取行为一致），无匹配流时回退 EBML。
3. **EBML ↔ FFprobe 匹配防错位**：FFmpeg 可能跳过无法识别的字幕编码（如 USF），因此不能按数组下标硬配。采用「按 TrackEntry 顺序 + `codec_compatible` 编解码兼容表的双指针消费匹配」，保证即使第 1 条字幕流 USF 被跳过/无法映射，后续两条 SRT 仍正确映射到 `streamIndex=2, 3` 而不前移（已有专项单测 `ebml_ffprobe_matching_survives_skipped_usf_track` 与人工注入 USF 的实测验证）。未匹配到 ffprobe 流的 USF 标记 `streamIndex=None`、`textImportSupported=false`。EBML 整体解析失败时才回退纯 ffprobe 列表并记录 `WARN` 日志。
4. **触发与缓存上下文**：导入 `.mkv` 成功时写入 `subtitles/mkv_import_context.json`（记录原始 MKV 所在目录与原始文件名，供严格外挂发现；绝不写进会触发 `additionalProperties:false` 校验冲突的位置）。导入后前端通过窗口事件 `es:mkv-imported` 触发后台扫描：发现内嵌或外挂候选才自动弹出选择窗；无内嵌且无外挂时**不弹窗、不虚构字幕提示**，仅保留工具栏入口。

### 四种轨道编号与 libmpv `sid` 的明确映射关系（严禁混用）

| 编号 | 来源 | 含义与稳定性 | 本次用途 |
|---|---|---|---|
| Matroska `TrackNumber` | EBML `TrackEntry/TrackNumber`（0xD7） | Matroska 容器内数据块（Block）引用的轨道号，通常 1 起但允许不连续/有空洞 | 存入 `mkvMeta.matroskaTrackNumber` 供溯源与展示；**不直接传给 ffmpeg `-map` 或 mpv `sid`** |
| `mkvTrackIndex` | EBML `TrackEntry` 在全部 TrackEntry（含音视频字幕）中的 **0 基序号** | 与 `mkvmerge -J` / `mkvextract tracks TID:` 的 track id 语义对应（mkvextract 的 TID 不是 Matroska `TrackNumber`） | 存入 `mkvMeta.mkvTrackIndex`，显式区别于其他编号 |
| FFmpeg `streamIndex` | FFprobe `stream.index`（全局 0 基 `AVStream` 下标） | 当前文件的 demuxer 流索引 | 提取时唯一使用 `-map 0:<ffStreamIndex>`（不是 `-map 0:s:N`，避免字幕相对序号在交错流中选错轨） |
| libmpv `sid`（轨道 `id`） | mpv `track-list/N/id` | mpv 在字幕类型内部从 1 起编号的轨道 ID，外挂字幕加入后会变化 | 不持久化固定 sid 值，而是在运行时实时按 `ff-index == streamIndex` 从当前 `track-list` 解析出 mpv `id` 再设给 `sid` |

C 类测试素材 `C_multi_lang.mkv` 刻意设计为 `0:v, 1:a(eng), 2:s(eng), 3:a(chi), 4:s(chi ass), 5:s(jpn)` 交错封装，实测结果（E2E `C1`、`C5` 验证）：

| 字幕轨 | Matroska TrackNumber | mkvTrackIndex（全 TrackEntry 0 基） | FFmpeg streamIndex | libmpv sid（实时查 `ff-index`） |
|---|---:|---:|---:|---:|
| English SRT（`S_TEXT/UTF8`） | **3** | **2** | **2** | **1** |
| Chinese ASS（`S_TEXT/ASS`） | **5** | **4** | **4** | **2** |
| Japanese SRT（`S_TEXT/UTF8`） | **6** | **5** | **5** | **3** |

C5 实测：调 `mpv_set_sid_by_ffindex(streamIndex=4)` 返回并读回 `sid="2"`；`streamIndex=5` 返回 `"3"`；传音频流 `streamIndex=3` 返回 `"no"`；传 `None` 返回 `"no"`，全程 `track-list` 字幕 `ffIndex=[2,4,5]`、`id=[1,2,3]`。

## 4. 支持的 Matroska Codec ID

分类与提取矩阵（`mkv.rs` `classify_subtitle_codec` / `classify` 及单测 `subtitle_codec_classification_matrix`）：

| Matroska Codec ID | FFprobe `codec_name` | 类型判定 | 提取目标与命令参数（`-map 0:<ffStreamIndex>` 后） | 本次状态 |
|---|---|---|---|---|
| `S_TEXT/UTF8` | `subrip`（或 `text`） | 文本 | SRT：`-c:s srt -f srt pipe:1` | **已实现 + E2E 通过** |
| `S_TEXT/ASCII` | `subrip` | 文本 | 同 UTF8 → SRT | 已实现（分类/映射单测覆盖；ASCII 在 UTF-8 下亦安全） |
| `S_TEXT/ASS` | `ass` | 文本（样式型） | ASS：优先 `-c:s copy -f ass pipe:1`，失败回退 `-c:s ass -f ass` | **已实现 + E2E 通过（完整保留头/样式/标签）** |
| `S_TEXT/SSA` | `ass`/`ssa` | 文本（样式型） | 优先 `-c:s ssa -f ass pipe:1`，回退 `-c:s copy -f ass pipe:1`；逻辑扩展名 `.ssa`，解析器按内容识别 SSA/ASS | 已实现（回退双路径） |
| `S_TEXT/WEBVTT` | `webvtt` | 文本 | VTT：优先 `-c:s copy -f webvtt pipe:1`，回退 `-c:s webvtt -f webvtt` | 已实现（FFmpeg 命令已验证输出标准 `WEBVTT` 文件；pysubs2 支持 `vtt` 解析） |
| `S_TEXT/USF` | 内置 FFmpeg 4.1 无对应 demuxer 解码支持（ffprobe 可能跳过或报未知） | 文本类 XML（`text` 但 `textImportSupported=false`） | 当前不做有损/不可靠自动转换；保留轨道元数据，UI 明确显示原因，引导用户转换为 SRT/ASS 后导入 | **已识别、不误配流、明确提示不支持直接转换** |
| `S_HDMV/PGS` | `hdmv_pgs_subtitle`（解码器名 `pgssub`） | 图像 | 原始 PGS `.sup`（`-c:s copy -f sup`）+ libmpv 原生显示 | **已实现 + E2E 原始提取与像素上屏通过** |
| `S_VOBSUB` | `dvd_subtitle`（解码器名 `dvdsub`） | 图像 | 原始 VobSub `.idx + .sub`（无损重建见第 6 节）+ libmpv 原生显示 | **已实现 + E2E 字节级往返与像素上屏通过** |
| `S_DVBSUB` | `dvb_subtitle`（解码器名 `dvbsub`） | 图像 | 识别为图像；尝试重封装原始 `.ts` 码流素材（FFmpeg 无独立 `.dvb` muxer） | 识别与原生显示路径已实现；`.ts` 原始重封装未纳入本轮实测素材，列为已知未验证边界 |
| 其他未知 `S_*` | 任意 | `unknown` | 拒绝按文本导入，UI 显示「暂不支持的 MKV 字幕编码，不按 SRT 文本轨处理」 | **安全拒绝** |

## 5. 文本字幕提取方案

完全复用现有 v1.0.5/v1.1.0 字幕管理体系，不另造字幕数据结构：

1. **提取**：从项目内 `dir.join(project.source.video.rel_path)`（**项目内的原 MKV 副本，绝不从手动代理 MP4 提取**）通过 FFmpeg 独立子进程提取单个流字节（`-nostdin -hide_banner -loglevel error -i <video> -map 0:<streamIndex>`，Windows `CREATE_NO_WINDOW=0x08000000`、显式工作目录、120 秒超时、stdout 64MB 上限保护、stderr 线程并发排空）。只解码/复封装对应字幕流，不碰视频流。
2. **预览与入库（复用 `pysubs2`）**：提取后的字节直接走 `subtitle_tracks::build_preview_with_origin`（带服务端缓存元数据与优先语言标签），内部调现有 `subtitle_parse.py`（`python -I -B` 隔离短进程，`pysubs2 1.9.1` 解析 SRT/VTT/ASS/SSA，UTF-8/BOM/GBK/GB18030/UTF-16/CP1252 编码识别，去除 ASS 覆写标签保留样式名与 `styleMeta`）。随后两种使用方式：
   - **MKV 弹窗批量/单条一键导入**（`mkv_import_tracks`）：以 `mode="add"` 逐条独立建轨；单条失败记入该条 `failedCount` 与原因继续后续轨道，不整体回滚已成功轨道；已导入过的 `(origin, ffStreamIndex)` 默认 `allowDuplicates=false` 跳过不建重复轨（结果标 `skipped=true`）。
   - **「预览并确认导入…」单条预览**（`mkv_extract_text_preview` → 复用现有 `ImportModal`）：完整复用现有「新增独立轨 / 确认后替换 / 取消」三选项与 6 类安全修正预览。
3. **服务端来源防伪造**：`origin="mkv_embedded"` 与 `mkvMeta` 写入服务端 `CachedImportPayload`（位于 `cache/subtitle_import_preview/pv_<hex>.json`，commit 时校验文件字节大小与指纹）。`CommitImportOptions` 中没有可注入 `origin/mkvMeta` 的字段，前端无法伪造来源元数据；用普通外部文件替换 MKV 轨道时 `origin/mkvMeta` 自动清空（反之亦然）。
4. **语言与编号优先级**：`language` 字段优先采用 Matroska 语言标签经 ISO 639-2→639-1 映射后的值（`eng→en, chi/zho→zh, jpn→ja, kor→ko` 等；`LanguageIETF` 优先；如 `jpn` 日文内容汉字/拉丁启发式测不准时也能正确得到 `ja`），原始标签保留在 `mkvMeta.languageTag`。C2 实测三轨语言为 `["en","zh","ja"]`。
5. **ASS/SSA 保真与右侧面板统一规范**：
   - `original_1.ass` 完整保存含 `[Script Info]`、`[V4+ Styles]`、`PlayResX/Y`、`Style: ...` 和 `{\i1}` 等原始标签的文件（B3 实测 823 字节原文完整保留，含 `Style: CNStyle,Microsoft YaHei,42`）。
   - 右侧 `SubtitleDoc` 正文继续用 `pysubs2` 清洗后的纯文本，UI 保持 `20px`（B1 实测 `.es-sub-text` `getComputedStyle().fontSize === "20px"`、`data-font-px="20"`），辅轨 `fontSize` 也为 `20px`（C4 实测）。不还原原 ASS 字号特效到学习面板（符合任务书统一规范）。
   - 不伪造真实词级时间：内嵌字幕 `wordTimestamps=false`（B1/B3 实测），前端沿用 `source === 'imported'` 的现有内存估算词逻辑，生成的词全部标记 `estimated=true, probability=0` 且不持久化为真实词时间（`data-word-mode="estimated-word"`）。
6. **默认不覆盖当前激活字幕**：导入模式固定 `mode="add"` 独立新增；当项目已有激活轨（如 AI 或外部字幕轨）时 `autoActivate` 默认 `false`（弹窗勾选框默认未勾选，C2 实测 `autoActivateCheckboxDefault=false` 且批量导入后 `activeSubtitleTrackId` 前后完全相同），只有用户勾选「导入后设为当前激活字幕」或原本无激活轨时才切换激活指针。绝不删除或覆盖 AI 轨与外挂轨文件。

## 6. 图像字幕处理方案

本阶段严格执行任务书允许的边界：**A 原始素材提取 + B libmpv 原生显示** 完整落地，**C OCR 转文字留作独立后续功能**（详细选型评估见下）。图像字幕**绝不进入 `subtitle_parse.py`、绝不创建文本 `SubtitleTrack`、绝不生成伪造 cue 或假时间戳**（E2E `D2` 实测：对图像流调文本导入返回失败计数且不建轨，调 `mkv_extract_text_preview` 明确报错「图像型字幕（PGS），不按文本解析…」）。

### A. 原始字幕素材提取（不捆绑 MKVToolNix）

- **PGS → `.sup`**：FFmpeg `-map 0:<si> -c:s copy -f sup` 输出标准 PGS `.sup`（`PG` 魔数 + PTS/DTS + 段类型/长度段序列），实测提取 19,284 字节文件，经 FFmpeg `pgssub` 解码器可解出位图数据。
- **VobSub → `.idx + .sub`（自研无损重建算法）**：由于 FFmpeg 只有 `vobsub` demuxer 没有 muxer（直接 `-c:s copy out.sub` 会按扩展名误选 microdvd 失败，`-f data` 又丢时间戳和调色板），实现两步：
  1. `ffmpeg -c:s copy -map 0:<si> -f data pipe:1` 取**原始字幕包裸负载字节**，同时 `ffprobe -show_packets` 读取这些包的 `size` 和 `pts_time`；按 `size` 顺序精确切分裸字节缓冲（校验总消耗字节数与缓冲长度严格相等）。
  2. 将每个包封装为标准 MPEG-PS PES 记录（`00 00 01 BD` + 长度 + `80 00 00` + 子流号 `0x20` + 负载；超长包安全分段）写入 `original.sub`；同时生成 `original.idx`（`# VobSub index file, v7`、画面 `size:`、来自 EBML `CodecPrivate` 的 `palette:` 行或二进制调色板转换、语言 `id:`、`timestamp: HH:MM:SS:mmm, filepos: <hex偏移>`）。
  - 实测 `D3 PASS`：用 FFmpeg `vobsub` demuxer 重新读取我们提取的 `.idx`（自动配对 `.sub`）导出的包字节，与直接从原 MKV 提取的裸包字节**逐字节完全相等（`vobByteExactRoundtrip=true`）**，`.idx` 含调色板与精确 2 条时间戳。
- **存储与不覆盖**：保存到项目内 `subtitles/extracted/si_<streamIndex>/`（PGS `original.sup`；VobSub `original.idx` 与 `original.sub`），先写 `.part` 再 rename 原子落盘；已存在原始素材时**直接复用不覆盖**（E2E 实测二次提取 `mtime` 不变）。清单记录在 `subtitles/extracted/manifest.json`（`{"assets":[...]}`），扫描时回填 `existsOnDisk`，重启后可在弹窗底部查看已提取原始素材路径。
- **DVBSub**：识别为图像并支持原生显示；原始素材尝试重封装 `.ts`（当前 FFmpeg 无独立 DVB 字幕文件 muxer）。本轮未构造 DVBSub 素材做提取实测，在已知限制中如实说明。

### B. libmpv 原生显示与防重复

- 原生文本字幕默认一律不显示（`sid=no`）。右侧可编辑字幕统一由 English Shadow `SubtitlePanel` 展示。
- 图像字幕的「播放器原生显示」按钮只在 `useMediaCompatStore.sourceKind === 'original'`（原片直放，非手动代理 MP4）下允许点击，内部调 `mpvClient.setSidByFfIndex(streamIndex)` 仅设置 libmpv `sid`。
- **原生上屏真实像素级验收**（C/D 类截图，原生 HWND 无法被 CDP `Page.captureScreenshot` 截到，故使用屏幕物理坐标 `ImageGrab` 并先用 `WindowFromPoint` 校验画面区域未被其他应用窗口遮挡）：
  - PGS 开启 `sid="1"` 对比 `sid=no`：差异像素 **15,781**（截图 `docs/mkv-evidence/D-native-pgs-on.png` 清晰呈现底部白色位图块）；
  - 切到 VobSub `sid="2"` 对比 `sid=no`：差异像素 **18,262**（截图 `D-native-vob-on.png` 呈现另一宽度位置白色块）；
  - 切换前后 `timePos` 1.463s → 1.463s 不变、`aid` `"1"` → `"1"` 不变、`fileLoadedCount` 不变（不重载、不 seek）；
  - 右侧出现 `#es-native-sub-banner` 状态条；点击 `#es-btn-close-native-sub` 后 `sid="no"`，再次截图与 `sid=no` 基准差异像素为 **0**（画面完全恢复，无残留烧字）。
- 原生字幕属「当前已加载媒体实例」的会话态：切项目或重启加载新文件时由 `mpv_load_file` 强制回到 `sid=no`（E2E `F2` 验证重启后 `sid="no"`），不会跨项目串联或自动烧字。模态弹窗使用 `.es-modal-backdrop` class，由现有 `VideoPlayer` 的 MutationObserver 自动隐藏原生视频子窗口防止遮挡弹窗（隐藏期间播放与时钟逻辑不中断），关闭弹窗自动恢复。

### C. OCR 转文字评估结论（本阶段不实现，作为独立后续里程碑）

按任务书 VI.2.C「如果当前阶段 OCR 成本过高，可以先实现图像字幕识别、原始提取及 libmpv 原生显示，并将 OCR 转文字作为独立后续功能」，本阶段未实现 OCR，原因是经过实测后认定加入 OCR 需要引入新的 Python 依赖与预览确认流水线，贸然塞进主链路风险大于收益：

1. **为什么不走 FFmpeg CLI 渲染位图 PNG**：实测 bundled FFmpeg 对 `.sup`/位图轨直接输出 PNG 报 `Output file does not contain any stream`（字幕流不会自动路由到 image2 视频编码器）；`subtitles=` 滤镜（libass）报 `Only text based subtitles are currently supported`；`overlay` 的 `sub2video` 对位图输出不可靠（实测有效字幕像素为 0）且 PGS `end_display_time` 哨兵值会把时间拉长。因此不采用 FFmpeg CLI 抽帧 OCR。
2. **本地已有可用解码底座（已实测）**：现有 venv 已内置 **`PyAV 16.1.0` + `numpy` + `onnxruntime-directml 1.24.4`**（PyAV 已随打包自检包含，无需新增解码库）。主线程实测 PyAV 16.1.0 行为：`codec_context.decode2(pkt)` 返回的是 `BitmapSubtitle` 对象（字段为 `width / height / x / y / type / nb_colors / planes[0]`，无 `rects` 属性，`planes[0]` 是紧密 `w*h` 调色板索引字节面，`len(bytes(plane)) == w*h`），对象本身不暴露 `pts`，需从 `container.demux` 的 `packet.pts` 取时间戳；且对空清屏显示集 PyAV 16.1.0 未返回空矩形对象。后续做 OCR 时应基于 `packet.pts` 序列跟踪活动位图区间闭合（或由 PGS PCS 空对象段自行解析清屏点），不能照搬「`decode2` 会返回空 `rects` 事件」的假设。本阶段已用 PyAV 成功验证测试 PGS 解出精确 `200×30` 位图矩形。
3. **OCR 引擎选型**：首选 **RapidOCR（新版统一包 `rapidocr`，Apache-2.0，代码与模型均 Apache-2.0）**，支持中英文混合与多语言 PP-OCR 模型，支持直接传 numpy 数组。安装时必须使用 `--no-deps` 或严格锁定依赖，**严禁拉入 CPU 版 `onnxruntime` 覆盖现有 `onnxruntime-directml`**（二者共用目录会互相覆盖），体积增量约 40–60MB。次选 Tesseract 5.x（Apache-2.0，纯英文轻量但需精确裁剪与二值化、对描边/花体字和中文较弱）；不建议随包引入 PaddlePaddle 全家桶（安装后常达 400MB–1GB+）。
4. **后续实现必须包含的交互**：后台可取消任务 → 位图合成二值图与帧哈希去重 → OCR 置信度过滤与低置信标记 → **用户预览/修改识别文本与缩略图确认** → 标记 OCR 来源（`origin="ocr"` 或来源备注）后再通过现有字幕导入事务创建可编辑 `SubtitleTrack`，绝不覆盖原始 `.sup` / `.idx+.sub` 文件。

## 7. 外挂字幕发现机制

### 扫描规则（严格避免误关联无关文件）

- 目录来源：`import_video` 写入的 `mkv_import_context.json` 中原 MKV 的原始目录（而非项目内部 `source/` 目录），支持在弹窗中输入自定义目录扫描（非空且真实存在的目录持久化为 `externalDirOverride`）。重启后再次打开项目仍可查原始目录。
- 扩展名白名单：`srt, vtt, ass, ssa, lrc, txt`（大小写不敏感，不支持 `.sub`/`.idx` 作为文本外挂直接导入）。
- 文件名 stem 匹配（视频 stem 记作 `Movie`，纯函数 `match_external_stem` 有正反例单测）：
  1. 完全相同：`Movie.<ext>` → 命中，语言后缀 None。
  2. 带后缀：`Movie.<suffix>.<ext>` 或 `Movie_<suffix>.<ext>`（分隔符首字符必须 `.` 或 `_`），`suffix` 按 `.` 或 `_` 拆分后每个 token 都必须满足以下之一：
     - 语言标签：2–3 个 ASCII 字母，可带 `-` + 2–3 位字母数字区域码（如 `en`、`eng`、`zh`、`zh-CN`、`zh-TW`）；
     - 固定标记词白名单（忽略大小写）：`forced, sdh, cc, hi, default, full, bilingual, chs, cht, sc, tc`。
- 候选信息：文件名、格式、后缀推测语言、文件大小（字节）、`encodingGuess`（读取前最多 64KB 探测 UTF-8 BOM → `"utf-8-bom"`、UTF-16LE/BE BOM、严格 UTF-8 → `"utf-8"`，否则标注推测编码——UI 明示是推测，真正解码由 Python `subtitle_parse.py` 在导入时权威识别）。

### 导入与共存

- 弹窗外挂区显示勾选列表（文件名/格式/推测语言/大小/推测编码/路径），支持多选导入、「导入此条」单导与「预览…」（走原 `inspectSubtitleFile` 详细预览弹窗）。
- 批量导入采用现有外部导入流程 `do_inspect_file` + `do_commit_import(mode="add")`，全部为新增独立 `SubtitleTrack`（`source="imported"`、`origin=None`），绝不覆盖现有字幕。
- **防任意路径读取安全校验**：`importMkvTracks` 接收 `externalPaths` 时，后端重新计算当前项目的同名发现候选列表，只允许传入路径落在该候选集合内（含规范化路径比较）。E2E `E2` 实测直接传入干扰文件 `Movie_E_trailer.srt` 被拒绝（`failedCount=1`、`tracksCreated=0`）。
- E2E `E1` 实测：`Movie_E.srt / Movie_E.en.srt / Movie_E.zh-CN.ass / Movie_E.zh-CN.srt` 4 个合法文件全部命中，UTF-8 BOM 的 `.srt` 准确标 `utf-8-bom`；6 个干扰文件（`Movie_E2.srt`、`Movie_E_trailer.srt`、`Movie_E.remux.srt`、`Movie_E花絮.srt`、`OtherMovie.srt`、`Movie_E2.en.srt`）**一个都未误关联**。

## 8. SubtitleTrack 数据结构调整

遵循最小必要扩展与向后兼容原则，**未新增 `source` 枚举值**，保持 `source: "imported"`：

- 原因：保留 `source="imported"` 后，现有右侧面板的估算词高亮分支（`source==='imported'`）、AI 重新识别只覆盖 `source==="ai"` 的保护逻辑、轨道切换、删除校验和导出逻辑全部零改动自然生效；即使降级给旧版本打开，`project.json` 的 `source` 值仍在旧 schema 枚举内。
- 变更内容（Rust `subtitle_tracks.rs`、TS `types.ts`、`schemas/project.schema.json` 三处严格同步）：
  - `SubtitleTrack` 新增两个可选字段（serde `#[serde(default, skip_serializing_if = "Option::is_none")]`）：
    - `origin?: string | null`（MKV 内嵌固定 `"mkv_embedded"`；普通外部导入为 None/省略；schema 允许 `"mkv_embedded" | "external_file" | null`，不在 `required` 列表中）；
    - `mkvMeta?: MkvSubtitleTrackMeta | null`（嵌套对象，schema `additionalProperties:false` 已同步声明全部子字段）。
  - `mkvMeta` 字段：
    - `containerFormat`（`"matroska"`）
    - `matroskaTrackNumber`（EBML `TrackNumber`）
    - `mkvTrackIndex`（全 TrackEntry 0 基序号，对应 mkvmerge/mkvextract track id 语义）
    - `trackUid?`（Matroska `TrackUID` 的十进制字符串，避免 u64 超 JS 安全整数精度丢失）
    - `ffStreamIndex`（ffprobe `stream.index`，提取唯一权威参数）
    - `codecId`（Matroska CodecID 字符串）
    - `ffmpegCodecName?`、`originalTrackName?`、`languageTag?`
    - `defaultFlag`、`forcedFlag`、`hearingImpairedFlag`
  - 前端徽章 `subtitleTrackKindLabel` 对 `origin === 'mkv_embedded'` 显示 `MKV 内嵌 · 语言` / `MKV内嵌·已编辑`（`Pick` 类型保持 `origin` 可选，向后兼容既有测试调用）。
- 删除与撤销模型：
  - 当前 v1.0.5 原本**没有单条字幕轨道删除命令**（`clear_subtitles` 只清 legacy 镜像用于重新识别）。本次新增 `delete_subtitle_track`（强制 `confirm=true` 二次确认）与 `restore_deleted_subtitle_track`。
  - 不新增软删除字段到 `SubtitleTrack`，避免现有 `tracks.find` / `activeSubtitleTrackId` 校验漏过滤已删项；而是从 `subtitleTracks` 移除并把整个轨道目录 `fs::rename` 搬入 `subtitles/backups/deleted_tracks/<tombstoneId>/track_files`（原位置所有相对路径在搬回后完全不变），同时在凭据目录落盘 `receipt.json`（完整 `SubtitleTrack` 快照、原数组下标、删除前主/辅轨 ID）。恢复成功后将 `receipt.json` 改名 `receipt.restored.json` 防重放，绝不物理删除任何字幕文件。
  - 删除最后一条轨道时，同时把根目录 `subtitles/subtitles.srt/.vtt/.json` 三个 legacy 镜像搬入凭据目录 `legacy_mirror/` 并置 `project.subtitles=None`、`activeSubtitleTrackId=None`，防止 `ensure_reconciled` 把残留 legacy 镜像**复活成新轨道**（Rust 单测连续 3 次 reconcile + 重载验证不复活）。
  - 前端 `UnifiedUndoCoordinator` 扩展第三个域 `EditDomain = 'clip' | 'subtitle' | 'subtitleTrack'`，`DomainUndoExecutor` 增加可选 `reset`，`reset()` 同步清空各域内部栈。新模块 `subtitleTrackHistory.ts` 注册该域，接入全局 `Ctrl+Z / Ctrl+Y`（`commandBridge.unifiedUndo/unifiedRedo`），切项目由既有 `resetProjectHistory` 自动清空。删除与撤销前均先 flush 未保存编辑，完成后通过 `es:reload-subtitle-panel-doc` 通知 `SubtitlePanel` 重新加载当前服务端激活轨内容并重置 cue 撤销基线，杜绝把已删轨道残留文本写回新轨。
- 向后兼容说明：老 `project.json` 无 `origin/mkvMeta` 时反序列化为 None，行为与升级前完全一致；但需如实注意——若将带有 `mkvMeta` 的项目用**旧版 exe** 打开并触发轨道写盘，旧 Rust 结构不含这些可选字段会将其省略（轨道文件与内容本身仍在，只是丢失 MKV 映射标注）。

## 9. 本地文件存储结构

严格沿用当前项目实际目录体系（任务书示例中的 `subtitle_track_001` 目录名在当前实现中由 `trackId` `sub_<hex>` 取代，按任务书要求「以当前项目实际实现为准」）：

```text
Video_xxx/                                   # 项目文件夹（改名后 library.json relPath 同步更新，内部全相对路径有效）
  source/
    original_video.mkv                       # 复制的原 MKV，只读不修改（原外部源文件亦永不改动）
  subtitles/
    tracks/
      sub_<hex1>/                            # MKV 内嵌文本轨（独立稳定 trackId，trackId 一经生成不变）
        original_1.srt                       # 提取的原始 SRT（ASS 则为 original_1.ass，VobSub 不入文本轨）
        parsed.json                          # SubtitleDoc 解析+确认修正基线（用户后续编辑永不覆盖）
        current.json                         # 当前工作 SubtitleDoc（编辑只写这里，轨道间隔离）
        current.srt
        current.vtt
        revisions/rev_<ts>/                  # 仅当用户主动选择「替换该轨道」时对旧版本归档副本
      sub_<hex2>/                            # 另一条内嵌或外挂字幕轨（目录结构同上，互不干扰）
        original_1.ass
        ...
      sub_<hex_ai>/                          # AI 字幕轨（source="ai"，与内嵌/外挂轨共存）
    subtitles.srt / .vtt / .json             # 当前激活轨兼容镜像（切换轨道即同步更新，供既有工具/导出读取）
    backups/
      backup_<ts>/                           # 「备份并重新识别」时对根镜像的备份
      deleted_tracks/
        dt_<hex>/
          receipt.json                       # 未撤销删除的凭据（轨道元数据快照/原下标/原主辅轨ID）；恢复后改名 receipt.restored.json
          track_files/                       # 被删轨道完整目录（含 original_1.*、parsed/current/revisions），可精确搬回
          legacy_mirror/                     # 若删光了全部轨道，搬移至此保存的原根镜像（防 legacy 复活）
    extracted/                               # 图像字幕原始提取素材（非文本轨道，不混入 SubtitleTrack）
      manifest.json                          # {"assets":[ExtractedImageAsset...]} 清单（相对路径、大小、包数、时间）
      si_<streamIndex>/
        original.sup                         # PGS 原始提取文件（或 VobSub 目录下为 original.idx + original.sub）
    mkv_import_context.json                  # MKV 原始目录/文件名、外挂目录覆盖设置与外挂导入记录（项目内部上下文）
  audio/  recordings/  exports/  cache...    # 既有音频/录音/导出目录不变
  project.json                               # subtitleTracks 含可选 origin/mkvMeta，activeSubtitleTrackId、secondarySubtitleTrackId 持久化
```

`project.json` 内所有轨道路径均为相对项目根的 `/` 分隔路径（`subtitles/tracks/<trackId>/...`），`originalRelPath` 也不记录外部源文件绝对路径。项目重命名目录后已实测（`F4`）源路径有效、所有轨道 `load_subtitle_track_doc` 正常读取、内容完整。删除文本轨道只搬移轨道目录，绝不修改 `source/original_video.mkv` 中的字幕流（E2E 用 SHA-256 证明原 MKV 未变）。

## 10. 修改的代码模块

所有编码子代理严格按文件所有权并行开发，**没有任何两个代理同时修改同一个文件**。主 Agent 负责跨模块集成、schema、命令注册与最终合并编译验收。

### 新增文件

| 文件 | 职责 |
|---|---|
| `src-tauri/src/ebml.rs` | 只读流式 EBML VINT/master/Info/Tracks/Attachments 解析器（纯 std）+ 5 个单测 |
| `src-tauri/src/mkv.rs` | 轨道扫描与 EBML↔FFprobe 映射、ISO 语言映射、CodecID 分类、文本提取、PGS/VobSub 原始提取与 manifest、外挂严格发现与路径白名单校验、批量选择导入、导入上下文管理 + 7 个单测 |
| `src/modules/mkvSubtitleModel.ts` | 前端纯函数模型：格式标签、徽章、默认推荐预选、可导入/可提取判定 + 8 个 Vitest |
| `src/modules/mkvSubtitleStore.ts` | MKV 弹窗 Zustand 状态与动作（自动扫描弹窗、刷新、多选、批量导入、预览分发、图像提取、原生显示、目录扫描） |
| `src/modules/subtitleTrackHistory.ts` | 轨道删除撤销栈、`subtitleTrack` 域注册、删除/撤销/重做业务与按钮动作 + 6 个 Vitest |
| `src/components/MkvSubtitleModal.tsx` | MKV 内嵌与外挂字幕选择管理弹窗（用 `createPortal` + `.es-modal-backdrop` 渲染，支持概览/附件、内嵌列表、外挂列表、已提取原始素材列表） |
| `src/styles/mkv-subtitles.css` | 弹窗、列表、徽章、原生字幕状态条样式（全部使用 `--es-*` 主题令牌，兼容深浅色主题） |
| `src/modules/__tests__/mkvSubtitleModel.test.ts`、`src/modules/__tests__/subtitleTrackHistory.test.ts` | 前端单元测试 |
| `scripts/gen_mkv_fixtures.py` | 离线生成 A–E 类 MKV 测试素材脚本（纯 stdlib + bundled FFmpeg/FFprobe，自带 PGS/SPU 生成器，无需 MKVToolNix） |
| `scripts/e2e_mkv_subtitles.py` | A–G 真实桌面 E2E 脚本（CDP + Win32 对话框 + 无遮挡校验的原生 HWND 像素比对 + AJV schema 校验，支持 `--packaged` 打包模式验证） |
| `docs/English Shadow MKV 播放与内嵌字幕管理开发报告.md` | 本报告 |

### 修改的既有文件（13 个核心代码/配置/文档文件）

| 文件 | 主要变更 |
|---|---|
| `src-tauri/src/main.rs` | 声明 `mod ebml; mod mkv;`；`import_video` 对 `mkv` 写入导入上下文；4 个 MKV 薄包装命令（参数名与 TS invoke 对齐）；注册 MKV 4 命令、轨道删除/恢复 2 命令、libmpv `mpv_set_sid_by_ffindex`/`mpv_set_sub_visibility` 2 命令 |
| `src-tauri/src/subtitle_tracks.rs` | `SubtitleTrack` 增 `origin`/`mkvMeta`；`CachedImportPayload` 增同名字段；`build_preview` 委托新增 `pub(crate) build_preview_with_origin`（支持 `preferred_language`）；`do_commit_import` add/replace 分支写入或清理来源元数据；`read_track_doc` 改 `pub(crate)`；新增非破坏删除/恢复事务函数与 Tauri 命令 + 2 个单测 |
| `src-tauri/src/mpv_player.rs` | `MpvTrackInfo` 增 `codec`/`image`；`SharedInner`/`MpvStateSnapshot` 增 `sid`/`subVisibility`；init opts 与 `mpv_load_file` 强制 `sid=no`；新增 `mpv_set_sid_by_ffindex`、`mpv_set_sub_visibility` 命令与映射单测 2 个 |
| `schemas/project.schema.json` | `$defs/subtitleTrack.properties` 新增可选 `origin` 与 `mkvMeta`（嵌套 schema `additionalProperties:false`），同步保持旧项目兼容 |
| `src/types.ts` | `SubtitleTrackInfo` 增可选 `origin/mkvMeta`；新增 `MkvSubtitleTrackMeta` 与全部 MKV 扫描/导入/提取/删除恢复 DTO 类型 |
| `src/api.ts` | 新增 6 个前端 API 封装方法（对应后端命令参数名） |
| `src/modules/libmpvClient.ts` | `MpvTrackInfo` 增可选 `codec/image`，`MpvStateSnapshot` 增可选 `sid/subVisibility`；`mpvClient` 增 `setSidByFfIndex`、`setSubVisibility` |
| `src/components/SubtitlePanel.tsx` | `subtitleTrackKindLabel` 支持 `MKV 内嵌` 标签；工具栏新增 `#es-btn-mkv-subtitles`；原生字幕状态条与关闭按钮；轨道设置区非破坏删除（双步确认）与撤销/重做按钮；监听 `es:open-subtitle-preview`（复用原导入确认弹窗）与 `es:reload-subtitle-panel-doc`（安全刷新当前激活轨内容） |
| `src/modules/unifiedHistory.ts` | `EditDomain` 增 `'subtitleTrack'`，`DomainUndoExecutor` 增可选 `reset` 并在 `reset()` 调用 |
| `src/store.ts` | `importVideo` 导入 `.mkv` 完成后派发 `es:mkv-imported`（含 `projectId/isMkv/hasActiveTrack`） |
| `src/App.tsx` | 挂载 `<MkvSubtitleModal />`（与 `ExportModal` 并列，全局单实例） |
| `THIRD_PARTY_NOTICES.md` | 版本更新至 1.2，补充 §1.7 MKV 扩展第三方组件与许可证边界说明；更新 FFmpeg/FFprobe 用途描述 |
| `README.md` | 新增 MKV 播放与内嵌/外挂/图像字幕功能说明与测试命令；交接文档追加后续状态章节（见 `docs/handover/ENGLISH_SHADOW_HANDOFF.md` 第 11 节） |

### 未改动打包脚本（已验证不需要改）

`src-tauri/Cargo.toml` 无新增 crate；`package.json` 无新增依赖；`tauri.conf.json` `bundle.active=false` 由自研 staging/NSIS 脚本打包，staging 目录原样复制 `EnglishShadow.exe`、`ffmpeg/`、`ai/`、`licenses/` 和 `THIRD_PARTY_NOTICES.md`。因此 `build_portable_package.py` 与 `build_installer.py` / NSIS 脚本**零修改**即可正确带入新功能。

## 11. 第三方依赖及许可证

### 本阶段新增第三方组件：**0 个**

- Rust crate 新增 0 个（EBML 解析只用 `std`，其余用已有 `serde/serde_json/chrono/base64`）。
- npm 包新增 0 个。
- Python 包新增 0 个（字幕解析复用随包 vendored `pysubs2 1.9.1` MIT；OCR 调研未安装任何新包，`onnxruntime-directml` 环境未受影响）。
- **未捆绑 MKVToolNix（`mkvmerge.exe`/`mkvextract.exe`）**。

### 为什么不引入 MKVToolNix（许可与体积审查）

- MKVToolNix 为 **GPL-2.0-or-later** 软件（Windows 包还包含 Qt6、libEBML、libmatroska、Boost 等依赖）。随包分发需要：新增 `licenses/GPL-2.0.txt`（当前 `licenses/` 目录只有 GPL-3.0 没有 GPL-2.0 全文）、新增对应源码精确 commit/归档 URL 与 3 年源码书面获取承诺文件、在 `THIRD_PARTY_NOTICES.md` 新增完整声明、修改打包复制脚本。
- 体积代价：最小抽取 `mkvmerge`/`mkvextract` + Qt6 DLL 解压后约 **60–120MB**，压缩进安装包仍净增约 25–45MB，而现有 staging 已含 `ffmpeg/`（138.7MB）和 `libmpv-2.dll`（120MB）。
- 我们已通过纯 std EBML + 已随包分发的 FFmpeg/FFprobe 实现了同等目标（包括 VobSub `.idx+.sub` 无损重建），所以**既不捆绑也不默认调用 MKVToolNix**，测试在完全无 MKVToolNix 环境下通过。源码完全自研，未复制 MKVToolNix 代码。

### 复用的既有第三方组件（许可证义务保持原声明不变）

| 组件 | 版本 / 许可 | 在 MKV 功能中的角色 | 合规状态 |
|---|---|---|---|
| `ffmpeg.exe` / `ffprobe.exe` | GPL-3.0-or-later（现有随包二进制，§1.3 原样声明） | 独立子进程读流/包元数据、提取文本与 PGS/VobSub 原始包 | 独立子进程调用不链接主程序；GPL-3.0 文本、`FFMPEG-SOURCE-AND-BUILD.txt`（精确 commit + 3 年源码承诺）均随包复制，`licensesPresent=true` |
| `libmpv-2.dll` | 官方 v0.42.0 非 GPL 构建，整体 LGPL-3.0-or-later（mpv LGPL-2.1+） | MKV 解码播放、`track-list`、原生 PGS/VobSub 渲染 | 构建期固定 SHA-256 校验（实测与官方值完全一致）；运行期允许用户替换 DLL；随附 LGPL-3.0/LGPL-2.1 文本与源码说明 |
| `pysubs2` | 1.9.1 MIT | 提取后 SRT/VTT/ASS/SSA 解析 | 原 `ai/vendor/pysubs2` 与 `LICENSE.txt` 原样随包复制 |

已更新 `THIRD_PARTY_NOTICES.md` 并实测随包 `THIRD_PARTY_NOTICES.md` 包含新增 §1.7 章节（证据 `docs/mkv-evidence/portable-staging-check.json`）。

## 12. 实际测试素材

测试素材生成脚本：`scripts/gen_mkv_fixtures.py`（输出到已被 `.gitignore` 忽略的 `english-shadow/test-media/mkv/`，避免大二进制进 Git，并附 `manifest.json` 记录预期流/编号/外挂匹配清单）。

| 类别 | 文件 / 目录 | 封装构成（ffprobe 实测验证） | 特别设计 |
|---|---|---|---|
| A 无内嵌字幕 | `A_clean/A_no_sub.mkv` | H.264 640×360 25fps + AAC 44.1kHz 单声道，10.023s，**0 字幕流**，所在目录无任何外挂字幕 | 验证不误报字幕、播放、手动导外挂、UI 导入流程 |
| A 语音无字幕（AI 测试） | `A_speech/A_speech_for_asr.mkv` | 真实 Saul 英文对白片段（22s 源切片重封装）+ H.264 画面，无内嵌字幕 | 用于点击 UI「生成字幕」跑真实 faster-whisper small 识别 |
| B 单条文本 | `B1_h264_utf8.mkv` | H.264 + AAC + `S_TEXT/UTF8`（`subrip`），eng，默认轨 | 英文 3 条 SRT |
| B 单条文本 | `B2_hevc_utf8.mkv` | HEVC（`libx265` 编码 hvc1）+ AAC + `S_TEXT/UTF8`，eng，默认轨 | 验证 HEVC 容器探测与提取 |
| B 单条文本 | `B3_h264_ass.mkv` | H.264 + AAC + `S_TEXT/ASS`（`ass`），chi，默认轨 | 带自定义 `CNStyle` 字体字号样式与 `{\i1}` 标签 |
| C 多语言多音轨 | `C_multi_lang.mkv` | 6 流交错封装：`0:v(h264), 1:a(aac eng), 2:s(eng S_TEXT/UTF8 默认), 3:a(aac chi), 4:s(chi S_TEXT/ASS), 5:s(jpn S_TEXT/UTF8)` | TrackNumber `[3,5,6]` vs `streamIndex` `[2,4,5]` vs `libmpv sid` `[1,2,3]` vs `mkvTrackIndex` `[2,4,5]`；包含日语 `jpn` 标签 |
| D 图像字幕 | `D1_pgs.mkv` | H.264 + AAC + `S_HDMV/PGS`（`hdmv_pgs_subtitle`） | 自研纯 Python 构造合法 PGS PCS/WDS/PDS/ODS/END 码流（PyAV 已验证解出精确 `200×30` 位图矩形），两句不同位置/宽度白色块 |
| D 图像字幕 | `D2_vobsub.mkv` | H.264 + AAC + `S_VOBSUB`（`dvd_subtitle`） | 自研构造带 `SET_COLOR/SET_CONTR/SET_DAREA/SET_DSPXA` 的有效 SPU 与 `.idx/.sub`，两句不同坐标 `260×30` 位图块（FFmpeg 解出完整位图编码） |
| D 双图像轨 | `D3_pgs_and_vobsub.mkv` | H.264 + AAC + PGS（streamIndex=2）+ VobSub（streamIndex=3） | 同一项目同时识别两种图像格式、分别提取与切换原生显示 |
| E 内嵌+外挂共存 | `E_coexist/Movie_E.mkv`（22s，真实英文对白色频） + 同目录 4 个合法外挂（`Movie_E.srt`、`Movie_E.en.srt`、`Movie_E.zh-CN.srt`[UTF-8 BOM]、`Movie_E.zh-CN.ass`）+ 6 个干扰字幕文件 | 2 条内嵌（英 SRT + 中 ASS）+ 多语言/多编码外挂 + 干扰项 | 外挂严格匹配与共存测试；真实对白使 E4 能在同一项目上运行真实 AI 识别验证与既有轨共存 |

注：测试用 faster-whisper `small` 模型通过 NTFS 硬链接挂入隔离 `LOCALAPPDATA` 下的 `EnglishShadow/models/faster-whisper-small/`（完整满足 `ModelManager` 文件大小与完整性校验），零下载且绝不修改仓库原模型；BandIt v2 ONNX 权重通过产品自带 `import_separation_model` 对话框导入到隔离模型库（遵守 CC BY-SA 4.0 不随包分发的既有规则，仅测试期导入隔离目录）。

## 13. 所有测试结果

### 13.1 单元测试与构建汇总

| 项 | 修改前基线 | 本次完成后实测 | 状态 |
|---|---:|---:|---|
| Rust 单元测试（`cargo test --offline --features tauri/custom-protocol --bin english-shadow`） | 68/68 | **84 / 84 通过**（新增：EBML 5、MKV 7、libmpv `sid` 2、轨道删除/防复活恢复 2） | 通过 |
| Rust release 编译（`cargo build --release --offline --features tauri/custom-protocol`） | 通过 | **通过，0 警告**；产物 `src-tauri/target/release/english-shadow.exe`（SHA-256 `dac202cc4039f55890626a9e8c49c6cd7a95a202bb22cef1fe6fdb8a57b3155a`） | 通过 |
| TypeScript 类型检查（`npx tsc --noEmit`） | 通过 | **0 错误** | 通过 |
| 前端 Vitest（`npx vitest run --no-cache`） | 101/101（14 文件） | **115 / 115 通过（16 文件）** | 通过 |
| Python 单元测试（`ai/` 下 `test_subtitle_parse` + `test_theme_llm_client`） | 22/22（含 `test_model_download`） | **14 / 14 通过**（本轮单独复跑的两组共 14 项；模型下载测试未重复跑以免触发镜像 429 外部限流） | 通过 |
| AJV `project.schema.json` 严格校验（两套 E2E 重启前后各一轮） | 既有测试含 1.0.5 校验 | **4 轮全部通过（`allOk=true`）** | 通过 |

新增 Rust 测试重点覆盖：8 字节 size VINT debug 移位安全、unknown size Segment、子元素不得越父边界、截断/垃圾输入不 panic、`FlagDefault` 缺省 true 与 `LanguageIETF` 优先、`CodecPrivate` 与附件 `FileData` 大小跳过；USF 被跳过/人工置于最前时后续 SRT 的 `streamIndex` 仍准确映射到 2/3 不串位、Codec 分类矩阵、ISO 639 映射、外挂 stem 正反例白名单、VobSub PES 头与 `.idx` 时间码/调色板、camelCase 序列化契约、`sid` 映射绝不回退 `"auto"`、最后一条轨道删除后多次 reconcile 不复活且撤销恢复原字节/偏移/元数据。

### 13.2 开发模式桌面 E2E：39 / 39 全部通过

- 证据 JSON：`docs/mkv-evidence/mkv-e2e-results.json`（`summary: {passed: 39, total: 39, allPassed: true}`，耗时约 4m47s）
- 隔离运行目录：`test-media/mkv-e2e-work/20261226-132109`（保留供核查，未触碰用户真实 `%LOCALAPPDATA%\EnglishShadow`）
- 原生子画面截图证据：
  - `docs/mkv-evidence/D-native-sid-off.png`（关闭原生字幕基准图）
  - `docs/mkv-evidence/D-native-pgs-on.png`（PGS 原生显示白色位图条）
  - `docs/mkv-evidence/D-native-vob-on.png`（VobSub 原生显示白色位图条）

按 A–G + 删除撤销 + Schema 逐项结果如下（全部 PASS）：

| 编号 | 验收点 | 实测关键数据 |
|---|---|---|
| A1 | 导入无字幕 MKV、复制校验、源文件只读、不误弹字幕 | 建 `original_video.mkv` 且哈希一致；`subtitleTracks` 为空；弹窗未自动弹出；扫描 0 字幕流 |
| A2 | 扫描报告 0 内嵌字幕、媒体元数据正确 | 时长 10.023s、640×360、25.0fps、`aac`、音轨列表 1 条（streamIndex=1） |
| A3 | libmpv 原片直放、播放推进、暂停、精确 seek、`sid=no` | 路径为 `original_video.mkv`（非代理）；播放后时钟推进约 1.52s；seek 目标 4.25s 实测 4.263s；`sid` 始终 `"no"` |
| A4 | 手动导入外挂 SRT | 真实文件对话框 + 预览弹窗「确认导入」后轨道 0→1，文本 `Manual external subtitle line` 正确 |
| A5 | 无内嵌字幕 MKV 允许真实 AI 字幕识别（UI 点击「生成字幕」） | `task.start` 真实跑 small（CPU int8）成功：生成 1 条 AI 轨道、**7 条字幕、含非估算真实逐词时间戳**，首句 `Don't let false allegations bully you into an unfair fight.` |
| B1 | H.264+UTF8 弹窗单导建 SRT 轨道（5 件套 + 20px + `sid=no`） | 列表 1 行 `S_TEXT/UTF8`；`origin=mkv_embedded`、`format=srt`、`original_1.srt/parsed.json/current.json/current.srt/current.vtt` 5 文件齐全；`ffStreamIndex=2`、`matroskaTrackNumber=3`、`mkvTrackIndex=2`、`trackUid="3"`；3 条 cue；computed `fontSize=20px`；`sid=no`；`wordTimestamps=false` |
| B2 | HEVC+UTF8 识别与提取、重复导入默认去重 | `videoCodec=hevc`；首次导入 `importedCount=1`，重复导入 `skippedCount=1` 且轨道数仍为 1、3 条英文原文正确 |
| B3 | ASS 保留 CodecPrivate 头与样式至原文件、解析去标签与元数据 | `original_1.ass` 含 `Title: MKV Embedded Chinese ASS`、`Style: CNStyle,Microsoft YaHei,42`、`{\i1}`；解析文本无标签含「斜体中文第二句练习内容」；`styleName=CNStyle`、`styleMeta` 存在；`wordTimestamps=false` |
| C1 | 多语言 + 交错音轨扫描与四套编号映射 | `streamIndex=[2,4,5]`、TrackNumber=`[3,5,6]`、`mkvTrackIndex=[2,4,5]`、语言 `[en,zh,ja]`、`codecId=[S_TEXT/UTF8,S_TEXT/ASS,S_TEXT/UTF8]`、defaultFlag 仅第一轨 true；音轨 `streamIndex=[1,3]` |
| C2 | 已有激活轨批量导入默认不改激活指针 | 勾选框默认不勾选；全选导入后 3 条 MKV 轨道独立共存，主激活轨 ID 前后完全不变；`ffStreamIndex` 集合 `[2,4,5]`、语言 `[en,ja,zh]` |
| C3 | 已导入内嵌流去重 | 再次批量导入 3 条已导入流，MKV 轨道数仍为 3 |
| C4 | 字幕切换与双语同显不重置时间与音轨、20px 不变 | 切中文轨后显示「斜体中文第二句练习内容」，`timeBefore=timeAfter=4.223`，`aid=1` 不变；UI 开启双语并选英文辅轨后 `#es-sub-secondary-display` 绑定正确英文轨、`fontSize=20px`、显示对应英文句 |
| C5 | libmpv `ff-index → sid` 映射精确且防误选 | `ffIndex=4→sid"2"`、`ffIndex=5→sid"3"`、音频 `ffIndex=3→"no"`、`None→"no"`；mpv 内嵌字幕 `ffIndex=[2,4,5]`、`id=[1,2,3]` |
| C6 | 多音轨切换不影响字幕与播放 | `aid` `1→2→1`，`sid` 保持 `"no"`，`fileLoadedCount` 不变（6→6），时间位置无跳变 |
| D1 | PGS/VobSub 图像类型正确识别 | `S_HDMV/PGS`→`PGS` image，`S_VOBSUB`→`VobSub` image；均 `textImportSupported=false`、`rawExtractSupported=true` |
| D2 | 图像字幕不按文本导入 | 尝试文本导入两条图像流结果 `importedCount=0, failedCount=2`、文本轨道数仍 0；预览接口明确拒绝 PGS |
| D3 | PGS `.sup` 可解码、VobSub `.idx+.sub` 无损往返与幂等不覆盖 | `.sup` 19,284B 经 pgssub 解码出位图数据；`.idx` 含 palette 和 2 个时间戳，FFmpeg vobsub 读回包字节与原 MKV 裸包**逐字节相等**；二次提取 `mtime` 不变未覆盖 |
| D4 | PGS/VobSub 原生上屏真实渲染、切轨不重载不重置 | 无遮挡校验全 true；PGS 像素差 **15,781**、VobSub 像素差 **18,262**；`sid` 1→2；`timePos` 前后 1.463s 不变、`aid` 前后 `"1"` 不变；右侧原生状态条出现 |
| D5 | 状态条一键关闭原生字幕 | `sid` 回到 `"no"`，画面与关闭基准像素差为 **0** |
| D6 | PGS-only 与 VobSub-only 独立 MKV 不串轨 | 各自只识别出 1 条对应图像格式轨道 |
| E1 | 外挂严格同名发现与字段完整 | 精确命中 4 个合法文件、0 个干扰文件误中；UTF-8 BOM 编码提示 `utf-8-bom`；文件大小/格式/语言齐全 |
| E2 | 防任意路径导入安全校验 | 传入干扰路径被拒绝，轨道数 0，`failedCount=1` |
| E3 | 内嵌+外挂多选共存为独立轨道 | 一次导入 2 内嵌 + 2 外挂 `importedCount=4, failedCount=0`，共 4 个不同 `trackId`，每条内容非空且不串；来源标注正确（2 个 `origin=mkv_embedded`、2 个普通外部） |
| E4 | AI 识别轨与内嵌/外挂轨共存且不覆盖 | 走 UI「重新识别→备份并重新识别」确认流程生成 **1 条含真实词时间的 AI 轨**，既有 **6 条内嵌/外挂轨全部保留**且各自 `current.json` 的 **SHA-256 前后完全一致（零改动）** |
| E5 | 多来源轨道逐一切换不串内容 | 逐一切换读取均成功返回各自字幕首句（英内嵌、中内嵌、英文外挂、中 ASS 外挂、英精确同名外挂、简中外挂各不相同） |
| DEL1 | 非破坏删除轨道（UI 双步确认） | 3→2 轨道，原轨道目录移入 `backups/deleted_tracks/dt_*/track_files`，备份内 `original_1.*` 字节原样保留，原 MKV 哈希不变 |
| DEL2 | 撤销删除恢复（UI 一键撤销走统一撤销协调器） | 轨道数恢复 3，原 `trackId` 恢复、原始提取文件 SHA-256 逐字节恢复 |
| G1 | 学习片段创建、真实分离后进入片段跟读并退出 | 对 `[1.0, 5.0]` 创建片段，真实 BandIt 分离 **28.53s** 完成；点击 `#es-clip-play-*` 成功进入（卡片 `.is-following` 出现、播放头在片内 1.9s 附近），CDP Escape 正常退出回全片模式（未用兜底按钮） |
| G2 | 片段导出读取激活内嵌字幕、独立 SRT/VTT 与时间归零 | 片段 MP4 时长 **4.000s**；同出 `.srt` 与 `.vtt`；SRT 首句 `00:00:00,020 --> 00:00:01,820 第一条中文内嵌样式字幕`，最小起点 **0.020s**、最大终点 **4.0s**（归零且严格裁剪在片段内） |
| G3 | 片段字幕烧录导出在 MKV 源上正常完成 | `status=done` 且通过应用媒体流校验，输出 MP4 时长 **4.000s** |
| G4 | 全片导出不受影响、原始文件不变 | 全片导出 MP4 时长 **8.023s**、未混入原 MKV 字幕流（0 个字幕流）；原始提取 ASS 与源 MKV 哈希均未改变 |
| F0–F4 | 重启恢复、跨项目隔离、目录改名 | UI 修改一条字幕保存并设主轨/辅轨/`offsetMs=250`；完全 `WM_CLOSE` 退出（干净退出码）后重启同隔离库：轨道数、全部 `trackId`、`mkvMeta`、主/辅激活轨、`offsetMs=250` 和 UI 编辑文本全部恢复（`F1`）；重启后 `sid=no`（`F2`）；切到 B1 再切回无串字幕（`F3`）；先切走释放占用后重命名目录为 `C_Renamed_MKV_Project` 再切回，目录/显示名更新、源路径与全部轨道文档仍有效（`F4`） |
| SEC1 | 原始素材哈希终检 | 外部全部原 MKV（A/B1/B2/B3/C）SHA-256 与导入前完全一致 |
| S1–S2 | 全部落盘 `project.json` 严格 JSON Schema 校验 | 重启前、重启并改名后两轮 AJV（2020-12）校验全部 `allOk=true` |

### 13.3 便携包 staging 模式验证：39 / 39 全部通过（运行时零开发环境变量覆盖）

- 验证对象：`.build-portable/staging/EnglishShadow/EnglishShadow.exe`（只调用 `copy_runtime_files_and_ai()` 更新 staging 并复用已有 `runtime-python`，**未覆盖 `dist-portable` 原 1.1.0 zip，也未覆盖旧 `portable-verify.json`**）。
- 预检证据 `docs/mkv-evidence/portable-staging-check.json`：staging exe 与最新 release SHA-256 一致（`dac202cc...`）、官方 LGPL libmpv SHA-256 匹配、`ffmpeg/ffprobe` 齐全、`runtime-python/python.exe` 齐全、`pysubs2` vendored 存在、`THIRD_PARTY_NOTICES.md` 含 MKV §1.7、无 `mkvmerge/mkvextract` 混入、全部许可证文件存在。
- 运行证据 `docs/mkv-evidence/packaged/mkv-packaged-e2e-results.json`：**39 / 39 通过（`allPassed=true`）**，耗时 5m02s（其截图保存在 `docs/mkv-evidence/packaged/`）。`--packaged` 模式清除了 `ES_FFMPEG_DIR / ES_AI_DIR / ES_LIBMPV_DLL / ES_MODELS_DIR`。
- 运行时解析路径证据 `docs/mkv-evidence/packaged-runtime-resolution.json`（提取自该轮隔离 `app.log`）：
  - `sidecar started python=.../.build-portable/staging/EnglishShadow/ai/runtime-python/python.exe`（`packagedPythonUsed=true`）
  - `init ok ... ffprobe=.../.build-portable/staging/EnglishShadow/ffmpeg/ffprobe.exe`（`packagedFfprobeUsed=true`）
  - 该轮两次真实 faster-whisper 识别（A5/E4）、BandIt 分离、字幕解析入库全部在包内自包含 Python 运行时上跑通。

### 13.4 打包 / 许可证检查结论

- 安装包 NSIS 脚本与便携包 staging 脚本均按整目录复制与既有 `ffmpeg/`、`ai/vendor`、`licenses/` 规则工作，**无需修改打包脚本**。本轮为保留 1.1.0 既有 zip 发布物未生成覆盖式新 zip（staging 目录已通过完整全量 E2E 证明打包布局与运行时正确）。
- `build_portable_package.py` 内建固定 SHA-256 校验已通过；包内 `THIRD_PARTY_NOTICES.md` 已更新并包含 MKV 许可说明；无 MKVToolNix 或其它 GPL-2.0 新组件进入分发目录。

## 14. 已知限制

1. **OCR 文本化未在本阶段实现**（符合任务书 VI.2.C 允许的边界）：PGS/VobSub/DVBSub 已做类型识别、原始素材提取和 libmpv 原生显示，但未转为右侧可搜索/可编辑的文本轨；已在第 6 节给出基于已装 PyAV + RapidOCR 的具体后续方案与 PyAV 16.1.0 实测 API 细节。
2. **`S_TEXT/USF` 只识别不自动转文本**：内置 FFmpeg 4.1 无 USF 解码支持，代码保留轨道信息、不误配其它流（`streamIndex=None`），UI 显示原因并建议转换为 SRT/ASS 导入。`S_TEXT/ASCII`、`S_TEXT/SSA`、`S_TEXT/WEBVTT` 代码路径已实现且有命令/解析支持，但本轮 E2E 素材集中以 UTF8/SRT 与 ASS 为主，未把 ASCII/SSA/独立 VTT 单独各跑一轮桌面 E2E（相关编码分类、ffmpeg 提取参数与 pysubs2 解析均有单测或命令实测）。
3. **DVBSub `.ts` 原始重封装未实测**：识别与原生显示路径已实现，FFmpeg 没有独立 `.dvb` 字幕 muxer，原始素材重封装为 `.ts` 的分支本轮未造 DVBSub 样本验证。
4. **手动兼容代理 MP4 下内嵌流不可用**：手动代理只封装单视频+单音频到 MP4 会丢弃原 MKV 内嵌字幕且重排 stream index。我们的提取固定从项目内原 MKV 读取（不受代理影响），原生图像字幕按钮在 `sourceKind !== 'original'` 时禁用并明确提示，但此时用户在原片上看到的原生字幕流与代理播放器当前加载轨不同（已在按钮提示中引导回原片模式）。
5. **原生图像字幕显示为会话态**：切项目或重启后会恢复 `sid=no`（防跨项目烧字与重复显示），用户若希望继续看原生图像字幕需重新选择；原生图像字幕也不会随当前文本导出逻辑自动烧进 MP4（导出烧录沿用现有 `subtitles=` 文本滤镜，任务书要求优先保留原 ASS 文件按统一规范导出，按原 ASS 特效样式烧录属后续独立高级功能）。
6. **全片独立旁挂 SRT/VTT 与 ASS 样式烧录沿用现有导出边界**：现有 `export7` 的独立 `.srt/.vtt` 输出仅在「片段导出」勾选时生成（已实测通过）；全片导出 MP4 正常，全片当前轨未加偏移的 SRT/VTT 在轨道目录 `current.srt/.vtt` 和根镜像 `subtitles/subtitles.srt/.vtt`（`load_active_export_doc` 应用偏移仅用于烧录/片段旁挂，直接拷根镜像不含 `offsetMs`）。导出烧录把激活 ASS 渲染为默认 SRT 样式（与现有外部 ASS 导入一致），辅轨双语字幕不参与导出。
7. **视频 OS 拖拽未新增**：现有窗口 `dragDropEnabled=false` 且视频导入原不支持拖拽；本次按任务书「如果现有架构已支持」未改动该架构（文件对话框与 CLI 导入完整支持 MKV，字幕区拖入外挂文件原有能力保留）。
8. **观察到两处既有系统边界（本次未擅改，仅记录）**：
   - `subtitleTaskStore` 的 `task://state` 监听只在非终态设 `runningProjectId`，不在收到 `completed/failed/cancelled` 事件时清理（正常 UI `task.start` 的 `finally` 会清理；只有绕过 store 直接 invoke `start_transcribe` 的外部调用方会让 `runningProjectId` 残留）。本测试改为走真实 `task.start` UI 后正常。
   - `start_transcribe` 保留旧守卫 `if project.subtitles.is_some()` 拒绝直接识别（因任何激活轨都会同步 legacy 摘要 `project.subtitles`）。在已有 MKV/外挂字幕的项目上补充 AI 字幕需走现有 UI「重新识别 → 二次确认备份」流程（`clearSubtitles` 清 legacy 摘要但保留全部独立轨道），E2E `E4` 已验证该流程完整保留全部既有轨道内容哈希。若产品后续希望提供「一键补充生成 AI 字幕轨（不清摘要）」入口，可将守卫细化为「已有 AI 轨且无确认才拒绝」。

## 15. 后续改进方向

1. **本地 OCR 独立里程碑（优先级高）**：采用 PyAV（读取字幕包解码位图 + packet PTS 跟踪显示集时间区间，必要时补解析 PGS PCS 空对象清屏段确定结束时间）+ RapidOCR（`--no-deps` 锁定依赖、复用 `onnxruntime-directml` 不引入 CPU `onnxruntime`）实现后台可取消识别任务 → 置信度分级 → 缩略图与文本预览/批量修改确认 → 标记 `origin="ocr"` 入库。先针对纯英文 PGS/VobSub 做试点，再扩展中日韩与双语分行拆分。
2. **更完整的容器编号/元数据可选增强**：若未来遇到 USF 自动转换刚需，可评估纯 Python XML 解析器对 USF `<text>` 与 `<timing>` 节点转 SRT（USF 本质 XML，自研转换无需 GPL MKVToolNix），或对 ASS 保留原始样式的高级烧录选项（单独走 `.ass` + libass 原样式滤镜，不破坏现有 SRT 烧录路径）。
3. **「补充生成 AI 字幕」专用入口**：如第 14.8 条所述，为用户已有内嵌/外挂轨道时提供更直观的「同时生成一条 AI 字幕轨」按钮（内部备份摘要后走 `startTranscribe`，无需让用户在语义上点「重新识别」），同时顺手在 `subtitleTaskStore` 事件监听里补上终态清理 `runningProjectId` 的防御逻辑。
4. **测试扩展与安装包发布**：补充 `S_TEXT/ASCII`、`S_TEXT/SSA`、`S_TEXT/WEBVTT` 与 DVBSub 原始提取的专项 E2E 样本；在正式发版时以新版本号运行标准 `build_installer.py` / `build_portable_package.py` 生成带 MKV 能力的安装包并复跑安装/升级哈希验证（本轮为保留 1.1.0 发布物未覆盖旧 zip）。

---

## 附录 A：多代理研究与开发执行记录

| 代理 | 角色与范围 | 执行结果与关键贡献 |
|---|---|---|
| 研究代理 A（`mkv-container-research`） | MKV 容器与内嵌字幕技术只读研究 | 后台运行 23 分钟未返回报告，主 Agent 通过 `TaskStop` 终止（只读无文件副作用）。其范围由主 Agent 独立完成并实测：EBML VINT 与 TrackNumber/TrackUID/CodecID/CodecPrivate 解析（纯 std + 真实 FFmpeg MKV 验证）、FFprobe stream.index 与 `-map 0:<index>` 语义、FFmpeg n4.1 官方源码 `supdec.c`/`pgssubdec.c`/`mpeg.c`/`dvdsubdec.c` 核对（确定 PGS 13 字节头、段 ID 0x14–0x17/0x80、PCS 11 字节固定头、ODS RLE 与 VobSub PES/substream 规则）、VobSub `.idx/.sub` 重建往返字节一致实测、PGS `.sup` 生成与解码实测，以及 MKVToolNix GPL-2.0 许可与体积分析。 |
| 研究代理 B（`libmpv-mkv-research`） | libmpv MKV 播放与内部字幕轨道管理 | **5m15s 完成**，只读并在临时内存探测中验证：确认 MKV 原片可经现有 `mediaCompatStore` 直开链路播放；发现 `sub-auto=no` 不足以防内嵌字幕自动烧屏（实测默认 `sid` 变为 `"2"`）；证实 `track-list/N/ff-index` 等于 ffprobe `stream.index` 而 mpv `id` 按字幕类型 1 起编号；指出 `.es-modal-backdrop` 会自动隐藏原生子窗口。直接指导了 `sid=no` 双保险与 `mpv_set_sid_by_ffindex` 实现。 |
| 研究代理 C（`subtitle-integration-research`） | 文本字幕提取、解析与 SubtitleTrack 集成 | **8m08s 完成**，精确核对 `SubtitleTrack` 字段/`source` 枚举/5 件套落盘目录/预览服务端缓存 `pv_*`/`pysubs2` 解析规则；建议 `source` 保持 `imported` + 可选 `origin`/`mkvMeta` 且从服务端缓存写入（防前端伪造）；指出删除最后一条轨道时 legacy 根镜像会被 `ensure_reconciled` 复活的坑、估算词 `estimated=true` 分支与导出 `offsetMs`/时间归零机制。方案全部采纳。 |
| 研究代理 D（`image-sub-ocr-research`） | PGS/VobSub 图像字幕与本地 OCR 评估 | **9m20s 完成**，核实 codec 命名差异（`hdmv_pgs_subtitle` 而非解码器名 `pgssub`、`dvd_subtitle`、`dvb_subtitle`）、FFmpeg 无 VobSub muxer/无通用 DVB 容器、FFmpeg CLI 渲染位图不可靠；调研 RapidOCR 3.10.1（Apache-2.0）/ PaddleOCR / Tesseract 许可证与依赖体积，指出严禁 CPU `onnxruntime` 覆盖 `onnxruntime-directml`。支持了本阶段做 A+B、暂缓 C 的决策。 |
| 研究代理 E（`test-package-license-research`） | 测试、打包与许可证检查 | **8m57s 完成**，确认 staging 整目录复制/NSIS 打包无需改脚本、自包含 Python 运行时路径解析（`runtime-python/python.exe` 优先）、MKVToolNix 随包 GPL-2.0 成本、CDP/Win32 对话框/按 PID 隔离清理测试基建要点与 150% DPI 注意事项。 |
| 编码子代理 M（`worker-mkv-backend`） | 新建 `src-tauri/src/ebml.rs`、`src-tauri/src/mkv.rs`（独占） | **约 28m 完成**，只新建这 2 个文件。产出完整 EBML 解析与 MKV 扫描/提取/外挂/导入模块；在临时 crate 隔离验证中发现并修复 `size_width==8` 时 `u8` 左移掩码 debug 溢出、EBML 全局 `mkv_track_index` 计数问题；12 个模块单测与真实 MKV 提取/VobSub 重建再封装字节一致/USF 注入映射测试通过。 |
| 编码子代理 L（`worker-libmpv-sid`） | 修改 `src-tauri/src/mpv_player.rs`、`src/modules/libmpvClient.ts`（独占） | **5m40s 完成**，实现 `codec/image/sid/subVisibility` 状态、默认 `sid=no` 防烧字、`mpv_set_sid_by_ffindex`（绝不回退 auto）与 `mpv_set_sub_visibility` 命令及前端封装；隔离编译验证 + 2 个单测通过。 |
| 编码子代理 U（`worker-mkv-ui`） | 新建 MKV 弹窗/模型/store/轨道删除撤销模块/测试/CSS，并修改 `src/components/SubtitlePanel.tsx`（独占） | **10m56s 完成**，完成全部 UI 集成与统一撤销 `subtitleTrack` 域接入；其交付时 `tsc` 通过、全量 Vitest 115/115 通过。 |
| 主 Agent | 基线核查、跨模块集成（`main.rs`/`subtitle_tracks.rs`/schema/`types`/`api`/`App`/`store`/`unifiedHistory`）、许可证与 README、测试素材/E2E 脚本、合并编译、两套全量桌面验收与报告 | 全程协调，未让任何两个编码子代理修改同一文件；修复合并期测试夹具与 E2E 选择器/外部窗口遮挡干扰后，开发版与便携版各 39/39 全过，Rust 84/84、Vitest 115/115。 |

## 附录 B：复现命令与证据索引

```bash
# 1) 生成 A–E 测试素材（离线，输出到 gitignore 忽略的 test-media/mkv）
cd english-shadow
python scripts/gen_mkv_fixtures.py

# 2) 单元测试与 release 构建（MSVC 环境变量按交接文档 7.2 设置）
npx tsc --noEmit
npx vitest run --no-cache
cd src-tauri && cargo test --offline --features tauri/custom-protocol --bin english-shadow
cargo build --release --offline --features tauri/custom-protocol

# 3) 开发模式全量桌面 E2E（用带 PIL/websocket-client/psutil 的系统 python；独占桌面）
cd english-shadow
python scripts/e2e_mkv_subtitles.py

# 4) 便携包 staging 组装（不覆盖 dist-portable 既有 zip）与打包运行时全量 E2E
cd <Git 根目录>
python -c "import sys; sys.path.insert(0,'english-shadow/scripts'); import build_portable_package as b; b.copy_runtime_files_and_ai()"
cd english-shadow
python scripts/e2e_mkv_subtitles.py --packaged --exe "<Git根>/.build-portable/staging/EnglishShadow/EnglishShadow.exe" --evidence-dir "<本目录>/docs/mkv-evidence/packaged"
```

| 证据文件（均位于 `english-shadow/` 下） | 内容 |
|---|---|
| `docs/mkv-evidence/mkv-e2e-results.json` | 开发模式 A–G + 删除撤销 + Schema 全量 39/39 结果与每项实测明细 |
| `docs/mkv-evidence/D-native-sid-off.png` / `D-native-pgs-on.png` / `D-native-vob-on.png` | libmpv 原生 HWND 图像字幕关闭 / PGS 开启 / VobSub 开启实拍截图 |
| `docs/mkv-evidence/packaged/mkv-packaged-e2e-results.json` 及同目录 3 张 PNG | 便携包 staging 模式（零开发环境变量注入）39/39 全量结果与实拍截图 |
| `docs/mkv-evidence/portable-staging-check.json` | staging 文件构成、exe/libmpv SHA-256、`THIRD_PARTY_NOTICES` §1.7 与无 MKVToolNix 捆绑检查 |
| `docs/mkv-evidence/packaged-runtime-resolution.json` | 便携包隔离日志证明 sidecar 使用包内 `runtime-python/python.exe`、FFprobe 使用包内 `ffmpeg/ffprobe.exe` |
| `test-media/mkv/manifest.json`（gitignore 忽略的二进制素材目录） | A–E 测试素材文件与预期编号/外挂匹配清单；由 `scripts/gen_mkv_fixtures.py` 可随时离线重建 |
