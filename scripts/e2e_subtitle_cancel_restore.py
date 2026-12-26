#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归验证：已有字幕项目「重新识别」中途取消后，自动恢复先前字幕（内容/元数据/UI），无需用户手动 Ctrl+Z。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from es_e2e_lib import CdpSession, find_app_hwnd, focus_app, force_us_layout, user32  # noqa: E402

ROOT = os.path.dirname(HERE)
WORKSPACE = os.path.dirname(ROOT)
EV_DIR = os.path.join(ROOT, "docs", "stage7-audit-evidence")
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "english-shadow.exe")
FFMPEG = os.path.join(WORKSPACE, ".toolchain", "ffmpeg", "ffmpeg.exe")
REAL_VIDEO = os.path.expandvars(r"%LOCALAPPDATA%\EnglishShadow\Library\Video_001\source\original_video.mp4")
REAL_MODELS = os.path.expandvars(r"%LOCALAPPDATA%\EnglishShadow\models")
AI_DIR = os.path.join(ROOT, "ai")
PORT = 9278
WM_CLOSE = 0x0010

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:1000]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} | {detail}", flush=True)


def ensure_topmost():
    hwnd = find_app_hwnd()
    user32.ShowWindow(hwnd, 3)
    user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0003)
    focus_app()
    force_us_layout()
    time.sleep(0.08)


def invoke(cdp, cmd, args=None, to=60):
    cdp.ws.settimeout(to + 15)
    try:
        return cdp.eval(f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})", await_promise=True)
    finally:
        cdp.ws.settimeout(20)


def sha256(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def main():
    appdata = os.path.join(os.environ["TEMP"], f"es_srst_appdata_{int(time.time())}")
    os.makedirs(os.path.join(appdata, "EnglishShadow"), exist_ok=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(appdata, "EnglishShadow", "models"), REAL_MODELS], capture_output=True)
    s120 = os.path.join(os.environ["TEMP"], f"es_srst_{int(time.time())}.mp4")
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-ss", "495", "-t", "120", "-i", REAL_VIDEO, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", s120], check=True, timeout=90)
    srt_in = os.path.join(os.environ["TEMP"], f"es_srst_in_{int(time.time())}.srt")
    lines = []
    for i in range(10):
        s = i * 5
        lines += [str(i + 1), f"00:00:{s:02d},000 --> 00:00:{s+3:02d},500", f"Original subtitle line {i+1}", ""]
    open(srt_in, "w", encoding="utf-8").write("\n".join(lines))

    env = dict(os.environ)
    env["LOCALAPPDATA"] = appdata
    env["WEBVIEW2_USER_DATA_FOLDER"] = os.path.join(appdata, "WebView2UDF")
    env["ES_AI_DIR"] = AI_DIR
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--disable-gpu --no-sandbox --remote-debugging-port={PORT} --remote-allow-origins=*"
    proc = subprocess.Popen([EXE], env=env)
    cdp = None
    try:
        cdp = CdpSession(port=PORT, timeout=40)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=40)
        time.sleep(3.0)
        ensure_topmost()
        pid_p = invoke(cdp, "import_video", {"srcPath": s120}, to=90)["projectId"]
        invoke(cdp, "import_subtitle_file", {"projectId": pid_p, "srcPath": srt_in}, to=30)
        # 强制默认模型 small 以便在转写窗口内稳定取消
        settings = invoke(cdp, "app_init", {}, to=15)["settings"]
        settings["audioTranscribe"] = {**(settings.get("audioTranscribe") or {}), "model": "small"}
        invoke(cdp, "save_settings", {"settings": settings}, to=15)
        invoke(cdp, "load_project", {"projectId": pid_p}, to=15)
        cdp.eval("window.location.reload()")
        time.sleep(7.0)
        cdp.close()
        cdp = CdpSession(port=PORT, timeout=40)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=40)
        time.sleep(3.0)
        ensure_topmost()

        sums = invoke(cdp, "list_projects", {}, to=15)
        folder = next(s["folderName"] for s in sums if s["projectId"] == pid_p)
        pdir = os.path.join(appdata, "EnglishShadow", "Library", folder)
        srt_p = os.path.join(pdir, "subtitles", "subtitles.srt")
        orig_sha = sha256(srt_p)
        cdp.click(f"#es-tree-item-{folder}")
        time.sleep(2.5)
        dom_before = cdp.eval("document.querySelectorAll('.es-sub-item').length")

        # 真实 UI 点击「重新识别」→ 二次确认「备份并重新识别」
        ensure_topmost()
        refresh_sel = cdp.eval("(() => { const b = document.querySelector('button[aria-label*=\"重新识别字幕\"]'); return b ? (b.id || 'btn-with-aria') : null; })()")
        if refresh_sel == 'btn-with-aria':
            cdp.eval("document.querySelector('button[aria-label*=\"重新识别字幕\"]').click()")
        else:
            cdp.click(f"#{refresh_sel}")
        time.sleep(0.6)
        ensure_topmost()
        cdp.click("#es-btn-refresh-confirm")

        # 等待识别任务 running 并进入模型/转写阶段后取消
        t_s = time.time()
        tid = None
        while time.time() - t_s < 30:
            tasks = invoke(cdp, "list_background_tasks", {}, to=15) or []
            at = next((t for t in tasks if t["kind"] == "transcribe" and t["projectId"] == pid_p and t["status"] == "running"), None)
            if at:
                tid = at["taskId"]
                if at["stage"] in ("model_load", "preprocess", "transcribe"):
                    break
            time.sleep(0.1)
        time.sleep(1.0)
        # 确认取消按钮存在并物理点击
        cdp.wait_until("!!document.querySelector('#es-btn-cancel-transcribe')", timeout=15)
        ensure_topmost()
        cdp.click("#es-btn-cancel-transcribe")
        # 等任务进入 cancelled 终态 & store 收尾恢复原字幕
        end_t = time.time() + 30
        t_rec = None
        while time.time() < end_t:
            tasks = invoke(cdp, "list_background_tasks", {}, to=15) or []
            t_rec = next((t for t in tasks if t["taskId"] == tid), None)
            if t_rec and t_rec["status"] in ("cancelled", "completed", "failed") and not cdp.eval("!!document.querySelector('#es-btn-cancel-transcribe')"):
                break
            time.sleep(0.2)
        time.sleep(3.0)  # 等 SubtitlePanel loadSubtitles + setDoc + forceRender

        pj_after = invoke(cdp, "load_project", {"projectId": pid_p}, to=15)
        doc_after = invoke(cdp, "load_subtitles", {"projectId": pid_p}, to=15) or {}
        cues_after = doc_after.get("cues") or []
        srt_sha_after = sha256(srt_p) if os.path.isfile(srt_p) else None
        dom_after = cdp.eval("document.querySelectorAll('.es-sub-item').length") or 0
        dom_text = cdp.eval("Array.from(document.querySelectorAll('.es-sub-item')).slice(0,2).map(e => e.innerText).join(' | ')") or ""

        check("字幕取消回归：重新识别中途取消后原字幕自动恢复（SRT 字节级一致、project.json 元数据恢复、状态 cancelled 而非 done）",
              t_rec and t_rec["status"] == "cancelled"
              and pj_after["aiState"]["subtitleTask"]["status"] == "cancelled"
              and (pj_after.get("subtitles") or {}).get("cueCount") == 10
              and srt_sha_after == orig_sha
              and len(cues_after) == 10,
              f"taskStatus={t_rec and t_rec['status']} projTaskStatus={pj_after['aiState']['subtitleTask']['status']} srtShaSame={srt_sha_after == orig_sha} cueCount={(pj_after.get('subtitles') or {}).get('cueCount')}")
        check("字幕取消回归：字幕面板无需 Ctrl+Z 即直接显示恢复的原字幕内容",
              dom_before >= 10 and dom_after >= 10 and "Original subtitle line 1" in dom_text,
              f"domBefore={dom_before} domAfter={dom_after} sample={dom_text[:120]}")

        cdp.shot(os.path.join(EV_DIR, "subtitle-retranscribe-cancel-restored.png"))
        cdp.close()
        cdp = None
        hwnd = find_app_hwnd()
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        time.sleep(1.0)
        shutil.copy2(os.path.join(appdata, "EnglishShadow", "logs", "app.log"), os.path.join(EV_DIR, "subtitle-cancel-restore-app.log"))
        return 0 if all(r["ok"] for r in RESULTS) else 1
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("字幕取消回归脚本无未捕获异常", False, str(e))
        return 1
    finally:
        if cdp:
            try: cdp.close()
            except Exception: pass
        if proc.poll() is None:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
            time.sleep(1.0)
        link_p = os.path.join(appdata, "EnglishShadow", "models")
        if os.path.lexists(link_p):
            try: os.rmdir(link_p)
            except Exception: pass
        shutil.rmtree(appdata, ignore_errors=True)
        for f in (s120, srt_in):
            try: os.remove(f)
            except Exception: pass
        with open(os.path.join(EV_DIR, "subtitle-cancel-restore-results.json"), "w", encoding="utf-8") as f:
            json.dump({"allPassed": all(r["ok"] for r in RESULTS), "results": RESULTS}, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    sys.exit(main())
