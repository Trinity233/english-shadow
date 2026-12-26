#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证打包后的（安装版/便携版）exe 在无任何外部环境变量（无 venv/PYTHONHOME/ES_AI_DIR）下，
使用自带 runtime-python + ai/subtitle_parse.py + ai/vendor/pysubs2 真实解析 GBK SRT 与 ASS 字幕。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from es_e2e_lib import CdpSession, user32  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SRC_VIDEO = os.path.join(ROOT, "test-media", "test_a_720p_20s.mp4")


def find_hwnd_for_pid(pid: int) -> int:
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _l):
        if user32.IsWindowVisible(h):
            p = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(h, ctypes.byref(p))
            if p.value == pid:
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(h, buf, 256)
                if buf.value == "English Shadow":
                    found.append(h)
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if found else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", required=True)
    ap.add_argument("--port", type=int, default=9315)
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", "subtitle-import-evidence", "packaged-subtitle-parse-verify.json"))
    args = ap.parse_args()
    exe = os.path.abspath(args.exe)
    assert os.path.isfile(exe), exe
    install_root = os.path.dirname(exe)
    parser_py = os.path.join(install_root, "ai", "subtitle_parse.py")
    vendor_pkg = os.path.join(install_root, "ai", "vendor", "pysubs2", "__init__.py")
    bundled_py = os.path.join(install_root, "ai", "runtime-python", "python.exe")
    files_ok = all(os.path.isfile(p) for p in (parser_py, vendor_pkg, bundled_py))

    appdata = os.path.join(os.environ["TEMP"], f"es_pkg_sub_{int(time.time())}")
    os.makedirs(os.path.join(appdata, "EnglishShadow"), exist_ok=True)
    env = dict(os.environ)
    env["LOCALAPPDATA"] = appdata
    env["WEBVIEW2_USER_DATA_FOLDER"] = os.path.join(appdata, "WebView2UDF")
    for k in ("ES_AI_DIR", "ES_FFMPEG_DIR", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "PYTHONPATH"):
        env.pop(k, None)
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        "--disable-gpu --no-sandbox --disable-background-networking --disable-component-update "
        f"--remote-debugging-port={args.port} --remote-allow-origins=*"
    )

    proc = subprocess.Popen([exe], cwd=os.environ["TEMP"], env=env)
    ok = False
    detail = {}
    try:
        cdp = CdpSession(port=args.port, timeout=45)
        cdp.wait_until("!!document.querySelector('.es-file-tree')", timeout=45)
        time.sleep(2.5)
        hwnd = find_hwnd_for_pid(proc.pid)
        if hwnd:
            user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
            user32.SetForegroundWindow(hwnd)

        def invoke(cmd, payload=None):
            return cdp.eval(
                f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(payload or {}, ensure_ascii=False)})",
                await_promise=True,
            )

        p_imp = invoke("import_video", {"srcPath": SRC_VIDEO})
        pid_proj = p_imp["projectId"]
        gbk_path = os.path.join(appdata, "gbk_fixture.srt")
        text_cn = "打包环境自带运行时 GBK 中文解析验证"
        open(gbk_path, "wb").write(("1\n00:00:01,000 --> 00:00:03,500\n" + text_cn + "\n\n").encode("gbk"))
        ass_path = os.path.join(appdata, "ass_fixture.ass")
        open(ass_path, "w", encoding="utf-8").write(
            "[Script Info]\nScriptType: v4.00+\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:02.00,0:00:05.00,Default,,0,0,0,,{\\pos(100,200)}Packaged ASS clean text\n"
        )
        gbk_prev = invoke("inspect_subtitle_file", {"projectId": pid_proj, "srcPath": gbk_path})
        ass_prev = invoke("inspect_subtitle_file", {"projectId": pid_proj, "srcPath": ass_path})
        comm = invoke("commit_subtitle_import", {
            "projectId": pid_proj,
            "options": {
                "previewId": gbk_prev["previewId"], "mode": "add", "confirmReplace": False, "autoActivate": True,
                "name": None, "language": None,
                "fixes": {"sortByTime": True, "swapInverted": True, "fixNonPositive": True, "trimOverlap": False, "dropOutOfBounds": False, "dropEmpty": False, "dropDuplicates": False},
            },
        })
        loaded = invoke("load_subtitles", {"projectId": pid_proj})
        rt = invoke("ai_runtime_status", {})
        py_path = str(rt.get("pythonPath") or rt.get("python_path") or "")
        detail = {
            "exe": exe,
            "bundledFilesPresent": files_ok,
            "pythonPathFromRuntimeStatus": py_path,
            "pythonInsideInstallDir": os.path.normcase(install_root).lower() in py_path.lower() or install_root.lower() in py_path.lower(),
            "gbkEncoding": gbk_prev.get("encoding"),
            "gbkParser": gbk_prev.get("parser"),
            "gbkText": gbk_prev["sampleCues"][0]["text"] if gbk_prev.get("sampleCues") else "",
            "assFormat": ass_prev.get("detectedFormat"),
            "assText": ass_prev["sampleCues"][0]["text"] if ass_prev.get("sampleCues") else "",
            "loadedCuesAfterCommit": len(loaded.get("cues") or []) if loaded else 0,
            "activeTrackSource": (comm.get("project", {}).get("subtitleTracks") or [{}])[-1].get("source"),
        }
        detail["ok"] = bool(
            files_ok and detail["gbkEncoding"] == "gbk" and detail["gbkText"] == text_cn
            and detail["assFormat"] == "ass" and detail["assText"] == "Packaged ASS clean text"
            and detail["loadedCuesAfterCommit"] == 1 and detail["activeTrackSource"] == "imported"
            and detail["gbkParser"].startswith("pysubs2")
        )
        ok = detail["ok"]
        cdp.close()
    except Exception as e:  # noqa: BLE001
        detail["exception"] = str(e)
    finally:
        hwnd = find_hwnd_for_pid(proc.pid)
        if hwnd:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)
        try:
            proc.wait(timeout=20)
        except Exception:
            proc.kill()
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        json.dump(detail, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        shutil.rmtree(appdata, ignore_errors=True)
        print("PACKAGED_SUBTITLE_PARSE_VERIFY:", json.dumps(detail, ensure_ascii=False), flush=True)
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
