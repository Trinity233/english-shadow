#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P2 取证脚本：在全屏暂停状态下用 Win32 GetCursorInfo 高频采样系统光标，验证是否发生闪烁。

采样期间不截屏、不抢焦点、不移动鼠标，纯只读查询 OS 光标标志位与句柄。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from es_e2e_lib import CdpSession, find_app_hwnd, focus_app, get_cursor_state, os_cursor_showing, press_key, user32  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
EV_DIR = os.path.join(ROOT, "docs", "stage7-fix2-evidence")
os.makedirs(EV_DIR, exist_ok=True)
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "english-shadow.exe")
SRC_VIDEO = os.path.join(ROOT, "test-media", "test_b_1080p_35s.mp4")
REAL_MODELS = os.path.expandvars(r"%LOCALAPPDATA%\EnglishShadow\models")
PORT = 9286
VK_SPACE = 0x20
WM_CLOSE = 0x0010


def launch(appdata: str, disable_gpu: bool):
    env = dict(os.environ)
    env["LOCALAPPDATA"] = appdata
    env["WEBVIEW2_USER_DATA_FOLDER"] = os.path.join(appdata, "WebView2UDF")
    gpu_flag = "--disable-gpu " if disable_gpu else ""
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        f"{gpu_flag}--no-sandbox --disable-background-networking --remote-debugging-port={PORT} --remote-allow-origins=*"
    )
    proc = subprocess.Popen([EXE], env=env)
    cdp = CdpSession(port=PORT, timeout=40)
    cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=45)
    time.sleep(2.5)
    hwnd = find_app_hwnd()
    user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
    user32.SetForegroundWindow(hwnd)
    focus_app()
    return proc, cdp


def invoke(cdp, cmd, args=None):
    cdp.ws.settimeout(60)
    try:
        return cdp.eval(f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})", await_promise=True)
    finally:
        cdp.ws.settimeout(20)


def sample_for(seconds: float, interval: float = 0.02):
    t0 = time.time()
    seq = []
    while time.time() - t0 < seconds:
        sh, hc = get_cursor_state()
        t = round((time.time() - t0) * 1000, 1)
        seq.append((t, 1 if sh else 0, hc or 0))
        time.sleep(interval)
    flips = sum(1 for i in range(1, len(seq)) if seq[i][1] != seq[i - 1][1])
    hidden_ms = sum((seq[i][0] - seq[i - 1][0]) for i in range(1, len(seq)) if seq[i][1] == 0)
    handles = len({s[2] for s in seq})
    return {"samples": len(seq), "flips": flips, "hiddenMs": round(hidden_ms, 1), "distinctHandles": handles,
            "firstSeq": seq[:5], "lastSeq": seq[-5:]}


def run_mode(disable_gpu: bool) -> dict:
    tag = "sw" if disable_gpu else "hw"
    appdata = os.path.join(os.environ["TEMP"], f"es_cur_diag_{tag}_{int(time.time())}")
    os.makedirs(os.path.join(appdata, "EnglishShadow"), exist_ok=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(appdata, "EnglishShadow", "models"), REAL_MODELS], capture_output=True)
    proc = None
    out = {"mode": tag}
    try:
        proc, cdp = launch(appdata, disable_gpu)
        pj = invoke(cdp, "import_video", {"srcPath": SRC_VIDEO})
        invoke(cdp, "load_project", {"projectId": pj["projectId"]})
        cdp.eval("window.location.reload()")
        time.sleep(6.0)
        cdp.close()
        cdp = CdpSession(port=PORT, timeout=40)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=40)
        time.sleep(2.0)
        hwnd = find_app_hwnd()
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
        user32.SetForegroundWindow(hwnd)
        focus_app()

        # 注入 DOM 观察器记录 class 翻转与 mousemove 事件
        cdp.eval("""(() => {
            window.__curDiag = { clsFlips: [], moves: 0, zeroMoves: 0 };
            const mo = new MutationObserver(() => {
                window.__curDiag.clsFlips.push({ t: performance.now(), hidden: document.documentElement.classList.contains('es-cursor-hidden') });
            });
            mo.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
            window.addEventListener('mousemove', (e) => {
                window.__curDiag.moves += 1;
                if (!e.movementX && !e.movementY) window.__curDiag.zeroMoves += 1;
            }, true);
        })()""")

        # 真全屏（按物理 F）
        press_key(ord('F'))
        time.sleep(1.5)
        fs_state = cdp.eval("({ storeFs: !!document.querySelector('.es-player.is-fullscreen-player'), winIsFs: window.outerHeight === screen.height })")
        # 播放
        press_key(VK_SPACE)
        time.sleep(1.0)
        # 鼠标移到视频中央（使用 SetCursorPos 物理级移动）
        cx, cy = int(user32.GetSystemMetrics(0) / 2), int(user32.GetSystemMetrics(1) / 2)
        user32.SetCursorPos(cx, cy)
        # 触发一次真实微移确保 pointerActivity
        user32.SetCursorPos(cx + 5, cy + 5)
        time.sleep(2.6)
        hidden_play = not os_cursor_showing()
        cls_hidden_play = cdp.eval("document.documentElement.classList.contains('es-cursor-hidden')")
        log_off = os.path.getsize(os.path.join(appdata, "EnglishShadow", "logs", "app.log"))

        # 物理空格暂停
        press_key(VK_SPACE)
        time.sleep(0.6)
        paused = cdp.eval("document.querySelector('#es-video-main').paused")
        store_playing = cdp.eval("(() => { const v = document.querySelector('#es-video-main'); return { paused: v.paused, playbackRate: v.playbackRate }; })()")
        cls_after_pause = cdp.eval("document.documentElement.classList.contains('es-cursor-hidden')")
        os_shown_after_pause = os_cursor_showing()

        # 暂停态 30 秒连续采样（鼠标放在视频中央）
        s_center = sample_for(30.0, 0.02)
        diag_center = cdp.eval("({ ...window.__curDiag })")

        # 移动鼠标到屏幕左上角（非按钮位置）再测 10 秒
        user32.SetCursorPos(80, 80)
        time.sleep(0.5)
        s_corner = sample_for(10.0, 0.02)

        logp = os.path.join(appdata, "EnglishShadow", "logs", "app.log")
        with open(logp, 'rb') as f:
            f.seek(max(0, log_off - 5000))
            tail = f.read().decode('utf-8', errors='replace')
        cur_lines = [l for l in tail.splitlines() if 'cursor ' in l or '[ui] pause' in l]

        out.update({
            "fsState": fs_state,
            "hiddenBeforePause": hidden_play,
            "clsHiddenBeforePause": cls_hidden_play,
            "pausedAfterSpace": paused,
            "storeAfterPause": store_playing,
            "clsHiddenAfterPause": cls_after_pause,
            "osShownImmediatelyAfterPause": os_shown_after_pause,
            "pause30sCenter": s_center,
            "pause10sCorner": s_corner,
            "diag": diag_center,
            "cursorAndPauseLogs": cur_lines[-30:],
        })
    finally:
        if proc:
            try:
                user32.PostMessageW(find_app_hwnd(), WM_CLOSE, 0, 0)
                proc.wait(timeout=10)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        try:
            import shutil
            link = os.path.join(appdata, "EnglishShadow", "models")
            if os.path.isdir(link):
                os.rmdir(link)
            shutil.rmtree(appdata, ignore_errors=True)
        except Exception:
            pass
    return out


def main() -> int:
    res = []
    for disable_gpu in (False, True):
        r = run_mode(disable_gpu)
        res.append(r)
        print(json.dumps(r, ensure_ascii=False, indent=2), flush=True)
    path = os.path.join(EV_DIR, "p2-cursor-pause-diagnosis-before.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    print("SAVED", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
