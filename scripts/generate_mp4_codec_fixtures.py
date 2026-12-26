#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""English Shadow MP4 多编码兼容性与媒体播放引擎测试素材生成与自检脚本。

特点：
- 版权干净：全部画面来自 testsrc2 / smptebars lavfi 源 + drawtext 烧录用例 ID、帧号、时间码；
  音频来自 sine / aevalsrc 多频正弦信号，无外部版权素材。
- 生成失败与播放器不支持严格分离：素材生成失败只记录 ffmpeg 返回码、muxer/encoder stderr 与分类原因；
  生成成功后独立执行 ffprobe 结构化解析、FFmpeg 全片解码自检、非黑帧/帧推进抽帧自检、音量检测。
- 预期内失败显式标注 intent（expected_muxer_failure / negative_corrupt / negative_container），
  不把「故意验证 MP4 muxer 封装限制的用例」或「故意损坏的负样本」混入意外失败统计。
- 默认输出到仓库外 .mp4-compat-work/fixtures/，不污染 Git 工作区。

用法示例：
  python scripts/generate_mp4_codec_fixtures.py
  python scripts/generate_mp4_codec_fixtures.py --group video --only v_h264_baseline_720p,v_hevc_main_720p_hvc1
  python scripts/generate_mp4_codec_fixtures.py --force --manifest <out>/manifest.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import statistics
import struct
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = WORKSPACE_ROOT / ".mp4-compat-work" / "fixtures"
DEFAULT_TOOLCHAIN_FFMPEG = WORKSPACE_ROOT / ".toolchain" / "ffmpeg" / "ffmpeg.exe"
DEFAULT_TOOLCHAIN_FFPROBE = WORKSPACE_ROOT / ".toolchain" / "ffmpeg" / "ffprobe.exe"
DEFAULT_SUMMARY_JSON = REPO_ROOT / "docs" / "mp4-compat-research" / "fixtures-manifest-summary.json"
FONT_FILE = r"C\:/Windows/Fonts/arial.ttf"

GROUPS = ("video", "audio", "props")
_DEFAULT_AUDIO = object()  # 区分「未指定音频（用默认 AAC）」与「显式 audio=None（-an 无音轨）」


# ---------------------------------------------------------------------------
# 用例定义
# ---------------------------------------------------------------------------

def aac_track(freq=440.0, sr=48000, ch=2, bitrate="160k", profile="aac_low", disposition=None, lang=None):
    t = {
        "kind": "sine",
        "freq": freq,
        "sample_rate": sr,
        "channels": ch,
        "args": ["-c:a", "aac", "-profile:a", profile, "-b:a", bitrate],
    }
    if ch == 2 and freq == 440.0:
        t["kind"] = "dual_sine"  # L=440Hz, R=880Hz 便于声道映射验证
    if disposition is not None:
        t["disposition"] = disposition
    if lang:
        t["lang"] = lang
    return t


def h264_args(profile="high", pix_fmt="yuv420p", preset="veryfast", crf=20, extra=None, use_crf=True):
    args = ["-c:v", "libx264", "-preset", preset, "-pix_fmt", pix_fmt]
    if use_crf:
        args += ["-crf", str(crf)]
    if profile:
        args += ["-profile:v", profile]
    if extra:
        args += extra
    return args


def hevc_args(pix_fmt="yuv420p", preset="ultrafast", crf=26, tag="hvc1", extra=None):
    args = ["-c:v", "libx265", "-preset", preset, "-crf", str(crf), "-pix_fmt", pix_fmt, "-tag:v", tag]
    if extra:
        args += extra
    return args


def build_cases() -> list[dict]:
    cases: list[dict] = []

    def add(cid, group, title, width=1280, height=720, fps=30, duration=5.0,
            v_args=None, pix_fmt="yuv420p", audio=_DEFAULT_AUDIO, extra_out=None,
            tags=None, intent="playback", notes="", source="testsrc2",
            vf_extra=None, audio_tracks=None, audio_extra_inputs=None,
            filename=None, expected_failure_reason=None, postprocess=None,
            expected_props=None, source_duration=None):
        cases.append({
            "id": cid,
            "group": group,
            "title": title,
            "intent": intent,
            "width": width,
            "height": height,
            "fps": fps,
            "duration": duration,
            "v_args": v_args if v_args is not None else h264_args(),
            "pix_fmt_filter": pix_fmt,
            "audio": aac_track() if audio is _DEFAULT_AUDIO else audio,
            "audio_tracks": audio_tracks,
            "audio_extra_inputs": audio_extra_inputs,
            "extra_out_args": extra_out or [],
            "tags": tags or [],
            "notes": notes,
            "source": source,
            "vf_extra": vf_extra,
            "filename": filename or f"{cid}.mp4",
            "expected_failure_reason": expected_failure_reason,
            "postprocess": postprocess,
            "expected_props": expected_props or {},
            "source_duration": source_duration,
        })

    # ---------------- video：视频编码与 profile/level/bitrate ----------------
    add("v_h264_baseline_720p", "video", "H.264 Baseline yuv420p 720p",
        v_args=h264_args("baseline"), tags=["h264", "baseline", "yuv420p", "720p"],
        expected_props={"codec_name": "h264", "pix_fmt": "yuv420p", "profile": "Constrained Baseline"},
        notes="libx264 -profile:v baseline 实测写入 Constrained Baseline（受限基线，Baseline 子集），Windows/浏览器硬解普遍支持。")
    add("v_h264_main_720p", "video", "H.264 Main yuv420p 720p",
        v_args=h264_args("main"), tags=["h264", "main", "yuv420p", "720p"],
        expected_props={"codec_name": "h264", "pix_fmt": "yuv420p", "profile": "Main"})
    add("v_h264_high_720p", "video", "H.264 High yuv420p 720p（基准参考样本）",
        v_args=h264_args("high"), tags=["h264", "high", "yuv420p", "720p", "reference"],
        expected_props={"codec_name": "h264", "pix_fmt": "yuv420p", "profile": "High"},
        notes="音频编码对比、moov 位置对比等均以此类 H.264 High 参数作为公共视频载体。")
    add("v_h264_high10_720p", "video", "H.264 High 10 (10-bit yuv420p10le) 720p",
        duration=4.0, fps=25, v_args=h264_args("high10", "yuv420p10le"),
        pix_fmt="yuv420p10le", tags=["h264", "high10", "10bit", "yuv420p10le"],
        expected_props={"codec_name": "h264", "pix_fmt": "yuv420p10le", "profile": "High 10"},
        notes="x264 10bit 编码 H.264 High 10 profile，浏览器/系统解码器常不支持。")
    add("v_h264_high_1080p_20m_60fps", "video", "H.264 High 1080p60 20Mbps 高码率",
        width=1920, height=1080, fps=60, duration=4.0,
        v_args=h264_args("high", "yuv420p", "veryfast", 20,
                         ["-b:v", "20M", "-minrate", "20M", "-maxrate", "20M", "-bufsize", "40M"],
                         use_crf=False),
        audio=aac_track(bitrate="192k"),
        tags=["h264", "high", "1080p", "60fps", "high_bitrate", "20mbps"],
        expected_props={"codec_name": "h264", "width": 1920, "height": 1080, "min_format_bitrate_mbps": 18.0})
    add("v_h264_high_4k_20m", "video", "H.264 High 4K(3840x2160) 20Mbps",
        width=3840, height=2160, fps=30, duration=3.0,
        v_args=h264_args("high", "yuv420p", "veryfast", 20,
                         ["-b:v", "20M", "-minrate", "20M", "-maxrate", "20M", "-bufsize", "40M"],
                         use_crf=False),
        audio=aac_track(bitrate="192k"),
        tags=["h264", "4k", "2160p", "high_bitrate", "20mbps"],
        notes="高分辨率与高码率双重压力样本，3s 控制体积。",
        expected_props={"width": 3840, "height": 2160, "min_format_bitrate_mbps": 18.0})
    add("v_hevc_main_720p_hvc1", "video", "H.265/HEVC Main yuv420p 720p (hvc1)",
        v_args=hevc_args("yuv420p", "ultrafast", 26, "hvc1"),
        tags=["hevc", "h265", "main", "hvc1", "720p"],
        expected_props={"codec_name": "hevc", "codec_tag": "0x31637668", "pix_fmt": "yuv420p"},
        notes="codec_tag hvc1（0x31637668）。是否硬解取决于 Windows HEVC 扩展/硬件与 WebView2 解码策略。")
    add("v_hevc_main_1080p_hev1", "video", "H.265/HEVC Main yuv420p 1080p (hev1)",
        width=1920, height=1080, fps=25, duration=4.0,
        v_args=hevc_args("yuv420p", "ultrafast", 26, "hev1"),
        tags=["hevc", "h265", "main", "hev1", "1080p"],
        notes="codec_tag hev1，与 hvc1 标签在 Chromium/WebView2 中的识别差异对照。")
    add("v_hevc_main10_1080p", "video", "H.265/HEVC Main 10 (yuv420p10le) 1080p",
        width=1920, height=1080, fps=25, duration=4.0,
        v_args=hevc_args("yuv420p10le", "ultrafast", 28, "hvc1"),
        pix_fmt="yuv420p10le", tags=["hevc", "main10", "10bit", "hvc1"],
        expected_props={"codec_name": "hevc", "pix_fmt": "yuv420p10le"},
        notes="BT.709 标记的 Main10（未开 HDR），隔离 10bit 色深因素。")
    add("v_av1_main_8bit_small", "video", "AV1 Main 8-bit (libaom-av1, 320x180)",
        width=320, height=180, fps=24, duration=3.0,
        v_args=["-c:v", "libaom-av1", "-cpu-used", "8", "-crf", "42", "-b:v", "0",
                "-threads", "4", "-strict", "-2"],
        tags=["av1", "main", "8bit", "small_res"],
        notes="2018 工具链 libaom-av1 为 experimental（必须 -strict -2），无 libsvtav1；cpu-used=8 下 320x180 3s 编码约 19s，故用小分辨率保证可重复生成。",
        expected_props={"codec_name": "av1", "pix_fmt": "yuv420p", "width": 320})
    add("v_av1_main_10bit_small", "video", "AV1 Main 10-bit (yuv420p10le, 320x180)",
        width=320, height=180, fps=24, duration=3.0,
        v_args=["-c:v", "libaom-av1", "-cpu-used", "8", "-crf", "42", "-b:v", "0",
                "-threads", "4", "-pix_fmt", "yuv420p10le", "-strict", "-2"],
        pix_fmt="yuv420p10le",
        tags=["av1", "main10", "10bit", "small_res"],
        notes="AV1 10-bit 同样使用 320x180 超小分辨率与 cpu-used=8 预设。",
        expected_props={"codec_name": "av1", "pix_fmt": "yuv420p10le"})
    add("v_mpeg4_part2_720p", "video", "MPEG-4 Part 2 (mp4v) 720p",
        v_args=["-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p"],
        source="testsrc2", tags=["mpeg4_part2", "mp4v", "legacy"],
        notes="老式 MPEG-4 Part 2 + mp4v 标签（testsrc2 动态画面保证帧推进自检有效）。",
        expected_props={"codec_name": "mpeg4", "codec_tag": "0x7634706d"})
    add("v_vp9_720p_mp4", "video", "VP9 in MP4 (libvpx-vp9, vp09)",
        duration=4.0, fps=24,
        v_args=["-c:v", "libvpx-vp9", "-b:v", "2M", "-pix_fmt", "yuv420p", "-row-mt", "1"],
        tags=["vp9", "in_mp4", "vp09"],
        notes="VP9 封装在 MP4 中（2018 muxer 直接接受，codec_tag vp09）；浏览器通常支持 VP9 但原生播放器对 MP4 内 VP9 支持不一。",
        expected_props={"codec_name": "vp9"})

    # ---------------- audio：音频编码、采样率、声道 ----------------
    add("a_aac_lc_48k_stereo", "audio", "AAC-LC 48kHz 立体声 (L=440Hz, R=880Hz)",
        audio=aac_track(440, 48000, 2, "192k"),
        tags=["aac_lc", "48k", "stereo"],
        expected_props={"audio_codec_name": "aac", "sample_rate": "48000", "channels": 2, "channel_layout": "stereo"},
        notes="L/R 双不同频率正弦，可验证声道是否被错误交换或合并。")
    add("a_aac_lc_44k_mono_128k", "audio", "AAC-LC 44.1kHz 单声道 128kbps",
        audio=aac_track(660, 44100, 1, "128k", "aac_low"),
        tags=["aac_lc", "44.1k", "mono"],
        expected_props={"sample_rate": "44100", "channels": 1, "channel_layout": "mono"})
    add("a_aac_lc_48k_5_1", "audio", "AAC-LC 48kHz 5.1 六声道多频信号",
        audio={"kind": "sine_5_1", "sample_rate": 48000, "channels": 6,
               "channel_layout": "5.1", "args": ["-c:a", "aac", "-profile:a", "aac_low", "-b:a", "384k"]},
        tags=["aac_lc", "5.1", "6ch", "multichannel"],
        notes="6 声道分别注入 250/440/660/880/1100/1500Hz 正弦，channel_layout 指定 5.1；用于测试播放器下混与多声道解码。",
        expected_props={"channels": 6, "channel_layout": "5.1"})
    add("a_aac_5_1_downmix_stereo", "audio", "5.1 源经 pan 下混为立体声 AAC-LC",
        audio={"kind": "sine_5_1_downmix", "sample_rate": 48000, "channels": 2,
               "args": ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]},
        tags=["aac_lc", "downmix", "5.1_to_stereo"],
        notes="源信号为 6 声道独立频率正弦，生成侧用标准 5.1->stereo pan 矩阵下混，与 a_aac_lc_48k_5_1 对照播放侧下混。")
    add("a_he_aac_48k_stereo", "audio", "HE-AAC (aac_he) 48kHz 立体声 64kbps（工具链产出实测异常，如实保留）",
        audio=aac_track(440, 48000, 2, "64k", "aac_he"),
        tags=["he_aac", "aac_he", "48k", "toolchain_bitstream_defect"],
        notes="2018 工具链原生 aac 编码器接受 -profile:a aac_he 且退出码为 0，但实测产出 AudioSpecificConfig SBR+21 异常（采样率被解析为 96000Hz），ffprobe 与 ffmpeg 自身均报 Audio object type SBR+21 is not implemented。本脚本如实保留文件并标记 fixture_valid_for_playback_matrix=False，严禁将其计入『播放器不支持 HE-AAC』结论。若后续换用 libfdk_aac 或新版 FFmpeg 可重跑该用例获得有效 HE-AAC 素材。")
    add("a_mp3_48k_stereo", "audio", "MP3 in MP4 48kHz 立体声 192kbps",
        audio={"kind": "sine", "freq": 440.0, "sample_rate": 48000, "channels": 2,
               "args": ["-c:a", "libmp3lame", "-b:a", "192k"]},
        tags=["mp3", "in_mp4", "48k"],
        notes="2018 MP4 muxer 将 MP3 封装为 mp4a(0x6134706d) 标签而非 .mp3 标签（-tag:a .mp3 会被 muxer 拒绝）。",
        expected_props={"audio_codec_name": "mp3", "audio_codec_tag": "0x6134706d"})
    add("a_ac3_48k_stereo", "audio", "Dolby AC-3 48kHz 立体声 192kbps",
        audio={"kind": "sine", "freq": 440.0, "sample_rate": 48000, "channels": 2,
               "args": ["-c:a", "ac3", "-b:a", "192k"]},
        tags=["ac3", "dolby", "48k"],
        expected_props={"audio_codec_name": "ac3", "sample_rate": "48000", "channels": 2})
    add("a_ac3_48k_5_1", "audio", "Dolby AC-3 48kHz 5.1 448kbps",
        audio={"kind": "sine_5_1", "sample_rate": 48000, "channels": 6,
               "channel_layout": "5.1", "args": ["-c:a", "ac3", "-b:a", "448k"]},
        tags=["ac3", "5.1", "6ch"],
        expected_props={"audio_codec_name": "ac3", "channels": 6})
    add("a_eac3_48k_stereo", "audio", "Dolby E-AC-3 48kHz 立体声 192kbps",
        audio={"kind": "sine", "freq": 440.0, "sample_rate": 48000, "channels": 2,
               "args": ["-c:a", "eac3", "-b:a", "192k"]},
        tags=["eac3", "dolby_plus", "48k"],
        expected_props={"audio_codec_name": "eac3", "sample_rate": "48000"})
    add("a_eac3_48k_5_1", "audio", "Dolby E-AC-3 48kHz 5.1 640kbps",
        audio={"kind": "sine_5_1", "sample_rate": 48000, "channels": 6,
               "channel_layout": "5.1", "args": ["-c:a", "eac3", "-b:a", "640k"]},
        tags=["eac3", "5.1", "6ch"],
        expected_props={"audio_codec_name": "eac3", "channels": 6})
    add("a_opus_48k_stereo_strict2", "audio", "Opus in MP4 (-strict -2) 48kHz 立体声",
        audio={"kind": "sine", "freq": 440.0, "sample_rate": 48000, "channels": 2,
               "args": ["-c:a", "libopus", "-b:a", "128k", "-ar", "48000"]},
        extra_out=["-strict", "-2"],
        tags=["opus", "in_mp4", "strict2"],
        notes="2018 MP4 muxer 对 Opus 标记 experimental，必须 -strict -2 才能封装。",
        expected_props={"audio_codec_name": "opus"})
    add("a_opus_no_strict_muxfail", "audio", "[预期封装失败] Opus in MP4 不加 -strict -2",
        audio={"kind": "sine", "freq": 440.0, "sample_rate": 48000, "channels": 2,
               "args": ["-c:a", "libopus", "-b:a", "128k", "-ar", "48000"]},
        intent="expected_muxer_failure",
        expected_failure_reason="opus in MP4 support is experimental, add '-strict -2'",
        tags=["opus", "in_mp4", "expected_muxer_failure"],
        notes="故意不加 -strict -2，实测验证旧版 MP4 muxer 的实验性 Opus 拦截行为。")
    add("a_flac_48k_stereo_strict2", "audio", "FLAC in MP4 (-strict -2) 48kHz 立体声无损",
        audio={"kind": "sine", "freq": 440.0, "sample_rate": 48000, "channels": 2,
               "args": ["-c:a", "flac"]},
        extra_out=["-strict", "-2"],
        tags=["flac", "lossless", "in_mp4", "strict2"],
        notes="FLAC in MP4 在 2018 FFmpeg 中也是 experimental，需要 -strict -2；codec_tag=fLaC。",
        expected_props={"audio_codec_name": "flac"})
    add("a_pcm_s16le_mp4_muxfail", "audio", "[预期封装失败] PCM s16le in MP4",
        audio={"kind": "sine", "freq": 440.0, "sample_rate": 48000, "channels": 2,
               "args": ["-c:a", "pcm_s16le"]},
        intent="expected_muxer_failure",
        expected_failure_reason="Could not find tag for codec pcm_s16le",
        tags=["pcm_s16le", "in_mp4", "expected_muxer_failure"],
        notes="验证旧版 FFmpeg MP4 muxer 不接受 pcm_s16le（不伪造 ipcm 标签、不改扩展名冒充 MP4）。")
    add("a_pcm_s24le_mp4_muxfail", "audio", "[预期封装失败] PCM s24le in MP4",
        audio={"kind": "sine", "freq": 440.0, "sample_rate": 48000, "channels": 2,
               "args": ["-c:a", "pcm_s24le"]},
        intent="expected_muxer_failure",
        expected_failure_reason="Could not find tag for codec pcm_s24le",
        tags=["pcm_s24le", "in_mp4", "expected_muxer_failure"],
        notes="验证 24-bit PCM 在 MP4 muxer 中的封装限制。")

    # ---------------- props：分辨率/帧率/VFR/像素格式/HDR/旋转/moov/结构/文件名 ----------------
    add("p_res_2560x1440_2k", "props", "2K QHD 2560x1440 H.264 High",
        width=2560, height=1440, fps=30, duration=4.0,
        tags=["resolution", "1440p", "2k"],
        expected_props={"width": 2560, "height": 1440})
    for f in (24, 25, 50, 60):
        add(f"p_fps_{f}", "props", f"帧率 {f}fps (720p H.264 High)",
            fps=f, duration=5.0, tags=["framerate", f"{f}fps"],
            expected_props={"r_frame_rate": f"{f}/1"})
    add("p_vfr_variable_intervals", "props", "VFR 非恒定帧间隔 (select + vsync vfr)",
        fps=30, duration=5.0,
        vf_extra="select='not(mod(n\\,3))*gt(mod(n\\,15)\\,0)'",
        extra_out=["-vsync", "vfr"],
        tags=["vfr", "timestamps"],
        expected_props={"vfr": True},
        notes="用 select 不均匀抽帧 + -vsync vfr，保留原始非均匀时间间隔；manifest 中记录 pkt/frame pts 间隔方差验证 VFR。")
    add("p_pixfmt_yuv422p_720p", "props", "yuv422p 4:2:2 色度抽样 (H.264 High 4:2:2)",
        pix_fmt="yuv422p", v_args=h264_args("high422", "yuv422p"),
        tags=["yuv422p", "chroma422"],
        expected_props={"pix_fmt": "yuv422p", "profile": "High 4:2:2"})
    add("p_pixfmt_yuv444p_720p", "props", "yuv444p 4:4:4 色度抽样 (H.264 High 4:4:4 Predictive)",
        pix_fmt="yuv444p", v_args=h264_args("high444", "yuv444p"),
        tags=["yuv444p", "chroma444"],
        expected_props={"pix_fmt": "yuv444p"})
    add("p_highbr_45m_1080p60", "props", "高码率 45Mbps 1080p60",
        width=1920, height=1080, fps=60, duration=3.0,
        v_args=h264_args("high", "yuv420p", "veryfast", 18,
                         ["-b:v", "45M", "-minrate", "45M", "-maxrate", "45M", "-bufsize", "90M"],
                         use_crf=False),
        tags=["high_bitrate", "45mbps", "1080p60"],
        notes="纯 ABR/minrate/maxrate 约束（不混用 CRF），3 秒控制体积。",
        expected_props={"min_format_bitrate_mbps": 40.0})
    add("p_hdr10_hevc_main10", "props", "HDR10 (bt2020nc / smpte2084 + mastering meta) HEVC Main10",
        width=1920, height=1080, fps=25, duration=4.0,
        v_args=hevc_args("yuv420p10le", "ultrafast", 28, "hvc1", [
            "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
            "-x265-params", "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,500):max-cll=1000,400:hdr10=1",
        ]),
        pix_fmt="yuv420p10le",
        tags=["hdr10", "bt2020", "smpte2084", "hevc"],
        expected_props={"color_space": "bt2020nc", "color_transfer": "smpte2084", "color_primaries": "bt2020"})
    add("p_hdr_hlg_hevc_main10", "props", "HLG (arib-std-b67 / bt2020nc) HEVC Main10",
        width=1280, height=720, fps=25, duration=4.0,
        v_args=hevc_args("yuv420p10le", "ultrafast", 26, "hvc1", [
            "-color_primaries", "bt2020", "-color_trc", "arib-std-b67", "-colorspace", "bt2020nc",
        ]),
        pix_fmt="yuv420p10le",
        tags=["hlg", "arib_std_b67", "bt2020"],
        expected_props={"color_transfer": "arib-std-b67", "color_primaries": "bt2020"})
    add("p_rotate_90_displaymatrix", "props", "旋转元数据 90°（tkhd display matrix side_data）",
        duration=4.0, postprocess="rotate_90",
        tags=["rotation", "display_matrix", "90deg"],
        expected_props={"rotation": 90},
        notes="2018 FFmpeg 无 -display_rotation 且 -metadata:s:v rotate=90 不写入 displaymatrix；采用标准 ISO BMFF tkhd matrix 写入后由 ffprobe side_data_list 验证 rotation=90。")
    add("p_moov_end_no_faststart", "props", "moov atom 位于文件末尾（无 +faststart）",
        duration=5.0, extra_out=[],
        tags=["moov", "no_faststart", "streaming"],
        expected_props={"moov_after_mdat": True})
    add("p_moov_faststart", "props", "moov atom 位于文件开头（+faststart）",
        duration=5.0, extra_out=["-movflags", "+faststart"],
        tags=["moov", "faststart", "streaming"],
        expected_props={"moov_before_mdat": True})
    add("p_multi_audio_3tracks", "props", "多音频流（3 轨不同语言/频率/默认标记）",
        audio=None,
        audio_tracks=[
            {"kind": "sine", "freq": 440.0, "sample_rate": 48000, "channels": 2,
             "args": ["-c:a", "aac", "-b:a", "128k"], "disposition": "default", "lang": "eng", "title": "English 440Hz"},
            {"kind": "sine", "freq": 880.0, "sample_rate": 48000, "channels": 2,
             "args": ["-c:a", "aac", "-b:a", "128k"], "disposition": "0", "lang": "chi", "title": "Chinese 880Hz"},
            {"kind": "sine", "freq": 1320.0, "sample_rate": 48000, "channels": 2,
             "args": ["-c:a", "aac", "-b:a", "128k"], "disposition": "0", "lang": "jpn", "title": "Japanese 1320Hz"},
        ],
        tags=["multi_audio", "3_tracks", "disposition"],
        expected_props={"audio_stream_count": 3})
    add("p_no_audio_an", "props", "无音频流（-an 纯视频 MP4）",
        audio=None, tags=["no_audio", "video_only"],
        expected_props={"audio_stream_count": 0})
    # 纯音频无视频流样本（显式构造以设置 audio_only=True）
    cases.append({
        "id": "p_audio_only_no_video", "group": "props", "title": "无视频流（纯 AAC 音频 MP4）",
        "intent": "playback", "width": 0, "height": 0, "fps": 0, "duration": 5.0,
        "v_args": [], "pix_fmt_filter": "yuv420p", "audio": aac_track(440, 48000, 2, "192k"),
        "audio_tracks": None, "audio_extra_inputs": None, "extra_out_args": [], "audio_only": True,
        "tags": ["no_video", "audio_only"], "notes": "纯音频 MP4，用于验证导入器/播放器对无视频流 MP4 的提示与错误分类。",
        "source": "testsrc2", "vf_extra": None, "filename": "p_audio_only_no_video.mp4",
        "expected_failure_reason": None, "postprocess": None,
        "expected_props": {"video_stream_count": 0, "audio_stream_count": 1}, "source_duration": None,
    })
    add("p_nonzero_start_ts_offset", "props", "非零 start_time / 时间戳偏移（-output_ts_offset 1.5）",
        duration=4.0, extra_out=["-output_ts_offset", "1.5"],
        tags=["start_time", "nonzero_pts"],
        expected_props={"nonzero_start_time": True},
        notes="format.start_time 与视频流 start_time 约 1.478/1.5s，检验播放器对非零起始时间戳的处理。")
    add("p_filename_cjk_space", "props", "中文/空格/方括号文件名 MP4 样本",
        filename="MP4 中文 空格 [HEVC].mp4", duration=4.0,
        v_args=hevc_args("yuv420p", "ultrafast", 26, "hvc1"),
        tags=["filename", "unicode", "cjk", "spaces"],
        notes="真实文件名含中文、空格与方括号，检验 URL 编码、convertFileSrc、路径传参与导入复制。")
    add("p_wrong_ext_mkv_in_mp4", "props", "错扩展名：Matroska(MKV) 内容命名为 .mp4",
        intent="negative_container", duration=4.0,
        extra_out=["-f", "matroska"],
        tags=["negative", "wrong_extension", "container_mismatch"],
        notes="强制使用 matroska muxer 但输出 .mp4 扩展名；FFmpeg 能按内容嗅探解码，播放器按扩展名/MIME 判断时可能失败。")
    add("p_corrupt_truncated", "props", "损坏 MP4：文件截断至 40%（moov 缺失/数据不完整）",
        intent="negative_corrupt", duration=4.0, postprocess="corrupt_truncate",
        extra_out=[],
        tags=["negative", "corrupted", "truncated"],
        notes="先生成 moov 在末尾的完整 MP4，再截断到 40% 字节；预期 ffprobe/解码自检失败，属故意损坏负样本。")
    add("p_corrupt_bad_moov", "props", "损坏 MP4：破坏 moov box 类型标识",
        intent="negative_corrupt", duration=4.0, postprocess="corrupt_moov",
        tags=["negative", "corrupted", "bad_moov"],
        notes="将 moov box type 覆写为 'xxxx' 并破坏其内部子 box 头，预期 moov atom not found。")

    # audio_only 键补齐
    for c in cases:
        c.setdefault("audio_only", False)
    return cases


# ---------------------------------------------------------------------------
# 命令构建与后处理
# ---------------------------------------------------------------------------

def drawtext_vf(case: dict) -> str:
    label = case["id"].replace("'", "")
    # 使用 ASCII 安全字符：竖线分隔用例 ID、帧号、时间码
    return (
        f"drawtext=fontfile={FONT_FILE}:"
        f"text='{label}  f=%{{n}}  t=%{{pts\\:hms}}':"
        "x=24:y=24:fontsize=28:fontcolor=white:box=1:boxcolor=black@0.78:boxborderw=10"
    )


def build_ffmpeg_args(case: dict, ffmpeg_path: str, out_path: Path) -> list[str]:
    d = case["duration"]
    sd = case["source_duration"] or d
    args = [ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y"]

    audio_tracks = case["audio_tracks"]
    single_audio = case["audio"] if (not audio_tracks and not case["audio_only"]) else None
    if case["audio_only"]:
        audio_tracks = None
        single_audio = case["audio"]

    # 1) 视频输入
    if not case["audio_only"]:
        src_name = case["source"]
        args += ["-f", "lavfi", "-i", f"{src_name}=size={case['width']}x{case['height']}:rate={case['fps']}:duration={sd}"]

    # 2) 音频输入收集（记录每个音轨对应的 lavfi 输入序号）
    def audio_input_spec(tr: dict) -> str:
        kind = tr.get("kind", "sine")
        sr = tr.get("sample_rate", 48000)
        if kind == "dual_sine":
            return f"aevalsrc='sin(2*PI*440*t)|sin(2*PI*880*t)':s={sr}:d={sd}"
        if kind == "sine_5_1":
            return (f"aevalsrc='sin(2*PI*250*t)|sin(2*PI*440*t)|sin(2*PI*660*t)|"
                    f"sin(2*PI*880*t)|sin(2*PI*1100*t)|sin(2*PI*1500*t)':s={sr}:d={sd}")
        if kind == "sine_5_1_downmix":
            return (f"aevalsrc='sin(2*PI*250*t)|sin(2*PI*440*t)|sin(2*PI*660*t)|"
                    f"sin(2*PI*880*t)|sin(2*PI*1100*t)|sin(2*PI*1500*t)':s={sr}:d={sd}")
        return f"sine=frequency={tr.get('freq', 440)}:sample_rate={sr}:duration={sd}"

    n_audio_inputs = 0
    if case["audio_only"]:
        args += ["-f", "lavfi", "-i", audio_input_spec(single_audio)]
        n_audio_inputs = 1
    else:
        tracks_to_in = audio_tracks if audio_tracks else ([single_audio] if single_audio else [])
        for tr in tracks_to_in:
            args += ["-f", "lavfi", "-i", audio_input_spec(tr)]
            n_audio_inputs += 1

    # 3) 映射与视频滤镜
    vf_parts = []
    if not case["audio_only"]:
        vf_parts.append(drawtext_vf(case))
        if case["vf_extra"]:
            vf_parts.append(case["vf_extra"])
        if case["pix_fmt_filter"]:
            vf_parts.append(f"format={case['pix_fmt_filter']}")
        args += ["-map", "0:v:0", "-vf", ",".join(vf_parts)]
        args += case["v_args"]

    # 4) 音轨输出参数
    if case["audio_only"]:
        tr = single_audio
        args += ["-map", "0:a:0"] + tr["args"]
        if tr.get("channel_layout"):
            args += ["-channel_layout", tr["channel_layout"]]
        elif tr.get("channels"):
            args += ["-ac", str(tr["channels"])]
        args += ["-ar", str(tr["sample_rate"])]
    elif audio_tracks:
        for idx, tr in enumerate(audio_tracks):
            args += ["-map", f"{idx + 1}:a:0"] + tr["args"]
            if tr.get("channels"):
                args += ["-ac", str(tr["channels"])]
            args += ["-ar", str(tr["sample_rate"])]
            if tr.get("disposition"):
                args += [f"-disposition:a:{idx}", tr["disposition"]]
            if tr.get("lang"):
                args += [f"-metadata:s:a:{idx}", f"language={tr['lang']}"]
            if tr.get("title"):
                args += [f"-metadata:s:a:{idx}", f"title={tr['title']}"]
    elif single_audio:
        tr = single_audio
        if tr.get("kind") == "sine_5_1_downmix":
            args += ["-filter_complex",
                     "[1:a:0]pan=stereo|FL=0.707*c0+0.707*c2+0.707*c4+0.5*c3|FR=0.707*c1+0.707*c2+0.707*c5+0.5*c3[aout]",
                     "-map", "[aout]"]
        else:
            args += ["-map", "1:a:0"]
        args += tr["args"]
        if tr.get("channel_layout"):
            args += ["-channel_layout", tr["channel_layout"]]
        elif tr.get("channels") and tr.get("kind") != "sine_5_1_downmix":
            args += ["-ac", str(tr["channels"])]
        args += ["-ar", str(tr["sample_rate"])]
    else:
        args += ["-an"]

    args += case["extra_out_args"]
    if not case["audio_only"]:
        # VFR 用例不加 -t 截断以免丢掉尾部 VFR 帧；统一 -t 控制精确时长
        args += ["-t", f"{d:.3f}"]
    args.append(str(out_path))
    return args


def patch_tkhd_rotation_90(path: Path) -> dict:
    data = bytearray(path.read_bytes())
    idx = data.find(b"tkhd")
    if idx < 4:
        raise RuntimeError("tkhd box not found in generated file")
    box_start = idx - 4
    version = data[idx + 4]
    moff = box_start + (56 if version == 1 else 48)
    # 经 ffprobe 实测可得到 side_data rotation = 90 的标准正交矩阵
    # 平移量取原始显示高度（16.16 定点）
    # 从 stream width/height 外部传入较繁琐，使用 720p 高度 720
    mat = [0, -65536, 0, 65536, 0, 0, 720 * 65536, 0, 0x40000000]
    for i, v in enumerate(mat):
        data[moff + i * 4:moff + i * 4 + 4] = struct.pack(">i", v)
    path.write_bytes(data)
    return {"patched_box": "tkhd", "matrix_offset": moff, "matrix_int32": mat}


def postprocess_file(case: dict, path: Path) -> dict | None:
    kind = case.get("postprocess")
    if not kind:
        return None
    if kind == "rotate_90":
        return patch_tkhd_rotation_90(path)
    if kind == "corrupt_truncate":
        raw = path.read_bytes()
        keep = int(len(raw) * 0.40)
        path.write_bytes(raw[:keep])
        return {"action": "truncate", "original_size": len(raw), "kept_size": keep}
    if kind == "corrupt_moov":
        data = bytearray(path.read_bytes())
        idx = data.find(b"moov")
        if idx < 4:
            raise RuntimeError("moov box not found")
        data[idx:idx + 4] = b"xxxx"
        # 同时覆写其后 32 字节内部 mvhd 头
        for i in range(idx + 8, min(len(data), idx + 40)):
            data[i] = 0xFF
        path.write_bytes(data)
        return {"action": "corrupt_moov", "moov_offset": idx - 4}
    raise ValueError(f"Unknown postprocess: {kind}")


# ---------------------------------------------------------------------------
# 探测、自检与容器布局分析
# ---------------------------------------------------------------------------

def run_cmd(cmd: list[str], timeout: int = 300) -> dict:
    t0 = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        out = p.stdout.decode("utf-8", errors="replace")
        err = p.stderr.decode("utf-8", errors="replace")
        return {
            "returncode": p.returncode,
            "stdout": out,
            "stderr": err,
            "elapsed_sec": round(time.time() - t0, 3),
            "timeout": False,
        }
    except subprocess.TimeoutExpired as e:
        return {
            "returncode": -1,
            "stdout": (e.stdout or b"").decode("utf-8", errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or ""),
            "stderr": f"TIMEOUT after {timeout}s",
            "elapsed_sec": round(time.time() - t0, 3),
            "timeout": True,
        }


def scan_mp4_boxes(path: Path) -> dict:
    info = {"boxes": [], "moov_offset": None, "mdat_offset": None, "moov_size": None, "mdat_size": None,
            "moov_position": "unknown", "error": None}
    try:
        size_total = path.stat().st_size
        with path.open("rb") as f:
            pos = 0
            while pos + 8 <= size_total and len(info["boxes"]) < 32:
                f.seek(pos)
                hdr = f.read(16)
                if len(hdr) < 8:
                    break
                bsize, btype_raw = struct.unpack(">I4s", hdr[:8])
                hdr_len = 8
                if bsize == 1 and len(hdr) >= 16:
                    bsize = struct.unpack(">Q", hdr[8:16])[0]
                    hdr_len = 16
                elif bsize == 0:
                    bsize = size_total - pos
                btype = btype_raw.decode("latin1")
                info["boxes"].append({"type": btype, "offset": pos, "size": bsize, "header_size": hdr_len})
                if btype == "moov" and info["moov_offset"] is None:
                    info["moov_offset"], info["moov_size"] = pos, bsize
                if btype == "mdat" and info["mdat_offset"] is None:
                    info["mdat_offset"], info["mdat_size"] = pos, bsize
                if bsize <= 0:
                    break
                pos += bsize
        if info["moov_offset"] is not None and info["mdat_offset"] is not None:
            info["moov_position"] = "before_mdat" if info["moov_offset"] < info["mdat_offset"] else "after_mdat"
        elif info["moov_offset"] is None:
            info["moov_position"] = "missing"
    except Exception as e:  # noqa: BLE001
        info["error"] = str(e)
    return info


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def classify_generation_failure(stderr: str) -> tuple[str, str]:
    s = stderr.lower()
    if "could not find tag for codec" in s:
        return "muxer_tag_not_supported", "MP4 muxer 不支持该 codec tag 封装"
    if "is experimental but experimental codecs are not enabled" in s:
        return "experimental_encoder_requires_strict", "编码器为 experimental，需要 -strict -2"
    if "in mp4 support is experimental" in s:
        return "experimental_mp4_mux_requires_strict", "该编码封装进 MP4 为 experimental，需要 -strict -2"
    if "unknown encoder" in s or "encoder" in s and "not found" in s:
        return "encoder_missing", "编码器不存在或未编译进当前 FFmpeg"
    if "unknown option" in s or "unrecognized option" in s or "option not found" in s:
        return "option_unsupported", "当前 FFmpeg 版本不支持指定参数"
    if "incorrect codec parameters" in s:
        return "muxer_header_rejected", "MP4 muxer 拒绝 codec 参数写头"
    return "other_ffmpeg_error", "其他 FFmpeg 生成错误（见 stderr 摘要）"


def summarize_ffprobe(raw: dict, layout: dict) -> dict:
    fmt = raw.get("format", {})
    streams = raw.get("streams", [])
    out_streams = []
    for s in streams:
        sd_list = s.get("side_data_list") or []
        rotation = None
        sd_types = []
        for sd in sd_list:
            t = sd.get("side_data_type")
            if t:
                sd_types.append(t)
            if "rotation" in sd:
                rotation = sd["rotation"]
        disp = s.get("disposition") or {}
        out_streams.append({
            "index": s.get("index"),
            "codec_type": s.get("codec_type"),
            "codec_name": s.get("codec_name"),
            "codec_long_name": s.get("codec_long_name"),
            "profile": s.get("profile"),
            "level": s.get("level"),
            "pix_fmt": s.get("pix_fmt"),
            "bits_per_raw_sample": s.get("bits_per_raw_sample"),
            "width": s.get("width"),
            "height": s.get("height"),
            "r_frame_rate": s.get("r_frame_rate"),
            "avg_frame_rate": s.get("avg_frame_rate"),
            "time_base": s.get("time_base"),
            "sample_rate": s.get("sample_rate"),
            "channels": s.get("channels"),
            "channel_layout": s.get("channel_layout"),
            "start_time": _float_or_none(s.get("start_time")),
            "duration": _float_or_none(s.get("duration")),
            "bit_rate": s.get("bit_rate"),
            "codec_tag": s.get("codec_tag"),
            "color_range": s.get("color_range"),
            "color_space": s.get("color_space"),
            "color_transfer": s.get("color_transfer"),
            "color_primaries": s.get("color_primaries"),
            "disposition": {k: v for k, v in disp.items() if k in (
                "default", "dub", "original", "comment", "lyrics", "karaoke", "forced",
                "hearing_impaired", "visual_impaired", "clean_effects", "attached_pic")},
            "rotation": rotation,
            "side_data_types": sd_types,
            "tags": {k: v for k, v in (s.get("tags") or {}).items() if k in ("language", "title", "handler_name")},
        })

    v_frames = [f for f in (raw.get("frames") or []) if f.get("media_type") == "video" and f.get("pts_time") is not None]
    pts_list = sorted(float(f["pts_time"]) for f in v_frames)
    deltas = [round(pts_list[i + 1] - pts_list[i], 6) for i in range(len(pts_list) - 1)]
    timing = {
        "video_frame_count": len(pts_list),
        "first_pts_time": pts_list[0] if pts_list else None,
        "last_pts_time": pts_list[-1] if pts_list else None,
        "pts_delta_min": min(deltas) if deltas else None,
        "pts_delta_max": max(deltas) if deltas else None,
        "pts_delta_mean": round(statistics.mean(deltas), 6) if deltas else None,
        "pts_delta_stdev": round(statistics.pstdev(deltas), 6) if len(deltas) > 1 else 0.0,
        "is_vfr_measured": bool(len(deltas) > 10 and (max(deltas) - min(deltas)) > 0.015 and statistics.pstdev(deltas) > 0.01),
        "sample_pts_first20": [round(x, 4) for x in pts_list[:20]],
    }

    v_streams = [s for s in out_streams if s["codec_type"] == "video"]
    a_streams = [s for s in out_streams if s["codec_type"] == "audio"]
    v0 = v_streams[0] if v_streams else {}
    a0 = a_streams[0] if a_streams else {}
    summary = {
        "format_name": fmt.get("format_name"),
        "duration": _float_or_none(fmt.get("duration")),
        "size": int(fmt["size"]) if str(fmt.get("size", "")).isdigit() else None,
        "bit_rate": int(fmt["bit_rate"]) if str(fmt.get("bit_rate", "")).isdigit() else None,
        "start_time": _float_or_none(fmt.get("start_time")),
        "nb_streams": fmt.get("nb_streams"),
        "nb_video_streams": len(v_streams),
        "nb_audio_streams": len(a_streams),
        "video_count": len(v_streams),
        "audio_count": len(a_streams),
        "codec_name": v0.get("codec_name") or a0.get("codec_name"),
        "codec_long_name": v0.get("codec_long_name") or a0.get("codec_long_name"),
        "profile": v0.get("profile"),
        "level": v0.get("level"),
        "pix_fmt": v0.get("pix_fmt"),
        "bits_per_raw_sample": v0.get("bits_per_raw_sample"),
        "width": v0.get("width"),
        "height": v0.get("height"),
        "r_frame_rate": v0.get("r_frame_rate"),
        "avg_frame_rate": v0.get("avg_frame_rate"),
        "time_base": v0.get("time_base"),
        "start_time_video": v0.get("start_time"),
        "codec_tag": v0.get("codec_tag") if v_streams else a0.get("codec_tag"),
        "color_range": v0.get("color_range"),
        "color_space": v0.get("color_space"),
        "color_transfer": v0.get("color_transfer"),
        "color_primaries": v0.get("color_primaries"),
        "audio_codec_name": a0.get("codec_name") if a_streams else None,
        "audio_codec_tag": a0.get("codec_tag") if a_streams else None,
        "sample_rate": a0.get("sample_rate") if a_streams else None,
        "channels": a0.get("channels") if a_streams else None,
        "channel_layout": a0.get("channel_layout") if a_streams else None,
        "audio_start_time": a0.get("start_time") if a_streams else None,
        "streams": out_streams,
        "frame_timing": timing,
        "moov_position": layout.get("moov_position"),
    }
    return summary


def _float_or_none(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def check_expected_props(case: dict, summary: dict) -> dict:
    checks = {}
    ep = case.get("expected_props") or {}

    def cmp_key(name, actual, expected):
        checks[name] = {"expected": expected, "actual": actual, "ok": actual == expected}

    mapping = {
        "codec_name": "codec_name", "profile": "profile", "pix_fmt": "pix_fmt",
        "width": "width", "height": "height", "r_frame_rate": "r_frame_rate",
        "codec_tag": "codec_tag", "audio_codec_tag": "audio_codec_tag",
        "audio_codec_name": "audio_codec_name",
        "sample_rate": "sample_rate", "channels": "channels",
        "channel_layout": "channel_layout", "color_space": "color_space",
        "color_transfer": "color_transfer", "color_primaries": "color_primaries",
    }
    for k, target in mapping.items():
        if k in ep:
            cmp_key(k, summary.get(target), ep[k])

    if "rotation" in ep:
        rots = [s.get("rotation") for s in summary.get("streams", []) if s.get("rotation") is not None]
        cmp_key("rotation", rots[0] if rots else None, ep["rotation"])
    if "vfr" in ep:
        cmp_key("vfr", summary["frame_timing"]["is_vfr_measured"], ep["vfr"])
    if "moov_after_mdat" in ep:
        cmp_key("moov_after_mdat", summary.get("moov_position") == "after_mdat", ep["moov_after_mdat"])
    if "moov_before_mdat" in ep:
        cmp_key("moov_before_mdat", summary.get("moov_position") == "before_mdat", ep["moov_before_mdat"])
    if "min_format_bitrate_mbps" in ep:
        br_mbps = (summary.get("bit_rate") or 0) / 1e6
        checks["min_format_bitrate_mbps"] = {
            "expected_min": ep["min_format_bitrate_mbps"], "actual": round(br_mbps, 3),
            "ok": br_mbps >= ep["min_format_bitrate_mbps"],
        }
    if "nonzero_start_time" in ep:
        st = summary.get("start_time")
        cmp_key("nonzero_start_time", bool(st is not None and abs(st) > 1e-3), ep["nonzero_start_time"])
    if "video_stream_count" in ep:
        cmp_key("video_stream_count", summary.get("nb_video_streams"), ep["video_stream_count"])
    if "audio_stream_count" in ep:
        cmp_key("audio_stream_count", summary.get("nb_audio_streams"), ep["audio_stream_count"])
    return checks


def run_selfchecks(case: dict, ffmpeg: str, ffprobe: str, path: Path, summary: dict | None) -> dict:
    res = {}
    # 即使 ffprobe 失败（如损坏文件、HE-AAC 异常 bitstream），也直接跑 ffmpeg -map 解码以捕获真实解码器报错
    n_v = summary.get("nb_video_streams") if summary else (0 if case.get("audio_only") else 1)
    n_a = summary.get("nb_audio_streams") if summary else 1

    r = run_cmd([ffmpeg, "-v", "error", "-i", str(path), "-map", "0:v:0", "-f", "null", "-"], timeout=180)
    if n_v != 0 or r["returncode"] == 0:
        res["decode_video"] = {
            "ok": r["returncode"] == 0, "returncode": r["returncode"],
            "elapsed_sec": r["elapsed_sec"], "stderr_tail": r["stderr"][-800:],
        }
    else:
        res["decode_video"] = {"skipped": True, "reason": "no video stream (ffmpeg map returned rc!=0)", "stderr_tail": r["stderr"][-400:]}

    r = run_cmd([ffmpeg, "-v", "error", "-i", str(path), "-map", "0:a:0", "-f", "null", "-"], timeout=180)
    if n_a != 0 or r["returncode"] == 0:
        res["decode_audio"] = {
            "ok": r["returncode"] == 0, "returncode": r["returncode"],
            "elapsed_sec": r["elapsed_sec"], "stderr_tail": r["stderr"][-800:],
        }
    else:
        res["decode_audio"] = {"skipped": True, "reason": "no audio stream (ffmpeg map returned rc!=0)", "stderr_tail": r["stderr"][-400:]}

    if summary is not None:
        # 非黑帧与帧推进抽帧验证（纯 stdlib 读取 rawvideo gray 流）
        if summary.get("nb_video_streams", 0) > 0:
            dur = summary.get("duration") or case["duration"]
            t_a = 0.2
            t_b = min(max(0.8, dur * 0.55), max(0.3, dur - 0.25))
            visual = _visual_sample_check(ffmpeg, path, t_a, t_b)
            res["visual_frame_sample"] = visual
        else:
            res["visual_frame_sample"] = {"skipped": True, "reason": "no video stream"}

        # volumedetect 验证音频非静音
        if summary.get("nb_audio_streams", 0) > 0:
            r = run_cmd([ffmpeg, "-hide_banner", "-i", str(path), "-map", "0:a:0",
                         "-af", "volumedetect", "-f", "null", "-"], timeout=120)
            mean_v, max_v = None, None
            for line in r["stderr"].splitlines():
                if "mean_volume:" in line:
                    try:
                        mean_v = float(line.split("mean_volume:")[1].split("dB")[0].strip())
                    except ValueError:
                        pass
                if "max_volume:" in line:
                    try:
                        max_v = float(line.split("max_volume:")[1].split("dB")[0].strip())
                    except ValueError:
                        pass
            res["audio_volumedetect"] = {
                "ok": r["returncode"] == 0 and max_v is not None and max_v > -60.0,
                "returncode": r["returncode"], "mean_volume_db": mean_v, "max_volume_db": max_v,
            }
        else:
            res["audio_volumedetect"] = {"skipped": True, "reason": "no audio stream"}
    else:
        res["visual_frame_sample"] = {"skipped": True, "reason": "ffprobe failed, no stream info"}
        res["audio_volumedetect"] = {"skipped": True, "reason": "ffprobe failed, no stream info"}
    return res


def _visual_sample_check(ffmpeg: str, path: Path, t_a: float, t_b: float) -> dict:
    def grab(t: float):
        r = subprocess.run([
            ffmpeg, "-v", "error", "-ss", f"{t:.3f}", "-i", str(path),
            "-frames:v", "1", "-vf", "scale=64:36", "-f", "rawvideo", "-pix_fmt", "gray", "-"
        ], capture_output=True, timeout=60)
        return r.stdout if r.returncode == 0 else b""

    ba, bb = grab(t_a), grab(t_b)
    if len(ba) != 2304 or len(bb) != 2304:
        return {"ok": False, "error": "failed to decode sample gray frames", "bytes_a": len(ba), "bytes_b": len(bb)}
    mean_a = sum(ba) / len(ba)
    mean_b = sum(bb) / len(bb)
    diff = sum(abs(x - y) for x, y in zip(ba, bb)) / len(ba)
    non_black = mean_a > 12.0 and mean_b > 12.0
    advances = diff > 1.0
    return {
        "ok": non_black and advances,
        "sample_times": [t_a, round(t_b, 3)],
        "mean_luma_t0": round(mean_a, 2),
        "mean_luma_t1": round(mean_b, 2),
        "mean_abs_pixel_diff": round(diff, 2),
        "non_black": non_black,
        "frame_advances": advances,
    }


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def resolve_binary(explicit: str | None, default_tc: Path, name: str) -> str:
    if explicit:
        return str(Path(explicit).resolve())
    if default_tc.is_file():
        return str(default_tc)
    found = shutil.which(name)
    if found:
        return found
    return str(default_tc)


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Generate MP4 codec/property compatibility fixtures and manifest.")
    p.add_argument("--out", default=str(DEFAULT_OUT), help="输出目录（默认仓库外 .mp4-compat-work/fixtures）")
    p.add_argument("--ffmpeg", default=None, help="ffmpeg.exe 路径（默认优先项目 .toolchain/ffmpeg）")
    p.add_argument("--ffprobe", default=None, help="ffprobe.exe 路径")
    p.add_argument("--group", default="all", help="all | video | audio | props（也支持逗号分隔多组）")
    p.add_argument("--only", default="", help="逗号分隔的用例 ID 列表，指定后覆盖 --group 过滤")
    p.add_argument("--force", action="store_true", help="即使文件已存在也强制重新生成")
    p.add_argument("--manifest", default=None, help="manifest.json 输出路径（默认 <out>/manifest.json）")
    p.add_argument("--summary-json", default=str(DEFAULT_SUMMARY_JSON),
                   help="精简汇总 JSON 输出路径；传空字符串 '' 表示不写")
    return p.parse_args(argv)


def load_existing_manifest(path: Path) -> dict:
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
    return {}


def is_fixture_valid(c: dict) -> bool | None:
    if not c["generation"]["generated"]:
        return None
    if c["intent"] != "playback":
        return None  # 负样本不参与有效正样本判定
    if not c.get("ffprobe_summary"):
        return False
    return _quick_decode_ok(c)


def build_summary_dict(manifest: dict, ffmpeg_info: dict) -> dict:
    cases = manifest["cases"]
    succ = [c for c in cases if c["generation"]["generated"]]
    gen_fail = [c for c in cases if not c["generation"]["generated"]]
    exp_fail = [c for c in gen_fail if c["intent"] == "expected_muxer_failure"]
    unexp_fail = [c for c in gen_fail if c["intent"] != "expected_muxer_failure"]
    neg_cases = [c for c in succ if c["intent"] in ("negative_corrupt", "negative_container")]
    reg_cases = [c for c in succ if c["intent"] == "playback"]
    invalid_fixtures = [c for c in reg_cases if not is_fixture_valid(c)]
    valid_playback_fixtures = [c for c in reg_cases if is_fixture_valid(c)]

    prop_failed = []
    for c in valid_playback_fixtures:
        for k, chk in (c.get("property_checks") or {}).items():
            if not chk.get("ok"):
                prop_failed.append({"id": c["id"], "check": k, **chk})

    by_group = {}
    for g in GROUPS:
        by_group[g] = {
            "defined": sum(1 for c in cases if c["group"] == g),
            "generated": sum(1 for c in succ if c["group"] == g),
            "generation_failed": sum(1 for c in gen_fail if c["group"] == g),
            "valid_playback_fixtures": sum(1 for c in valid_playback_fixtures if c["group"] == g),
        }

    return {
        "schema_version": 1,
        "generated_at": manifest["generated_at"],
        "generator_script": "scripts/generate_mp4_codec_fixtures.py",
        "ffmpeg": ffmpeg_info,
        "out_dir": manifest["out_dir"],
        "manifest_path": manifest["manifest_path"],
        "totals": {
            "total_cases_in_manifest": len(cases),
            "generated_success": len(succ),
            "generation_failed": len(gen_fail),
            "expected_muxer_failures": len(exp_fail),
            "unexpected_generation_failures": len(unexp_fail),
            "playback_intent_generated": len(reg_cases),
            "valid_playback_fixtures_selfcheck_passed": len(valid_playback_fixtures),
            "invalid_self_produced_playback_fixtures": len(invalid_fixtures),
            "intentional_negative_samples_generated": len(neg_cases),
            "property_check_failures_count": len(prop_failed),
            "total_size_mb": round(sum((c.get("size_bytes") or 0) for c in succ) / (1024 * 1024), 2),
        },
        "by_group": by_group,
        "generation_failures": [
            {
                "id": c["id"], "intent": c["intent"], "category": c["generation"].get("failure_category"),
                "expected": c["intent"] == "expected_muxer_failure",
                "reason": c["generation"].get("failure_reason"),
                "stderr_excerpt": (c["generation"].get("stderr_tail") or "")[-400:],
            }
            for c in gen_fail
        ],
        "invalid_self_produced_fixtures_detail": [
            {
                "id": c["id"],
                "reason": "生成退出码为 0 但 ffprobe 或 FFmpeg 解码/非黑帧自检未通过，属工具链产出的坏素材，不得归为播放器不支持",
                "ffprobe_returncode": c.get("ffprobe_raw_returncode"),
                "ffprobe_error_tail": (c.get("ffprobe_error_tail") or "")[-500:],
                "decode_selfcheck": c.get("decode_selfcheck"),
            }
            for c in invalid_fixtures
        ],
        "property_check_failures": prop_failed,
        "cases_compact": [
            {
                "id": c["id"],
                "group": c["group"],
                "intent": c["intent"],
                "title": c["title"],
                "filename": c["filename"],
                "path": c["path"],
                "tags": c["tags"],
                "generated": c["generation"]["generated"],
                "fixture_valid_for_playback_matrix": is_fixture_valid(c),
                "size_bytes": c.get("size_bytes"),
                "sha256": c.get("sha256"),
                "format_name": (c.get("ffprobe_summary") or {}).get("format_name"),
                "duration": (c.get("ffprobe_summary") or {}).get("duration"),
                "bit_rate": (c.get("ffprobe_summary") or {}).get("bit_rate"),
                "video": {
                    k: (c.get("ffprobe_summary") or {}).get(k)
                    for k in ("codec_name", "profile", "level", "pix_fmt", "width", "height",
                              "r_frame_rate", "avg_frame_rate", "codec_tag", "color_space",
                              "color_transfer", "color_primaries")
                } if (c.get("ffprobe_summary") or {}).get("nb_video_streams") else None,
                "audio": {
                    k: (c.get("ffprobe_summary") or {}).get(k)
                    for k in ("audio_codec_name", "sample_rate", "channels", "channel_layout", "audio_codec_tag")
                } if (c.get("ffprobe_summary") or {}).get("nb_audio_streams") else None,
                "nb_video_streams": (c.get("ffprobe_summary") or {}).get("nb_video_streams"),
                "nb_audio_streams": (c.get("ffprobe_summary") or {}).get("nb_audio_streams"),
                "start_time": (c.get("ffprobe_summary") or {}).get("start_time"),
                "moov_position": (c.get("ffprobe_summary") or {}).get("moov_position"),
                "rotation": next((s.get("rotation") for s in (c.get("ffprobe_summary") or {}).get("streams", []) if s.get("rotation") is not None), None),
                "is_vfr_measured": ((c.get("ffprobe_summary") or {}).get("frame_timing") or {}).get("is_vfr_measured"),
                "decode_selfcheck_ok": _quick_decode_ok(c),
                "property_checks_all_ok": all(v.get("ok") for v in (c.get("property_checks") or {}).values()),
                "notes": c["notes"],
            }
            for c in cases
        ],
    }


def _quick_decode_ok(c):
    sc = c.get("decode_selfcheck") or {}
    results = []
    for k in ("decode_video", "decode_audio", "visual_frame_sample"):
        v = sc.get(k) or {}
        if not v.get("skipped") and v:
            results.append(bool(v.get("ok")))
    return all(results) if results else False


def main(argv=None) -> int:
    args = parse_args(argv)
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = Path(args.manifest).resolve() if args.manifest else (out_dir / "manifest.json")
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    ffmpeg = resolve_binary(args.ffmpeg, DEFAULT_TOOLCHAIN_FFMPEG, "ffmpeg")
    ffprobe = resolve_binary(args.ffprobe, DEFAULT_TOOLCHAIN_FFPROBE, "ffprobe")

    ver_res = run_cmd([ffmpeg, "-version"], timeout=15)
    ver_lines = (ver_res["stdout"] or ver_res["stderr"]).splitlines()
    fp_ver_res = run_cmd([ffprobe, "-version"], timeout=15)
    fp_ver_lines = (fp_ver_res["stdout"] or fp_ver_res["stderr"]).splitlines()
    ffmpeg_info = {
        "ffmpeg_path": ffmpeg,
        "ffprobe_path": ffprobe,
        "version_banner": ver_lines[0] if ver_lines else "unknown",
        "version_detail": "\n".join(ver_lines[:6]),
        "ffprobe_version_banner": fp_ver_lines[0] if fp_ver_lines else "unknown",
        "ffprobe_version_detail": "\n".join(fp_ver_lines[:4]),
        "version_mismatch_warning": (
            "工具链中 ffmpeg.exe 与 ffprobe.exe 版本不一致（2018 N-92722 vs 2023-02-13 gyan.dev FFmpeg 6.0-dev）。"
            "封装失败/解码自检结论以同一工具链自洽性交叉验证为准。"
        ) if (ver_lines and fp_ver_lines and ver_lines[0].split()[2] != fp_ver_lines[0].split()[2]) else None,
    }
    print(f"[INFO] FFmpeg: {ffmpeg_info['version_banner']}", flush=True)
    print(f"[INFO] FFprobe: {ffmpeg_info['ffprobe_version_banner']}", flush=True)

    all_cases = build_cases()
    by_id = {c["id"]: c for c in all_cases}

    # 过滤本次执行集合
    if args.only:
        wanted = [x.strip() for x in args.only.split(",") if x.strip()]
        unknown = [w for w in wanted if w not in by_id]
        if unknown:
            print(f"[ERROR] Unknown --only case ids: {unknown}", file=sys.stderr)
            return 2
        selected = [by_id[w] for w in wanted]
    else:
        groups_req = {g.strip() for g in args.group.split(",") if g.strip()}
        if "all" not in groups_req:
            bad = groups_req - set(GROUPS)
            if bad:
                print(f"[ERROR] Unknown --group values: {sorted(bad)}; allowed: all,{','.join(GROUPS)}", file=sys.stderr)
                return 2
        selected = [c for c in all_cases if "all" in groups_req or c["group"] in groups_req]

    print(f"[INFO] Selected {len(selected)} cases -> {out_dir}", flush=True)

    existing = load_existing_manifest(manifest_path)
    existing_map = {c["id"]: c for c in (existing.get("cases") or [])}

    for idx, case in enumerate(selected, 1):
        cid = case["id"]
        out_file = out_dir / case["filename"]
        rec = {
            "id": cid,
            "group": case["group"],
            "title": case["title"],
            "intent": case["intent"],
            "tags": case["tags"],
            "notes": case["notes"],
            "filename": case["filename"],
            "path": str(out_file),
            "spec": {
                "width": case["width"], "height": case["height"], "fps": case["fps"],
                "duration_nominal": case["duration"], "pix_fmt_target": case["pix_fmt_filter"],
                "expected_failure_reason": case["expected_failure_reason"],
            },
            "generation": {},
            "ffprobe_summary": None,
            "ffprobe_raw_returncode": None,
            "container_layout": None,
            "property_checks": {},
            "decode_selfcheck": {},
            "size_bytes": None,
            "sha256": None,
            "mtime_iso": None,
        }

        need_gen = args.force or not out_file.is_file() or out_file.stat().st_size == 0
        gen_info = {
            "regenerated": bool(need_gen),
            "command": [],
            "command_shell_preview": "",
            "returncode": None,
            "elapsed_sec": 0.0,
            "generated": False,
            "failure_category": None,
            "failure_reason": None,
            "stderr_tail": "",
            "postprocess": None,
        }

        if need_gen:
            if out_file.exists():
                out_file.unlink()
            cmd = build_ffmpeg_args(case, ffmpeg, out_file)
            gen_info["command"] = cmd
            gen_info["command_shell_preview"] = subprocess.list2cmdline(cmd)
            r = run_cmd(cmd, timeout=360)
            gen_info["returncode"] = r["returncode"]
            gen_info["elapsed_sec"] = r["elapsed_sec"]
            gen_info["stderr_tail"] = r["stderr"][-2000:]
            # 部分失败用例 ffmpeg 会留下 0 字节残骸文件
            file_ok = out_file.is_file() and out_file.stat().st_size > 0
            if r["returncode"] == 0 and file_ok:
                try:
                    gen_info["postprocess"] = postprocess_file(case, out_file)
                except Exception as e:  # noqa: BLE001
                    r["returncode"] = -99
                    gen_info["returncode"] = -99
                    gen_info["stderr_tail"] += f"\nPostprocess exception: {e}"
                    gen_info["failure_category"] = "postprocess_error"
                    gen_info["failure_reason"] = str(e)

            if gen_info["returncode"] == 0 and out_file.is_file() and out_file.stat().st_size > 0:
                gen_info["generated"] = True
            else:
                # 清理 0 字节残骸避免后续误用（保留非空的损坏文件供负样本测试）
                if out_file.exists() and out_file.stat().st_size == 0:
                    try:
                        out_file.unlink()
                    except OSError:
                        pass
                cat, human = classify_generation_failure(gen_info["stderr_tail"])
                if gen_info["failure_category"]:
                    cat = gen_info["failure_category"]
                gen_info["failure_category"] = cat
                gen_info["failure_reason"] = human
        else:
            gen_info["command"] = build_ffmpeg_args(case, ffmpeg, out_file)
            gen_info["command_shell_preview"] = subprocess.list2cmdline(gen_info["command"])
            gen_info["returncode"] = 0
            gen_info["generated"] = True
            print(f"  [{idx}/{len(selected)}] {cid}: reuse existing file (use --force to regenerate)", flush=True)

        rec["generation"] = gen_info

        if gen_info["generated"]:
            layout = scan_mp4_boxes(out_file)
            rec["container_layout"] = layout
            # 负样本（故意损坏/容器伪装）也如实跑 ffprobe 与解码自检，结果单独按 intent 归类
            probe_cmd = [ffprobe, "-v", "warning", "-print_format", "json",
                         "-show_format", "-show_streams", "-show_frames", str(out_file)]
            pr = run_cmd(probe_cmd, timeout=180)
            rec["ffprobe_raw_returncode"] = pr["returncode"]
            if pr["returncode"] == 0 and pr["stdout"].strip():
                raw_json = json.loads(pr["stdout"])
                summary = summarize_ffprobe(raw_json, layout)
                rec["ffprobe_summary"] = summary
                rec["property_checks"] = check_expected_props(case, summary)
            else:
                rec["ffprobe_error_tail"] = pr["stderr"][-1500:]

            rec["decode_selfcheck"] = run_selfchecks(case, ffmpeg, ffprobe, out_file, rec["ffprobe_summary"])
            rec["fixture_valid_for_playback_matrix"] = is_fixture_valid(rec)
            st = out_file.stat()
            rec["size_bytes"] = st.st_size
            rec["mtime_iso"] = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()
            # 正样本计算 sha256（全部 <30MB 很快；故意截断/改坏的也算哈希以便追踪）
            rec["sha256"] = sha256_file(out_file)
            print(f"  [{idx}/{len(selected)}] {cid}: GENERATED ({st.st_size/1024:.0f} KB) "
                  f"selfcheck_valid={rec['fixture_valid_for_playback_matrix']} "
                  f"decode/visual_ok={_quick_decode_ok(rec)} intent={case['intent']}", flush=True)
        else:
            print(f"  [{idx}/{len(selected)}] {cid}: GENERATION_FAILED "
                  f"({gen_info['failure_category']}) expected={case['intent']=='expected_muxer_failure'}", flush=True)

        existing_map[cid] = rec
        # 每完成一个用例增量落盘 manifest，防中途意外丢失
        ordered_ids = [c["id"] for c in all_cases]
        merged_cases = [existing_map[k] for k in ordered_ids if k in existing_map]
        merged_cases += [v for k, v in existing_map.items() if k not in ordered_ids]
        manifest = {
            "schema_version": 1,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "ffmpeg_info": ffmpeg_info,
            "out_dir": str(out_dir),
            "manifest_path": str(manifest_path),
            "cases": merged_cases,
        }
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    manifest = load_existing_manifest(manifest_path)
    summary = build_summary_dict(manifest, manifest.get("ffmpeg_info") or ffmpeg_info)
    # manifest 顶层也写一份汇总统计（不含大段 frames 数组，前面已剔除）
    manifest["summary_totals"] = summary["totals"]
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.summary_json:
        sj = Path(args.summary_json).resolve()
        sj.parent.mkdir(parents=True, exist_ok=True)
        sj.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[INFO] Summary JSON written: {sj}", flush=True)

    t = summary["totals"]
    print(f"[DONE] total={t['total_cases_in_manifest']} generated={t['generated_success']} "
          f"gen_failed={t['generation_failed']} (expected_muxer_fail={t['expected_muxer_failures']}, "
          f"unexpected={t['unexpected_generation_failures']}) "
          f"valid_playback_fixtures={t['valid_playback_fixtures_selfcheck_passed']} "
          f"invalid_self_produced={t['invalid_self_produced_playback_fixtures']} "
          f"prop_check_fails={t['property_check_failures_count']} sizeMB={t['total_size_mb']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
