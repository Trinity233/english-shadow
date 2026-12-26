#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""外部字幕解析模块（与字幕 UI / 宿主状态解耦）。

职责（任务书第九部分流程的前半段）：
    文件字节读取/解码（UTF-8 / UTF-8 BOM / GBK / GB18030 / UTF-16）
    -> 格式内容识别（SRT / VTT / ASS / SSA / LRC / TXT，不仅凭扩展名）
    -> 解析（SRT/VTT/ASS/SSA 由成熟开源库 pysubs2 1.9.1 承担；LRC/TXT 使用明确的专用轻量规则）
    -> 时间戳标准化为秒 + 文本规范化（保留多行、去除 ASS 位置/特效覆写标签以保持学习 UI 布局）
    -> 返回统一字幕 cue 列表与 ASS 样式元数据。

既可作为模块被 Python 单元测试直接调用，也可作为一次性隔离 CLI 运行：
    python -I -B subtitle_parse.py
    stdin:  {"path": "..."} 或 {"fileName": "...", "dataBase64": "..."}（可选 videoDuration）
    stdout: {"ok": true, "result": {...}} 或 {"ok": false, "code": "...", "error": "..."}
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

# -I 隔离模式下 Python 不会自动把脚本目录加入 sys.path，这里显式加入脚本目录与内置 vendor 目录
_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (_HERE, os.path.join(_HERE, "vendor")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pysubs2  # noqa: E402

PYSUBS2_VERSION = getattr(pysubs2, "VERSION", "1.9.1")
SUPPORTED_FORMATS = ("srt", "vtt", "ass", "ssa", "lrc", "txt")
SUPPORTED_EXTS = {".srt", ".vtt", ".ass", ".ssa", ".lrc", ".txt"}
MAX_SUBTITLE_BYTES = 64 * 1024 * 1024


class SubtitleParseError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


_LRC_TIME_RE = re.compile(r"\[(\d{1,4}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_LRC_TAG_ONLY_RE = re.compile(r"^\s*\[(?:ti|ar|al|by|la|length|offset|re|ve):[^\]]*\]\s*$", re.IGNORECASE)
_TS_ARROW_RE = re.compile(r"\d{1,3}:\d{1,2}(?::\d{1,2})?[.,]\d{1,3}\s*-->\s*\d{1,3}:\d{1,2}")


def decode_subtitle_bytes(data: bytes) -> Tuple[str, str]:
    """返回 (解码后的 Unicode 文本, 编码标签)。"""
    if not data or not data.strip():
        raise SubtitleParseError("empty_file", "字幕文件为空（0 字节或无有效内容）。请选择非空的字幕文件。")
    if len(data) > MAX_SUBTITLE_BYTES:
        raise SubtitleParseError("file_too_large", "字幕文件超过 64 MB 上限，疑似非普通字幕文件。")

    # 1) BOM 优先
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return data.decode("utf-8-sig"), "utf-8-bom"
        except UnicodeDecodeError as exc:
            raise SubtitleParseError("encoding_error", f"文件带 UTF-8 BOM 但正文 UTF-8 解码失败：{exc}") from exc
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        try:
            enc = "utf-16le" if data.startswith(b"\xff\xfe") else "utf-16be"
            text = data.decode("utf-16")
            return text, enc
        except UnicodeDecodeError as exc:
            raise SubtitleParseError("encoding_error", f"UTF-16 字幕解码失败：{exc}") from exc

    # 2) 严格 UTF-8（纯英文在 UTF-8 下同样成立，顺序必须早于 GBK）
    try:
        text = data.decode("utf-8")
        return text, "utf-8"
    except UnicodeDecodeError:
        pass

    # 3) GBK（简体中文常用），随后放宽到 GB18030（兼容生僻汉字/扩展码位）
    for enc_name, label in (("gbk", "gbk"), ("gb18030", "gb18030")):
        try:
            text = data.decode(enc_name)
            if "\x00" not in text or text.count("\x00") < max(4, len(text) // 100):
                return text.replace("\x00", ""), label
        except UnicodeDecodeError:
            continue

    # 4) 最后尝试 Windows 西文 ANSI（CP1252）
    try:
        text = data.decode("cp1252")
        return text, "cp1252"
    except UnicodeDecodeError as exc:
        raise SubtitleParseError(
            "encoding_unrecognized",
            "无法识别字幕文本编码（已尝试 UTF-8 / UTF-8 BOM / UTF-16 / GBK / GB18030）。建议先将文件另存为 UTF-8 编码后重试。",
        ) from exc


def _file_ext(file_name: str) -> str:
    return os.path.splitext(file_name or "")[1].lower().lstrip(".")


def detect_subtitle_format(text: str, file_name: str) -> Tuple[str, str]:
    """按实际内容优先识别格式，返回 (格式, 判定依据说明)。"""
    ext = _file_ext(file_name)
    norm = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    head = norm.lstrip()[:256].upper()
    lower = norm.lower()

    if head.startswith("WEBVTT"):
        return "vtt", "content:WEBVTT header"
    if "[script info]" in lower and ("dialogue:" in lower or "[v4+ styles]" in lower or "[v4 styles]" in lower):
        script_line = next((ln for ln in lower.splitlines() if ln.startswith("scripttype:")), "")
        if ext == "ssa" and "v4.00+" not in script_line:
            return "ssa", "content:Script Info (SSA)"
        if "v4.00" in script_line and "v4.00+" not in script_line:
            return "ssa", "content:ScriptType v4.00 (SSA)"
        return "ass", "content:Script Info + Dialogue"
    if "-->" in norm and _TS_ARROW_RE.search(norm):
        # 有 --> 且具标准时间码；无 WEBVTT 头按 SubRip 结构解析（pysubs2 srt 兼容 . 与 , 毫秒）
        return "srt", "content:timestamp arrow"
    lrc_hits = sum(1 for ln in norm.splitlines() if _LRC_TIME_RE.search(ln))
    if lrc_hits >= 1:
        return "lrc", f"content:{lrc_hits} LRC timestamp tags"
    if ext in ("srt", "vtt", "ass", "ssa", "lrc"):
        # 扩展名为已知字幕格式但内容特征不完整：交给对应格式解析器给出准确语法错误，而不静默当作纯文本
        return ext, f"extension:.{ext} fallback"
    if ext == "txt":
        return "txt", "extension:.txt plain text"
    raise SubtitleParseError(
        "format_unrecognized",
        f"无法从文件内容识别字幕格式（扩展名 .{ext or '无'}）。支持 SRT、VTT、ASS、SSA、LRC、TXT；"
        "请确认文件未损坏或不是音频/压缩包伪装改名。",
    )


def _clean_text(raw: str) -> str:
    s = (raw or "").replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    # 去除行尾多余空格但保留多行结构
    lines = [ln.rstrip() for ln in s.split("\n")]
    out = "\n".join(lines).strip("\n")
    # 不 strip 普通内部空格，仅裁掉首尾空白行/首尾空格
    return out.strip()


def _ass_color_hex(c: Any) -> str:
    try:
        return f"#{int(c.r):02X}{int(c.g):02X}{int(c.b):02X}"
    except Exception:  # noqa: BLE001
        return str(c)


def _extract_ass_style_meta(subs: Any) -> Dict[str, Any]:
    info_raw: Dict[str, str] = {}
    try:
        for k, v in dict(subs.info).items():
            if k.lower() in ("title", "original script", "original translation", "scripttype", "playresx", "playresy", "wrapstyle"):
                info_raw[str(k)] = str(v)
    except Exception:  # noqa: BLE001
        info_raw = {}
    styles: List[Dict[str, Any]] = []
    try:
        items = subs.styles.items()
    except Exception:  # noqa: BLE001
        items = []
    for name, st in items:
        if len(styles) >= 128:
            break
        try:
            styles.append({
                "name": str(name),
                "fontname": str(getattr(st, "fontname", "") or ""),
                "fontsize": float(getattr(st, "fontsize", 0) or 0),
                "primaryColor": _ass_color_hex(getattr(st, "primarycolor", None)),
                "bold": bool(getattr(st, "bold", False)),
                "italic": bool(getattr(st, "italic", False)),
                "alignment": int(getattr(st, "alignment", 2) or 2),
            })
        except Exception:  # noqa: BLE001
            continue
    return {"info": info_raw, "styles": styles}


def _parse_with_pysubs2(text: str, fmt: str) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]], int]:
    try:
        subs = pysubs2.SSAFile.from_string(text, format_=fmt)
    except Exception as exc:  # noqa: BLE001
        raise SubtitleParseError(
            "parse_failed",
            f"{fmt.upper()} 解析失败：{str(exc)[:300]}。请检查字幕格式是否完整、时间码是否规范或文件是否损坏。",
        ) from exc

    cues: List[Dict[str, Any]] = []
    skipped_comments = 0
    events = list(subs)
    for ev in events:
        if getattr(ev, "is_comment", False) or str(getattr(ev, "type", "Dialogue")) != "Dialogue":
            skipped_comments += 1
            continue
        start = float(ev.start) / 1000.0
        end = float(ev.end) / 1000.0
        body = _clean_text(getattr(ev, "plaintext", None) or ev.text or "")
        style_name = str(getattr(ev, "style", "") or "").strip() or None
        item: Dict[str, Any] = {
            "id": f"cue_{len(cues) + 1:04d}",
            "startSec": round(start, 3),
            "endSec": round(end, 3),
            "text": body,
        }
        if fmt in ("ass", "ssa") and style_name:
            item["styleName"] = style_name
        cues.append(item)

    style_meta = _extract_ass_style_meta(subs) if fmt in ("ass", "ssa") else None
    return cues, style_meta, skipped_comments


def _parse_lrc(text: str) -> Tuple[List[Dict[str, Any]], None, int]:
    """LRC 只有单个时间点：按时间升序排序后，区间终点取「下一行起点」与「本行+5s」较小者（单行最短 0.5s 防重叠吞没）。最后一条默认 4s。"""
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    offset_ms = 0.0
    raw_points: List[Tuple[float, str]] = []
    meta_ignored = 0
    for ln in norm.split("\n"):
        stripped = ln.strip()
        if not stripped:
            continue
        if _LRC_TAG_ONLY_RE.match(stripped):
            meta_ignored += 1
            m_off = re.match(r"^\[offset:([+-]?\d+)\]", stripped, re.IGNORECASE)
            if m_off:
                offset_ms = float(m_off.group(1))
            continue
        tags = list(_LRC_TIME_RE.finditer(ln))
        if not tags:
            # 没有时间的文本行跳过并计入元/无效行，避免把说明文字伪装成有时间的字幕
            meta_ignored += 1
            continue
        lyric = ln[tags[-1].end():].strip()
        for m in tags:
            h_or_m = int(m.group(1))
            sec = int(m.group(2))
            frac_raw = m.group(3) or "0"
            frac = float(f"0.{frac_raw}")
            t = h_or_m * 60.0 + sec + frac + offset_ms / 1000.0
            raw_points.append((max(0.0, round(t, 3)), lyric))

    raw_points.sort(key=lambda p: p[0])
    cues: List[Dict[str, Any]] = []
    for i, (s, lyric) in enumerate(raw_points):
        if i + 1 < len(raw_points):
            nxt = raw_points[i + 1][0]
            end = max(s + 0.5, min(nxt, s + 5.0))
        else:
            end = s + 4.0
        cues.append({
            "id": f"cue_{len(cues) + 1:04d}",
            "startSec": round(s, 3),
            "endSec": round(end, 3),
            "text": lyric,
        })
    return cues, None, meta_ignored


def _parse_txt(text: str) -> List[Dict[str, Any]]:
    lines = [ln.strip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if ln.strip()]
    cues = []
    for i, ln in enumerate(lines):
        s = round(i * 3.0, 3)
        cues.append({
            "id": f"cue_{i + 1:04d}",
            "startSec": s,
            "endSec": round(s + 3.0, 3),
            "text": ln,
        })
    return cues


def detect_language_and_bilingual(cues: List[Dict[str, Any]]) -> Tuple[Optional[str], bool, int]:
    sample = "\n".join(c.get("text", "") for c in cues[:400])
    cjk = sum(1 for ch in sample if "\u4e00" <= ch <= "\u9fff")
    latin = sum(1 for ch in sample if ("a" <= ch.lower() <= "z"))
    bilingual_line_cues = 0
    for c in cues:
        t = c.get("text", "")
        has_zh = any("\u4e00" <= ch <= "\u9fff" for ch in t)
        has_en = any("a" <= ch.lower() <= "z" for ch in t)
        if has_zh and has_en and ("\n" in t or len(t) < 120):
            bilingual_line_cues += 1
    is_bilingual = cjk >= 10 and latin >= 25
    lang: Optional[str] = None
    if is_bilingual:
        lang = "zh-en"
    elif cjk >= 5:
        lang = "zh"
    elif latin >= 10:
        lang = "en"
    return lang, is_bilingual, bilingual_line_cues


def parse_subtitle_bytes(data: bytes, file_name: str, video_duration: Optional[float] = None) -> Dict[str, Any]:
    del video_duration  # 解析阶段不改写原始时间戳；越界检测在宿主校验阶段执行
    text, encoding = decode_subtitle_bytes(data)
    fmt, reason = detect_subtitle_format(text, file_name)

    style_meta: Optional[Dict[str, Any]] = None
    skipped_extra = 0
    interval_derived = False
    if fmt in ("srt", "vtt", "ass", "ssa"):
        cues, style_meta, skipped_extra = _parse_with_pysubs2(text, fmt)
    elif fmt == "lrc":
        cues, style_meta, skipped_extra = _parse_lrc(text)
        interval_derived = True
    elif fmt == "txt":
        cues = _parse_txt(text)
        skipped_extra = 0
        interval_derived = True
    else:
        raise SubtitleParseError("format_unsupported", f"不支持的字幕格式：{fmt}")

    # 重新编号保证 ID 唯一稳定
    for i, c in enumerate(cues):
        c["id"] = f"cue_{i + 1:04d}"

    if not cues:
        raise SubtitleParseError(
            "no_cues",
            f"识别为 {fmt.upper()} 格式，但没有解析到有效字幕条目"
            + (f"（跳过注释/非对话行 {skipped_extra} 行）。" if skipped_extra else "，请确认文件包含字幕正文。"),
        )

    lang, is_bilingual, bilingual_cues = detect_language_and_bilingual(cues)
    return {
        "detectedFormat": fmt,
        "format": fmt,
        "detectReason": reason,
        "encoding": encoding,
        "language": lang,
        "isBilingual": is_bilingual,
        "bilingualCueCount": bilingual_cues,
        "intervalDerived": interval_derived,
        "parser": f"pysubs2-{PYSUBS2_VERSION}" if fmt in ("srt", "vtt", "ass", "ssa") else "native-lrc-txt",
        "skippedNonDialogueLines": skipped_extra,
        "rawCueCount": len(cues),
        "cues": cues,
        "styleMeta": style_meta,
    }


def parse_from_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    video_duration = payload.get("videoDuration")
    try:
        vd = float(video_duration) if video_duration is not None else None
    except Exception:  # noqa: BLE001
        vd = None
    if payload.get("path"):
        p = str(payload["path"])
        if not os.path.isfile(p):
            raise SubtitleParseError("file_not_found", f"字幕文件不存在或已被移动：{p}")
        if os.path.getsize(p) > MAX_SUBTITLE_BYTES:
            raise SubtitleParseError("file_too_large", "字幕文件超过 64 MB 上限。")
        with open(p, "rb") as f:
            data = f.read()
        name = os.path.basename(p)
    elif payload.get("dataBase64"):
        try:
            data = base64.b64decode(str(payload["dataBase64"]), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise SubtitleParseError("bad_payload", f"拖入字幕数据 Base64 解码失败：{exc}") from exc
        name = str(payload.get("fileName") or "dropped.srt")
    else:
        raise SubtitleParseError("bad_payload", "缺少字幕文件路径或文件字节内容。")
    return parse_subtitle_bytes(data, name, vd)


def main() -> int:
    raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    try:
        payload = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        sys.stdout.buffer.write(json.dumps({"ok": False, "code": "bad_json", "error": f"解析请求 JSON 无效：{exc}"}, ensure_ascii=False).encode("utf-8"))
        sys.stdout.buffer.flush()
        return 0
    try:
        result = parse_from_payload(payload)
        out = {"ok": True, "result": result}
    except SubtitleParseError as exc:
        out = {"ok": False, "code": exc.code, "error": exc.message}
    except Exception as exc:  # noqa: BLE001
        out = {"ok": False, "code": "unexpected", "error": f"字幕解析出现异常：{str(exc)[:300]}"}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
