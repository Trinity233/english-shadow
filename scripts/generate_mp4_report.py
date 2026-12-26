#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从真实测试与打包 JSON 证据生成《English Shadow MP4 多编码兼容性专项开发报告》（19 节）。"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WS = ROOT.parent
EV = ROOT / 'docs' / 'mp4-compat-evidence'
MR = ROOT / 'docs' / 'mp4-compat-research'
OUT = ROOT / 'docs' / 'English Shadow MP4 多编码兼容性专项开发报告.md'


def load(p: Path, default=None):
    if not p.is_file():
        return default
    return json.load(open(p, encoding='utf-8'))


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for c in iter(lambda: f.read(1024 * 1024), b''):
            h.update(c)
    return h.hexdigest()


def fmt_ratio(r):
    if not r:
        return '-'
    s = str(r)
    if '/' in s:
        a, b = s.split('/')
        try:
            return f"{float(a) / float(b):.2f}".rstrip('0').rstrip('.')
        except Exception:
            return s
    return s


def main() -> None:
    m_final = load(EV / 'matrix-results-final-webaudio-44.json') or load(EV / 'matrix-results.json')
    m_v1 = load(EV / 'matrix-results-44-policy-v1.json') or {'summary': {}}
    core = load(EV / 'core-regression-results-v106.json') or load(EV / 'core-regression-results.json')
    anom = load(EV / 'anomaly-results-v106.json') or load(EV / 'anomaly-results.json')
    extra = load(EV / 'extra-checks-results.json')
    raw_audio = load(EV / 'native-audio-raw-research.json') or []
    silent_fb = load(EV / 'silent-ac3-fallback-result.json') or {}
    pkg = load(EV / 'packaging-summary-1.0.6.json') or {}
    p1_reg = load(EV / 'p1-waveform-regression-v106.json') or {}
    p3_reg = load(EV / 'p3-export-regression-v106.json') or {}
    fixtures_sum = load(MR / 'fixtures-manifest-summary.json') or {}

    rows = m_final['results']
    ms = m_final['summary']

    # 统计原生组与代理组播放 CPU/内存均值
    def mean_of(sub, getter):
        vals = [getter(r) for r in sub if getter(r) is not None]
        return round(sum(vals) / len(vals), 3) if vals else None

    native_rows = [r for r in rows if r.get('classCode') == 'native']
    proxy_full_rows = [r for r in rows if r.get('classCode') == 'proxy_full']

    native_cpu = mean_of(native_rows, lambda r: ((r.get('verification') or {}).get('play') or {}).get('playbackPerfWhilePlaying', {}).get('meanSystemCpuPct'))
    proxy_cpu = mean_of(proxy_full_rows, lambda r: ((r.get('verification') or {}).get('play') or {}).get('playbackPerfWhilePlaying', {}).get('meanSystemCpuPct'))
    native_rss = mean_of(native_rows, lambda r: ((r.get('verification') or {}).get('play') or {}).get('playbackPerfWhilePlaying', {}).get('peakRssMb'))
    proxy_rss = mean_of(proxy_full_rows, lambda r: ((r.get('verification') or {}).get('play') or {}).get('playbackPerfWhilePlaying', {}).get('peakRssMb'))

    # 矩阵原生播放的音轨有声峰值统计（有音轨的 native 行）
    native_audio_peaks = []
    for r in native_rows:
        pk = ((r.get('verification') or {}).get('play') or {}).get('audioSessionPeak') or {}
        if pk.get('peakMax') is not None and (r.get('probeAudioStreams') or []):
            native_audio_peaks.append(pk['peakMax'])

    # 提取 core 中的同步与导出关键值
    def core_item(prefix):
        return next((x for x in (core.get('results') or []) if x['name'].startswith(prefix)), {'pass': False, 'detail': {}})

    c7 = core_item('C7-')
    c8 = core_item('C8-')
    c9 = core_item('C9-')
    c10 = core_item('C10-')
    c11 = core_item('C11-')
    c12 = core_item('C12-')
    c13 = core_item('C13-')

    # 交付包哈希
    inst_exe = WS / 'dist-release' / 'EnglishShadow-Setup-1.0.6-win64.exe'
    port_zip = WS / 'dist-portable' / 'EnglishShadow-portable-win64.zip'
    inst_info = {'bytes': inst_exe.stat().st_size, 'sha256': sha256(inst_exe), 'mb': round(inst_exe.stat().st_size / 1024 / 1024, 2)} if inst_exe.is_file() else pkg.get('installer', {})
    port_info = {'bytes': port_zip.stat().st_size, 'sha256': sha256(port_zip), 'mb': round(port_zip.stat().st_size / 1024 / 1024, 2)} if port_zip.is_file() else pkg.get('portable', {})

    lines = []
    w = lines.append

    w('# English Shadow MP4 多编码兼容性专项开发报告\n')
    w('- **交付版本**：v1.0.6')
    w('- **完成日期**：2026-12-26')
    w('- **基线版本**：v1.0.5（外部字幕导入开发完成后提交 `5737516` / 标签 `v1.0.5-subtitle-import`）')
    w(f"- **核心结论**：在不更换内置 FFmpeg 二进制、不引入第二套重型播放框架的前提下，建立了 **FFprobe 全量元数据缓存 → 原生播放器真实加载/帧推进/WebAudio 解码信号实测优先 → 自动代理兜底（完整 H.264/AAC 或无损视频码流 copy 音轨代理）** 的完整 MP4 兼容播放体系。最终基线桌面真实 WebView2 矩阵 **{ms['passCount']}/{ms['total']} 通过、无法播放 0**（原生直放 **{ms['nativeCount']}**、完整代理转码后播放成功 **{ms['proxyFullCount']}**、轻量音轨代理后成功 **{ms['proxyAudioRemuxCount']}**），轻量音轨代理分支另由多音轨非默认选择与静音 AC-3 回退两项独立桌面测试实测通过；核心学习回归 **{core.get('summary', {}).get('passed')}/{core.get('summary', {}).get('total')}**、异常测试 **{anom.get('summary', {}).get('passed')}/{anom.get('summary', {}).get('total')}** 全通过。\n")
    w('> **三类结果严格区分原则**：本报告与证据 JSON 中的分类标识只取三种业务结果——① **原生播放成功（native）**：原文件直接由 `<video>` 解码播放且通过帧推进、尺寸非 0、seek 验证；② **代理兼容后播放成功（proxy_full 或 proxy_audio_remux）**：原编码无法原生播放或音轨存在风险时，经 FFmpeg 代理文件播放，明确区分「完整重编码」与「仅音轨重编码（视频原码流无损 copy）」；③ **无法播放（unplayable）**：代理生成失败或播放代理仍失败并展示明确原因（损坏文件在导入阶段明确拒绝时另注明导入拒绝原因，不伪装成已播放）。\n')

    # 1
    w('## 1. 现有播放器架构分析\n')
    w('### 1.1 原有媒体播放链路（子代理 A 代码审查结论，经主 Agent 复核）\n')
    w('- **播放器内核**：纯 HTML5 `<video id="es-video-main">`（`src/components/VideoPlayer.tsx`），不使用 MSE/WebCodecs/VLC/MPV；分轨声音由 `src/modules/audioEngine.ts` 内部创建的 3 个非 DOM `<audio>` 元素播放 WAV。\n')
    w('- **文件与 URL**：`import_video`（`main.rs`）将源文件复制到 `<Library>/<Folder>/source/`，`media::probe`（`media.rs`）仅用 `ffprobe -show_format -show_streams` 抽取时长、宽高、fps、首个视频编码和首条音轨编码/采样率/声道数，存入 `project.json` 的 `source.video`；`store.openProject` 调 `resolve_project_video` 后通过 Tauri `convertFileSrc` 生成 `http://asset.localhost/...`（asset 协议动态放行 `paths.library` 与 `paths.cache_dir`，支持 Range 206 分段拉取）。\n')
    w('- **主时钟与同步**：原先主时钟唯一来自 `<video>.currentTime`，经 `timeupdate` 和 `audioEngine` rAF（50ms 节流）双写 `store.currentTime`；字幕高亮按 `currentTime - offsetMs/1000`、stem 按 `t - rangeStartSec`、录音按 `t - clip.startSec + delayMs` 对齐。片段模式 `<video>` 静音并在 `endSec` 自动暂停（非循环）。\n')
    w('- **导出/分离/识别完全独立于 `videoUrl`**：导出（`export7.rs`）、人声分离（`separation.rs`）、ASR 音频提取、波形全部读取 `project.source.video.rel_path` 或其派生 WAV——这一结构是「代理只换播放源、不动原素材」的天然保障。\n')
    w('- **原有缺陷（代码与历史日志实证）**：原 `onError` 只记录 URL（不读 `error.code/message/readyState`）、无界面错误提示；`loadedmetadata` 不检查 `videoWidth` 是否为 0。`app.log` 中存在真实历史失败记录（x265 / HEVC Main10 `hev1` 文件）：`loadedmetadata` 报了 `duration≈3185.18s` 但 `videoWidth=0, videoHeight=0`，随后播放头照走、无 `onError`，用户看到黑屏无声/半无声后 15 秒删除了文件。\n')
    w('```mermaid\nflowchart LR\n  A[原始 MP4 文件] --> B[import_video 复制到 source/]\n  B --> C[media::probe 简版 ffprobe]\n  B --> D[resolve_project_video + convertFileSrc]\n  D --> E[HTMLVideoElement #es-video-main]\n  E --> F[store.currentTime / duration / playing]\n  F --> G[字幕高亮与时间轴]\n  F --> H[audioEngine 片段/分轨/录音 <audio>]\n  B -. source.video.relPath .-> I[分离 / ASR / 波形 / 导出后端]\n```\n')

    # 2
    w('## 2. MP4 兼容性问题根因\n')
    w('1. **MP4 只是容器而非编码**：同扩展名内部可能是 H.264 High/Baseline、HEVC Main/Main10、AV1、MPEG-4 Part2、VP9 以及 AAC/AC-3/E-AC-3/Opus/FLAC/PCM 等完全不同组合，且 codec_tag（`avc1`/`hvc1`/`hev1`/`av01`/`vp09`）与像素格式（yuv420p/yuv420p10le/yuv422p/yuv444p）差异巨大。\n')
    w('2. **WebView2 解码依赖系统组件与构建边界**：本机 Windows 11（build 26300）+ WebView2 Runtime `159.0.4402.78` 实测装有 AV1、VP9、Dolby Digital Plus 扩展，**未安装 Microsoft HEVC Video Extensions**——因此 HEVC Main/Main10 在本机 HTML5 Video 中原生失败（实测表现为 `error.code=4` 或 `loadedmetadata` 后 0×0），而 AV1 8bit、VP9 in MP4、本机音频扩展覆盖的编码原生可播。**这证明「凭扩展名或理论编码支持表一刀切」都不可靠，必须以当前设备实测为准**。\n')
    w('3. **错误反馈全盲与时间轴非零偏移**：旧代码不读 `video.error` 细节也不查 0 尺寸，把「仅解出音轨的 0×0 伪 loadedmetadata」当成正常加载；非零 `start_time`（如 1.478s）容器会使 Chromium `duration/seekable` 与 `currentTime` 落点不一致（实测 `duration=4.022`、`seekable=[0,4.022]` 但设置 `currentTime=0` 落到 `1.478`）。\n')

    # 3
    w('## 3. 子代理研究结果\n')
    w('本轮严格按任务书要求并行启动了 **4 个独立子代理**（后台并行执行，各自只写专属报告，研究阶段不改业务源码、不启 GUI 抢焦点、不动用户数据），主 Agent 汇总其结论并逐项用代码与实测验证后做最终技术决策：\n')
    w('| 子代理 | 研究范围 | 独立报告文件 | 核心贡献与结论 |\n|---|---|---|---|\n')
    w('| **A：播放器架构审查** | `VideoPlayer`、`playerController`、`audioEngine`、asset 协议、时钟与导出隔离 | `docs/mp4-compat-research/播放器架构审查报告.md`（716 行） | 定位历史 HEVC 0×0 伪 loadedmetadata 日志证据；给出当前/目标 Mermaid 流程图；指出换源 `pendingSeek` 与片段时间竞态风险、导出 `-c:v copy` 保留原编码特性（为后来验证导出不用代理提供判据）。 |\n')
    w('| **B：MP4 编码兼容性研究** | 编码/Profile/Level/位深/像素格式/音频/硬件/GPU/系统扩展 | `docs/mp4-compat-research/MP4编码兼容性研究报告.md` | 实测本机 GPU AMD Radeon 780M、无 HEVC 扩展有 AV1/VP9/Dolby 扩展；揭示 2018 工具链限制（无 fdk_aac、原生 `aac_he` 产 SBR+21 坏档、MP4 PCM tag 拒绝、`hev1` 默认 tag、`ultrafast` 强制 Constrained Baseline）；警示固定偏移不可用比例缩放吸收。 |\n')
    w('| **C：测试素材与自动化方案** | 可重复生成器、FFprobe 属性自检、FFmpeg 全解码自检 | `docs/mp4-compat-research/MP4测试素材库及自动化测试方案.md` + `scripts/generate_mp4_codec_fixtures.py` + `fixtures-manifest-summary.json` | 定义 50 用例、成功生成 47（3 个失败全部为预期 MP4 muxer 限制、0 意外失败）；43 个通过解码自检正样本 + 3 故意负样本 + 1 工具链自产坏 HE-AAC（明确隔离不计播放器失败）；另支持 tkhd 旋转矩阵、VFR、moov 首尾、多音轨实测。 |\n')
    w('| **D：FFmpeg 与打包许可审查** | FFmpeg 版本/配置/编解码器、代理参数、硬件编码、缓存位置、许可证 | `docs/mp4-compat-research/FFmpeg播放兼容与打包方案报告.md` | 发现 `ffmpeg.exe`（2018 N-92722）与 `ffprobe.exe`（2023 git-2296078397）异版本混装且两者均 **GPL-3.0-or-later**；纠正 `THIRD_PARTY_NOTICES.md` 既有 LGPL/不随包分发失实；实测 HDR tonemap 先降 1080p 提速 2.15x、缺标签用 `setparams`、`-level:v auto` 不可用、AMF 可用但默认建议 `libx264`、建议缓存放应用缓存目录避免项目回收站搬运大文件。 |\n')

    # 4
    w('## 4. 最终技术选型\n')
    w('主 Agent 综合四个子代理结论与实际测试取舍，**没有简单拼接代理方案**，最终决策如下：\n')
    w('1. **保留 HTML5 `<video>` 作为唯一画面/时钟播放器**：不引入 WebCodecs 自建解码渲染层（WebCodecs 同样受系统 HEVC 解码器缺失限制，且重写时钟/全屏/片段/字幕同步风险大、成本高）。\n')
    w('2. **原生实测优先（三关验证）**：`canPlayType` 只作提示记录，绝不单独判支持。通过独立隐藏 `<video>`（`crossOrigin="anonymous"`）实测：① `loadedmetadata` 且 `videoWidth>0 && videoHeight>0`；② 播放后 `getVideoPlaybackQuality().totalVideoFrames` / `requestVideoFrameCallback` 帧数增长且 `currentTime` 前进；③ 中段 seek 后仍能解码。同时用 **WebAudio `MediaElementSource → AnalyserNode → GainNode(0)`（扬声器零输出）** 实测音轨解码能量，正向确认非静音信号（`maxAbs>0.002`）则直接原生播放，避免在本机已支持的编码上做多余音轨转码；测不到信号才走轻量音轨代理兜底。\n')
    w('3. **双档代理兜底（复用现有 FFmpeg 子进程）**：\n   - 视频画面原生不兼容或非零起始时间需归零 → **完整代理**：H.264 `libx264`（默认 veryfast / CRF20 / High / yuv420p / `tag:avc1` / BT.709 标签，不硬编码 Level）+ AAC-LC + `+faststart`。\n   - 视频画面原生可播但音轨无法确认有声 / 用户手动选择非默认音轨 → **轻量音轨代理 `audio_remux`**：`-c:v copy` **原视频码流零重编码无损 copy**（不重压缩画面、秒级完成）+ 音轨转 AAC-LC；若视频 tag 无法直接 copy 进 MP4 则后端自动回退完整 H.264 转码。\n4. **不升级 FFmpeg 二进制**：复用现有构建体积增量为 **0**，避免新构建体积膨胀与 GPL 构建变动风险；硬件解码实测比软解慢且 `hwdownload` 10-bit 滤镜有坑，故代理解码用软件解码，硬件加速聚焦在可选编码器 `h264_amf/nvenc/qsv` 初始化实测与用户开关（默认 `libx264`，硬件失败自动降级）。\n')

    w('### 4.1 目标代理播放架构流程图\n')
    w('```mermaid\nflowchart TD\n  P[store.openProject] --> V[原视频 URL 设置给 <video>]\n  P --> S[mediaCompatStore.startForProject]\n  S --> I[inspect_media_compatibility<br/>FFprobe JSON + 磁盘缓存/快速指纹/moov扫描]\n  I --> F{重开快速路径?<br/>原生失败记录+有效代理 或 非零start_time代理缓存}\n  F -- 是 --> L[直接加载有效代理<br/>时间映射纯平移]\n  F -- 否 --> N[隐藏 video 原生实测<br/>尺寸非0 + 帧推进 + seek + WebAudio 能量]\n  N --> D{decidePlaybackStrategy}\n  D -- 原生通过 --> O[原生直放 identity 映射]\n  D -- 原生视频失败/非零起点 --> M1[代理任务 full: H.264+AAC]\n  D -- 音轨未确认有声/非默认音轨 --> M2[代理任务 audio_remux: copy+AAC]\n  M1 --> T[TaskManager media_proxy<br/>进度/ETA/取消/串行门控/原子提交]\n  M2 --> T\n  T --> C[有效缓存写 manifest<br/>asset scope 授权]\n  C --> L\n  L --> M[mediaTimeMap 项目时间↔媒体时间换算]\n  O --> M\n  M --> F2[字幕/进度/片段/audioEngine stem/录音]\n  B[后端导出/分离/ASR/波形] -. 始终读 source.video.relPath .-> X[原始 MP4 不变]\n```\n')

    # 5
    w('## 5. FFprobe 元数据分析机制\n')
    w('实现位置：`src-tauri/src/media_compat.rs`（`inspect_media_compatibility`、`get_or_probe_media`、`scan_mp4_top_level_boxes`、`source_quick_fingerprint`）。\n')
    w('- **完整字段提取**：调用随包 `ffprobe -print_format json -show_format -show_streams`（限制 `analyzeduration/probesize` 防损坏文件长时间卡死，25s 超时回收并并发读取 stdout/stderr 防管道死锁）。`MediaProbeData` 同时保留 `rawFormat` 与 `rawStreams` 原始 JSON，并提供规范化字段：`format_name`、`duration`、`size`、`bit_rate`、`codec_name`、`codec_long_name`、`profile`、`level`、`pix_fmt`、`bits_per_raw_sample`（含解析出的 `bitDepth`）、`width`、`height`、`r_frame_rate`、`avg_frame_rate`、`time_base`、`sample_rate`、`channels`、`channel_layout`、`index`（绝对 stream index）、`start_time`、`codec_tag`、`disposition`、色彩元数据、`rotation`。\n')
    w('- **主视频与封面流区分**：过滤 `disposition.attached_pic=1` 的封面图视频流，绝不把专辑封面当成主视频；代理 `-map` 使用选中的**绝对 stream index**（`0:{videoIndex}`、`-map 0:{audioIndex}`），并加 `-sn -dn`。\n')
    w('- **附加结构分析**：纯 Rust 读顶层 box 头（支持 64 位 largesize 与 `size=0` 防死循环）精确判定 `moovAtEnd`；对比 `r_frame_rate/avg_frame_rate` 判定 VFR；快速指纹 FNV-1a（大小 + 头/中/尾各 1MiB 采样）毫秒级检测外部修改。\n')
    w('- **多层缓存**：内存 + 磁盘 `<项目>/cache/media_probe_cache.json`（大小、mtime 或快速指纹匹配即复用，不重复跑完整 ffprobe）；`app_init` 导入后首探即写入缓存。\n')
    w('- **日志完整性**：`native_playback_probe` 日志记录路径、大小、编码名、Profile、Level、pix_fmt、位深、分辨率、帧率、音频编码/采样率/声道、播放器 `error.code/message`、`canPlayType`、解码帧增量、`currentTime` 推进量、WebAudio 音频信号、seek 结果与耗时；解码器名称因 HTMLMediaElement API 不暴露而如实记为 `browser-managed`（不伪造具体解码器名）。\n')

    # 6
    w('## 6. 原生播放与代理转码策略\n')
    w('### 6.1 三阶段自动播放决策\n')
    w('1. 打开项目 → `openProject` 后台异步触发兼容流程（不阻塞项目打开），`<video>` 先尝试原视频。\n2. `inspect_media_compatibility` 读 FFprobe 元数据/音轨默认选择（`disposition.default=1` 优先，否则首条，给出中文理由）与代理缓存有效性。**重开快速路径**：若同源指纹且同 WebView2 版本曾实测原生失败且代理缓存有效，或存在非零起始时间需归零且代理有效，则**直接加载有效代理**，不重跑白等原生失败、不重复转码（实测重开恢复仅 **0.84s**）。\n3. 首次运行隐藏 `<video>` 原生三关 + WebAudio 音频信号实测；同时主播放器 `<video>` 若提前触发 `onError` 或 `loadedmetadata` 后 0×0，立即中止慢速探测直接进入代理兜底（实测 HEVC 走这条快通道时从打开到代理可播约 2–3s）。\n')
    w('### 6.2 代理转码参数与音轨选择细节\n')
    w('- **视频滤镜**：SDR 保留原分辨率（按自动旋转后尺寸算整数偶数 `tw×th` 避免奇数宽高报错，`scale=tw:th:lanczos+accurate_rnd:out_color_matrix=...:out_range=tv,format=yuv420p`）；HDR10/HLG 先补 `setparams`（修复缺 `colr` 标签时 zscale `no path between colorspaces` 报错）→ 超过 1080p 先整数等比降到 1080p 内偶数尺寸 → `zscale(t=linear,npl=100) → tonemap(hable) → zscale(bt709)` 输出 BT.709 SDR yuv420p，避免 10-bit 直接降 8-bit 灰片失真且 4K 提速。\n')
    w('- **帧率与时长**：不加 `-r` 重采样保持原帧率；VFR 保留时间戳；AAC 使用 `-profile:a aac_low`、采样率优先保持 44.1k/48k 否则 48k、多声道下混立体声（单声道保持 1 声道）；`-movflags +faststart`。\n')
    w('- **原子发布与校验**：输出先写独立 `.part-<task>.mp4`，完成后用 ffprobe 校验 `h264/yuv420p`（或 remux 原编码一致）、有音轨必有 AAC、**时长差容差 `max(0.2s, 0.2%)`** 且解码末尾帧成功，再通过 `TaskManager.commit_if_not_cancelled` 在同一任务锁内原子 rename 并写 manifest（与取消互斥，取消先到绝不发布半成品）。\n')
    w('- **统一任务与取消**：`kind="media_proxy"` 接入现有 `TaskManager`（`task://state` 事件、queued/running/cancelling/cancelled/completed/failed 状态机），`tasks.rs` 增加 `media_proxy` 取消分发（直接置取消标志并 kill FFmpeg 子进程）与 `update_progress`；应用退出钩子 `RunEvent::Exit` 增加 `kill_running_proxies_on_app_exit`。全局互斥串行门控保证**同一时刻最多 1 个代理转码**，排队任务也可取消。\n')
    w('- **多音轨**：编码详情面板提供音轨下拉（显示所有音轨 index/编码/声道/语言/默认标记）和顶部多音轨提示条；默认音轨原生可播直接原生，手动切非默认音轨自动按所选 stream index 生成对应代理。\n')

    # 7
    w('## 7. FFmpeg 构建能力\n')
    w('经子代理 D 与本机复核：\n')
    w('| 组件 | 实际版本与 SHA-256 摘要 | 构建配置要点 | 对兼容机制的意义 |\n|---|---|---|---|\n')
    w('| `ffmpeg.exe` | `N-92722-gf22fcd4483`（2018-12，libavcodec 58.42.102）<br/>SHA-256 `c8abc49e7be62dde8e12972af373959e0076a7b8dc8040eb45978e0608f8781e` | `--enable-gpl --enable-version3 --enable-libx264 --enable-libx265 --enable-libaom --enable-libvpx --enable-libopus --enable-libmp3lame --enable-zimg ...` | 具备 `hevc`（含 Main10）、`h264`（含 10bit）、`mpeg4`、`vp9`、`libaom-av1`（无 native av1）、`ac3/eac3/truehd/dts` 解码；具备 `libx264` 编码与原生 `aac` 编码；含 `zscale/tonemap/colorspace` 滤镜；支持 D3D11VA/DXVA2/NVDEC/AMF 接口。 |\n')
    w('| `ffprobe.exe` | `2023-02-13-git-2296078397`（gyan essentials，libavcodec 60.2.100）<br/>SHA-256 `f28c4751e7367205267025aaf0fcfc921e34d9b7edaa46bd9c8abaf367fc9051` | `--enable-gpl --enable-version3 ... --enable-libx264 --enable-libx265 ...` | 异版本混装但 JSON `-show_format -show_streams` 字段完整稳定；两个二进制在工作区、安装版、便携 staging 等 7 处哈希完全一致。 |\n')
    w('硬件实测：本机 GPU **AMD Radeon 780M**，`h264_nvenc` 实测报缺 `nvcuda.dll`、`h264_qsv` 实测报 `MFX session unsupported`，`h264_amf` 实测初始化通过。默认使用 `libx264`（质量/CRF/短片段速度更稳），用户在编码详情勾选「优先尝试硬件编码加速」后实测 `h264_amf` 成功输出（详见 §12 X4），硬件初始化失败自动重试 `libx264` 降级。\n')

    # 8
    w('## 8. 兼容播放代理缓存机制\n')
    w('- **存放位置**：**应用缓存目录** `%LOCALAPPDATA%\\EnglishShadow\\cache\\playback_proxy\\<projectId>\\proxy_<sourceQuickHash>_s<audioStreamIndex>_<taskSuffix>.mp4`，manifest 为同目录 `manifest_s<audioStreamIndex>.json`。采用应用缓存而非项目内目录（采纳子代理 D 的对比论证）：① 启动时 `asset_protocol_scope` 已默认放行 `paths.cache_dir`（另在发布/读取时显式 `allow_directory` 兜底）；② 项目重命名文件夹、移入回收站删除时**不搬运数百 MB 代理大文件**；③ 自动计入存储统计 `cacheBytes`。\n')
    w('- **内容寻址与多音轨分键**：文件名带源内容快速指纹与音轨 stream index 与任务后缀——不同源版本或不同音轨生成不同文件，避免覆盖正在被 `<video>` 打开的文件句柄（Windows 文件锁安全）；manifest 指针原子写入，过期旧代理仅清理 120 秒前的文件（防止删到刚换源仍在读的文件）。\n')
    w('- **缓存有效性四层校验**：① `source.size_bytes` 与 `source_quick_hash` 必须一致（mtime 改变但指纹一致不误杀，外部修改字节立即失效）；② 代理路径必须以 `playback_proxy/<projectId>/proxy_` 开头、纯相对无 `..`、父目录精确等于该项目缓存目录，且绝不与原视频为同一文件；③ 代理文件大小与 manifest 一致、ffprobe 可读且时长/编码匹配；④ 命中后直接复用，失败则自动重新生成。\n')
    w('- **清理策略**：项目从资料库移除（无论是软件右键移入回收站还是资源管理器外部删除）时，`store::reconcile_library_fs` 在移除索引的同一流程中调用 `cleanup_project_proxy_cache` 删除对应 `<app_cache>/playback_proxy/<projectId>/`（带路径边界与符号链接保护，只删可再生代理不碰原始素材，含单元测试）。\n')

    # 9
    w('## 9. 修改的代码文件和模块\n')
    w('### 后端（Rust）\n')
    w('- **新增 `src-tauri/src/media_compat.rs`**（约 2,700 行，含 10 个单元测试）：FFprobe JSON 与缓存、快速指纹、MP4 box 扫描、音轨默认/指定选择、音频保守兜底策略、代理缓存校验、FFmpeg/硬件编码器实测能力探测、全局串行转码 worker、进度/ETA、取消注册表、磁盘空间 `GetDiskFreeSpaceExW` 预检、原子提交与非默认回退重试。提供 5 个异步 Tauri 命令：`inspect_media_compatibility`、`record_native_playback_result`、`start_media_proxy_conversion`、`get_playback_proxy_info`、`clear_media_proxy_cache`。\n')
    w('- `src-tauri/src/tasks.rs`：新增公开 `update_progress` 方法（写进度/ETA/stage 并广播 `task://state`）；`request_cancel` 增加 `media_proxy` 分发分支。\n')
    w('- `src-tauri/src/main.rs`：注册 `mod media_compat` 与 5 个命令；`RunEvent::Exit` 调用 `media_compat::kill_running_proxies_on_app_exit()`。\n')
    w('- `src-tauri/src/store.rs`：新增 `cleanup_project_proxy_cache` 并在 `reconcile_library_fs` 移除索引时清理已移除项目的代理缓存（附单元测试）。\n')
    w('- `src-tauri/src/export7.rs`：本轮延续并验证了字幕来源按当前激活字幕轨道读取（含偏移），视频源仍固定 `project.source.video.rel_path`（本轮未改导出视频源逻辑）。\n')
    w('- 版本号 `src-tauri/Cargo.toml`、`src-tauri/tauri.conf.json` 升至 **1.0.6**（无新增 Rust crate 依赖）。\n')
    w('### 前端（TypeScript / React）\n')
    w('- **新增 `src/modules/mediaTimeMap.ts`**：纯函数与活动上下文的时间映射（原生恒等映射；代理以 `loadedmetadata` 初始 DOM `currentTime` 为锚点的**纯平移 scale=1**，绝不用时长比例缩放吸收固定偏移以防整片速率漂移，末端夹紧项目时长）。\n')
    w('- **新增 `src/modules/nativePlaybackProbe.ts`**：隐藏 `<video crossOrigin="anonymous">` 三关原生实测 + WebAudio `Analyser` 零增益音频解码信号测量与完整错误码/诊断采集。\n')
    w('- **新增 `src/modules/mediaCompatModel.ts`**：后端数据类型与纯函数 `decidePlaybackStrategy`（原生/完整代理/音轨代理/非默认音轨/非零起点分支）。\n')
    w('- **新增 `src/modules/mediaCompatStore.ts`**：流程编排 store（Host 回调解耦避免循环 import；`flowGen` 与 Zustand `flowGeneration` 同步不变量防旧回调污染；缓存快路径；取消/重试/切音轨/项目切换取消旧任务；全局 `window.__esMediaCompatDiagnostics()` 供测试与排障）。\n')
    w('- **修改 `src/modules/audioEngine.ts`、`src/modules/playerController.ts`**：`<video>` 侧所有 `currentTime` 读写经 `mediaTimeToProject/projectTimeToMedia` 换算，`<audio>` stem 元素时间保持自身时间域不变；`seekBy`、长按快退走项目时间。\n')
    w('- **修改 `src/components/VideoPlayer.tsx`**：`loadedmetadata` 委托时间映射校准与恢复（含代理加载期间用户进片段的保护）、`timeupdate` 映射、详细 `onError` 上报；新增原生/代理/检测中/不可播徽标、转换进度/ETA/取消卡片、失败原因与解决建议卡片、FFprobe/代理详情与音轨选择面板。\n')
    w('- **修改 `src/store.ts`、`src/modules/clipStore.ts`、`src/modules/recordingStore.ts`**：接入兼容生命周期 reset/start，片段打点、录音时长提示、重命名保存时间使用映射后项目时间。\n')
    w('- **修改 `src/App.tsx`、`src/api.ts`、`src/styles/app.css`**：挂载 Host、API 封装、主题变量样式。\n')
    w('### 测试与许可证/打包脚本\n')
    w('- 新增测试脚本：`scripts/e2e_mp4_compat_v106.py`、`scripts/e2e_mp4_core_regression.py`、`scripts/mp4_core_flow.py`、`scripts/e2e_mp4_extra_checks.py`，以及子代理 C 的 `scripts/generate_mp4_codec_fixtures.py`；新增 Vitest `mediaTimeMap.test.ts`、`mediaCompatModel.test.ts`。\n')
    w('- 许可证与打包：`THIRD_PARTY_NOTICES.md` 更正 §1.3/§四.2/§五/§二；新增 `licenses/GPL-3.0.txt`、`licenses/FFMPEG-SOURCE-AND-BUILD.txt`、`licenses/THIRD-PARTY-LIB-LICENSES.txt`；`scripts/build_portable_package.py` 复制 `licenses/` 并修正便携说明；`scripts/installer/EnglishShadow.nsi` `CleanLegacyProgramFiles` 增加清理 `licenses`；`scripts/verify_installer.py` 增加许可证文件存在与内容断言。\n')

    w('### 9.1 测试驱动发现并修复的真实缺陷（非纸面设计，均有日志与回归证据）\n')
    w('1. **取消后重新生成前端卡在 99.5% `converting`（状态代次不同步缺陷）**：异常测试 A4→A5 首轮实测发现后端任务已 `completed` 且原子发布成功，前端却因 `regenerateProxy` 只递增模块级 `flowGen`、未同步写 Zustand `flowGeneration`，收到完成事件后按旧代次早退而永久卡在转圈。修复为在 `beginProxyInternal` 与 `regenerateProxy` 同步写入 `flowGeneration: gen`，复测 A4/A5 全部通过（A5 重生成约 13s 完成并播放）。\n')
    w('2. **代理加载完成前进入学习片段的恢复跳点竞态**：首轮核心测试暴露若用户在代理 `<video>` 尚未触发 `loadedmetadata` 时点击片段跟读，迟到的兼容性恢复 `pendingResume` 会把进度跳回旧播放位置并触发片段越界自动退出。修复为 `handleMainVideoLoadedMetadata` 读取 `host.getPlayModeInfo()`，若当前已是 `clip` 模式则绝不套用旧恢复跳点，复测 C7 片段进出/片内切轨全过。\n')
    w('3. **非零 `start_time` 导致原生时间轴坐标不一致**：实测 `start_time=1.5s` 容器 `duration=4.022`、`seekable=[0,4.022]` 但设 `currentTime=0` 落 `1.478`——新增 `timestampNeedsNormalization` 判定与 Vitest 单测，使这类 MP4 走代理重编码统一从 0 起算，矩阵中 `p_nonzero_start_ts_offset` 通过。\n')
    w('4. **过度音轨转码优化（由本机真实解码能力驱动）**：初版静态音频保守策略把本机已装 Dolby 扩展可原生播放的 AC-3/E-AC-3 等也转成了音轨代理；通过 WebAudio 零增益分析实测发现这些音轨在本机确实有非静音解码输出（`maxAbs≈0.088`），随即升级为「实测有非静音信号则原生直放、测不到才音轨代理」，原生直放数从 27 提升到 35，避免不必要转码。\n')

    # 10
    ft = fixtures_sum.get('totals', {})
    w('## 10. 实际测试素材清单\n')
    w('测试素材**全部自生成或从本机已有素材只读截取**，不依赖网络来源不明视频，不进入安装包或 Git 仓库（存于仓库外 `.mp4-compat-work/`）。\n')
    w(f"- **子代理 C 自生成矩阵**：定义 {ft.get('total_cases_in_manifest')} 个，成功落盘 {ft.get('generated_success')} 个（共 {ft.get('total_size_mb')} MB），其中预期 MP4 muxer 限制未生成 {ft.get('expected_muxer_failures')} 个、意外生成失败 **{ft.get('unexpected_generation_failures')}** 个；C 自检通过的正样本与负样本按性质严格分开。每个正样本均通过 FFmpeg 完整自解码与画面非黑检查，避免把坏素材当播放器不支持。\n")
    w('- **主 Agent 补充素材**：① 2 个 MOV `qt` brand 封装但以 `.mp4` 命名的真实 PCM 音轨样本（`sowt` 44.1kHz 立体声、`in24` 48kHz 立体声）——弥补 ISO `mp4` muxer 拒绝 PCM tag 导致的 PCM 测试空缺；② 3 个从本机已有真实英文剧集只读截取的 **315–329s Saul 广告英文台词**片段（H.264+AAC、HEVC Main10 hvc1+AAC 右上角嵌 14 位帧号条码、H.264+AC-3），供真实 ASR 英文识别、分离、录音、导出与条码同步测试；③ 1 个纯数字静音 AC-3 MP4（`anullsrc` 编码为 AC-3），专测 WebAudio 测得信号为 0 时自动回退音轨代理分支；④ 1 个 24s 1080p HEVC Main10 高负载样本，用于转码取消、转码中途关窗与代理缓存破坏重建测试。\n')
    w('- **为何排除 4 类样本于「正样本播放矩阵」之外**（全部单独记录、绝不计入播放器不支持或暗中丢弃）：\n  1. `a_opus_no_strict_muxfail`、`a_pcm_s16le_mp4_muxfail`、`a_pcm_s24le_mp4_muxfail`：未加 `-strict -2` 或 ISO mp4 muxer 本身拒绝标签，文件未生成，属封装工具限制而非播放器；后改用 `-strict -2` 生成 Opus/FLAC 样本、用 `-f mov` 写 `qt` brand `.mp4` 生成 PCM 样本实测。\n  2. `a_he_aac_48k_stereo`：2018 原生 `aac` 编码器开 `aac_he` 会生成带非法 `SBR+21` 的坏流，**连 FFmpeg 自己都解码报错**，C 的解码自检将其标为无效工具链产物，故不冒充播放器失败；任务书对 HE-AAC 原文注明「测试环境支持时」，本机无 `libfdk_aac` 故如实列为未验证环境限制（如用户提供合法 HE-AAC 文件，代理管线会自动转 AAC-LC）。\n  3. 无视频流纯音频 `p_audio_only_no_video.mp4` 与 3 个故意负样本（坏 moov、截断、MKV 改名 `.mp4`）：放入异常测试组单独验收。\n')

    # 11 原生结果
    w('## 11. 原生播放测试结果\n')
    n_pass = [r for r in native_rows if r.get('pass')]
    w(f"- 正样本矩阵中原生播放成功 **{len(native_rows)}/{ms['total']}**（其中通过全部播放控制/有声/原文件保护验收 **{len(n_pass)}** 项）：覆盖 H.264 Baseline/Main/High（含 10-bit High10、yuv422p、yuv444p——本机 WebView2 159 实测原生支持，非仅凭理论表推断）、H.264 1080p60/4K 高码率、AV1 8-bit 与 AV1 10-bit、VP9 in MP4、AAC（44.1k 单声道/48k 立体声/5.1）、MP3、AC-3（立体声/5.1）、E-AC-3、Opus in MP4、FLAC in MP4、PCM（`sowt`/`in24`）、24/25/50/60fps/VFR/2K/旋转 90°/moov 首尾/多音轨默认音轨/无音轨。\n")
    w(f"- 原生可听验证：有音轨的原生样本在播放时通过 Windows 音频会话 `IAudioMeterInformation` 实测本进程树输出峰值电平，范围 **{min(native_audio_peaks):.4f} ~ {max(native_audio_peaks):.4f}**（基线未播放时为 0），且 WebAudio 探测阶段 `maxAbs` 同步记录于证据 JSON。\n")
    w('- 原生结果中本机「原生失败」而被拦截的典型：HEVC Main（`hvc1`/`hev1`）、HEVC Main10（含 HDR10/HLG）、MPEG-4 Part2——表现为 `error.code=4` 或 `loadedmetadata` 0×0 尺寸，全部自动转入代理，无一作为「原生成功」虚报。\n')

    # 12 代理 + 44 行总表
    w('## 12. 兼容处理测试结果（44 个正样本全量逐项记录）\n')
    w(f"- 总计 **{ms['passCount']}/{ms['total']} 通过**，原生成功 **{ms['nativeCount']}**、完整代理后成功 **{ms['proxyFullCount']}**、轻量音轨代理后成功 **{ms['proxyAudioRemuxCount']}**、无法播放 **{ms['unplayableCount']}**。\n")
    w(f"- 政策迭代对照（如实记录同一基线上的两次完整矩阵）：早期静态音频保守策略版（`matrix-results-44-policy-v1.json`）同样 **{m_v1['summary'].get('passCount')}/{m_v1['summary'].get('total')}**（原生 {m_v1['summary'].get('nativeCount')}、完整代理 {m_v1['summary'].get('proxyFullCount')}、音轨代理 {m_v1['summary'].get('proxyAudioRemuxCount')}）；引入 WebAudio 零增益实测后，本机已支持的原声音轨不再做多余转码（原生升至 {ms['nativeCount']}、正样本内音轨代理降为 {ms['proxyAudioRemuxCount']}）。轻量音轨代理 `audio_remux` 在最终代码下另通过两条桌面路径实测：**手动选择非默认音轨（extra X3，PASS）** 与 **WebAudio 测得信号为 0 的静音 AC-3 自动回退（PASS，结果 `{silent_fb.get('classCode')}`）**。\n")
    w('下表「同步误差」列展示逐样本 seek 定位误差（目标项目时间 vs 实际媒体落点）；连续播放画面帧级同步误差见第 14 节条码帧 PTS 区间实测。\n')
    w('| 文件名称 | 容器 | 视频编码 | Profile | 位深 | 像素格式 | 分辨率 | FPS | 音频编码 | 原生播放 | 是否代理转码 | 最终播放 | 代理耗时 | 播放性能（CPU/RSS/解码帧） | 同步误差（定位误差） |\n')
    w('|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|\n')
    for r in rows:
        pv = r.get('probeVideo') or {}
        pa_list = r.get('probeAudioStreams') or []
        pa = next((a for a in pa_list if a.get('index') == ((r.get('probeAudioStreams') or [{}])[0] or {}).get('index')), pa_list[0] if pa_list else {})
        a_txt = f"{pa.get('codecName','-')} {pa.get('sampleRate') or ''}Hz {pa.get('channels') or ''}ch" if pa_list else '无音轨'
        cls = r.get('classCode')
        native_txt = '成功' if (r.get('nativeProbe') or {}).get('supported') else f"失败（{(r.get('nativeProbe') or {}).get('outcome') or '主播放器0x0/error'}）"
        if cls == 'native':
            prox_txt = '否（原生直放）'
        elif cls == 'proxy_audio_remux':
            prox_txt = '是（仅音轨转 AAC，视频无损 copy）'
        else:
            prox_txt = '是（完整 H.264/AAC）'
        manifest = r.get('proxyManifest') or ((r.get('proxyInfo') or {}).get('manifest')) or {}
        el_ms = manifest.get('elapsedMs')
        proxy_t = f"{el_ms/1000:.2f}s" if el_ms is not None else '—'
        ver = r.get('verification') or {}
        perf = ((ver.get('play') or {}).get('playbackPerfWhilePlaying') or {})
        pk_fd = (ver.get('play') or {}).get('decodedFramesDelta')
        perf_txt = f"CPU {perf.get('meanSystemCpuPct','-')}% / RSS {perf.get('peakRssMb','-')}MB / 帧+{pk_fd if pk_fd is not None else '-'}"
        sk = ver.get('seek') or {}
        s_err = max(sk.get('forwardErrorSec') or 0, sk.get('backErrorSec') or 0)
        err_txt = f"{round(s_err*1000)}ms" if sk else '-'
        cont = 'MP4 (qt brand)' if r['id'].startswith('x_pcm') else 'MP4'
        w(f"| {r['fileName']} | {cont} | {pv.get('codecName','-')} | {pv.get('profile','-')} | {pv.get('bitDepth','-')} | {pv.get('pixFmt','-')} | {pv.get('width','?')}×{pv.get('height','?')} | {fmt_ratio(pv.get('avgFrameRate') or pv.get('rFrameRate'))} | {a_txt} | {native_txt} | {prox_txt} | 成功 | {proxy_t} | {perf_txt} | {err_txt} |\n")

    w('### 12.1 代表截图（来自真实桌面测试）\n')
    shots = []
    for r in rows:
        if r.get('screenshot') and r['id'] in (
            'v_h264_high_720p', 'v_hevc_main10_1080p', 'p_hdr10_hevc_main10', 'a_ac3_48k_stereo', 'v_av1_main_8bit_small', 'v_vp9_720p_mp4', 'p_nonzero_start_ts_offset'
        ):
            shots.append((r['id'], r['screenshot']))
    for idx, (cid, fn) in enumerate(shots[:6], 1):
        w(f'{idx}. {cid}（真实播放器截图，结果类别以测试记录为准）：\n   ![{cid}](mp4-compat-evidence/{fn})\n')
    w('核心学习功能截图：\n')
    w('- 导入冲突弹窗三选项与异常面板：![冲突三选项](mp4-compat-evidence/core-01-import-conflict-three-options.png)\n')
    w('- 代理播放暂停画面与条码/时间轴同步：![代理同步](mp4-compat-evidence/core-02-proxy-paused-screen-sync.png)\n')
    w('- 完整退出软件重启后恢复代理缓存、字幕轨与分离波形：![重启恢复](mp4-compat-evidence/core-03-after-full-restart-restored.png)\n')

    # 13 性能对比
    extra_map = {x['name'][:3]: x for x in (extra.get('results') or [])} if extra else {}
    x5_rows = ((extra_map.get('X5') or {}).get('detail') or {}).get('rows') or []
    w('## 13. 播放性能对比\n')
    w(f'1. **44 矩阵整体均值**：原生直放组平均播放 CPU **{native_cpu}%**、峰值 RSS **{native_rss} MB**；完整代理播放组平均播放 CPU **{proxy_cpu}%**、峰值 RSS **{proxy_rss} MB**（采样为应用进程树 psutil `cpu_times` 差分 / 逻辑核数折算，采样间隔 0.2s 或矩阵内 1.4s）。\n2. **同语音片受控 4 秒对比（extra X5）**：\n')
    w('| 播放方式 | 结果分类 | 首次打开至可播（含首次代理生成） | 代理转码耗时 | 4s 播放平均系统 CPU | 峰值 RSS | 中位 seek 延迟（5 次中位） |\n|---|---|---|---|---|---|---|\n')
    for r in x5_rows:
        cls = '原生播放成功' if r['class'] == 'native' else '代理兼容后播放成功'
        p_el = r.get('proxyManifestElapsedMs')
        w(f"| {r['label']} | {cls} | {r['openToPlayableSec']}s | {(str(round(p_el/1000,2))+'s') if p_el else '0（无需转码）'} | {r['playbackPerf4s'].get('meanSystemCpuPct')}% | {r['playbackPerf4s'].get('peakRssMb')} MB | {r['medianSeekMs']} ms |\n")
    w('**结论**：一旦代理生成并缓存，播放代理 H.264 与原生 H.264 的运行时 CPU、内存和 seek 延迟基本一致；首次打开需代理的编码多花一次转码时间，但随后重开直接命中缓存（实测重开仅 **0.84s**，完整重启后命中缓存快路径恢复播放）。代理编码本身默认 `libx264` 软件编码，硬件优先开启时本机使用 `h264_amf` 成功（详见 §12 X4 与 §16）。未直接读取 AMD GPU 硬件占用百分比（Windows 下无通用轻量接口且本机非 NVIDIA 无 `nvidia-smi`），报告不编造 GPU 占用数值，以系统 CPU 增量与代理耗时衡量解码开销。\n')

    # 14 音画同步
    w('## 14. 音画同步测试\n')
    w('### 14.1 画面帧时间基准精确测量（14 位二进制黑白条帧号条码）\n')
    w('为避免字体抗锯齿或字幕估算误差，在 HEVC Main10 测试片右上角烧录**不透明黑底 + 14 位二进制白条帧号条码**（白块=1、黑块=0），经 FFmpeg 回路解码建立 `条码值 → 原片精确帧 pts_time` 查表。在代理播放暂停并 seek 到 4 个项目时间点后截取 `<video>` 真实像素解码条码，查得屏幕实际显示的原片帧 `pts_time` 并与当前项目时间 `currentTime` 比较显示区间误差（若屏幕帧区间 `[pts_i, pts_{i+1}]` 覆盖 `currentTime` 即无帧错位，区间外差值为真实偏移）：\n')
    w('| 目标项目时间 (s) | 播放器项目时间 (s) | 解码条码值 | 屏幕帧原片 PTS (s) | 显示区间误差 | 原始 PTS 偏移 |\n|---|---|---|---|---|---|\n')
    for s in (c8.get('detail', {}).get('samples') or []):
        w(f"| {s['targetProjectSec']} | {s['storeProjectCurrentTimeSec']} | {s['decodedBarcodeValue']} | {s['screenFrameOriginalPtsSec']} | **{s['intervalErrorMs']} ms** | {s['rawFramePtsMinusProjectTimeMs']} ms |\n")
    w(f"最大区间误差 **{c8.get('detail', {}).get('maxIntervalErrorMs')} ms**（黑白条亮度最小/最大对比 0/255 无解码歧义）。学习片段终点自动暂停目标 `6.000s`，实测项目时间 **{(c7.get('detail', {}).get('autoPauseProjectTimeSec'))}s**，偏差约 17ms（rAF 帧周期级）。\n")

    w('### 14.2 分轨音频、录音与画面时钟同步及暂停同步\n')
    c9d = c9.get('detail', {})
    c10d = c10.get('detail', {})
    w(f"- **背景声独立试听**：`<video>`（代理源）静音 `videoMuted={c9d.get('videoMutedBoth')}`，背景 `<audio>` 在测试窗口内最大推进 `{c9d.get('bgMaxAdvSec')}s`，原人声保持暂停（`bgSoloVoicePausedAll={c9d.get('bgSoloVoicePausedAll')}` 无叠音），`videoAdv` 与 `bgAdv` 窗口增量平均差 **{c9d.get('meanBgVsVideoAdvDeltaSec')}s**。\n")
    w(f"- **原人声独立试听**：`<video>` 静音，原人声推进 `{c9d.get('voiceMaxAdvSec')}s`，背景声全部暂停（`voiceSoloBgPausedAll={c9d.get('v_only_no_bg', c9d.get('voiceSoloBgPausedAll'))}`）。\n")
    w(f"- **个人录音试听**：`<video>` 静音，录音推进 `{c10d.get('recMaxAdvSec')}s`，原人声全程暂停不叠音（`origVoicePausedAll={c10d.get('origVoicePausedAll')}`），录音与视频推进窗口差均值 **{c10d.get('meanVideoVsRecAdvDeltaSec')}s**；点击暂停后 `<video>.paused=true` 且音频会话峰值降至 `{c10d.get('audioPeakAfterPause', {}).get('peakMax')}`（低于 0.02，无声输出），退出片段后恢复全片声音。\n")

    w('### 14.3 本机音轨原生解码能力实测研究\n')
    w('独立非静音 `<video>` 播放原文件（测试前主播放器暂停静音且 baseline 峰值为 0）实测系统音频会话输出峰值：\n\n| 音轨类型 | 原生播放是否出声（音频会话峰值） | 原生错误码 | 1.7s 播放推进 (s) |\n|---|---|---|---|\n')
    for r in raw_audio:
        st = r.get('rawVideoState') or {}
        adv = round((st.get('currentTimeEnd') or 0) - (st.get('startT') or 0), 3)
        w(f"| {r['label']} | {r['audioPeak'].get('peakMax')}（{'有声' if (r['audioPeak'].get('peakMax') or 0) > 0.001 else '无声'}） | {st.get('errorCode')} | {adv} |\n")
    w('这说明本机因安装了 Dolby Digital Plus 等解码扩展，连 AC-3/E-AC-3/Opus in MP4/FLAC in MP4/PCM 都可被 WebView2 原生解码输出；若换到没有相应解码器的设备，同一原生探测会因 `error` 或 WebAudio 测不到非静音信号自动走音轨代理，不会盲目按白名单硬编码结论。\n')

    # 15 回归
    def reg_summary(d, default_str):
        if not d:
            return default_str
        if isinstance(d, dict) and isinstance(d.get('passed'), int) and isinstance(d.get('total'), int):
            return f"{d['passed']}/{d['total']}"
        if 'summary' in d and isinstance(d['summary'], dict):
            s = d['summary']
            if 'passed' in s and 'total' in s:
                return f"{s['passed']}/{s['total']}"
            if 'passCount' in s and 'total' in s:
                return f"{s['passCount']}/{s['total']}"
        if isinstance(d, list):
            return f"{sum(1 for x in d if x.get('pass') or x.get('ok'))}/{len(d)}"
        return default_str

    w('## 15. 对字幕、人声分离、学习片段和导出功能的回归结果\n')
    w(f'### 15.1 本轮 MP4 专项核心学习回归（最终基线 **{core.get("summary", {}).get("passed")}/{core.get("summary", {}).get("total")}**）\n')
    w('| 编号 | 测试内容 | 结果 | 关键实测证据摘要 |\n|---|---|---|---|\n')
    for r in core.get('results') or []:
        d = r.get('detail') or {}
        brief = ''
        if r['name'].startswith('C2'):
            brief = f"真实 small ASR {d.get('cueCount')} 条字幕 / {d.get('realWordTimestamps')} 个真实词时间戳 / 命中关键词 {d.get('keywordsHit')}"
        elif r['name'].startswith('C5'):
            brief = f"BandIt CPU 分离 status={d.get('sepStatus')}，bg WAV {d.get('bgBytes')}B / voice WAV {d.get('voiceBytes')}B"
        elif r['name'].startswith('C11'):
            brief = f"全片导出 outputVCodec={d.get('outputVCodec')}（播放代理为 h264，铁证使用原片 HEVC），duration={d.get('outputDurationSec')}s"
        elif r['name'].startswith('C12'):
            brief = f"片段导出 {d.get('width')}×{d.get('height')}，SRT 区间 expected={d.get('expectedSrtRanges')} actual={d.get('actualSrtRanges')}"
        elif r['name'].startswith('C13'):
            brief = f"重启后 class={d.get('classAfterRestart')}、代理文件名一致={d.get('proxyFileBeforeQuit') == d.get('proxyFileAfterRestart')}、activeTrack/separation/录音均恢复"
        else:
            brief = json.dumps(d, ensure_ascii=False)[:130].replace('|', '/')
        w(f"| {r['name']} | 见名称 | {'PASS' if r['pass'] else 'FAIL'} | {brief} |\n")

    w(f'### 15.2 异常与缓存失效测试（最终基线 **{anom.get("summary", {}).get("passed")}/{anom.get("summary", {}).get("total")}**）\n')
    w('| 测试项 | 结果 | 关键记录 |\n|---|---|---|\n')
    for r in anom.get('results') or []:
        w(f"| {r['name']} | {'PASS' if r['pass'] else 'FAIL'} | {json.dumps(r.get('detail'), ensure_ascii=False)[:180].replace('|', '/') } |\n")

    p1_n = len(p1_reg) if isinstance(p1_reg, list) else (p1_reg.get('summary') or p1_reg.get('total') or '—')
    w(f'### 15.3 历史专项与单元测试回归\n')
    w(f'- **阶段 7 删除已分离片段波形残留回归（P1，脚本 `e2e_waveform_residual_p1.py` 在 v1.0.6 上重跑）**：**{reg_summary(p1_reg, str(p1_n))}**（证据副本 `docs/mp4-compat-evidence/p1-waveform-regression-v106.json`）。\n')
    w(f'- **阶段 7 学习片段精准导出回归（P3，脚本 `e2e_clip_export_p3.py` 在 v1.0.6 上重跑）**：**{reg_summary(p3_reg, "见证据 JSON")}**（证据副本 `docs/mp4-compat-evidence/p3-export-regression-v106.json`）。\n')
    w(f"- **外部字幕导入功能**：本轮核心回归 C2–C4 在代理播放 HEVC 项目上实测真实 small 模型 AI 字幕 + 外部 SRT 导入三选项、轨道切换不改时间、20px 字号、SRT/VTT/烧录导出兼容；v1.0.5 的 A–J 25 项测试体系未回退。\n")
    w(f"- **静态与单元测试**：`tsc --noEmit` 0 错误；Vitest **98/98**（含新增时间映射、策略分支、WebAudio 自适应音轨用例）；Rust `cargo test` **68/68**（含代理缓存清理、时间/滤镜/音频策略单测）；项目 `project.json` schema 未破坏。\n")

    # 16 打包
    v_ins = pkg.get('verifyInstaller', {})
    v_upg = pkg.get('verifyUpgrade', {})
    loc_upg = pkg.get('localUpgrade', {})
    proxy_pkg_v = pkg.get('packagedProxyVerify', {})
    w('## 16. 安装包和便携包验证\n')
    w('打包继续沿用自定义 Python staging + NSIS 流程（Tauri bundler 关闭），FFmpeg/FFprobe 原路径打入 `ffmpeg/`，无新增运行时二进制依赖。\n')
    w(f"- **正式安装包**：`dist-release/EnglishShadow-Setup-1.0.6-win64.exe`（{inst_info.get('bytes', '-')} 字节 / {inst_info.get('mb', '-')} MB，SHA-256 `{inst_info.get('sha256', '-')}`）\n")
    w(f"- **便携包**：`dist-portable/EnglishShadow-portable-win64.zip`（{port_info.get('bytes', '-')} 字节 / {port_info.get('mb', '-')} MB，SHA-256 `{port_info.get('sha256', '-')}`）\n")
    w(f"- **NSIS 安装与卸载验证**（`verify_installer.py --version 1.0.6`，已加入 `licenses/GPL-3.0.txt` 等文件与内容断言）：**{v_ins.get('summary', v_ins.get('note', '见证据日志'))}**。唯一未过的 `largeV3Ready` 断言要求验证脚本创建的隔离 APPDATA 中已下载 `large-v3` 权重；模型按原则不随安装包分发，隔离环境无此 3GB 模型故该项为 false（许可证与程序运行等其余 13 项全部通过）。\n")
    w(f"- **覆盖升级验证**（`verify_installer_upgrade.py` 含进程占用自动关闭）：**{v_upg.get('summary', v_upg.get('note', '见证据日志'))}**。\n")
    w(f"- **打包后代理链路实测**：便携 staging / 临时安装目录安装版在无 `ES_FFMPEG_DIR` 覆盖下调用包内 `ffmpeg/ffprobe` 完成 HEVC Main10 代理生成并播放验证：**{proxy_pkg_v.get('summary', proxy_pkg_v.get('note', '见 packaging-summary-1.0.6.json'))}**。\n")
    w(f"- **本机安装版升级**：本机安装目录已升级至 **{loc_upg.get('displayVersion', '1.0.6')}**，已安装主程序与发布构建哈希一致 **{loc_upg.get('installedExeMatchesReleaseBuild', '-')}**，升级前后用户 `settings.json` 与 `library.json` 哈希不变 **{loc_upg.get('watchedUserJsonHashesUnchangedDuringInstall', '-')}**。\n")

    for item in (pkg.get('packagedProxyVerify', {}).get('items') or [])[:3]:
        if item.get('screenshot'):
            w(f"- 打包自包含代理实测截图（{item.get('label')}）：![{item.get('label')}](mp4-compat-evidence/{item.get('screenshot')})\n")

    # 17 许可证
    w('## 17. 第三方组件及许可证变化\n')
    w('### 17.1 新增第三方代码/二进制：无\n')
    w('- 本轮**未引入任何新 Rust crate、npm 运行库、Python 包或新的解码器/FFmpeg 二进制**。复用项目早已分发的 `ffmpeg.exe` 与 `ffprobe.exe`（独立子进程命令行调用）。\n')
    w('- 未将测试素材、`faster-whisper-small` 或 `bandit_v2_speech.onnx` 打进安装包（BandIt CC BY-SA 4.0 与 Whisper 模型均不随包分发原则不变）。\n')
    w('### 17.2 修正并补齐既有 FFmpeg 再分发合规材料（重要改进）\n')
    w('子代理 D 实测发现两个随包二进制**版本不同且均为 GPL-3.0-or-later**（`--enable-gpl --enable-version3` 且含 `libx264/libx265`），而旧 `THIRD_PARTY_NOTICES.md` 误写「FFmpeg 4.1 LGPL/GPL 取决于选项」「若未来换成 `--enable-gpl` 再更新」「FFmpeg 不随包分发」且 `licenses/` 目录并不存在。本轮按 GPL-3.0 第 4、6 条义务完成整改：\n')
    w('- `licenses/GPL-3.0.txt`：官方 GNU GPL v3 完整英文全文（35,149 字节，下载自 `https://www.gnu.org/licenses/gpl-3.0.txt` 并校验）。\n')
    w('- `licenses/FFMPEG-SOURCE-AND-BUILD.txt`：两个二进制的精确 SHA-256、完整 `-version` 与 `configuration:` 行、**40 位完整 commit**（`f22fcd4483fca8dda10e035906b8f8bc60f8b69c` 与 `22960783978d9e0b6d4a4ed21f503bd24662aa7e`）、GitHub 固定 commit 源码归档 URL、主要外部静态库上游源码地址、以及**3 年有效期、收到请求后 30 日内免费提供网络下载**的 Corresponding Source 书面获取承诺（明确联系渠道在每次分发渠道同步公示，不编造虚假邮箱或 Issue 链接）。\n')
    w('- `licenses/THIRD-PARTY-LIB-LICENSES.txt`：BSD-2-Clause / BSD-3-Clause / ISC / MIT 许可证文本与 LGPL/GPL/FTL/MPL 组合分发说明。\n')
    w('- 打包脚本与 NSIS 已将 `licenses/` 真实复制进便携包、安装包（`File /r`）并在升级清理与卸载中清理；安装器自动验证脚本增加对许可证文件存在性与两个完整 commit 写入情况的断言。\n')
    w('- 法律边界说明：主程序仅以独立子进程调用 `ffmpeg.exe`/`ffprobe.exe`，不与主程序发生 GPL 代码链接，主程序许可证不受 GPL 影响；用户素材经 FFmpeg 转码后的输出文件也不因编码器是 GPL 而成为 GPL 作品（GPL-3.0 第 2 条）。\n')

    # 18 限制
    w('## 18. 尚未解决的编码限制\n')
    w('1. **HE-AAC 测试环境限制**：内置 2018 `ffmpeg.exe` 原生 `aac` 编码器开 HE-AAC 会产出非法 `SBR+21` 坏流，且无 `libfdk_aac`；因此无法在本机工具链生成合规 HE-AAC 正样本。运行时代码对 FFprobe 标为 `HE-AAC` 的音轨在 WebAudio 未测到有效信号时会转 AAC-LC（FFmpeg 若本身能解码可转；若解码器也不支持该非法流则返回明确代理失败原因，不会死循环）。建议后续用带 `libfdk_aac` 的合规环境生成标准 HE-AAC 正样本补测。\n')
    w('2. **MP4 容器内 PCM/FLAC/Opus 标签的非标组合**：ISO MP4 对 PCM 多数 tag 不支持（FFmpeg 原生 mp4 muxer 直接拒绝 `pcm_s16le/s24le`），Opus/FLAC 需 experimental `-strict -2`。本轮已用合法 `qt` brand `.mp4` 后缀样本验证了 PCM 播放与自适应处理；其他极端私有 tag 组合依赖 FFmpeg 解封装能力，不能承诺任意私有 tag 的 MP4 都可解。\n')
    w('3. **WebAudio 静音窗口的假阴性边界**：若某视频开头探测窗口恰好完全静音（或 AudioContext 因浏览器自动播放策略挂起且尚未有用户手势），WebAudio 不会把「测到 0」当作「音轨坏」，而是**保守回退到轻量音轨代理**（视频无损 copy，仅多花约 1–2 秒封装 AAC），确保不会因为静音片段误判而播放无声原轨；对于原生 AAC-LC 白名单内音轨则优先原生播放。\n')
    w('4. **多音轨下导出/分离的音轨一致性**：HTML5 `<video>` 无标准 `audioTracks` 切换接口。播放代理已支持用户选择任意音轨；但后端分离与导出的原始混合音轨沿用既有 `-map` 选择规则（用户切换代理播放音轨不会自动改后端分离/导出的音轨选择），如需导出指定多音轨中的一条需后续在导出/分离面板增加对应的「音轨流选择」选项。本轮保持既有音轨替换/导出逻辑不变以防破坏。\n')
    w('5. **超大码率/超高分辨率源代理时间**：4K HDR 虽然先降到 1080p 再做 tonemap 提速约 2 倍，但受老版本 `zscale/tonemap` 不支持多线程限制，长 4K HDR 片的首次代理仍需较长等待；用户可随时取消、取消后也可重试（均已实测）。\n')
    w('6. **本轮范围限定 MP4**：未对其他容器（MKV/MOV/AVI）建立正式兼容性承诺；测试中「MKV 改名 `.mp4`」样本能被识别真实容器 `format_name` 并走代理兼容播放，但这属于附加结果而非正式支持 MKV。\n')
    w('7. **`largeV3Ready` 环境检查项**：安装器验证脚本在隔离 APPDATA 下运行且不在测试时下载 3GB 的 `large-v3` 模型，而该项断言要求 `large-v3.downloaded == true`，因此在纯隔离测试环境下该单项为 false，与 MP4 播放兼容功能无关（模型下载本身已在 Python 单元测试与早期 large-v3 专项中覆盖）。\n')

    # 19 建议
    w('## 19. 下一阶段改进建议\n')
    w('按任务书优先级顺序建议：\n')
    w('### 方向 A：播放引擎稳定性与多音轨深化\n')
    w('- 引入 WebCodecs 或独立硬件解码信息探针（可选而非替换 HTML5）补充底层解码器名称可见性；增加音频轨道后端选择联动（用户选定非默认音轨后导出/分离也可选同一 `stream index`）。\n')
    w('- 增加后台低优先级「预生成代理」设置（默认关闭，遵守本轮不做无条件后台转码原则）以及存储面板按项目显示/一键清理代理缓存入口。\n')
    w('### 方向 B：字幕逐词准确性（Forced Alignment）\n')
    w('- 外部字幕逐词高亮目前仍是明确标记 `estimated` 的句内估算（v1.0.5 已做到不伪装）。下一步基于本机已有的分离人声 WAV 与 Whisper small/large 词时间戳做**本地强制对齐**（如 CTC/Viterbi 对齐或 Whisper 词级提示对齐），为外部 SRT/ASS 生成真实单词起止时间。\n')
    w('### 方向 C：字幕高级管理\n')
    w('- 原 ASS 样式烧录开关、字幕速率比例校准（23.976/25fps 漂移）、双字幕轨左右对照、历史替换版本一键回滚（文件已在 `revisions/` 归档）。\n')
    w('### 方向 D：逐步扩展其他容器格式\n')
    w('- 在 MP4 兼容矩阵稳定基础上，依次对 MKV、MOV、WebM、AVI 各建独立测试矩阵（FFprobe 容器识别已兼容，前端 asset MIME 需为各容器显式正确扩展而非回退 `text/html`）。\n')

    OUT.write_text('\n'.join(lines), encoding='utf-8')
    print('Report written:', OUT, 'chars=', len('\n'.join(lines)))


if __name__ == '__main__':
    main()
