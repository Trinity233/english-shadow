#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 English Shadow MKV 测试素材集（A–E 类），完全离线、无需 MKVToolNix。

用法（在 english-shadow 目录执行）：
    python scripts/gen_mkv_fixtures.py [--out test-media/mkv]

说明：
- 生成产物默认写入已被 .gitignore 忽略的 `test-media/mkv/`，避免大二进制进入版本库。
- 同时写出 `manifest.json` 记录预期编码、Matroska TrackNumber、预期外挂匹配/反例清单，供 E2E 断言。
- C 类使用视频、音轨、字幕交错封装：字幕轨的 Matroska TrackNumber=[3,5,6]、0 基 mkvTrackIndex=[2,4,5]、
  FFmpeg stream.index=[2,4,5]、libmpv sid=[1,2,3] 互不混用；非连续 TrackNumber 另由 Rust EBML 单测覆盖。
"""
from __future__ import annotations

import argparse
import json
import struct
import subprocess
from pathlib import Path
from typing import Dict, List, Tuple

ES_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = ES_DIR.parent
DEFAULT_FFMPEG_DIR = ROOT_DIR / ".toolchain" / "ffmpeg"


def run(cmd: List[str]) -> None:
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise RuntimeError(f"命令失败 rc={p.returncode}: {' '.join(cmd)}\nstderr={p.stderr[-1200:]}")


# ---------------------------------------------------------------------------
# EBML 读取定位：用于把真实 MKV 内字幕轨 TrackNumber 原地改写为不连续编号
# ---------------------------------------------------------------------------

def read_id_size(data: bytes, pos: int) -> Tuple[int, int, int, bool]:
    first = data[pos]
    mask = 0x80
    w1 = 1
    while not (first & mask):
        mask >>= 1
        w1 += 1
        if w1 > 8:
            raise ValueError("id vint too long")
    eid = first
    for i in range(1, w1):
        eid = (eid << 8) | data[pos + i]

    p = pos + w1
    sfirst = data[p]
    smask = 0x80
    w2 = 1
    while not (sfirst & smask):
        smask >>= 1
        w2 += 1
        if w2 > 8:
            raise ValueError("size vint too long")
    size = sfirst & (smask - 1)
    all_ones = (sfirst & (smask - 1)) == (smask - 1)
    for i in range(1, w2):
        b = data[p + i]
        size = (size << 8) | b
        if b != 0xFF:
            all_ones = False
    return eid, size, p + w2, all_ones


def find_track_numbers_in_file(mkv: Path) -> List[Tuple[int, int, int]]:
    """返回 [(payload_offset, size, track_type), ...] 仅 TrackNumber 的偏移列表（按文件顺序）。"""
    data = mkv.read_bytes()
    results: List[Tuple[int, int, int]] = []

    def walk(start: int, end: int, depth: int) -> None:
        pos = start
        while pos < end:
            try:
                eid, size, ds, unk = read_id_size(data, pos)
            except Exception:
                return
            de = end if unk else min(end, ds + size)
            if eid == 0xAE:  # TrackEntry
                tnum = None
                ttype = None
                q = ds
                while q < de:
                    cid, csz, cds, cunk = read_id_size(data, q)
                    cde = de if cunk else min(de, cds + csz)
                    if cid == 0xD7:
                        tnum = (cds, csz)
                    elif cid == 0x83:
                        ttype = int.from_bytes(data[cds:cde], "big")
                    q = cde
                if tnum is not None and ttype is not None:
                    results.append((tnum[0], tnum[1], ttype))
            elif eid in (0x18538067, 0x1654AE6B) and depth < 6:
                walk(ds, de, depth + 1)
            pos = de if de > pos else end

    walk(0, len(data), 0)
    return results


def subtitle_track_numbers(mkv: Path) -> List[int]:
    """读取字幕轨 TrackEntry 的 EBML TrackNumber（只读，不修改文件）。

    注意：Matroska 数据块头同样引用 TrackNumber，绝不能只改 TrackEntry 而不改块头。
    """
    data = mkv.read_bytes()
    vals = []
    for off, sz, tt in find_track_numbers_in_file(mkv):
        if tt == 17:
            vals.append(int.from_bytes(data[off:off + sz], "big"))
    return vals


# ---------------------------------------------------------------------------
# PGS（S_HDMV/PGS）最小可见位图素材生成
# 已用 bundled FFmpeg pgssub 解码 + PyAV BitmapSubtitle 验证矩形尺寸/坐标
# ---------------------------------------------------------------------------

def pgs_segment(seg_type: int, payload: bytes, pts: int) -> bytes:
    return b"PG" + struct.pack(">II", pts, 0) + bytes([seg_type]) + struct.pack(">H", len(payload)) + payload


def build_pgs_sup() -> bytes:
    vw, vh = 640, 360
    out = bytearray()

    def add_display(pts: int, comp_no: int, state: int, rects: List[Tuple[int, int, int, int]]) -> None:
        # 支持最多 2 个并排位图对象，用于区分不同语言/样式显示
        pcs = struct.pack(">HHBHBBBB", vw, vh, 0x10, comp_no, state, 0, 0, len(rects))
        for idx, (x, y, w, h) in enumerate(rects):
            pcs += struct.pack(">HBBHH", idx + 1, 0, 0, x, y)
        out.extend(pgs_segment(0x16, pcs, pts))
        for idx, (x, y, w, h) in enumerate(rects):
            obj_id = idx + 1
            out.extend(pgs_segment(0x17, struct.pack(">HHHHH", 0, x, y, w, h), pts))
            # PDS: palette_id, version + 256 项 (color_id, Y, Cr, Cb, A)
            pds = bytes([0, 1]) + b"".join(
                bytes([c, 235 if c in (1, 2) else 16, 128 if c != 2 else 110, 128, 255 if c != 0 else 0])
                for c in range(256)
            )
            out.extend(pgs_segment(0x14, pds, pts))
            # ODS: 逐像素索引编码（非零字节 c 表示 1 个像素），每行 00 00 换行
            color_idx = 1 if idx == 0 else 2
            rle = (bytes([color_idx]) * w + b"\x00\x00") * h
            ods = (
                struct.pack(">HBB", obj_id, 1, 0x80)
                + (4 + len(rle)).to_bytes(3, "big")
                + struct.pack(">HH", w, h)
                + rle
            )
            out.extend(pgs_segment(0x15, ods, pts))
        out.extend(pgs_segment(0x80, b"", pts + 10))

    # 1.0s ~ 2.6s 左上/底部白块 240x28，3.0s ~ 4.6s 不同宽度块，5.0s 清屏（空 PCS）
    add_display(90000, 1, 0x80, [(80, 290, 240, 28)])
    add_display(234000, 2, 0x00, [])
    add_display(270000, 3, 0x00, [(160, 285, 320, 30)])
    add_display(414000, 4, 0x00, [])
    return bytes(out)


# ---------------------------------------------------------------------------
# VobSub（S_VOBSUB）最小可见 SPU + .idx/.sub 素材生成
# 已用 FFmpeg dvdsub 解码从 MKV 解出 188 字节位图编码（两个完整矩形）
# ---------------------------------------------------------------------------

def make_spu(x1: int, y1: int, w: int, h: int, end_date: int) -> bytes:
    x2, y2 = x1 + w - 1, y1 + h - 1
    darea = bytes([
        (x1 >> 4) & 0xFF, ((x1 & 0xF) << 4) | ((x2 >> 8) & 0xF), x2 & 0xFF,
        (y1 >> 4) & 0xFF, ((y1 & 0xF) << 4) | ((y2 >> 8) & 0xF), y2 & 0xFF,
    ])
    f1 = b"\x00\x03" * ((h + 1) // 2)
    f2 = b"\x00\x03" * (h // 2)
    rle1_off = 4
    rle2_off = rle1_off + len(f1)
    seq1_off = (rle2_off + len(f2) + 3) & ~3
    cmd1 = (
        b"\x03\x44\x44"          # SET_COLOR: colormap 0..3 都映射到调色板 index 4 (FFFFFF 白)
        + b"\x04\xff\xff"        # SET_CONTR: 4 个 alpha 全部 15 (完全不透明)
        + b"\x05" + darea        # SET_DAREA
        + b"\x06" + struct.pack(">HH", rle1_off, rle2_off)  # SET_DSPXA
        + b"\x01\xff"            # STA_DSP + CMD_END
    )
    seq2_off = seq1_off + 4 + len(cmd1)
    seq1 = struct.pack(">HH", 0, seq2_off) + cmd1
    seq2 = struct.pack(">HH", end_date, seq2_off) + b"\x02\xff"  # STP_DSP + CMD_END
    body = f1 + f2
    body += b"\x00" * (seq1_off - 4 - len(body)) + seq1 + seq2
    total = 4 + len(body)
    return struct.pack(">HH", total, seq1_off) + body


def make_pes(substream_id: int, payload: bytes) -> bytes:
    return (
        b"\x00\x00\x01\xbd"
        + struct.pack(">H", 4 + len(payload))
        + b"\x80\x00\x00"
        + bytes([substream_id])
        + payload
    )


def idx_ts(ms: int) -> str:
    return f"{ms // 3600000:02d}:{(ms // 60000) % 60:02d}:{(ms // 1000) % 60:02d}:{ms % 1000:03d}"


def build_vobsub_pair(base: Path) -> Tuple[Path, Path]:
    palette = ["000000", "3A3A3A", "7F7F7F", "B4B4B4", "FFFFFF"] + ["808080"] * 11
    header = (
        "# VobSub index file, v7 (do not modify this line!)\n"
        "size: 640, 360\n"
        "org: 0, 0\n"
        "scale: 100%, 100%\n"
        "alpha: 100%\n"
        "smooth: OFF\n"
        "fadein/out: 50, 50\n"
        "align: OFF at LEFT TOP\n"
        "time offset: 0\n"
        "forced subs: OFF\n"
        "lang: en\n"
        f"palette: {', '.join(palette)}\n"
    )
    sub = bytearray()
    lines = []
    for t_ms, x in [(1000, 90), (3000, 150)]:
        lines.append(f"timestamp: {idx_ts(t_ms)}, filepos: {len(sub):010x}\n")
        sub.extend(make_pes(0x20, make_spu(x, 285, 260, 30, int(1500 * 90 / 1024))))
    idx = base.with_suffix(".idx")
    sub_p = base.with_suffix(".sub")
    idx.write_text(header + "id: en, index: 0\n" + "".join(lines), encoding="ascii")
    sub_p.write_bytes(bytes(sub))
    return idx, sub_p


# ---------------------------------------------------------------------------
# 字幕文本内容
# ---------------------------------------------------------------------------

EN_SRT = """1
00:00:00,800 --> 00:00:02,600
First embedded English line.

2
00:00:03,000 --> 00:00:05,200
Second English sentence for shadowing.

3
00:00:05,600 --> 00:00:07,400
Practice makes progress.
"""

JA_SRT = """1
00:00:01,000 --> 00:00:02,800
日本語の字幕テストです。

2
00:00:03,200 --> 00:00:05,500
シャドーイングを練習します。
"""

ZH_ASS = """[Script Info]
Title: MKV Embedded Chinese ASS
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: CNStyle,Microsoft YaHei,42,&H00FFFFFF,&H000000FF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,2,1,2,40,40,36,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.80,CNStyle,,0,0,0,,第一条中文内嵌样式字幕
Dialogue: 0,0:00:03.20,0:00:05.40,CNStyle,,0,0,0,,{\\i1}斜体中文{\\i0}第二句练习内容
Dialogue: 0,0:00:05.80,0:00:07.50,CNStyle,,0,0,0,,第三条中文跟读句子
"""


def probe_json(fp: Path, path: Path) -> dict:
    p = subprocess.run(
        [str(fp), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return json.loads(p.stdout)


def verify_mkv_streams(fp: Path, path: Path, expected_sub_codecs: List[str]) -> List[dict]:
    info = probe_json(fp, path)
    subs = [s for s in info["streams"] if s.get("codec_type") == "subtitle"]
    got = [s.get("codec_name") for s in subs]
    assert got == expected_sub_codecs, f"{path.name} 字幕流不符: got={got} expected={expected_sub_codecs}"
    videos = [s for s in info["streams"] if s.get("codec_type") == "video"]
    assert len(videos) >= 1 and (videos[0].get("width") or 0) > 0, f"{path.name} 无有效视频流"
    return info["streams"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ES_DIR / "test-media" / "mkv"))
    ap.add_argument("--ffmpeg-dir", default=str(DEFAULT_FFMPEG_DIR))
    args = ap.parse_args()

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    fdir = Path(args.ffmpeg_dir).resolve()
    FF = str(fdir / "ffmpeg.exe")
    FP = Path(fdir / "ffprobe.exe")

    tmp = out / "_build_text"
    tmp.mkdir(parents=True, exist_ok=True)
    en_srt = tmp / "en.srt"
    en_srt.write_text(EN_SRT, encoding="utf-8")
    ja_srt = tmp / "ja.srt"
    ja_srt.write_text(JA_SRT, encoding="utf-8")
    zh_ass = tmp / "zh.ass"
    zh_ass.write_text(ZH_ASS, encoding="utf-8")

    manifest: Dict[str, object] = {"fixtures": {}, "notes": []}

    # ---------------- A 类：无内嵌字幕 ----------------
    a_clean_dir = out / "A_clean"
    a_clean_dir.mkdir(parents=True, exist_ok=True)
    a_no_sub = a_clean_dir / "A_no_sub.mkv"
    run([FF, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=10",
         "-f", "lavfi", "-i", "sine=frequency=523.25:duration=10",
         "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "96k", "-metadata:s:a:0", "language=eng", str(a_no_sub)])
    verify_mkv_streams(FP, a_no_sub, [])
    manifest["fixtures"]["A_no_sub"] = str(a_no_sub)

    # A 类允许 AI 字幕识别：使用 test_c 实测可稳定产出真实字幕的对白片段封装成 MKV（无内嵌字幕）
    real_src = ES_DIR / "test-media" / "风骚律师 0101.mp4"
    a_speech_dir = out / "A_speech"
    a_speech_dir.mkdir(parents=True, exist_ok=True)
    a_speech = a_speech_dir / "A_speech_for_asr.mkv"
    if real_src.is_file():
        run([FF, "-y", "-v", "error", "-ss", "315", "-t", "22", "-i", str(real_src),
             "-map", "0:v:0", "-map", "0:a:0",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "128k", str(a_speech)])
        verify_mkv_streams(FP, a_speech, [])
    manifest["fixtures"]["A_speech_for_asr"] = str(a_speech) if a_speech.is_file() else None

    # ---------------- B 类：单条文本字幕（H264+UTF8, HEVC+UTF8, H264+ASS）----------------
    b1 = out / "B1_h264_utf8.mkv"
    run([FF, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=8",
         "-f", "lavfi", "-i", "sine=frequency=600:duration=8",
         "-i", str(en_srt), "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-c:s:0", "srt",
         "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=English UTF8 Only", "-disposition:s:0", "default",
         str(b1)])
    verify_mkv_streams(FP, b1, ["subrip"])

    b2 = out / "B2_hevc_utf8.mkv"
    run([FF, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=8",
         "-f", "lavfi", "-i", "sine=frequency=660:duration=8",
         "-i", str(en_srt), "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
         "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-x265-params", "log-level=error",
         "-tag:v", "hvc1", "-c:a", "aac", "-c:s:0", "srt",
         "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=HEVC English SRT", "-disposition:s:0", "default",
         str(b2)])
    verify_mkv_streams(FP, b2, ["subrip"])

    b3 = out / "B3_h264_ass.mkv"
    run([FF, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=8",
         "-f", "lavfi", "-i", "sine=frequency=700:duration=8",
         "-i", str(zh_ass), "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-c:s:0", "ass",
         "-metadata:s:s:0", "language=chi", "-metadata:s:s:0", "title=Styled Chinese ASS", "-disposition:s:0", "default",
         str(b3)])
    verify_mkv_streams(FP, b3, ["ass"])
    manifest["fixtures"]["B1"] = str(b1)
    manifest["fixtures"]["B2"] = str(b2)
    manifest["fixtures"]["B3"] = str(b3)

    # ---------------- C 类：多语言 + 多音轨交错（四套轨道编号显式区分）----------------
    # 输出流顺序：0:v, 1:a(eng), 2:s(eng subrip), 3:a(chi), 4:s(chi ass), 5:s(jpn subrip)
    # FFmpeg Matroska 默认 TrackNumber 按 TrackEntry 顺序为 [1,2,3,4,5,6]，字幕轨 TrackNumber=[3,5,6]：
    #   English SRT -> streamIndex=2, mkvTrackIndex=2, matroskaTrackNumber=3, libmpv sid=1
    #   Chinese ASS -> streamIndex=4, mkvTrackIndex=4, matroskaTrackNumber=5, libmpv sid=2
    #   Japanese SRT-> streamIndex=5, mkvTrackIndex=5, matroskaTrackNumber=6, libmpv sid=3
    c_multi = out / "C_multi_lang.mkv"
    run([FF, "-y", "-v", "error",
         "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=8",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=8",
         "-f", "lavfi", "-i", "sine=frequency=880:duration=8",
         "-i", str(en_srt), "-i", str(zh_ass), "-i", str(ja_srt),
         "-map", "0:v:0", "-map", "1:a:0", "-map", "3:s:0", "-map", "2:a:0", "-map", "4:s:0", "-map", "5:s:0",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
         "-c:s:0", "srt", "-c:s:1", "ass", "-c:s:2", "srt",
         "-metadata:s:a:0", "language=eng", "-metadata:s:a:0", "title=English Audio", "-disposition:a:0", "default",
         "-metadata:s:a:1", "language=chi", "-metadata:s:a:1", "title=Chinese Audio", "-disposition:a:1", "0",
         "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=English Default SRT", "-disposition:s:0", "default",
         "-metadata:s:s:1", "language=chi", "-metadata:s:s:1", "title=中文样式 ASS", "-disposition:s:1", "0",
         "-metadata:s:s:2", "language=jpn", "-metadata:s:s:2", "title=日本語字幕 SRT", "-disposition:s:2", "0",
         str(c_multi)])
    verify_mkv_streams(FP, c_multi, ["subrip", "ass", "subrip"])
    tn_list = subtitle_track_numbers(c_multi)
    assert tn_list == [3, 5, 6], f"字幕 Matroska TrackNumber 预期 [3,5,6]，实际 {tn_list}"
    manifest["fixtures"]["C_multi_lang"] = {
        "path": str(c_multi),
        "expectedSubtitleStreamIndices": [2, 4, 5],
        "expectedMatroskaTrackNumbers": tn_list,
        "expectedMkvTrackIndices": [2, 4, 5],
        "expectedLibmpvSidIds": [1, 2, 3],
    }

    # ---------------- D 类：图像型字幕（PGS / VobSub / 双图像轨）----------------
    sup_path = tmp / "pgs_fixture.sup"
    sup_path.write_bytes(build_pgs_sup())
    d_pgs = out / "D1_pgs.mkv"
    run([FF, "-y", "-v", "error", "-copyts", "-f", "lavfi", "-i", "color=c=0x202830:s=640x360:r=25:d=6",
         "-f", "lavfi", "-i", "sine=frequency=500:duration=6",
         "-f", "sup", "-i", str(sup_path), "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-c:s:0", "copy",
         "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=PGS Native Subtitle", "-disposition:s:0", "default",
         str(d_pgs)])
    verify_mkv_streams(FP, d_pgs, ["hdmv_pgs_subtitle"])

    vob_base = tmp / "vob_fixture"
    vob_idx, _ = build_vobsub_pair(vob_base)
    d_vob = out / "D2_vobsub.mkv"
    run([FF, "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=0x202830:s=640x360:r=25:d=6",
         "-f", "lavfi", "-i", "sine=frequency=560:duration=6",
         "-i", str(vob_idx), "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-c:s:0", "copy",
         "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=VobSub Native Subtitle", "-disposition:s:0", "default",
         str(d_vob)])
    verify_mkv_streams(FP, d_vob, ["dvd_subtitle"])

    d_both = out / "D3_pgs_and_vobsub.mkv"
    run([FF, "-y", "-v", "error", "-i", str(d_pgs), "-i", str(d_vob),
         "-map", "0:v:0", "-map", "0:a:0", "-map", "0:s:0", "-map", "1:s:0", "-c", "copy",
         "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=PGS Track",
         "-metadata:s:s:1", "language=eng", "-metadata:s:s:1", "title=VobSub Track",
         str(d_both)])
    verify_mkv_streams(FP, d_both, ["hdmv_pgs_subtitle", "dvd_subtitle"])
    manifest["fixtures"]["D1_pgs"] = str(d_pgs)
    manifest["fixtures"]["D2_vobsub"] = str(d_vob)
    manifest["fixtures"]["D3_both"] = str(d_both)

    # ---------------- E 类：内嵌 + 严格同名外挂 + 干扰字幕文件 ----------------
    e_dir = out / "E_coexist"
    e_dir.mkdir(parents=True, exist_ok=True)
    e_mkv = e_dir / "Movie_E.mkv"
    # E 音视频底座使用真实 Saul 对白片段，保证 E4 在同一项目上执行真实 AI 识别时可产出语音字幕
    e_audio_src = real_src if real_src.is_file() else None
    if e_audio_src is not None:
        run([FF, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=22",
             "-ss", "315", "-t", "22", "-i", str(e_audio_src),
             "-i", str(en_srt), "-i", str(zh_ass),
             "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0", "-map", "3:s:0",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-c:s:0", "srt", "-c:s:1", "ass",
             "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=Embedded English", "-disposition:s:0", "default",
             "-metadata:s:s:1", "language=chi", "-metadata:s:s:1", "title=内嵌中文 ASS", "-disposition:s:1", "0",
             str(e_mkv)])
    else:
        run([FF, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=8",
             "-f", "lavfi", "-i", "sine=frequency=550:duration=8",
             "-i", str(en_srt), "-i", str(zh_ass),
             "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0", "-map", "3:s:0",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-c:s:0", "srt", "-c:s:1", "ass",
         "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=Embedded English", "-disposition:s:0", "default",
         "-metadata:s:s:1", "language=chi", "-metadata:s:s:1", "title=内嵌中文 ASS", "-disposition:s:1", "0",
         str(e_mkv)])
    verify_mkv_streams(FP, e_mkv, ["subrip", "ass"])

    ext_en_text = "1\n00:00:01,000 --> 00:00:02,500\nExternal English exact subtitle\n\n2\n00:00:03,000 --> 00:00:05,000\nSecond external line\n"
    ext_zh_text = "1\n00:00:01,200 --> 00:00:02,800\n外挂简体中文字幕第一条\n\n2\n00:00:03,200 --> 00:00:05,200\n外挂中文字幕第二条\n"
    ext_suffix_en = "1\n00:00:01,100 --> 00:00:02,700\nExternal suffix English dot en\n\n"
    ext_ass = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1280\nPlayResY: 720\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Microsoft YaHei,36,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2,0,2,40,40,30,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,外挂 zh-CN ASS 字幕\n"
    )
    (e_dir / "Movie_E.srt").write_text(ext_en_text, encoding="utf-8")
    (e_dir / "Movie_E.en.srt").write_text(ext_suffix_en, encoding="utf-8")
    (e_dir / "Movie_E.zh-CN.srt").write_text(ext_zh_text, encoding="utf-8-sig")
    (e_dir / "Movie_E.zh-CN.ass").write_text(ext_ass, encoding="utf-8")
    # 干扰项：必须一个都不进入自动关联列表
    decoys = [
        "Movie_E2.srt", "Movie_E_trailer.srt", "Movie_E.remux.srt",
        "Movie_E花絮.srt", "OtherMovie.srt", "Movie_E2.en.srt",
    ]
    for name in decoys:
        (e_dir / name).write_text("1\n00:00:01,000 --> 00:00:02,000\nDECOY MUST NOT MATCH\n\n", encoding="utf-8")

    manifest["fixtures"]["E_coexist"] = {
        "path": str(e_mkv),
        "expectedExternalFileNames": ["Movie_E.srt", "Movie_E.en.srt", "Movie_E.zh-CN.ass", "Movie_E.zh-CN.srt"],
        "decoyFileNames": decoys,
    }

    # 清理中间文本目录（纯脚本自己创建的临时目录）
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

    mpath = out / "manifest.json"
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"MKV fixtures generated at: {out}")
    print(f"Manifest: {mpath}")


if __name__ == "__main__":
    main()
