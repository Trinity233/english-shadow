# English Shadow MP4 测试素材库及自动化测试方案

- **交付角色**：子代理 C（测试素材库与自动化测试方案）
- **仓库版本背景**：v1.0.5（HEAD `5737516`；研究期间工作区内另有并行子代理正在修改媒体兼容相关源码，如 `src-tauri/src/media_compat.rs`、`src/modules/mediaCompatModel.ts` 等，本代理**未修改、未提交任何业务源码或既有脚本**，也未启动 English Shadow GUI、未触碰 `%LOCALAPPDATA%\EnglishShadow`）
- **姊妹研究文档（同目录，供交叉参考）**：`MP4编码兼容性研究报告.md`、`播放器架构审查报告.md`
- **配套脚本**：`english-shadow/scripts/generate_mp4_codec_fixtures.py`
- **素材根目录（仓库外，避免二进制进入 Git）**：`<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.mp4-compat-work\fixtures\`
- **完整生成清单**：`<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.mp4-compat-work\fixtures\manifest.json`（约 476 KB，含每条命令、stderr、ffprobe 结构化摘要、自检、SHA-256；**不含**大段逐帧数组，仅保留前 20 个 pts 抽样与间隔统计）
- **精简汇总 JSON（仓库内）**：`english-shadow/docs/mp4-compat-research/fixtures-manifest-summary.json`（约 84 KB，`cases_compact` 无大数组）

---

## 1. 真实生成结果汇总（全部来自实跑，不隐藏失败）

### 1.1 总体数字

| 指标 | 数量 | 说明 |
|---|---:|---|
| 定义用例总数 | **50** | `video` 13 + `audio` 15 + `props` 22（落在任务书建议的 35–55 区间） |
| 成功落盘文件数 | **47** | 磁盘占用合计约 **130.3 MB**，无 0 字节残骸文件（生成失败产生的 0 字节文件脚本自动清理） |
| 生成失败总数 | **3** | **全部为「预期内 MP4 muxer 封装限制」探针**（`intent=expected_muxer_failure`），非意外失败 |
| 意外生成失败（编码器缺失/参数异常等） | **0** | 除上述 3 个故意验证 muxer 拒绝行为的探针外，其余 47 个全部生成成功 |
| 有效正样本（`fixture_valid_for_playback_matrix=True`） | **43** | `intent=playback` 且通过 ffprobe、FFmpeg 全片视频/音频解码自检、非黑帧+帧推进抽帧自检、volumedetect 非静音检测、全部 `property_checks`（`property_check_failures_count=0`） |
| 工具链自产坏码流（`fixture_valid_for_playback_matrix=False`） | **1** | `a_he_aac_48k_stereo`：生成命令退出码为 0，但 2018 原生 AAC 编码器产出非法 `SBR+21` AudioSpecificConfig，ffprobe 与 ffmpeg 自身均无法打开音频解码器。**已在 manifest 明确隔离，后续测试严禁把它算作「播放器不支持 HE-AAC」** |
| 故意构造的负样本（`intent=negative_corrupt` / `negative_container`） | **3** | `p_corrupt_truncated`（截断 40%）、`p_corrupt_bad_moov`（破坏 moov 头）、`p_wrong_ext_mkv_in_mp4`（MKV 内容 `.mp4` 扩展名）。其中前两个 ffmpeg 解码自检如实为失败（预期内），错扩展名样本因 ffmpeg 按内容嗅探所以解码自检为成功 |

### 1.2 生成失败项及精确原因（3/3 均为预期内 muxer 拒绝）

三者 `returncode` 均为 `1`，脚本分类器给出明确 `failure_category` 与 stderr 原文：

| 用例 ID | `failure_category` | FFmpeg 关键 stderr 原文 | 结论性质 |
|---|---|---|---|
| `a_opus_no_strict_muxfail` | `experimental_mp4_mux_requires_strict` | `opus in MP4 support is experimental, add '-strict -2' if you want to use it.` / `Could not write header for output file #0 (incorrect codec parameters ?): Experimental feature` | 2018 MP4 muxer 把 Opus 标为 experimental；对照组 `a_opus_48k_stereo_strict2`（加 `-strict -2`）**生成成功**（`Opus` tag，0x7375704f），播放器测试应使用成功封装的对照组 |
| `a_pcm_s16le_mp4_muxfail` | `muxer_tag_not_supported` | `Could not find tag for codec pcm_s16le in stream #1, codec not currently supported in container` / `Invalid argument` | 该旧版 MP4 muxer 标签表不支持 `pcm_s16le`。额外探测 `pcm_s16be`、`pcm_alaw`、`pcm_mulaw`、`alac` 在 MP4 muxer 下同样全部被拒；未臆造 `ipcm` 标签、未用改名 `.mp4` 冒充合法 PCM MP4 |
| `a_pcm_s24le_mp4_muxfail` | `muxer_tag_not_supported` | `Could not find tag for codec pcm_s24le in stream #1, codec not currently supported in container` / `Invalid argument` | 同上，24-bit PCM 亦不被 MP4 muxer 接受 |

> **分类原则严格落地**：manifest 中每个用例有 `intent` 与 `generation.generated` 两个独立字段。播放器测试驱动读取 manifest 时，**只对存在且 `fixture_valid_for_playback_matrix=True`（或 `intent` 为负样本）的文件执行播放器测试**；3 个 `generation_failed` 项只出现在「生成失败」统计，绝不进入播放器失败分母。

---

## 2. 工具链与编码器/muxer 限制的重要实测发现

1. **工具链 `ffmpeg.exe` 与 `ffprobe.exe` 版本不一致（混装）**：
   - `.toolchain\ffmpeg\ffmpeg.exe`：`ffmpeg version N-92722-gf22fcd4483`（2018-12 构建，libavcodec 58.42.102，libavformat 58.24.101）。
   - `.toolchain\ffmpeg\ffprobe.exe`：`ffprobe version 2023-02-13-git-2296078397-essentials_build-www.gyan.dev`（FFmpeg 6.0-dev 时代库版本，libavcodec 60.2.100，libavformat 60.2.100）。
   - 两者版本号均已写入 manifest 的 `ffmpeg_info`（含 `version_mismatch_warning` 字段）。后续主 Agent 若做「产品自带 ffmpeg/ffprobe」验证，需另查安装包内嵌工具（`media.rs` 的 `resolve_tool` 支持 `ES_FFMPEG_DIR` 环境变量指定目录，测试可用此变量统一指定同一版本工具对）。
2. **HE-AAC 原生编码器产出缺陷（非播放器问题）**：
   - `-c:a aac -profile:a aac_he` 在 2018 原生 `aac` 编码器中被接受且退出码为 0，但实测产出被 ffprobe 报：
     `Audio object type SBR+21 is not implemented` → `Failed to open codec in avformat_find_stream_info`，流被识别为 `96000 Hz, 0 channels`（初始探测），`ffprobe -print_format json` 直接返回 rc=1 且 stdout 只有半截 `{`。
   - `ffmpeg -i ... -map 0:a:0 -f null -` 同样失败：`Error while opening decoder for input stream #0:1 : Function not implemented`。
   - 追加实验 `-ar 24000` / `-af aresample=24000` 均仍产出相同 `SBR+21` 错误；当前编译配置无 `libfdk_aac`。**因此素材库如实保留该文件并标记 `fixture_valid_for_playback_matrix=False`**；若要测「有效 HE-AAC 在 WebView2 中能否播放」，需换用带 `libfdk_aac` 的 FFmpeg 或新版 FFmpeg 编码，不能用本样本下结论。
3. **AV1 编码器限制与耗时控制**：工具链有 `libaom-av1`（experimental，必须 `-strict -2`），无 `libsvtav1`。实测 `libaom-av1 -cpu-used 8`：
   - `640x360 5s` 编码耗时约 **105.8 s**；`320x180 3s` 约 **19.3 s**（`-lag-in-frames 0` 反而更慢，约 64.9s；`-rt` 选项不支持）。
   - 因此两个 AV1 样本（8-bit / 10-bit）均采用 `320x180 @ 24fps, 3s, cpu-used=8, crf=42, -strict -2`，并在 `notes` 与 `tags` 标明 `small_res`。若 WebView2 不支持 AV1，失败原因不会被分辨率/编码超时混淆。
4. **其他 MP4 muxer / tag 细节**：
   - `FLAC in MP4` 同为 experimental，需 `-strict -2`，成功后 tag 为 `fLaC`（`0x43614c66`）。
   - `MP3 in MP4` 可直接封装，但旧 muxer 强制打 `mp4a`（`0x6134706d`）标签；尝试 `-tag:a .mp3` 会被拒绝：`Tag .mp3 incompatible with output codec id '86017' (mp4a)`。这意味着「按 `mp4a` 标签假定内部必为 AAC」的简易解析器会误判该样本，是极好的测试用例。
   - `HEVC` 默认 tag 为 `hvc1`（`0x31637668`），`hev1` 对照组实测 tag 为 `0x31766568`；`VP9 in MP4` tag 为 `vp09`（`0x39307076`）；`AV1` tag 为 `av01`（`0x31307661`）；`AC-3` 为 `ac-3`、`E-AC-3` 为 `ec-3`。
   - `libx264 -profile:v baseline` 实测 profile 为 **`Constrained Baseline`**（受限基线，level 31），已按真实 ffprobe 值写入 `expected_props`。
   - 5.1 声道布局差异：`a_aac_lc_48k_5_1` 的 `channel_layout` 为 `5.1`，而 AC-3/E-AC-3 的 5.1 样本 ffprobe 报 `5.1(side)`（均为 6 声道），对 WebAudio 声道顺序/下混矩阵测试很有意义。
5. **高码率参数陷阱（已修正）**：x264 同时传 `-crf` 与 `-b:v` 时实测 1080p60 只产出 11.3 Mbps。改为纯码控 `-b:v 20M -minrate 20M -maxrate 20M -bufsize 40M`（不传 `-crf`）后实测 format 码率达到 **~23.4 Mbps**，45Mbps 组达到 **~46 Mbps**（可用 manifest 中 `property_checks.min_format_bitrate_mbps` 复核，全部 ok=True）。
6. **旋转元数据写入**：2018 FFmpeg **不支持 `-display_rotation`**（报 `Unrecognized option`），`-metadata:s:v:0 rotate=90` 生成的文件在 ffprobe 中**没有** `side_data_list` 旋转信息（假成功）。脚本采用 Python 直接定位 `tkhd` box 并按 ISO BMFF 规范覆写 9×int32 显示矩阵（不动媒体流数据），生成后由 ffprobe 实测验证 `side_data_list` 含 `Display Matrix` 且 `rotation: 90`，`property_checks.rotation` 通过。
7. **moov/mdat 偏移验证**：脚本解析顶层 MP4 box（正确处理 32-bit size / 64-bit largesize），实测：
   - `p_moov_end_no_faststart`：`ftyp@0(size=32)` → `free@32` → `mdat@40(size=2,415,566)` → `moov@2,415,606(size=6,664)`，`moov_position="after_mdat"`。
   - `p_moov_faststart`：`ftyp@0` → `moov@32(size=6,688)` → `free@6720` → `mdat@6728(size=2,421,183)`，`moov_position="before_mdat"`。
   - 注：默认未加 `+faststart` 的普通样本同样全是 `after_mdat`（moov 在末尾），可通过对比观察本地 `asset.localhost` 流式加载首帧延迟差异。
8. **drawtext 字体提示**：stderr 中固定出现一行 `Fontconfig error: Cannot load default config file`（工具链未带 fontconfig 配置），但指定 `fontfile=C\:/Windows/Fonts/arial.ttf` 后 drawtext 实际正常烧录；脚本以 `returncode`、文件大小和抽帧非黑/帧推进综合判定成功，不受该行干扰。
9. **VFR 与非零 start_time 实测**：
   - `p_vfr_variable_intervals`：`r_frame_rate=10/1`、`avg_frame_rate=240/29`（≈8.28fps），抽帧 pts 间隔交替为 **0.1s / 0.2s**（`pts_delta_min=0.1, pts_delta_max=0.2, is_vfr_measured=True`），视频流 `start_time=0.1s`、format `start_time=0.0s`（edit list 偏移所致）。
   - `p_nonzero_start_ts_offset`（`-output_ts_offset 1.5`）：format `start_time=1.478s`，视频流 `start_time=1.5s`，format duration 4.022s。播放器 UI 若直接拿 `0` 当起点、忽略 `video.currentTime` 初值偏移，极易在此样本暴露时间轴映射错误。
10. **负样本自检真实表现**：`p_corrupt_truncated.mp4` 与 `p_corrupt_bad_moov.mp4` 的 ffprobe 均返回非 0（moov 缺失/解析失败），ffmpeg 解码自检失败（`fixture_valid_for_playback_matrix=None`，因为 `intent` 是 `negative_corrupt`）；`p_wrong_ext_mkv_in_mp4.mp4`（Matroska 数据 + `.mp4` 后缀）在 ffprobe 中 `format_name` 为 `matroska,webm`，而 ffmpeg 解码成功——完美区分「FFmpeg 按内容嗅探」与「播放器按扩展名/MIME 处理」。

---

## 3. 目录结构与 manifest 字段说明

### 3.1 目录结构

```
<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\
├─ .mp4-compat-work\                  # 仓库外工作目录（不进 Git）
│  └─ fixtures\
│     ├─ manifest.json                # 50 个用例完整清单与自检数据（476 KB）
│     ├─ v_h264_baseline_720p.mp4     # 常规命名：<case_id>.mp4（共 46 个此类 MP4/MKV内容文件）
│     ├─ ...                          # 其余按用例 ID 命名
│     ├─ MP4 中文 空格 [HEVC].mp4     # 特殊文件名用例（HEVC Main 720p）
│     └─ ...                          # 共 47 个落盘文件 + 1 个 manifest.json
└─ english-shadow\
   ├─ scripts\
   │  └─ generate_mp4_codec_fixtures.py
   └─ docs\mp4-compat-research\
      ├─ fixtures-manifest-summary.json
      └─ MP4测试素材库及自动化测试方案.md
```

### 3.2 `manifest.json` 单条用例字段（测试驱动可直接读取）

- 基础：`id`、`group`（`video`/`audio`/`props`）、`title`、`intent`（`playback` / `expected_muxer_failure` / `negative_corrupt` / `negative_container`）、`tags`、`notes`、`filename`、`path`（绝对路径）、`size_bytes`、`sha256`、`mtime_iso`。
- `spec`：目标宽高、fps、标称时长、目标 `pix_fmt`、`expected_failure_reason`。
- `generation`：`regenerated`、`command`（数组）与 `command_shell_preview`（可直接复制执行）、`returncode`、`elapsed_sec`、`generated`（是否成功落盘有效文件）、`failure_category` / `failure_reason`（失败分类）、`stderr_tail`、`postprocess`（如旋转矩阵覆写详情、截断前后字节数）。
- `ffprobe_summary`：`format_name`、`duration`、`size`、`bit_rate`、`start_time`、`nb_streams`、`nb_video_streams`、`nb_audio_streams`、主视频/音频汇总字段（`codec_name`、`codec_long_name`、`profile`、`level`、`pix_fmt`、`bits_per_raw_sample`、`width`、`height`、`r_frame_rate`、`avg_frame_rate`、`time_base`、`codec_tag`、`color_*`、`audio_codec_name`、`sample_rate`、`channels`、`channel_layout` 等），以及 `streams[]`（含每条流的 `disposition`、`tags.language`、`rotation`、`side_data_types`、`start_time`）与 `frame_timing`（`video_frame_count`、pts 间隔 min/max/mean/stdev、`is_vfr_measured`、`sample_pts_first20`）。
- `container_layout`：顶层 box 列表（type/offset/size）、`moov_offset`、`mdat_offset`、`moov_position`。
- `property_checks`：按用例预期属性逐项给出 `{expected, actual, ok}`。
- `decode_selfcheck`：
  - `decode_video` / `decode_audio`：`ok`、`returncode`、`elapsed_sec`（解码自检耗时）、`stderr_tail`；
  - `visual_frame_sample`：在 `t=0.2s` 与 `t≈0.55*duration` 抽取缩略灰度帧（64×36），给出 `mean_luma_t0/t1`、`mean_abs_pixel_diff`、`non_black`、`frame_advances`；
  - `audio_volumedetect`：`mean_volume_db`、`max_volume_db`、`ok`。
- `fixture_valid_for_playback_matrix`：`true`（43 个可放心用于播放器正样本测试）、`false`（HE-AAC 1 个，坏素材）、`null`（生成失败项或非 `playback` intent 的负样本）。

`fixtures-manifest-summary.json` 顶层含 `totals`、`by_group`、`generation_failures`（含预期/意外标志）、`invalid_self_produced_fixtures_detail`、`property_check_failures` 与精简的 `cases_compact[]`（供快速查看，详细字段仍以仓库外 `manifest.json` 为准）。

---

## 4. 如何重跑与扩展

### 4.1 环境依赖

纯 Python 3 标准库（`argparse/json/struct/statistics/hashlib/subprocess` 等），无需安装第三方包。默认自动使用：
- `--ffmpeg`：`<workspace>\.toolchain\ffmpeg\ffmpeg.exe`
- `--ffprobe`：`<workspace>\.toolchain\ffmpeg\ffprobe.exe`
- `--out`：`<workspace>\.mp4-compat-work\fixtures`

若后续换了含 `libfdk_aac` 或更新版本的 FFmpeg，可用 `--ffmpeg` / `--ffprobe` 显式指定成对的新工具重新生成。

### 4.2 CLI 参数与常用命令

支持参数：`--out`、`--ffmpeg`、`--ffprobe`、`--group all|video|audio|props`（也支持 `video,props` 逗号多选）、`--only id1,id2`、`--force`、`--manifest <path>`、`--summary-json <path>`（传 `""` 表示不写仓库内摘要）。

```bash
cd <USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow

# 1) 全量重跑（强制重新编码 + 全量自检 + 覆盖 manifest 与 summary）
python scripts/generate_mp4_codec_fixtures.py --force

# 2) 幂等增量：已存在的非空文件不重新编码，但仍重新执行 ffprobe 与解码/抽帧自检
python scripts/generate_mp4_codec_fixtures.py

# 3) 只重跑某组（如 props）并强制更新
python scripts/generate_mp4_codec_fixtures.py --group props --force

# 4) 只重跑指定用例（自动按 id 合并进既有 manifest，保留其余用例记录；摘要亦同步全量 50 条）
python scripts/generate_mp4_codec_fixtures.py --only a_he_aac_48k_stereo,v_h264_high_720p --force

# 5) 指定外部输出目录与工具链（例如验证新 ffmpeg 是否能修好 HE-AAC）
python scripts/generate_mp4_codec_fixtures.py --out D:\fixtures_new --ffmpeg D:\ffmpeg7\bin\ffmpeg.exe --ffprobe D:\ffmpeg7\bin\ffprobe.exe --only a_he_aac_48k_stereo --force --summary-json ""
```

**失败处理行为**：每个用例独立 `subprocess.run`（编码超时上限 360s），单个用例失败仅记录 `generation.generated=false`、返回码与分类原因，继续下一用例；每完成一个用例立即增量落盘 `manifest.json`，中途 Ctrl+C 也不丢已完成结果。`--only` 对未知 ID 会返回退出码 2 并打印未知名称（防止拼错 ID 静默漏测）。

**如何扩展参数化模板**：在 `build_cases()` 中调用 `add(...)` 即可新增用例，常用可扩展参数：`width/height/fps/duration`、`v_args`（编码器参数）、`pix_fmt`、`source`（`testsrc2`/`smptebars`）、`vf_extra`（插到 `format` 之前的额外滤镜）、`audio`（单音轨 dict，`kind` 支持 `sine`/`dual_sine`/`sine_5_1`/`sine_5_1_downmix`）、`audio_tracks`（多音轨列表）、`extra_out_args`、`filename`、`postprocess`（内置 `rotate_90`/`corrupt_truncate`/`corrupt_moov`）、`intent`、`expected_props`。

> 注：全部 50 个正样本画面使用 `testsrc2` 动态图案（移动色块/斜纹/渐变），配合左上角黑底白字烧录 `<用例ID>  f=<帧号>  t=<HH:MM:SS.mmm>`（drawtext `%{pts\:hms}`），保证任何两个非相邻时刻抽帧都有明显像素差异（`mean_abs_pixel_diff` 实测均远大于阈值 1.0，通常 3–40）。

---

## 5. 50 个用例实测清单总表

说明：
- 「有效正样本」= 生成成功且通过全部 ffprobe/解码/非黑帧/帧推进/音量/属性检查，可直接进入播放器正样本矩阵。
- 未特别注明的样本：画面 `1280x720 @ 30fps`（特殊注明除外），音频 AAC-LC 48kHz 双声道（L=440Hz、R=880Hz，tag `mp4a`），`moov` 位于末尾（`after_mdat`）。
- 体积/码率为本次实测，重跑编码器确定性参数下大小基本一致（x264/x265 默认线程池可能产生极小非确定性，SHA-256 以 manifest 为准）。

### 5.1 视频编码组（`group=video`，13/13 生成成功且全部自检有效）

| 用例 ID | 实测编码/profile/pix_fmt | 分辨率 / fps / 码率特征 | 时长 / 体积 | 备注（标签与封装事实） |
|---|---|---|---|---|
| `v_h264_baseline_720p` | h264 `Constrained Baseline` yuv420p lvl31 | 720p / 30fps | 5.0s / 2.90MB | 参考基线 1 |
| `v_h264_main_720p` | h264 `Main` yuv420p lvl31 | 720p / 30fps | 5.0s / 2.34MB | 参考基线 2 |
| `v_h264_high_720p` | h264 `High` yuv420p lvl31 | 720p / 30fps | 5.0s / 2.31MB | 主力对照参考样本 |
| `v_h264_high10_720p` | h264 `High 10` yuv420p10le lvl31 | 720p / 25fps | 4.0s / 1.69MB | 10-bit AVC，桌面浏览器常不支持 |
| `v_h264_high_1080p_20m_60fps` | h264 `High` yuv420p lvl42 | 1080p60 / 实测 format ~23.4Mbps | 4.0s / 11.10MB | 高码率+高帧率，level 42 |
| `v_h264_high_4k_20m` | h264 `High` yuv420p lvl51 | 3840×2160 / 30fps / ~20Mbps+ | 3.0s / 7.78MB | 4K 压力样本，level 51 |
| `v_hevc_main_720p_hvc1` | hevc `Main` yuv420p，tag `hvc1` (`0x31637668`) | 720p / 30fps | 5.0s / 1.53MB | HEVC 标签对照组 A |
| `v_hevc_main_1080p_hev1` | hevc `Main` yuv420p，tag `hev1` (`0x31766568`) | 1080p / 25fps | 4.0s / 2.21MB | HEVC 标签对照组 B |
| `v_hevc_main10_1080p` | hevc `Main 10` yuv420p10le，tag `hvc1` | 1080p / 25fps（BT.709） | 4.0s / 1.64MB | 非 HDR 的 10-bit HEVC |
| `v_av1_main_8bit_small` | av1 `Main` yuv420p，tag `av01` (`0x31307661`) | **320×180** / 24fps（libaom cpu-used=8） | 3.0s / 0.11MB | 超小分辨率 AV1 8bit（编码慢） |
| `v_av1_main_10bit_small` | av1 `Main` yuv420p10le，tag `av01` | **320×180** / 24fps | 3.0s / 0.11MB | 超小分辨率 AV1 10bit |
| `v_mpeg4_part2_720p` | mpeg4 `Simple Profile` yuv420p，tag `mp4v` (`0x7634706d`) | 720p / 30fps | 5.0s / 6.44MB | 老式 MPEG-4 Part 2 |
| `v_vp9_720p_mp4` | vp9 `Profile 0` yuv420p，tag `vp09` (`0x39307076`) | 720p / 24fps | 4.0s / 0.77MB | VP9 封装于 MP4 |

### 5.2 音频编码/声道组（`group=audio`，15 定义：12 生成成功，3 预期内 muxer 失败）

| 用例 ID | 实测音频流参数（绑定 H.264 High 720p30 视频） | 生成结果 | 备注 |
|---|---|---|---|
| `a_aac_lc_48k_stereo` | AAC-LC，48000Hz，2ch `stereo`，tag `mp4a`（L=440Hz/R=880Hz） | ✅ 有效正样本 | 双声道频率不同可验证声道映射 |
| `a_aac_lc_44k_mono_128k` | AAC-LC，**44100Hz，1ch `mono`**，128kbps | ✅ 有效正样本 | 44.1k 单声道与采样率转换测试 |
| `a_aac_lc_48k_5_1` | AAC-LC，48000Hz，**6ch `5.1`**，384kbps | ✅ 有效正样本 | 6 声道独立正弦 250/440/660/880/1100/1500Hz |
| `a_aac_5_1_downmix_stereo` | AAC-LC，48000Hz，2ch（5.1 源经 pan 标准矩阵下混） | ✅ 有效正样本 | 对照 5.1 由播放端下混的效果 |
| `a_he_aac_48k_stereo` | 生成参数 `aac_he` 64kbps；文件 ffprobe/解码失败 | ⚠️ **生成命令成功但自产码流无效**（`SBR+21`），`fixture_valid_for_playback_matrix=False` | **禁止计入播放器不支持** |
| `a_mp3_48k_stereo` | MP3（libmp3lame）192k，48000Hz stereo，**tag `mp4a` (`0x6134706d`)** | ✅ 有效正样本 | MP4 内 mp4a 标签裹 MP3 的特殊兼容测试 |
| `a_ac3_48k_stereo` | AC-3，48000Hz stereo，192k，tag `ac-3` | ✅ 有效正样本 | 杜比 AC-3 |
| `a_ac3_48k_5_1` | AC-3，48000Hz，**6ch `5.1(side)`**，448k，tag `ac-3` | ✅ 有效正样本 | 杜比 5.1 下混 |
| `a_eac3_48k_stereo` | E-AC-3，48000Hz stereo，192k，tag `ec-3` | ✅ 有效正样本 | 杜比+ |
| `a_eac3_48k_5_1` | E-AC-3，48000Hz，**6ch `5.1(side)`**，640k，tag `ec-3` | ✅ 有效正样本 | 杜比+ 5.1 |
| `a_opus_48k_stereo_strict2` | Opus（libopus）128k，48000Hz stereo，tag `Opus`（`-strict -2`） | ✅ 有效正样本 | MP4 内 Opus |
| `a_opus_no_strict_muxfail` | 同上但不加 `-strict -2` | ❌ 生成失败（预期内，`rc=1`） | muxer experimental 拦截 |
| `a_flac_48k_stereo_strict2` | FLAC 无损，48000Hz stereo，tag `fLaC`（`-strict -2`） | ✅ 有效正样本 | MP4 内无损 FLAC |
| `a_pcm_s16le_mp4_muxfail` | `pcm_s16le` 48k stereo | ❌ 生成失败（预期内，`rc=1`） | MP4 muxer 无 PCM tag |
| `a_pcm_s24le_mp4_muxfail` | `pcm_s24le` 48k stereo | ❌ 生成失败（预期内，`rc=1`） | MP4 muxer 无 PCM tag |

### 5.3 属性与负样本组（`group=props`，22/22 生成成功）

| 用例 ID | 核心属性与实测验证结果 | 自检/分类 |
|---|---|---|
| `p_res_2560x1440_2k` | 2560×1440 (2K QHD)，H.264 High，30fps，4s | ✅ 有效正样本 |
| `p_fps_24` / `p_fps_25` / `p_fps_50` / `p_fps_60` | `r_frame_rate` 实测分别为 `24/1`、`25/1`、`50/1`、`60/1`（720p H.264） | ✅ 4 个均有效正样本 |
| `p_vfr_variable_intervals` | VFR：`r_frame_rate=10/1`，`avg_frame_rate=240/29`，pts 间隔 0.1s/0.2s 交替，`is_vfr_measured=True` | ✅ 有效正样本 |
| `p_pixfmt_yuv422p_720p` | `yuv422p`（4:2:2），H.264 `High 4:2:2` | ✅ 有效正样本 |
| `p_pixfmt_yuv444p_720p` | `yuv444p`（4:4:4），H.264 `High 4:4:4 Predictive` | ✅ 有效正样本 |
| `p_highbr_45m_1080p60` | 1080p60 纯 ABR 45Mbps（min/max 45M），实测 format ~46Mbps，17.0MB，3s | ✅ 有效正样本 |
| `p_hdr10_hevc_main10` | HEVC Main10，1080p25，`color_space=bt2020nc`、`color_transfer=smpte2084`、`color_primaries=bt2020`，写入 master-display/max-cll | ✅ 有效正样本 |
| `p_hdr_hlg_hevc_main10` | HEVC Main10，720p25，`bt2020nc` / `arib-std-b67`（HLG）/ `bt2020` | ✅ 有效正样本 |
| `p_rotate_90_displaymatrix` | tkhd display matrix 旋转，`side_data_list` 实测 `rotation=90`（4s） | ✅ 有效正样本 |
| `p_moov_end_no_faststart` | moov 在 mdat 后（moov offset 2,415,606 > mdat offset 40），5s | ✅ 有效正样本 |
| `p_moov_faststart` | `+faststart`，moov 在 ftyp 后（moov offset 32 < mdat offset 6728），5s | ✅ 有效正样本 |
| `p_multi_audio_3tracks` | 3 条 AAC 音轨：index 1 `eng` 440Hz `disposition.default=1`；index 2 `chi` 880Hz `default=0`；index 3 `jpn` 1320Hz `default=0`（各带 title 元数据） | ✅ 有效正样本 |
| `p_no_audio_an` | `-an` 无音频流：实测 `nb_audio_streams=0`、`nb_video_streams=1` | ✅ 有效正样本 |
| `p_audio_only_no_video` | 纯 AAC 音频 `.mp4`：`nb_video_streams=0`、`nb_audio_streams=1` | ✅ 有效正样本（无视频流探针） |
| `p_nonzero_start_ts_offset` | 非零起始时间：format `start_time=1.478s`、视频流 `start_time=1.5s` | ✅ 有效正样本 |
| `p_filename_cjk_space` | 真实文件名为 **`MP4 中文 空格 [HEVC].mp4`**（HEVC Main 720p） | ✅ 有效正样本 |
| `p_wrong_ext_mkv_in_mp4` | Matroska 封装内容命名为 `.mp4`（`intent=negative_container`） | 🧪 负样本（ffmpeg 可按内容解码） |
| `p_corrupt_truncated` | 截断至 40%（0.75MB），ffprobe/解码自检失败（`intent=negative_corrupt`） | 🧪 负样本（预期损坏） |
| `p_corrupt_bad_moov` | moov type 改为 `xxxx` 并破坏内部头，ffprobe/解码自检失败 | 🧪 负样本（预期损坏） |

---

## 6. 真实桌面 WebView2 自动化测试方案（供主 Agent 后续执行）

> **本研究阶段未执行本节 GUI 测试**。以下方案基于仓库现有 `scripts/es_e2e_lib.py`、`scripts/e2e_clip_export_p3.py`、`scripts/e2e_subtitle_import_v105.py` 的真实方法、DOM 选择器与 Tauri `invoke` 命令编写，可直接落地为 `scripts/e2e_mp4_codec_compat.py`（由主 Agent 决定新增，非本代理写入范围）。

### 6.1 隔离环境与窗口/焦点防冲突

1. **绝对隔离的用户数据**（严禁触碰真实用户数据）：
   - 在测试根目录（如 `WORKSPACE\.mp4-compat-work\e2e-run-<timestamp>\`）下创建：
     - `appdata/` → 赋给子进程环境变量 `LOCALAPPDATA`（应用的 Library、`settings.json`、`library.json` 均在 `LOCALAPPDATA\EnglishShadow` 下读写，隔离后真实 `%LOCALAPPDATA%\EnglishShadow` 零改动；测试前后可对真实目录顶层文件 mtime/数量做一次只读快照核对）。
     - `webview2-udf/` → 赋给 `WEBVIEW2_USER_DATA_FOLDER`。
     - `exports/` → 专门接收导出文件，便于清理和比对。
   - 隔离 `PYTHONPATH`/`PYTHONHOME` 等非必要环境变量，保持 PATH 干净；如需统一产品使用的 FFmpeg 版本，可设置 `ES_FFMPEG_DIR` 指向选定工具目录（`media.rs` 支持该环境变量）。
2. **WebView2 CDP 启动参数（重要：GPU 参数分场景！）**：
   - 现有字幕 E2E 在 `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` 中加了 `--disable-gpu`。对 MP4 测试，**硬解/HEVC/4K/AV1 性能与画面解码测试不能加 `--disable-gpu`**，否则可能禁用 GPU 解码/合成路径，把「本可硬解」误测成软解失败或导致画面捕获差异。
   - 建议分两档配置：
     - **配置 N（默认真实桌面，带硬件加速）**：`--no-sandbox --disable-background-networking --disable-component-update --disable-features=Translate,MediaRouter,OptimizationHints --autoplay-policy=no-user-gesture-required --remote-debugging-port=<PORT> --remote-allow-origins=*`。**不加 `--disable-gpu`**（同时 `--autoplay-policy=no-user-gesture-required` 可避免 CDP `play()` 被自动播放策略拦截，另辅以真实物理点击播放按钮双保险）。
     - **配置 S（可选对照：软件渲染）**：在需要对比软/硬解或排查 GPU 驱动干扰时追加 `--disable-gpu`，并在记录中明确标注 `gpu_disabled=true`。
   - `PORT` 使用独立端口（例如 `9360`），通过 `es_e2e_lib.CdpSession(port=9360, timeout=45)` 连接，首屏等待 `cdp.wait_until("!!document.querySelector('.es-file-tree')", timeout=45)`。
3. **按 PID 精确锁定窗口与置顶**：
   - 复用 `e2e_subtitle_import_v105.py` 的 `find_hwnd_for_pid(proc.pid)`（枚举窗口时校验进程 PID 且标题等于 `English Shadow`），**不要直接用只按窗口标题查找的 `es_e2e_lib.find_app_hwnd()`**，以免找到本机正式安装版或并行子代理启动的窗口。
   - 置顶防失焦：`user32.ShowWindow(hwnd, 3)`（最大化）、`SetWindowPos(hwnd, -1, ..., SWP_NOMOVE|SWP_NOSIZE)`（HWND_TOPMOST）、`SetForegroundWindow`、`SetActiveWindow`。`press_key` 前先 `force_us_layout()`（防中文输入法拦截 `Ctrl+M`）。
   - 原生文件对话框导入时复用 `e2e_subtitle_import_v105.py` 的 `submit_dialog_clean(pid, file_path)`（向 `#32770` 对话框控件发 `WM_SETTEXT` + `BM_CLICK`，不往主窗口泄漏物理回车）。
   - **防冲突铁律**：研究/并行阶段不得同时运行多个带物理输入的 E2E；执行本测试前确认无其他子代理在跑桌面测试。

### 6.2 两层测试策略（区分「原生 `<video>` 能力」与「应用端到端结果」）

为了避免把「应用自动代理转码成功」误认为「WebView2 原生支持该编码」，必须分两层：

#### 第 A 层：纯 WebView2 原生解码能力探针（快速、不改项目库、不产生代理）

在已启动的 CDP 会话内创建一个**离屏独立 `<video>` 探针元素**（不要动主界面 `#es-video-main`）：

```js
async function probeNativeCodec(url, mime, timeoutMs = 12000) {
  return await new Promise((resolve) => {
    const v = document.createElement('video');
    v.preload = 'auto';
    v.muted = true;               // 探针静音自动播，避免多探针串音
    v.playsInline = true;
    const t0 = performance.now();
    const log = [];
    let done = false;
    const finish = (outcome, extra = {}) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      try { v.pause(); v.removeAttribute('src'); v.load(); } catch (e) {}
      resolve({ outcome, elapsedMs: Math.round(performance.now() - t0), events: log,
                canPlayTypeResult: v.canPlayType(mime || 'video/mp4'), ...extra });
    };
    ['loadstart','durationchange','loadedmetadata','loadeddata','canplay','canplaythrough','playing','error']
      .forEach(ev => v.addEventListener(ev, () => log.push({ ev, t: Math.round(performance.now() - t0) })));
    v.addEventListener('error', () => finish('error', {
      errorCode: v.error ? v.error.code : null,
      errorMessage: v.error ? v.error.message : null,
    }));
    v.addEventListener('loadedmetadata', async () => {
      const meta = { duration: v.duration, videoWidth: v.videoWidth, videoHeight: v.videoHeight,
                     readyState: v.readyState };
      if (v.videoWidth === 0 && (mime || '').startsWith('audio/')) {
        // 纯音频文件没有视频尺寸，单独标记
        try { await v.play(); } catch (e) { return finish('play_rejected', { ...meta, playError: String(e) }); }
      } else {
        try { await v.play(); } catch (e) { return finish('play_rejected', { ...meta, playError: String(e) }); }
      }
    });
    v.addEventListener('playing', () => {
      setTimeout(() => {
        finish('native_playing', {
          currentTimeAfter2s: v.currentTime, readyState: v.readyState,
          videoWidth: v.videoWidth, videoHeight: v.videoHeight,
        });
      }, 1800);
    });
    v.src = url;
    const timer = setTimeout(() => finish('timeout', {
      readyState: v.readyState, networkState: v.networkState,
      errorCode: v.error ? v.error.code : null,
    }), timeoutMs);
  });
}
```

- `url` 必须取 WebView2 可访问的 asset URL（应用前端在 `store.ts` 中通过 `@tauri-apps/api/core` 的 `convertFileSrc(absolute)` 生成 `http://asset.localhost/...` 形式 URL）。**最稳妥获取方式**：打开项目后从 `#es-video-main.src` 或前端 store 的 `videoUrl` 读取真实 URL（避免测试脚本手写 URL 编码与 `convertFileSrc` 规则不一致）。**推荐流程**：第 A 层与第 B 层都在真实导入项目后进行——打开项目时先观察应用自身设置的 `#es-video-main.src`：
  - 若 `#es-video-main.src` 指向原始 `source/original_video.mp4`（或其原扩展名），则第 A 层直接在该 src 上测原生播放；
  - 若应用已支持代理且把 `videoUrl` 指向了代理文件，则测试脚本另用 `invoke(cdp, "resolve_project_video", {"projectId": ...})` 拿到**原素材绝对路径**，转成与 `video.src` 同格式的 asset URL，在离屏探针 `<video>` 上测「原素材原生播放」；同时断言探针播放过程中**没有新转码子进程产生**。
- `canPlayType` 参考判定：对目标流组合调用 `video.canPlayType('video/mp4; codecs="avc1.640028, mp4a.40.2"')` 等 RFC 6381 codec string（返回值仅 `"probably"` / `"maybe"` / `""` 三档，**只是能力提示而非保证**，必须与上述真实播放推进交叉验证，最终以实测播放结果为准）。常用 codec 字符串映射表：
  - H.264 Baseline: `avc1.42E01F`，Main: `avc1.4D401F`，High: `avc1.64001F`，High10: `avc1.64000A`（实测 ffprobe level 为准）
  - HEVC Main: `hev1.1.6.L93.B0` 或 `hvc1.1.6.L93.B0`（两种前缀都试！）/ Main10: `hvc1.2.4.L120.B0`
  - AV1: `av01.0.04M.08`（8bit）/ `av01.0.04M.10`（10bit）；VP9: `vp09.00.31.08`；MPEG-4 Part2: `mp4v.20.3`
  - 音频：AAC-LC `mp4a.40.2`、HE-AAC `mp4a.40.5`、MP3 `mp4a.40.34` 或 `mp3`、Opus `opus`、FLAC `flac`；AC-3/E-AC-3 通常不是 Chromium 标准 `canPlayType` 注册项，重点看 `<video>` 实测解码与声音输出。

#### 第 B 层：应用完整端到端流程（走真实 `import_video` → 打开项目 → UI 交互）

每个用例在隔离环境执行：

1. **导入**：`invoke(cdp, "import_video", {"srcPath": case["path"]}, timeout_sec=180)`。
   - 返回 `ProjectData`（取 `projectId` 字段；若后端在导入时即做转码/拒绝，记录耗时与是否抛错）。
   - 检查磁盘：`%LOCALAPPDATA%\EnglishShadow\Library\Video_xxx\source\original_video.<ext>` 已复制生成，SHA-256 与原素材完全一致（非破坏复制原则，`import_video` 源码逻辑如此）。
   - 对于**无视频流**（`p_audio_only_no_video`）或**损坏文件**（`p_corrupt_*`），观察 `import_video` 是返回错误、警告还是仍创建项目：记录 UI 提示文案是否清晰（不应静默崩溃或留下打不开的幽灵项目；若留下项目文件夹且 `library.json` 有记录，重启后行为也要核对）。
2. **打开项目**：
   - 左侧文件树 `.es-tree-item[data-project-id="<pid>"]`（用 `js_click` 或真实物理点击），等待该元素 `data-open="true"`（参考 `e2e_subtitle_import_v105.py` 的 `open_project` 逻辑）。
   - `invoke(cdp, "resolve_project_video", {"projectId": pid})` 获取应用解析的原素材路径。
3. **定位主播放器 `<video>`**：
   - 选择器：`#es-video-main`（已在 `VideoPlayer.tsx` 与现有 E2E `seek_video_pause` 中确认）。
   - 采集属性模板：

```js
(() => {
  const v = document.getElementById('es-video-main');
  if (!v) return { exists: false };
  return {
    exists: true, src: v.currentSrc || v.src, paused: v.paused, ended: v.ended,
    currentTime: v.currentTime, duration: v.duration,
    videoWidth: v.videoWidth, videoHeight: v.videoHeight,
    readyState: v.readyState, networkState: v.networkState,
    errorCode: v.error ? v.error.code : null,
    errorMessage: v.error ? v.error.message : null,
    volume: v.volume, muted: v.muted,
    playbackRate: v.playbackRate,
    hasRVFC: typeof v.requestVideoFrameCallback === 'function',
    hasAudioTracks: !!v.audioTracks, audioTracksCount: v.audioTracks ? v.audioTracks.length : null,
  };
})()
```

   - `error.code` 标准枚举：`1=MEDIA_ERR_ABORTED`、`2=MEDIA_ERR_NETWORK`、`3=MEDIA_ERR_DECODE`（码流解码中途出错/格式内部解码失败）、`4=MEDIA_ERR_SRC_NOT_SUPPORTED`（容器或编码不支持，是原生不支持的典型信号）。务必同时记录 `error.message`（WebView2 会给出如 `MEDIA_ELEMENT_ERROR: Format error` 等描述）。
4. **事件监听与帧回调挂载**：打开项目后立即通过 CDP 在页面注入一段常驻采集器（挂到 `window.__mp4Probe`），监听 `#es-video-main` 的 `error / loadedmetadata / durationchange / canplay / playing / waiting / seeked / ended / timeupdate`，并用 `requestVideoFrameCallback`（若 `hasRVFC`）累计 `presentedFrames`、最后 `mediaTime` 与 `expectedDisplayTime`；同时每 100ms 记录 `currentTime` 形成轨迹数组，供精确计算 seek 收敛、暂停稳定性和卡顿占比。

### 6.3 播放推进、非黑帧、控制项、字幕、片段、分离/录音、导出测试步骤

#### A. 播放推进与非黑帧（核心证据，防止「currentTime 在走但画面全黑」）

1. `video.currentTime` 推进：调用 `play()` 后 2.5s，`currentTime` 增量应 `≥ 1.2s`（含启动缓冲时间；慢速硬解/软解则记录实际速率 `rate = ΔcurrentTime / Δwallclock`）。
2. **rVFC 帧计数**：若支持 `requestVideoFrameCallback`，2.5s 内 `presentedFrames` 增量应明显大于 0（如 ≥15 帧；对低帧率 AV1 24fps 3s 样本同理）。若 rVFC 不可用，回退到 `currentTime` 轨迹 + 截图帧差。
3. **非黑帧 + 帧推进（Python 截图客观判定）**：
   - 通过 `cdp.eval` 拿 `#es-video-main` 的 `getBoundingClientRect()` 与 `window.devicePixelRatio`（注意 WebView2 `Page.captureScreenshot` 截出的图像素是 CSS 像素还是物理像素，先用整图宽高与 `innerWidth * dpr` 校验一次比例系数，再裁剪）。
   - 在 `t≈0.8s` 与 `t≈2.8s`（暂停后截，防止截图瞬间画面又变）分别执行 `cdp.shot(png_path)` 截取页面，用 PIL 裁剪视频区域：
     - 非黑判定：灰度 `mean > 15` 且像素标准差 `stddev > 5`（排除全黑或纯色卡死帧）。
     - 帧推进判定：两帧灰度图 `MSE > 20`（testsrc2 动态图案实测帧间 MSE 远高于此）。
     - 画中画/字幕叠加检查：若裁剪区域被应用叠加层遮挡，可对比原视频对应时间点 ffmpeg 抽帧的缩略图结构相关性（`mse_gray` 缩放对齐后阈值放宽至 `MSE < 2500` 作为参考），并核对左上角烧录 `t=` 时间码读数。对于旋转样本 `p_rotate_90_displaymatrix`，检查画面方向为横向旋转后的竖屏比例（若 Chromium 应用 display matrix，`videoWidth`/`videoHeight` 与渲染框可能呈 90° 交换或保持编码宽高加 CSS 变换，记录 `videoWidth/videoHeight` 与截图方向两者）。

#### B. play / pause / resume / seek ± / ended

| 操作 | 方法 | 通过判据（容差） |
|---|---|---|
| play | 真实物理点击播放按钮（或 `#es-video-main.play()`） | `paused===false`，2s 内 `currentTime` 推进，`errorCode===null` |
| pause | 物理空格键或点击暂停按钮（确认 `VideoPlayer.tsx` 实际快捷键后执行，兜底 `v.pause()` 并注明） | `paused===true`；等待 400ms 后 `abs(currentTime - t_pause) < 0.03s` |
| resume | 再次触发播放 | `paused===false`，`currentTime` 从 `t_pause` 继续增长（不倒退重播） |
| seek +2s / -1s | 设置 `v.currentTime = target`（或拖动进度条/键盘方向键，物理键盘用于 UI 链路，直接赋值用于边界压力） | 500ms 内触发 `seeked`，收敛后 `abs(currentTime - target) < 0.15s`；VFR 样本额外检查字幕/高亮定位同步 |
| 非零起点样本 | `p_nonzero_start_ts_offset`：不 seek 直接播，再 seek 到 `1.6s` | 记录应用 playhead/进度条显示时间是 `0` 还是 `1.478`（检验是否把非零 `start_time` 当 `0` 处理导致字幕/片段整体错位） |
| ended | seek 到 `duration - 0.25s` 后播放 | 3s 内触发 `ended` 事件，`v.ended===true && v.paused===true`，应用播放状态图标同步变为非播放态 |

> VFR 专项：对 `p_vfr_variable_intervals` 播放至 4s，比较 `video.currentTime` 轨迹单调性、有无回退/卡死，并用 `captureStream` 或抽帧核对画面时间码与 `currentTime` 偏差不超过 1 帧间隔（0.2s）。

#### C. 音量与音频电平验证（可行性分析，不空谈）

1. **仅验证 `<video>.volume` / `.muted` 是必要非充分条件**：设置 `volume=0.5` / `muted=true` 读取属性返回值只能证明 DOM 属性正常，**不能证明音频被解码和发声**。
2. **WebAudio `createMediaElementSource`（不推荐挂主播放器）**：
   - 限制：一个 `HTMLMediaElement` 全生命周期只能被 `createMediaElementSource` 连接一次，强行调用会报错或破坏 `audioEngine.ts` 既有音频图拓扑；且跨源（`tauri.localhost` → `http://asset.localhost`）若 CORS 未放行，WebAudio 会收到静音流。
   - 正确用法：在**独立离屏探针 `<video>`**（第 A 层自建元素）上做：`ctx.createMediaElementSource(v)` → `ctx.createAnalyser()`（`fftSize=4096`）→ `ctx.destination`，用 `getFloatFrequencyData` 或时域数据计算 Goertzel/RMS。若输出恒为 -∞/0 但 `<video>` 在播放且未静音，则高度提示 CORS taint 或 capture 限制，需换系统级回环验证。
3. **`video.captureStream()` + WebAudio**：Chromium 支持 `captureStream()`，但同样受跨源 taint 约束（可能抛 `SecurityError` 或 MediaStreamTrack 静音），测试时 try/catch 记录可行性即可，不作为唯一判据。
4. **系统音频环回（WASAPI Loopback）——最客观的“真发声”验证**：
   - 测试机若已安装 `soundcard` / `PyAudioWPatch` 或 `VB-CABLE` 虚拟声卡，可对默认扬声器回环录音 2s，用 FFT/Goertzel 检查 `440Hz`/`880Hz` 特征频率能量是否显著高于底噪（`SNR > 10dB`），对多音轨/5.1 样本还能检查 `880Hz/1320Hz` 或 6 个独立频率分量是否在混音中存在。
   - **零外部依赖替代**：利用应用自身的「录音播放 / 片段导出」后端能力间接验证（后端 FFmpeg 导出混音后用 `e2e_clip_export_p3.py` 的 `goertzel_power` 方法检测特征音，已在仓库现有测试中证明稳定可靠）。若上述环回条件均不具备，测试结果中音频字段明确标注 `audio_output_verified: false, reason: "no_loopback_capture_device"`，**不要把“未验证发声”写成“音频正常”**。

#### D. 多音轨与 5.1

- Chromium/WebView2 的 `HTMLMediaElement.audioTracks` 属性通常**未实现或为空**（`hasAudioTracks` 如实记录）。因此 `p_multi_audio_3tracks` 的判据是：
  1. 原生播放应默认输出 `disposition.default=1` 的 eng 音轨（440Hz）；
  2. 若产品提供音轨选择 UI，检查是否列出 3 条轨道（eng/chi/jpn 语言标签）并在切换后声音主频从 440Hz 变为 880Hz/1320Hz（用环回/Analyser Goertzel 或后端音频导出检测）；若产品不支持多音轨切换，记录为功能边界而非崩溃，且不得串音或爆音。
- 5.1 样本（`5.1` 与 `5.1(side)` 两种布局）：重点验证下混后无爆音/削波（`max_volume_db` 在播放录音/回环中不过载）、左/右声道不缺失（六频正弦通过标准下混矩阵后左右均有能量）。

#### E. 字幕定位与高亮（无需 AI 模型、纯离线）

1. 测试脚本为当前素材生成配套 SRT（UTF-8）：
   - 条目 1：`00:00:00,500 --> 00:00:02,000` `ALPHA_FIRST_LINE`
   - 条目 2：`00:00:02,200 --> 00:00:04,000` `BETA_SECOND_LINE`
2. 导入并激活（复用 `e2e_subtitle_import_v105.py` 实测可用的 invoke 序列）：
   - `prev = invoke(cdp, "inspect_subtitle_file", {"projectId": pid, "srcPath": srt_path})`
   - `invoke(cdp, "commit_subtitle_import", {"projectId": pid, "options": {"previewId": prev["previewId"], "mode": "add", "confirmReplace": False, "targetTrackId": None, "autoActivate": True, "name": None, "language": None, "fixes": {"sortByTime": True, "swapInverted": True, "fixNonPositive": True, "trimOverlap": False, "dropOutOfBounds": False, "dropEmpty": False, "dropDuplicates": False}}})`
3. 定位断言：暂停并 seek 到 `t=1.0s` → `.es-sub-text` 文本含 `ALPHA_FIRST_LINE`；seek 到 `t=3.0s` → 含 `BETA_SECOND_LINE`；播放状态经过 `t≈2.5s` 时高亮词（`.is-current-word` 或 `[data-word-mode]` 对应激活元素）非空且随播放推进切换。
4. 特殊样本联动：`p_nonzero_start_ts_offset` 若应用播放头与 `video.currentTime` 差 1.478s，字幕定位极可能偏移——此项必须单独记录 `subtitle_offset_error_sec`；`p_rotate_90_displaymatrix` 检查旋转后字幕叠加层位置正常不越界；`p_vfr_variable_intervals` 在 0.5s/3.5s 定位检查字幕与画面不漂移。

#### F. 学习片段进出

- 创建片段：`invoke(cdp, "create_clip", {"projectId": pid, "startSec": 1.0, "endSec": 3.5})`（Rust 参数 `start_sec`/`end_sec` 对应 Tauri camelCase `startSec`/`endSec`，定义域受 `project.source.video.duration_sec` 校验）。
- 进入片段播放：断言播放头落在 `[startSec, endSec]` 内并循环/暂停于 `endSec` 附近（按产品片段模式规格）；退出片段恢复全片模式后，seek 到 `0.3s` 与 `4.8s`（超出片段区间）均能正常播放，证明退出片段不残留边界限制。对 `p_no_audio_an`（无音轨）片段进入/退出不得报错崩溃。

#### G. 分离音轨或「模拟分离轨」切换

- 真实分离依赖本地模型权重（参考字幕开发报告，本机模型目录可能缺 large-v3 / 分离模型）。为避免下载大模型和拖慢 MP4 兼容测试：
  - **默认做「模拟分离轨」测试**：先用 ffmpeg 从该 MP4 提取或生成两个特征轨 WAV——背景轨 `bg.wav`（880Hz 正弦）与人声轨 `voice.wav`（440Hz 正弦），按项目 `audio/` 目录约定的分离产物文件名预置（文件名先只读查看 `store.ts` 中 `bgUrl`/`voiceUrl` 对应字段，如 `bg_abs`/`voice_abs` 来自 `resolve_project_media_abs` 返回），再触发前端重新打开项目/加载音轨。
  - 断言：切换人声/背景开关或音量滑块时，`bgUrl`/`voiceUrl` 对应的 `<audio>` 元素（或 audioEngine 节点）`paused` 状态与 `volume` 正确切换，且**不改变 `#es-video-main.currentTime`、不重置播放状态**（与既有字幕轨道隔离原则一致）。
  - 若本机已具备分离模型且时间允许，再对 1–2 个代表性样本（H.264 基线 + 一个代理兼容样本）跑真实分离作为补充，并在结果中区分 `simulated_stem=true/false`。

#### H. 录音播放

- 复用 `e2e_clip_export_p3.py` 的思路：在测试项目某个片段下预置（或真实麦克风不可用时用命令/接口写入）一段 `3000Hz` 正弦个人录音 WAV（可用脚本中 `make_tone_wav_b64` 同样逻辑在 Python 生成 WAV 后通过项目记录写入，或走真实录音 UI 点击开始/停止）。
- 点击录音条播放：断言录音 `<audio>` 播放推进、原视频播放头不被重置（若设计为同步播放则验证同步误差 `<0.1s`）；若启用了「个人录音替换人声」选项，录音播放期间 440Hz 原声与人声轨切换符合预期（用 `clips::resolve_project_media_abs` 校验 WAV 路径可读）。

#### I. Ctrl+M 片段导出与全片导出（验证使用原素材）

1. 片段准备：确保当前选中 `start=1.0, end=3.5`（2.5s）的片段，并用 SRT 导入字幕。
2. **片段导出（Ctrl+M / UI）**：
   - 真实快捷键：先 `focus_app`/`ensure_topmost` 后 `force_us_layout()`，执行 `press_key(ord('M'), ctrl=True)`；若弹出导出对话框，检查 `#es-btn-export-video` 与 `#es-export-clip-select`（`e2e_subtitle_import_v105.py` 已实测这些选择器存在）并确认选中目标 `clipId` 后点击开始导出。
   - 或直接后端调用（绕过快捷键焦点偶发问题时作为确定性兜底）：先 `invoke(cdp, "get_export_preview", ...)` 获取 UI 默认 `options` 结构，再 `invoke(cdp, "start_video_export", {"projectId": pid, "options": {**默认options, "exportMode": "clip", "outputDir": exports_dir, "burnSubtitles": True, "exportSubtitleFile": True}}, timeout_sec=300)`，轮询 `invoke(cdp, "get_video_export_status")` 直到 `status` 为 `done` 或 `error`（或独立 `cancel_video_export` 测取消）。
3. **全片导出**：`exportMode="full"`、`burnSubtitles=False`（另跑一组 `True` 烧录），同样轮询至完成。
4. **原素材与正确性验证（Python 后端侧，不依赖主观目视）**：
   - **ffprobe 规格**：导出文件存在、体积 >0、视频编码可解码；片段时长 `abs(dur - 2.5) <= 0.15s`（±1 帧+音频帧余量），全片时长与源视频 `duration` 差 `< 0.15s`。
   - **画面区间来源验证**：用 ffmpeg 分别在导出片段 `t=0.5s`（对应原素材 `1.0+0.5=1.5s`）与原素材 `1.5s` 抽帧（`scale=160:90`），算 `mse_gray` 差值应很小（或结构一致）；再与片头 `t=0.2s` 对比应明显不同（MSE 显著更大），证明导出起点确实来自片段区间且画面非黑。
   - **烧录像素验证**：烧录版与未烧录版在同一相对时间点的画面 MSE 明显高于 0（参考字幕报告 MSE≈185 的实测效果）。
   - **独立 SRT/VTT**：若勾选 `exportSubtitleFile`，检查生成 `.srt` 时间戳从 `00:00:00,xxx` 起算且首条文本正确。
   - **对代理/原生不兼容源的意义**：对 HEVC、AV1、10-bit H.264 等若原生不可播但已生成代理的样本，导出时后端若直接拿原素材用 FFmpeg 编码，理论上应成功且画面来自原素材；若后端错误地拿「代理文件」去导出或拿「原素材」但解码失败，通过画面对比、时长与状态码都能直接抓出来。同时用 SHA-256 核对**原素材文件本身哈希全程未变**（非破坏原则）。

### 6.4 缓存命中与 mtime 修改失效测试

> 说明：v1.0.5 基线代码尚未包含代理转码缓存模块；研究期间主工作区正由其他代理引入 `media_compat.rs` 等模块。以下用例按「若应用实现了兼容代理缓存」执行，执行前先只读确认实际缓存目录与键规则（例如 `LOCALAPPDATA\EnglishShadow\...` 下缓存文件夹或项目内 `proxy/` 目录），并把实际路径写入证据。

1. **首次生成**：导入并打开一个需代理的样本（如 HEVC 720p 或 AV1 样本，以第 A 层探针确认其在本机确实不可原生播为前提）。记录首次转码耗时、生成的代理文件路径、`size`、`mtime` 和 `SHA-256`。
2. **缓存命中（不改动源文件）**：关闭项目再重新打开（或重启进程重开项目）。断言：
   - 打开到 `<video>` `canplay` 的时间明显短于首次（如 `< 首次转码耗时 × 0.3`）；
   - 代理文件 `mtime` 与 `SHA-256` **完全不变**（未被重新生成覆盖）；
   - 打开期间没有针对该源文件启动的新 `ffmpeg.exe` 子进程（用 Python 每 100ms 扫描 `Win32_Process` 中 `Name='ffmpeg.exe'` 且 `CommandLine` 含该缓存/源标识的进程实例计数与命令行快照）。
3. **mtime 变更触发失效**：
   - **子测试 M1（只改 mtime，内容不变）**：对源 MP4 调用 Python `os.utime(src_path, (new_atime, new_mtime))` 把 mtime 拨快 10 秒（内容 SHA-256 不变），重新导入/触发兼容检查。若产品规格为「mtime 或 size 变化即失效」，断言缓存 key 更新或代理文件被重新生成（新 mtime/新路径），播放正常。
   - **子测试 M2（改内容并改 mtime）**：把源文件替换为**同路径、同扩展名、但画面/时长不同的另一个 MP4**（例如把 `v_h264_main_720p.mp4` 替换到 `v_hevc_main_720p_hvc1.mp4` 的测试副本路径，保证新文件内容编码不同），`os.utime` 同步更新 mtime。重新打开后断言代理产物已更新、播放时长/画面与**新**内容一致，绝不串用旧代理画面。
   - **子测试 M3（缓存文件被人为损坏）**：把代理缓存文件覆写部分字节使其损坏，重新打开项目，验证应用能检测损坏并自动重建代理而非黑屏卡死。

### 6.5 取消转码测试

- 选转码耗时较长的样本（4K 20Mbps `v_h264_high_4k_20m` 或 1080p60 45Mbps `p_highbr_45m_1080p60`；若本机转码太快 <1s 完成，可临时生成一段 15s 4K HEVC 测试片专用于取消测试）。
- 触发导入/打开开始代理转码，确认出现对应 `ffmpeg.exe` 子进程后（约 0.5–1s）执行取消：
  - UI 路径：点击取消按钮（若 UI 有）；
  - 后端路径：优先调用媒体兼容层实际提供的取消命令（执行前查 `main.rs` `generate_handler!` 中新增的 media_compat 取消命令名）；通用后台任务可复用现有 `tasks::cancel_task`（`tasks.rs` 已实现 `cancel_task`）并核对命令行参数。
- 断言（取消后 3s 内）：
  1. 对应 `ffmpeg.exe` 进程已退出（通过 `Get-CimInstance Win32_Process -Filter "Name='ffmpeg.exe'"` 过滤命令行含本次隔离目录的进程数从 ≥1 降为 0），不存在杀不掉的孤儿转码进程继续吃满 CPU；
  2. 应用 UI 不卡在永久「转码中…」状态，提示已取消或允许重新打开；
  3. 临时半成品（如 `.tmp`/`.part` 文件）被清理，或不会被误当成已完成代理去播放（重新打开该源文件能重新触发转码并正常播放）；
  4. 原素材 SHA-256 不变。

### 6.6 损坏 / 错扩展名 / 无视频流 / 无音频流 / 不可解码 / 磁盘不足模拟

| 场景 | 使用素材/方法 | 预期正确行为与通过判据 |
|---|---|---|
| 损坏 MP4（截断 / moov 损坏） | `p_corrupt_truncated.mp4`、`p_corrupt_bad_moov.mp4` | 后端或播放器明确报错（`error.code=3` DECODE 或 `4` SRC_NOT_SUPPORTED、或导入/ffprobe 预检返回中文原因），UI 显示可理解的错误提示且可关闭；应用**不闪退、不永久转圈、不污染 library.json 留下无法打开的死项目**（若创建目录后失败应回滚目录——`import_video` 对复制失败已有 `remove_dir_all` 逻辑，对后续探测失败需实测核对）；原素材不动。记为 `expected_rejection_pass`。 |
| 局部数据损坏（补充） | 复制 `v_h264_high_720p` 后用 Python 翻转 `mdat` 中部连续 64KB 字节 | 播放器可能 `error.code=3` 或花屏后卡死，验证错误处理与 seek 跳过坏区能力。 |
| 错扩展名 | `p_wrong_ext_mkv_in_mp4.mp4`（MKV 内容 MP4 后缀）；另复制 H.264 MP4 为 `.mkv`/`.avi` 后缀测试反向场景 | 若导入器按扩展名白名单放行 `.mp4` 并直接交给 `<video>`：WebView2 按字节嗅探还是拒绝需实测记录；若导入器做 ffprobe 预检识别真实容器，应给出「文件内容与扩展名不符（实际为 Matroska）」的明确提示或正常兼容处理。禁止无提示黑屏。 |
| 无视频流（纯音频 MP4） | `p_audio_only_no_video.mp4` | 产品定位为视频学习软件时，合理行为是明确提示「未检测到视频流/不支持纯音频文件」并拒绝创建视频学习项目，或允许打开但显示音频波形不黑屏死机；两种结果按实际产品规格记录为 `policy_rejected` 或 `handled_gracefully`，绝不崩溃。 |
| 无音频流（纯视频 `-an`） | `p_no_audio_an.mp4` | 应**正常播放视频画面**（`duration≈5s`、非黑帧推进、`errorCode===null`），音量调节/波形/分离/跟读录音按钮合理禁用或空态提示，不得因找不到音频流导致整个播放引擎报错或 `loadedmetadata` 卡死。 |
| 原生不可解码但素材完好 | `v_h264_high10_720p`、`p_pixfmt_yuv422p_720p`、`p_pixfmt_yuv444p_720p`、以及第 A 层测出原生失败的 HEVC/AV1/AC-3/E-AC-3 样本 | 走三分类判定：若产品触发代理转码并在代理 `<video>` 上成功播放 → `代理兼容后播放成功`；若无代理且 `<video>` 报 `error.code=4`（或 `3`）→ `无法播放`，UI 应给出友好原因而非裸奔未捕获 Promise 异常（`unhandledrejection` 事件也需监听计数！）。 |
| 磁盘空间不足 | **严禁把 C 盘写满**。安全模拟优先级：① 若代码支持最小剩余空间阈值参数/环境变量，把阈值设为「当前磁盘剩余空间 + 5GB」，瞬间触发空间不足分支且零磁盘消耗；② 若无阈值注入，在**独立非系统测试分区/VHD** 上用 `fsutil file createnew <占位文件> <大小>` 填充至仅剩 <100MB 后再跑转码与导出（测试结束删除占位文件释放）；③ 代理输出目录指向已满分区而源库在 C 盘的交叉场景 | 转码/导出应在写入前预检或写入失败时中止并给出「磁盘空间不足」相关明确错误，清理 `.tmp` 半成品，不残留半截「已完成」代理缓存（否则下次会命中坏缓存！），原素材不受影响。 |

---

## 7. 性能指标采集方法

1. **CPU 与内存（按进程树聚合，区分播放与后台转码）**：
   - 优先使用 `psutil`（若环境已有）；无第三方依赖时用 Windows `ctypes`：
     - `Get-CimInstance Win32_Process` 定期枚举所有进程，按 `ParentProcessId` 递归构建从 `english-shadow.exe` 出发的进程树（覆盖主进程、`msedgewebview2.exe` 各 Renderer/GPU/Utility 进程、被拉起的 `ffmpeg.exe` 转码进程）。
     - 对每个 PID 用 `OpenProcess` + `GetProcessTimes` 读取 `KernelTime + UserTime`（100ns 单位），每 200ms 采样一次计算区间 CPU 占用百分比（单核 100% 归一：`Δcpu_time / (Δwall × 逻辑核数) × 100%`，同时另存「单核当量百分比」防止多核平均掩盖单核跑满）；内存读取 Working Set Size（`GetProcessMemoryInfo`）。
   - 汇总输出 `perf.cpu_mean_pct / cpu_p95_pct / rss_peak_mb`，并分时间段标注 `phase = startup_load | native_play | proxy_transcoding | proxy_play_after_transcode | export`，避免把「转码+播放同时进行」的高 CPU 误算到「播放本身」头上。
2. **GPU 与硬解活跃度**：
   - 用 Windows 性能计数器 `Get-Counter '\GPU Engine(*)\Utilization Percentage'`（或 `typeperf` 采样），过滤实例名中含本测试 WebView2 GPU 进程 PID 的 `engtype_3D` 与 `engtype_VideoDecode`（在 Windows 10/11 计数器中实例名形如 `pid_1234_engtype_VideoDecode`）。
   - 判据：`engtype_VideoDecode` 利用率 >0 说明正在走 **DXVA/D3D11 硬件解码**；若 HEVC 播放成功但 `VideoDecode` 为 0 且 CPU 偏高，说明走了**软件解码**（结果仍算「原生播放成功」，但在性能备注注明 `decode_path=software`）。
3. **代理转码耗时与效率**：
   - 三个时间点：① `t0` = 发起导入/打开（或检测到目标源文件的 ffmpeg 子进程创建，`CreationDate` 精确到毫秒）；② `t1` = 代理文件写入完成 / 后端代理状态变为 ready；③ `t2` = 主 `<video>` 切换到代理 `src` 后触发 `loadedmetadata`/`canplay`。
   - 指标：`probe_time = t_load_end - t0`、`transcode_wall_sec = t1 - t_transcode_start`、`ready_to_play_sec = t2 - t0`、`first_frame_sec`（从设置 src 到首帧非黑截图验证成功）。同时记录代理文件 ffprobe 编码（应为 H.264 `avc1` yuv420p + AAC 或 `-an` 对齐源）、码率、分辨率缩放（如 4K→1080p 还是保持原分辨率）以及 `speed = 源时长 / transcode_wall_sec`。
4. **音画同步误差测量（三层方法，按可行性降级）**：
   - **方法 1（首选，无需外接硬件）：WebAudio `getOutputTimestamp()` 硬件时钟对比**。
     - 在页面内创建（或复用已存在的）`AudioContext`（确保 `ctx.state === 'running'`），周期性（每 250ms）调用 `ts = ctx.getOutputTimestamp()`（返回 `{contextTime, performanceTime}`，表示音频硬件输出时刻 `contextTime` 对应的性能时钟时间 `performanceTime`）。
     - 同时读取当前发声 `<video>`（或分离音轨 `<audio>`）的 `currentTime`，用线性插值把 `video.currentTime` 对齐到 `performanceTime` 对应的墙钟时刻，计算差值 `offset_ms = (video.currentTime_at_output - audio_context_playback_time) * 1000`（当视频时钟与 WebAudio 音频时钟共享源时该值接近 0；当主 `<video>` 自带音频输出与独立 WebAudio 轨混合时，可测双轨偏差）。连续播放 30s（短样本循环拼接 60s 长测试片更佳）拟合漂移斜率（ppm），判断是否存在随时间累积的音画不同步。
     - 局限：若 `<video>` 原生音频未走该 `AudioContext`，`getOutputTimestamp` 反映的是该 context 的音频硬件时钟（同一台机器同一输出设备，时钟漂移仍具参考意义，但绝对相位差包含不同管线延迟差，适合测「漂移率」大于测「绝对毫秒偏移」）。
   - **方法 2（rVFC 呈现时间戳分析）**：用 `requestVideoFrameCallback` 采集每帧 `metadata.mediaTime`、`metadata.presentedFrames`、`expectedDisplayTime` 与 `processingDuration`。统计丢帧率：`1 - presentedFrames_delta / expectedFrames_delta`（`expectedFrames_delta` 由 `r_frame_rate * 墙钟时长` 计算，VFR 样本按实际源帧率间隔积分计算）；`processingDuration` 过高或相邻 `expectedDisplayTime` 间隔抖动（jitter stdev > 半帧周期）说明渲染调度不稳。
   - **方法 3（声光脉冲绝对校准，最准）**：用 10 行 ffmpeg 命令额外生成一段带 **1Hz 同步脉冲**的专用样本（每秒第 0 帧画面顶部白条全亮闪烁 100ms + 同一时刻 2000Hz 正弦短音 80ms，持续 20s，例如 `drawbox=y=0:h=60:color=white:enable='lt(mod(t,1),0.1)'` 叠加 `aevalsrc` 门控正弦）。播放时：
     - 视觉侧：rVFC 回调触发瞬间立即用 canvas `drawImage` 或 CDP 截屏高频采样顶部白条亮度，记录白条首次变亮的 `metadata.mediaTime`（即该帧在媒体时间轴上的精确位置 `t_pulse_media`）。
     - 听觉侧：WASAPI 环回录音（若可用）中检出 2000Hz 脉冲上升沿对应的输出墙钟时刻，与 rVFC `expectedDisplayTime`（同样基于 `performance.now()` 时钟系）对齐，差值即为真实音画同步偏移，连续 20 个脉冲取均值与 P95。无环回设备时此步标记 `skipped_no_loopback` 并仅报告方法 1/2 指标。

---

## 8. 「原生播放成功 / 代理兼容后播放成功 / 无法播放」三分类标准

### 8.1 测试前的素材准入分流（先看 manifest，防误判）

测试驱动读取 `manifest.json` 后按以下规则先分流，**绝不把素材问题混进播放器兼容率**：

| 素材子集 | 判定字段 | 测试归类标签 |
|---|---|---|
| 3 个 muxer 拒绝探针 | `generation.generated == False` | `NOT_RUN_GENERATION_FAILED`（仅出现在素材生成统计中，不生成文件、不测播放器） |
| 1 个 HE-AAC 坏码流 | `generated == True` 且 `fixture_valid_for_playback_matrix == False` | `BLOCKED_INVALID_FIXTURE`（额外可做「播放器是否同样报错」观察记录，但**不计入播放器不支持率分子/分母**） |
| 3 个故意负样本（截断/坏 moov/错容器） | `intent in ('negative_corrupt', 'negative_container')` | 走负样本专属断言 `EXPECTED_REJECTION`（如第 6.6 节表），单独统计通过率 |
| 43 个有效正样本（含纯音频 `p_audio_only_no_video` 单独标 `stream_topology=audio_only`） | `fixture_valid_for_playback_matrix == True` | 进入下方三分类矩阵（无音频流 `p_no_audio_an` 同样属于正样本，播放画面即可） |

### 8.2 三分类严格定义（仅针对正样本）

必须同时采集两类证据：**原始源 `<video>` 播放结果**（第 A 层原素材探针或未经替换的 `#es-video-main`）与**应用最终呈现结果**（第 B 层应用 `videoUrl` 播放结果 + 代理文件存在性）。

| 分类 | 判定条件（必须同时满足） | 关键反例（不算此类） |
|---|---|---|
| **原生播放成功** (`native_play_success`) | ① `<video>` 加载的是**原素材** URL（未被替换为代理转码产物，检查 `src` 指向源文件名且磁盘未产生对应新代理）；② 在超时窗口内（建议 12s）触发 `loadedmetadata` 与 `playing`，`error` 为 `null`，`duration` 为有限正数且与 ffprobe duration 偏差 `<0.5s`（VFR/非零起点按流起止修正后比对）；③ 连续播放 2s 内 `currentTime` 单调推进（Δ≥1.2s）且（若支持 rVFC）`presentedFrames` 增加 ≥10；④ 两个时间点截图裁剪视频区非黑（`mean>15, stddev>5`）且帧间 MSE>20；⑤ 含视频流样本 `videoWidth>0`。 | 用 `canPlayType` 返回 `"maybe"` 但 `play()` 报错或黑屏；`currentTime` 走但画面黑屏/静止；走了后台代理只是代码没报转码。 |
| **代理兼容后播放成功** (`proxy_compat_success`) | ① 原素材原生探针播放失败/不可解码（或产品策略判定需代理而直接转码），且应用确实生成了新的**代理媒体文件**（给出代理文件路径 + ffprobe 摘要，证明它是新转码的视频/音频载体而非简单改后缀）；② 应用主 `<video>` 的 `src` 切换为代理文件地址并成功加载播放，满足上述「原生播放成功」的全部 ②③④⑤ 播放健康判据；③ 播放过程中无未捕获 JS 异常、无 `error`；④ 核心学习功能抽查通过（seek、字幕定位，代理与源时间轴映射误差在 `duration` 比例换算后 `<0.15s`）；⑤ 若原素材含音轨，代理后音频流未意外丢失（`ffprobe` 代理音轨存在，除非源本身是 `-an`）。 | 把原素材改扩展名复制一份就当代理（ffprobe codec 未变且原生仍播不了）；代理文件本身也播不了；代理能播但时长/画面区间与原素材严重不符。 |
| **无法播放** (`cannot_play`) | 原素材未满足 `native_play_success`，**且**（未启用代理 / 代理生成报错或超时 / 代理未生成有效视频 / 应用最终 `<video>` 超时或触发 `error` 或 `play()` reject）/（代理后 `<video>` 仍黑屏、卡死不推进、`duration=NaN/Infinity` 无法恢复）。必须附 `error.code`/`error.message` 或代理 stderr、超时阶段（`loading_metadata`/`play_rejected`/`black_screen`/`stalled`）。 | 故意损坏文件被拒绝播放属于**预期拒绝正确**（单独记 `expected_rejection_pass`），不混入此类技术失败率；无视频流被产品策略拒绝单独记 `policy_rejected`。 |

> 对于 `p_audio_only_no_video`（纯音频）：若产品正常支持以音频模式播放，可参照「无画面版本」成功判据（音频 `readyState≥2`、`currentTime` 推进、`duration≈5s` 且不触发 error），在结果里单独标注 `audio_only_mode`，不与常规视频样本混算非黑帧指标。

### 8.3 每条用例结果 JSON 记录模板（供测试脚本落盘）

```json
{
  "caseId": "v_hevc_main_720p_hvc1",
  "fixtureIntent": "playback",
  "fixtureValid": true,
  "fixtureSha256": "<sha256>",
  "classification": "native_play_success | proxy_compat_success | cannot_play | expected_rejection_pass | policy_rejected | blocked_invalid_fixture",
  "reasonCode": "MEDIA_ERR_SRC_NOT_SUPPORTED | PROXY_READY_OK | EXPECTED_CORRUPT_REJECTED | ...",
  "summaryZh": "一句话结论与关键证据",
  "canPlayType": {"videoMp4": "maybe", "specificCodec": "probably"},
  "nativeOriginal": {
    "src": "http://asset.localhost/...", "outcome": "playing | error | timeout | play_rejected",
    "errorCode": null, "errorMessage": null, "playRejectName": null,
    "loadedMetadataMs": 180, "duration": 5.0, "videoWidth": 1280, "videoHeight": 720,
    "currentTimeAdvance": 2.1, "rvfcPresentedDelta": 58, "decodePathGuess": "hardware | software | unknown"
  },
  "proxy": {
    "triggered": false, "proxyPath": null, "proxyCodec": null, "proxyPixFmt": null,
    "transcodeWallSec": null, "cancelTested": null
  },
  "appVideo": {
    "finalSrc": "...", "isProxySrc": false, "readyState": 4, "duration": 5.0,
    "errorCode": null, "errorMessage": null, "rvfcSupported": true,
    "frameChecks": {"nonBlack": true, "meanLumaT0": 120.5, "meanLumaT1": 121.2, "frameMse": 312.4},
    "controls": {"playPauseResume": "pass", "seekPlusMinus": "pass", "ended": "pass"},
    "audio": {"volumeAttrOk": true, "loopbackVerified": false, "note": "no_loopback_capture_device"},
    "subtitle": {"importOk": true, "positionOk": true, "highlightOk": true},
    "clip": {"enterExitOk": true},
    "stemOrSimulatedStem": {"tested": false, "reason": "simulated_only"},
    "recordingPlayback": {"tested": false},
    "export": {"clipExportOk": null, "fullExportOk": null, "durationErrSec": null, "sourceMseCheck": null, "sourceShaUnchanged": true},
    "cache": {"hitReused": null, "mtimeInvalidated": null},
    "unexpectedJsErrors": []
  },
  "perf": {"cpuMeanPct": 0, "cpuP95Pct": 0, "rssPeakMb": 0, "gpuVideoDecodeMaxPct": null, "firstFrameMs": 0},
  "screenshots": ["evidence/case_t0.png", "evidence/case_t1.png"]
}
```

---

## 9. Markdown 人工复核记录表模板（可直接贴进验收报告）

| 用例 ID | 编码/属性摘要 | 原生素材 `canPlayType` | 原生素材实测结果（error.code/message） | 是否触发代理及代理编码 | 最终三分类 | 播放/暂停/seek/ended | 非黑帧与帧推进 | 音频发声/电平证据 | 字幕定位/高亮 | 片段/导出原素材校验 | 首帧耗时 / 转码耗时 | CPU / GPU VideoDecode / 峰值内存 | 证据截图路径 | 备注 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `v_h264_high_720p` | H.264 High 720p30 + AAC | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 基准对照 |
| `v_hevc_main_720p_hvc1` | HEVC Main 720p `hvc1` | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 待填 | 依赖 Windows HEVC 解码器 |
| … | （50 个用例可由驱动脚本根据 `manifest.json` 自动生成骨架表，实测后自动填充） | | | | | | | | | | | | | |

---

## 10. 执行前 Checklist（交给主 Agent）

1. 确认当前没有其他并行子代理正在跑桌面 E2E 或占用 `English Shadow` 窗口焦点。
2. 检查 `english-shadow/src-tauri/target/release/english-shadow.exe` 是否为包含本次媒体兼容改动的最新 release 构建（若主 Agent 修改了 Rust 源码需先重新 build；本代理未运行任何构建）。
3. 用 `scripts/generate_mp4_codec_fixtures.py`（不带 `--force`）跑一次增量自检，确认 `.mp4-compat-work/fixtures/manifest.json` 中 43 个 `fixture_valid_for_playback_matrix=True` 样本仍全部有效。
4. 测试全程使用独立 `LOCALAPPDATA` 与 `WEBVIEW2_USER_DATA_FOLDER`、独立调试端口（如 9360），按 PID 置顶窗口；测试前后核对真实 `%LOCALAPPDATA%\EnglishShadow` 的 `settings.json`/`library.json` 哈希未变。
5. 测硬解/HEVC/4K 时**不要加 `--disable-gpu`**；读取三分类结果前先核对素材 `intent` 与 `fixture_valid_for_playback_matrix`，确保 3 个生成失败、1 个 HE-AAC 坏码流不被误算为播放器缺陷。
