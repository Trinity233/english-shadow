#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
C5a 专项真实桌面验收（弹层关闭后浮动取消条 + 真实 UI 启动分离/取消分离 + 并行字幕不受影响）：
1. 通过真实 UI 打开分离面板并点击「开始分离」；
2. 再点击「生成字幕」（外部点击关闭分离弹层）→ 验证分离浮动运行/取消条仍在 DOM 可见（修复回归点）；
3. 验证两任务并行 running，物理点击浮动取消按钮 `#es-btn-cancel-separate`（测量点击→按钮显示“正在取消”时延）；
4. 验证仅分离被取消（workerStopMs <3s），字幕任务未受影响并最终真实完成。
"""
from __future__ import annotations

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
PORT = 9276
WM_CLOSE = 0x0010

RESULTS = []
PERF = {}


def check(name, ok, detail=""):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:1200]})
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


def main():
    appdata = os.path.join(os.environ["TEMP"], f"es_sepuic_appdata_{int(time.time())}")
    os.makedirs(os.path.join(appdata, "EnglishShadow"), exist_ok=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(appdata, "EnglishShadow", "models"), REAL_MODELS], capture_output=True)
    slice_mp4 = os.path.join(os.environ["TEMP"], f"es_sepuic_{int(time.time())}.mp4")
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-ss", "495", "-t", "60", "-i", REAL_VIDEO, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", slice_mp4], check=True, timeout=90)

    env = dict(os.environ)
    env["LOCALAPPDATA"] = appdata
    env["ES_AI_DIR"] = AI_DIR
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--disable-gpu --no-sandbox --remote-debugging-port={PORT} --remote-allow-origins=*"
    proc = subprocess.Popen([EXE], env=env)
    cdp = None
    try:
        cdp = CdpSession(port=PORT, timeout=40)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=40)
        time.sleep(3.0)
        ensure_topmost()
        pj = invoke(cdp, "import_video", {"srcPath": slice_mp4}, to=90)
        pid_p = pj["projectId"]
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
        cdp.click(f"#es-tree-item-{folder}")
        time.sleep(2.5)
        ensure_topmost()
        cdp.click("#es-btn-tl-sep")
        time.sleep(1.2)
        cdp.click("#es-btn-separate")  # 真实 UI 点击「开始分离」
        time.sleep(1.0)

        # 选 small 后点击「生成字幕」：该外部点击会关闭分离弹出层
        cdp.eval("""(() => { const s = document.querySelector('select[aria-label="识别模型"]'); if(s){ const st=Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value').set; st.call(s,'small'); s.dispatchEvent(new Event('change',{bubbles:true})); } })()""")
        ensure_topmost()
        cdp.click("#es-btn-transcribe")
        time.sleep(2.0)

        # 分离弹层此时已因外部点击关闭（或仍开），取消按钮必须在 DOM 中存在（浮动条或面板内）
        popover_closed = cdp.eval("!document.querySelector('#es-sep-panel')")
        cancel_visible = cdp.eval("!!document.querySelector('#es-btn-cancel-separate')")
        in_floating = cdp.eval("!!document.querySelector('.es-sep-floating-run #es-btn-cancel-separate')")
        check("前置：点击其他区域关闭分离弹层后，分离进度与取消按钮仍持久可见（不随弹层卸载消失）",
              popover_closed and cancel_visible and in_floating,
              f"popoverClosed={popover_closed} cancelBtnVisible={cancel_visible} inFloatingBar={in_floating}")

        # 等两任务同时 running
        both_running = False
        sep_tid = asr_tid = None
        t_b = time.time()
        while time.time() - t_b < 30:
            tasks = invoke(cdp, "list_background_tasks", {}, to=15) or []
            st = next((t for t in tasks if t["kind"] == "separate" and t["status"] == "running"), None)
            at = next((t for t in tasks if t["kind"] == "transcribe" and t["status"] == "running"), None)
            if st and at:
                both_running = True
                sep_tid, asr_tid = st["taskId"], at["taskId"]
                break
            time.sleep(0.1)

        # 物理点击取消分离按钮并测量 UI 反馈
        ensure_topmost()
        t_clk = time.perf_counter()
        cdp.click("#es-btn-cancel-separate")
        ui_fb_ms = None
        while (time.perf_counter() - t_clk) * 1000 < 1500:
            info = cdp.eval("""(() => { const b = document.querySelector('#es-btn-cancel-separate'); if (!b) return {gone:true, txt:'', dis:true}; return {gone:false, txt:b.textContent||'', dis:!!b.disabled}; })()""")
            if info and (info["gone"] or info["dis"] or "正在取消" in info["txt"]):
                ui_fb_ms = (time.perf_counter() - t_clk) * 1000.0
                break
            time.sleep(0.005)

        end_t = time.time() + 20
        sep_term = None
        while time.time() < end_t:
            tasks = invoke(cdp, "list_background_tasks", {}, to=15) or []
            sep_term = next((t for t in tasks if t["taskId"] == sep_tid), None)
            if sep_term and sep_term["status"] in ("cancelled", "completed", "failed"):
                time.sleep(0.2)
                break
            time.sleep(0.1)
        tasks_after = invoke(cdp, "list_background_tasks", {}, to=15) or []
        asr_after = next((t for t in tasks_after if t["taskId"] == asr_tid), None)

        # 等字幕真实完成
        end_a = time.time() + 180
        asr_final = None
        while time.time() < end_a:
            tasks = invoke(cdp, "list_background_tasks", {}, to=15) or []
            asr_final = next((t for t in tasks if t["taskId"] == asr_tid), None)
            if asr_final and asr_final["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.5)
        pj_end = invoke(cdp, "load_project", {"projectId": pid_p}, to=15)
        PERF.update({
            "bothRunningSimultaneously": both_running,
            "uiSepCancelFeedbackMs": round(ui_fb_ms, 1) if ui_fb_ms is not None else None,
            "sepWorkerStopMs": sep_term.get("workerStopMs") if sep_term else None,
            "asrStatusRightAfterSepCancel": asr_after.get("status") if asr_after else None,
            "asrFinalStatus": asr_final.get("status") if asr_final else None,
        })
        check("C5a 终验：真实 UI 启动并物理点击取消分离按钮后，分离取消且并行字幕不受影响并最终真实完成",
              both_running and sep_term and sep_term["status"] == "cancelled"
              and (ui_fb_ms is not None and ui_fb_ms < 300)
              and (sep_term.get("workerStopMs") or 99999) < 3000
              and asr_after and asr_after["status"] in ("running", "completed")
              and asr_final and asr_final["status"] == "completed"
              and (pj_end.get("subtitles") or {}).get("cueCount", 0) > 0,
              json.dumps(PERF, ensure_ascii=False))

        cdp.shot(os.path.join(EV_DIR, "c5a-ui-cancel-separation-floating-bar.png"))
        cdp.close()
        cdp = None
        hwnd = find_app_hwnd()
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        time.sleep(1.0)
        shutil.copy2(os.path.join(appdata, "EnglishShadow", "logs", "app.log"), os.path.join(EV_DIR, "c5a-sep-ui-app.log"))
        return 0 if all(r["ok"] for r in RESULTS) else 1
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("C5a 脚本执行无未捕获异常", False, str(e))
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
        try: os.remove(slice_mp4)
        except Exception: pass
        with open(os.path.join(EV_DIR, "p1-p2-sep-ui-results.json"), "w", encoding="utf-8") as f:
            json.dump({"allPassed": all(r["ok"] for r in RESULTS), "results": RESULTS, "performance": PERF}, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    sys.exit(main())
