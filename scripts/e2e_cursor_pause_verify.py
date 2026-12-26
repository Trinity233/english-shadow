#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P2 验收 E2E：全屏播放/暂停鼠标状态管理（任务书 9 项验收清单）。

光标隐藏判据使用 OS 级 GetCursorInfo：(CURSOR_SHOWING 标志未置位) 或 (hCursor == NULL)，
同时监控 DOM html.es-cursor-hidden class 翻转与控制器内部诊断（activeInstances/timerScheduled）。
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from es_e2e_lib import CdpSession, find_app_hwnd, focus_app, force_us_layout, get_cursor_state, press_key, user32  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
EV_DIR = os.path.join(ROOT, "docs", "stage7-fix2-evidence")
os.makedirs(EV_DIR, exist_ok=True)
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "english-shadow.exe")
SRC_VIDEO = os.path.join(ROOT, "test-media", "test_b_1080p_35s.mp4")
PORT = 9287
VK_SPACE = 0x20
VK_ESCAPE = 0x1B
WM_CLOSE = 0x0010

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:900]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} | {str(detail)[:300]}", flush=True)


def is_hidden_now() -> bool:
    sh, hc = get_cursor_state()
    return (not sh) or (not hc)


def sample_hidden(seconds: float, interval: float = 0.02, move_during: bool = False):
    t0 = time.time()
    total = 0
    hidden_count = 0
    flips = 0
    prev_h = None
    cx, cy = int(user32.GetSystemMetrics(0) / 2), int(user32.GetSystemMetrics(1) / 2)
    step = 0
    while time.time() - t0 < seconds:
        if move_during:
            step += 1
            dx = int(30 * ((step % 10) - 5))
            dy = int(20 * (((step // 10) % 6) - 3))
            user32.SetCursorPos(cx + dx, cy + dy)
        h = is_hidden_now()
        total += 1
        if h:
            hidden_count += 1
        if prev_h is not None and h != prev_h:
            flips += 1
        prev_h = h
        time.sleep(interval)
    return {"samples": total, "hiddenSamples": hidden_count, "flips": flips}


def invoke(cdp, cmd, args=None):
    cdp.ws.settimeout(60)
    try:
        return cdp.eval(f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})", await_promise=True)
    finally:
        cdp.ws.settimeout(20)


def ensure_keyboard_focus(cdp, center=False):
    hwnd = find_app_hwnd()
    if hwnd:
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
        user32.SetForegroundWindow(hwnd)
    focus_app()
    cdp.eval("(() => { const a = document.activeElement; if (a && a !== document.body && a.blur) a.blur(); })()")
    time.sleep(0.2)
    # 点击视频画面中央确保窗口客户区获得真实键盘焦点（video 元素无 click 动作，不改变播放状态）
    cx, cy = int(user32.GetSystemMetrics(0) / 2), int(user32.GetSystemMetrics(1) / 2)
    user32.SetCursorPos(cx, cy)
    time.sleep(0.15)
    cdp.click("#es-video-main")


def cur_diag(cdp):
    return cdp.eval("window.__esCursorDiagnostics ? window.__esCursorDiagnostics() : null")


def main() -> int:
    appdata = os.path.join(os.environ["TEMP"], f"es_cur_verify_{int(time.time())}")
    os.makedirs(os.path.join(appdata, "EnglishShadow"), exist_ok=True)
    env = dict(os.environ)
    env["LOCALAPPDATA"] = appdata
    env["WEBVIEW2_USER_DATA_FOLDER"] = os.path.join(appdata, "WebView2UDF")
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        f"--no-sandbox --disable-background-networking --remote-debugging-port={PORT} --remote-allow-origins=*"
    )
    proc = None
    cdp = None
    try:
        proc = subprocess.Popen([EXE], env=env)
        cdp = CdpSession(port=PORT, timeout=40)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=45)
        time.sleep(2.5)
        hwnd = find_app_hwnd()
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
        user32.SetForegroundWindow(hwnd)
        focus_app()
        force_us_layout()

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
        force_us_layout()

        # 监听 html class 翻转与 mousemove 计数
        cdp.eval("""(() => {
            window.__curMon = { clsChanges: [], moves: 0 };
            const mo = new MutationObserver(() => {
                window.__curMon.clsChanges.push({ t: performance.now(), hidden: document.documentElement.classList.contains('es-cursor-hidden') });
            });
            mo.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
            window.addEventListener('mousemove', () => { window.__curMon.moves += 1; }, true);
        })()""")

        # 1. 正常进入全屏
        ensure_keyboard_focus(cdp)
        press_key(ord('F'))
        time.sleep(1.5)
        fs_ok = cdp.eval("document.querySelector('.app-shell')?.classList.contains('is-fullscreen') === true && document.querySelector('.es-player')?.classList.contains('is-fullscreen-player') === true")
        check("1 正常进入原生窗口全屏", fs_ok, f"fsOk={fs_ok} diag={cur_diag(cdp)}")

        # 2. 播放视频，静止约 2 秒后隐藏（且不自醒）
        ensure_keyboard_focus(cdp)
        press_key(VK_SPACE)
        time.sleep(0.8)
        cx, cy = int(user32.GetSystemMetrics(0) / 2), int(user32.GetSystemMetrics(1) / 2)
        user32.SetCursorPos(cx, cy)
        user32.SetCursorPos(cx + 6, cy + 6)
        time.sleep(2.6)
        s_play_idle = sample_hidden(1.2, 0.02)
        check("2 全屏播放+鼠标静止约 2 秒后隐藏且保持隐藏不自醒",
              s_play_idle["hiddenSamples"] >= s_play_idle["samples"] * 0.95 and s_play_idle["flips"] == 0,
              f"sample={s_play_idle}")

        # 3. 移动鼠标立即显示
        user32.SetCursorPos(cx + 30, cy + 20)
        time.sleep(0.3)
        shown_after_move = not is_hidden_now() and not cdp.eval("document.documentElement.classList.contains('es-cursor-hidden')")
        check("3 全屏播放时光标隐藏后移动鼠标立即显示", shown_after_move, f"shown={shown_after_move}")

        # 4. 暂停视频，光标持续显示、隐藏定时器取消
        ensure_keyboard_focus(cdp)
        press_key(VK_SPACE)
        time.sleep(0.6)
        paused_ok = cdp.eval("document.querySelector('#es-video-main').paused") is True
        d_pause = cur_diag(cdp)
        mon_before = cdp.eval("window.__curMon.clsChanges.length")
        check("4 全屏暂停后立即显示光标、清除隐藏定时器、不再执行自动隐藏",
              paused_ok and not is_hidden_now() and d_pause and d_pause["timerScheduled"] is False and d_pause["playing"] is False,
              f"paused={paused_ok} diag={d_pause}")

        # 5. 暂停状态等待 30 秒不得闪烁（OS 采样 + class 翻转检查）
        s30 = sample_hidden(30.0, 0.02)
        cls_changes_30 = cdp.eval(f"window.__curMon.clsChanges.length - {mon_before}")
        check("5 全屏暂停持续 30 秒鼠标始终显示（OS 采样 0 次隐藏、class 0 次翻转）",
              s30["hiddenSamples"] == 0 and s30["flips"] == 0 and cls_changes_30 == 0,
              f"sample30s={s30} clsChanges={cls_changes_30}")
        cdp.shot(os.path.join(EV_DIR, "p2-cursor-01-pause-30s-visible.png"))

        # 6. 暂停状态下连续移动鼠标不得反复隐藏和显示（持续 8 秒往返移动 + 高频采样）
        s_move = sample_hidden(8.0, 0.02, move_during=True)
        d_after_move = cur_diag(cdp)
        check("6 全屏暂停状态下持续移动鼠标不出现反复隐藏/显示",
              s_move["hiddenSamples"] == 0 and s_move["flips"] == 0 and d_after_move and d_after_move["hidden"] is False and d_after_move["timerScheduled"] is False,
              f"moveSample={s_move} diag={d_after_move}")

        # 补充验证：DOM 直接 pause（不经 store 同步路径）也立即恢复光标
        user32.SetCursorPos(cx, cy)
        ensure_keyboard_focus(cdp)
        press_key(VK_SPACE)  # 播放
        time.sleep(2.8)
        hid_before_dom_pause = is_hidden_now()
        cdp.eval("document.querySelector('#es-video-main').pause()")
        time.sleep(0.25)
        dom_pause_shown = not is_hidden_now() and not cdp.eval("document.documentElement.classList.contains('es-cursor-hidden')")
        check("补充：引擎直接触发 video.pause()（store 尚未同步）0.25s 内光标恢复显示",
              hid_before_dom_pause and dom_pause_shown,
              f"hidBefore={hid_before_dom_pause} shownAfterDomPause={dom_pause_shown}")

        # 7. 恢复播放重新启用正常隐藏逻辑
        ensure_keyboard_focus(cdp)
        press_key(VK_SPACE)
        time.sleep(0.5)
        user32.SetCursorPos(cx + 5, cy)
        time.sleep(2.8)
        s_resume = sample_hidden(1.0, 0.02)
        check("7 恢复播放后重新启用静止自动隐藏逻辑",
              s_resume["hiddenSamples"] >= s_resume["samples"] * 0.95,
              f"resumeSample={s_resume}")

        # 8. 退出全屏恢复系统正常光标
        ensure_keyboard_focus(cdp)
        press_key(VK_ESCAPE)
        time.sleep(1.0)
        fs_off = cdp.eval("!document.querySelector('.app-shell').classList.contains('is-fullscreen')")
        s_exit = sample_hidden(2.5, 0.02)
        check("8 退出全屏立即恢复系统正常光标（不再自动隐藏）",
              fs_off and not is_hidden_now() and s_exit["hiddenSamples"] == 0,
              f"fsOff={fs_off} exitSample={s_exit}")

        # 9. 再次进入全屏并连续进出多次，确认无重复事件监听或状态累积
        loop_ok = True
        loop_details = []
        for i in range(3):
            # 将播放头定位到片头附近，避免累计播放触及 35s 片尾触发 ended 自动暂停
            cdp.eval("(() => { const v = document.querySelector('#es-video-main'); if (v) v.currentTime = 1.0 + " + str(i * 2) + "; })()")
            time.sleep(0.3)
            ensure_keyboard_focus(cdp)
            press_key(ord('F'))
            time.sleep(1.0)
            fs_in = cdp.eval("document.querySelector('.app-shell')?.classList.contains('is-fullscreen') === true")
            if cdp.eval("document.querySelector('#es-video-main').paused"):
                ensure_keyboard_focus(cdp)
                press_key(VK_SPACE)
                time.sleep(0.5)
            user32.SetCursorPos(cx + 10 * i, cy + 5)
            time.sleep(2.7)
            hid_loop = is_hidden_now()
            ensure_keyboard_focus(cdp)
            press_key(VK_ESCAPE)
            time.sleep(0.8)
            fs_out = cdp.eval("!document.querySelector('.app-shell').classList.contains('is-fullscreen')")
            shown_out = not is_hidden_now() and not cdp.eval("document.documentElement.classList.contains('es-cursor-hidden')")
            d_l = cur_diag(cdp)
            inst_ok = d_l and d_l["activeInstances"] == 1 and d_l["timerScheduled"] is False
            ok_i = fs_in and hid_loop and fs_out and shown_out and inst_ok
            loop_ok = loop_ok and ok_i
            loop_details.append({"iter": i + 1, "hidInFs": hid_loop, "fsOut": fs_out, "shownOut": shown_out, "activeInstances": d_l and d_l["activeInstances"]})
        check("9 连续 3 次再次进出全屏均无重复监听、无残留定时器、无闪烁累积", loop_ok, json.dumps(loop_details, ensure_ascii=False))
    finally:
        if proc is not None:
            try:
                user32.PostMessageW(find_app_hwnd(), WM_CLOSE, 0, 0)
                proc.wait(timeout=10)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        out = {
            "passed": sum(1 for r in RESULTS if r["ok"]),
            "total": len(RESULTS),
            "allPassed": all(r["ok"] for r in RESULTS) and len(RESULTS) > 0,
            "results": RESULTS,
        }
        with open(os.path.join(EV_DIR, "p2-cursor-verify-results.json"), "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        try:
            import shutil
            shutil.rmtree(appdata, ignore_errors=True)
        except Exception:
            pass
        print(f"P2_CURSOR_SUMMARY {out['passed']}/{out['total']} allPassed={out['allPassed']}", flush=True)
    return 0 if all(r["ok"] for r in RESULTS) and RESULTS else 2


if __name__ == "__main__":
    raise SystemExit(main())
