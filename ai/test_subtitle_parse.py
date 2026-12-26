#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""subtitle_parse.py 单元测试：格式识别、编码、ASS 样式/标签清理、LRC/TXT 与异常提示。"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from subtitle_parse import SubtitleParseError, parse_subtitle_bytes  # noqa: E402


class SubtitleParseTests(unittest.TestCase):
    def test_srt_multilingual_multiline_special_chars(self):
        s = (
            "1\r\n00:00:01,200 --> 00:00:03,400\r\nHello, world! \"Quotes\" & <amp> — café\r\n第二行 中文，标点：！？\r\n\r\n"
            "2\r\n00:00:04,000 --> 00:00:05,500\r\nDon't stop — it's (brackets) [tags]\r\n"
        )
        r = parse_subtitle_bytes(s.encode("utf-8"), "mixed.srt")
        self.assertEqual(r["format"], "srt")
        self.assertEqual(r["encoding"], "utf-8")
        self.assertEqual(r["rawCueCount"], 2)
        self.assertIn("第二行 中文", r["cues"][0]["text"])
        self.assertIn("\n", r["cues"][0]["text"])
        self.assertEqual(r["cues"][0]["startSec"], 1.2)
        self.assertEqual(r["cues"][0]["endSec"], 3.4)

    def test_vtt_content_detection_despite_wrong_extension(self):
        vtt = "WEBVTT - note\n\n00:00:00.500 --> 00:00:02.000 align:start\nHello VTT\nLine two\n\n"
        r = parse_subtitle_bytes(vtt.encode("utf-8"), "renamed_ass_extension.ass")
        self.assertEqual(r["format"], "vtt")
        self.assertEqual(r["rawCueCount"], 1)
        self.assertEqual(r["cues"][0]["text"], "Hello VTT\nLine two")

    def test_ass_and_ssa_styles_and_overrides_preserved_cleanly(self):
        ass = (
            "[Script Info]\nTitle: Demo\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Sub,Arial,52,&H00FFFF00,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,3,0,2,20,20,30,1\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:01.25,0:00:03.75,Sub,,0,0,0,,{\\pos(960,540)}{\\c&HFF0000&}First line\\NSecond line\n"
            "Comment: 0,0:00:04.00,0:00:05.00,Sub,,0,0,0,,Should be skipped comment\n"
        )
        r = parse_subtitle_bytes(ass.encode("utf-8"), "styled.ass")
        self.assertEqual(r["format"], "ass")
        self.assertEqual(r["rawCueCount"], 1)
        self.assertNotIn("\\pos", r["cues"][0]["text"])
        self.assertNotIn("{\\", r["cues"][0]["text"])
        self.assertEqual(r["cues"][0]["text"], "First line\nSecond line")
        self.assertEqual(r["cues"][0]["styleName"], "Sub")
        self.assertTrue(r["styleMeta"] and any(s["name"] == "Sub" and s["bold"] for s in r["styleMeta"]["styles"]))

        ssa = (
            "[Script Info]\nScriptType: v4.00\n[Events]\n"
            "Format: Marked, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: Marked=0,0:01:02.00,0:01:04.50,Default,,0,0,0,,SSA legacy text\n"
        )
        rs = parse_subtitle_bytes(ssa.encode("utf-8"), "old.ssa")
        self.assertEqual(rs["format"], "ssa")
        self.assertEqual(rs["cues"][0]["startSec"], 62.0)
        self.assertEqual(rs["cues"][0]["endSec"], 64.5)

    def test_encodings_utf8_bom_and_gbk(self):
        s = "1\n00:00:01,000 --> 00:00:03,000\n你好，世界！专有名词测试\n\n"
        rb = parse_subtitle_bytes(s.encode("utf-8-sig"), "bom.srt")
        self.assertEqual(rb["encoding"], "utf-8-bom")
        self.assertIn("你好，世界", rb["cues"][0]["text"])
        rg = parse_subtitle_bytes(s.encode("gbk"), "gbk.srt")
        self.assertEqual(rg["encoding"], "gbk")
        self.assertEqual(rg["cues"][0]["text"], "你好，世界！专有名词测试")
        # GBK 内容但扩展名写错成 txt 以外的 srt，同样按内容识别为 srt
        rg2 = parse_subtitle_bytes(s.encode("gbk"), "gbk_unknown_ext.data")
        self.assertEqual(rg2["format"], "srt")
        self.assertEqual(rg2["encoding"], "gbk")

    def test_lrc_derives_intervals_and_multiple_tags(self):
        lrc = "[ti:Title]\n[ar:Artist]\n[offset:+100]\n[00:01.00][00:05.00]Shared line\n[00:02.50]Next line\n[00:08.00]Last line\n"
        r = parse_subtitle_bytes(lrc.encode("utf-8"), "song.lrc")
        self.assertEqual(r["format"], "lrc")
        self.assertTrue(r["intervalDerived"])
        self.assertEqual(r["rawCueCount"], 4)
        self.assertAlmostEqual(r["cues"][0]["startSec"], 1.1, places=2)
        for c in r["cues"]:
            self.assertGreater(c["endSec"], c["startSec"])

    def test_txt_supported_explicitly(self):
        r = parse_subtitle_bytes("First plain line\nSecond line\n".encode("utf-8"), "notes.txt")
        self.assertEqual(r["format"], "txt")
        self.assertEqual(r["rawCueCount"], 2)
        self.assertEqual(r["cues"][1]["startSec"], 3.0)

    def test_corrupted_or_binary_or_empty_clear_errors(self):
        for data, name in [
            (b"", "empty.srt"),
            (b"\x00\x01\x02\xff\xfe\xfdbinarygarbage", "bad.srt"),
            ("this is not a subtitle at all".encode("utf-8"), "broken.srt"),
            ("WEBVTT\n\n".encode("utf-8"), "nocues.vtt"),
        ]:
            with self.assertRaises(SubtitleParseError) as ctx:
                parse_subtitle_bytes(data, name)
            self.assertTrue(ctx.exception.code and ctx.exception.message)

    def test_bilingual_detection(self):
        s = (
            "1\n00:00:01,000 --> 00:00:03,000\nHello teacher, how are you today?\n今天老师讲的英语内容你听明白了吗\n\n"
            "2\n00:00:04,000 --> 00:00:06,000\nAnother English sentence here for practice.\n再来一句中文翻译对照测试文本\n\n"
        )
        r = parse_subtitle_bytes(s.encode("utf-8"), "bilingual.srt")
        self.assertTrue(r["isBilingual"])
        self.assertEqual(r["language"], "zh-en")


if __name__ == "__main__":
    unittest.main()
