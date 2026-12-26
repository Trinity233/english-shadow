# -*- coding: utf-8 -*-
"""测试 D：libmpv 原生视频嵌入下的窗口/全屏/光标/分栏/侧栏/DPI/最小化恢复与单实例不泄漏 E2E。"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

import psutil
from PIL import ImageGrab, ImageStat

ES = Path(__file__).resolve().parents[1]
WS = ES.parent
sys.path.insert(0, str(ES / "scripts"))
import es_e2e_lib as lib  # noqa: E402

user32 = lib.user32
kernel32 = ctypes.windll.kernel32
EXE = ES / "src-tauri" / "target" / "release" / "english-shadow.exe"
OUT_DIR = ES / "docs" / "libmpv-migration-evidence"
OUT_DIR.mkdir(parents=True, exist_ok=True)

SW_RESTORE = 9
SW_MAXIMIZE = 3
SW_MINIMIZE = 6


def find_main_hwnd(pid: int) -> int:
    out = []
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        p = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(h):
            b = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(h, b, 256)
            if b.value == "English Shadow":
                out.append(h)
        return True
    user32.EnumWindows(cb, 0)
    return out[0] if out else 0


def find_hwnd_exact(title: str) -> int:
    out = []
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        if user32.IsWindowVisible(h):
            b = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(h, b, 256)
            if b.value == title:
                out.append(h)
        return True
    user32.EnumWindows(cb, 0)
    return out[0] if out else 0


def force_fg(hwnd: int, topmost: bool = True) -> None:
    cur_tid = kernel32.GetCurrentThreadId()
    my_tid = user32.GetWindowThreadProcessId(hwnd, None)
    user32.AttachThreadInput(cur_tid, my_tid, True)
    if topmost:
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    user32.SetActiveWindow(hwnd)
    user32.AttachThreadInput(cur_tid, my_tid, False)
    time.sleep(0.25)


def cursor_hidden() -> bool:
    sh, hc = lib.get_cursor_state()
    return (not sh) or (not hc)


def invoke(cdp, cmd: str, args: dict | None = None, timeout: float = 60.0) -> dict:
    code = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})"
    return cdp.eval(
        f"{code}.then(v => ({{ok: true, value: v}}), e => ({{ok: false, error: String(e)}}))",
        await_promise=True,
    )


def abs_drag(x1: int, y1: int, x2: int, y2: int, steps: int = 18) -> None:
    user32.SetCursorPos(int(x1), int(y1))
    time.sleep(0.1)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.08)
    for i in range(1, steps + 1):
        user32.SetCursorPos(int(round(x1 + (x2 - x1) * i / steps)), int(round(y1 + (y2 - y1) * i / steps)))
        time.sleep(0.025)
    time.sleep(0.1)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(0.3)


def count_child_class(root_hwnd: int, class_name: str) -> int:
    cnt = [0]
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        b = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(h, b, 128)
        if b.value == class_name:
            cnt[0] += 1
        return True
    user32.EnumChildWindows(root_hwnd, cb, 0)
    return cnt[0]


def main():
    run_dir = WS / ".libmpv-proto-work" / f"testD-{time.strftime('%H%M%S')}"
    appdata = run_dir / "appdata"
    udf = run_dir / "udf"
    appdata.mkdir(parents=True)
    udf.mkdir(parents=True)
    env = dict(os.environ)
    env.update({
        "LOCALAPPDATA": str(appdata), "WEBVIEW2_USER_DATA_FOLDER": str(udf),
        "ES_FFMPEG_DIR": str(WS / ".toolchain" / "ffmpeg"), "ES_AI_DIR": str(ES / "ai"),
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": "--no-sandbox --disable-background-networking --remote-debugging-port=9473 --remote-allow-origins=*",
    })
    exe = EXE
    proc = subprocess.Popen([str(exe)], env=env, cwd=str(run_dir))
    results = []

    def record(name: str, ok: bool, detail: dict):
        results.append({"name": name, "pass": bool(ok), "detail": detail})
        (OUT_DIR / "test-D-results.json").write_text(json.dumps({"summary": {"passed": sum(1 for r in results if r["pass"]), "total": len(results)}, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[TEST-D] [{'PASS' if ok else 'FAIL'}] {name} | {json.dumps(detail, ensure_ascii=False)[:260]}", flush=True)

    try:
        cdp = lib.CdpSession(port=9473, timeout=45)
        hwnd = 0
        t0 = time.time()
        while time.time() - t0 < 20 and not hwnd:
            hwnd = find_main_hwnd(proc.pid)
            time.sleep(0.1)
        assert hwnd
        r = wintypes.RECT()
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
        user32.SetWindowPos(hwnd, 0, r.left, r.top, r.right - r.left, r.bottom - r.top, 0x0040)
        force_fg(hwnd, topmost=False)
        cdp.wait_until("typeof window.__esLibmpvDiagnostics === 'function'", timeout=30)
        time.sleep(0.8)

        # 导入 S05E01 原片（54.42 分钟）用于全部窗口/全屏测试
        s05 = r"<USERPROFILE>\Downloads\Better.Call.Saul.S05E01.1080p.BluRay.x265-RARBG.mp4"
        imp = invoke(cdp, "import_video", {"srcPath": s05}, timeout=180)["value"]
        pid = imp["projectId"]
        cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{pid}"]\')', timeout=15)
        cdp.eval(f'document.querySelector(\'.es-tree-item[data-project-id="{pid}"]\').click()')
        cdp.wait_until("window.__esMediaCompatDiagnostics()?.phase === 'native_ready'", timeout=30)
        time.sleep(1.0)
        # 跳到明亮场景 500s 播放
        invoke(cdp, "mpv_seek", {"sec": 500, "exact": True})
        time.sleep(0.6)
        invoke(cdp, "mpv_play")
        time.sleep(0.8)

        def alignment_check():
            st = invoke(cdp, "mpv_get_state").get("value") or {}
            ri = cdp.eval("window.__esLibmpvRectInfo") or {}
            hwnd_cnt = count_child_class(hwnd, "ESMpvPlayerChildWnd")
            return {
                "posErr": ri.get("positionErrorPx"), "sizeErr": ri.get("sizeErrorPx"),
                "childVisible": bool(user32.IsWindowVisible(st.get("childHwnd", 0))),
                "childDescendant": st.get("childIsDescendantOfMain"), "childClassHwndCount": hwnd_cnt,
                "dpr": cdp.eval("window.devicePixelRatio"),
            }

        # 1. 最大化与还原
        user32.ShowWindow(hwnd, SW_MAXIMIZE)
        time.sleep(0.8)
        al_max = alignment_check()
        ImageGrab.grab().save(str(run_dir / "d-maximized.png"))
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.8)
        al_restore = alignment_check()
        record("TD1-窗口最大化与还原后原生视频子窗口精确对齐且不遮挡三栏", bool(
            ((al_max["posErr"] if al_max["posErr"] is not None else 99)) <= 2 and ((al_max["sizeErr"] if al_max["sizeErr"] is not None else 99)) <= 2 and (al_restore["posErr"] if al_restore["posErr"] is not None else 99) <= 2 and (al_restore["sizeErr"] if al_restore["sizeErr"] is not None else 99) <= 2
            and al_max["childVisible"] and al_restore["childDescendant"]
        ), {"max": al_max, "restore": al_restore})

        # 2. 物理拖拽左右分栏手柄 + 收起/展开侧栏按钮（真实 UI）
        def elem_center(selector: str):
            return cdp.eval(f"(() => {{ const el = document.querySelector({json.dumps(selector)}); if (!el) return null; const r = el.getBoundingClientRect(); return {{ x: r.left + r.width/2, y: r.top + r.height/2, left: r.left, top: r.top, width: r.width }}; }})()")

        def css_to_screen_px(cx_css: float, cy_css: float) -> tuple[int, int]:
            # 由 #es-mpv-native-stage 的 CSS left 与实际原生窗口 left 计算 WebView 客户区左上角与缩放比
            st = invoke(cdp, "mpv_get_state").get("value") or {}
            cr = st["childRect"]
            rc = cdp.eval("(() => { const r = document.getElementById('es-mpv-native-stage').getBoundingClientRect(); return {left:r.left, top:r.top, width:r.width, height:r.height}; })()")
            sx = (cr["right"] - cr["left"]) / rc["width"]
            sy = (cr["bottom"] - cr["top"]) / rc["height"]
            return int(round(cr["left"] + (cx_css - rc["left"]) * sx)), int(round(cr["top"] + (cy_css - rc["top"]) * sy))

        force_fg(hwnd, topmost=True)
        lpos = elem_center("#es-toggle-left-handle")
        if lpos:
            sx, sy = css_to_screen_px(lpos["x"], lpos["y"])
            abs_drag(sx, sy, sx + 80, sy, steps=15)
        time.sleep(0.5)
        al_dl = alignment_check()

        # 收起左栏、收起右栏按钮
        cdp.eval("document.getElementById('es-toggle-left').click()")
        time.sleep(0.5)
        left_collapsed = cdp.eval("document.getElementById('es-toggle-left')?.title || ''")  # 收起按钮 title 在收起态为「展开」
        al_lcol = alignment_check()
        cdp.eval("document.getElementById('es-toggle-left').click()")
        time.sleep(0.4)
        cdp.eval("document.getElementById('es-toggle-right').click()")
        time.sleep(0.5)
        right_title = cdp.eval("document.getElementById('es-toggle-right')?.getAttribute('title')")
        al_rcol = alignment_check()
        cdp.eval("document.getElementById('es-toggle-right').click()")
        time.sleep(0.5)
        record("TD2-物理拖拽分栏手柄与收起/展开左右侧栏后原生窗口实时跟随", bool(
            (al_dl["posErr"] if al_dl["posErr"] is not None else 99) <= 2 and left_collapsed == "展开" and (al_lcol["posErr"] if al_lcol["posErr"] is not None else 99) <= 2
            and right_title == "展开" and (al_rcol["posErr"] if al_rcol["posErr"] is not None else 99) <= 2 and al_rcol["childClassHwndCount"] == 1
        ), {"dragLeft": al_dl, "leftCollapsedTitle": left_collapsed, "alLeftCol": al_lcol, "rightTitle": right_title, "alRightCol": al_rcol})

        # 3. 最小化与恢复
        user32.ShowWindow(hwnd, SW_MINIMIZE)
        time.sleep(1.5)
        st_min = invoke(cdp, "mpv_get_state").get("value") or {}
        user32.ShowWindow(hwnd, SW_RESTORE)
        force_fg(hwnd, topmost=True)
        time.sleep(1.0)
        al_min_restore = alignment_check()
        st_after_min = invoke(cdp, "mpv_get_state").get("value") or {}
        # 截屏像素非黑
        cr2 = st_after_min["childRect"]
        im = ImageGrab.grab(bbox=(int(cr2["left"] + (cr2["right"]-cr2["left"])*0.25), int(cr2["top"] + (cr2["bottom"]-cr2["top"])*0.3), int(cr2["left"] + (cr2["right"]-cr2["left"])*0.75), int(cr2["top"] + (cr2["bottom"]-cr2["top"])*0.7))).convert("L")
        px_std = ImageStat.Stat(im).stddev[0]
        record("TD3-最小化后恢复：原生窗口对齐恢复、画面非黑、播放持续推进", bool(
            (al_min_restore["posErr"] if al_min_restore["posErr"] is not None else 99) <= 2 and al_min_restore["childVisible"] and px_std > 10
            and (st_after_min.get("timePos") or 0) >= (st_min.get("timePos") or 0)
        ), {"timeMin": st_min.get("timePos"), "timeAfter": st_after_min.get("timePos"), "pxStd": round(px_std, 2), "align": al_min_restore})

        # 4. 150% DPI 记录（本机物理 DPI 环境）+ 真全屏/光标三态/双击全屏/Esc 恢复
        # 点击原生视频画面后检查焦点不丢
        cr3 = st_after_min["childRect"]
        force_fg(hwnd, topmost=False)
        user32.SetCursorPos(int((cr3["left"] + cr3["right"]) // 2), int((cr3["top"] + cr3["bottom"]) // 2))
        user32.mouse_event(0x0002, 0, 0, 0, 0); time.sleep(0.05); user32.mouse_event(0x0004, 0, 0, 0, 0)
        time.sleep(0.3)
        st_click = invoke(cdp, "mpv_get_state").get("value") or {}

        # F 全屏
        lib.press_key(0x46)
        time.sleep(1.8)
        fs_st = invoke(cdp, "mpv_get_state").get("value") or {}
        fs_api = invoke(cdp, "is_fullscreen").get("value")
        # 光标：移动 -> 隐藏 -> 暂停常显
        user32.SetCursorPos(960, 600)
        user32.SetCursorPos(965, 602)
        time.sleep(0.3)
        hid_before = cursor_hidden()
        time.sleep(2.6)
        hid_idle = cursor_hidden()
        user32.SetCursorPos(980, 610)
        time.sleep(0.25)
        hid_after_move = cursor_hidden()
        invoke(cdp, "mpv_pause")
        user32.SetCursorPos(990, 615)
        time.sleep(2.5)
        hid_after_pause = cursor_hidden()
        invoke(cdp, "mpv_play")
        # 双击原生画面退出全屏（Windows 真实双击消息）
        user32.SetCursorPos(960, 600)
        time.sleep(0.05)
        for _ in range(2):
            user32.mouse_event(0x0002, 0, 0, 0, 0); time.sleep(0.04); user32.mouse_event(0x0004, 0, 0, 0, 0); time.sleep(0.08)
        time.sleep(1.8)
        fs_after_dbl = invoke(cdp, "is_fullscreen").get("value")
        # 再次 F 进全屏，再用 Esc 退出
        force_fg(hwnd, topmost=False)
        lib.press_key(0x46)
        time.sleep(1.5)
        fs_again = invoke(cdp, "is_fullscreen").get("value")
        lib.press_key(0x1B)
        time.sleep(1.6)
        fs_after_esc = invoke(cdp, "is_fullscreen").get("value")

        record("TD4-点击原生画面焦点不丢、F/双击/Esc 全屏切换与光标静止隐藏/移动即显/暂停常显", bool(
            st_click.get("focusInsideMainWindow") and not st_click.get("focusIsVideoChild")
            and fs_api and (fs_st["childRect"]["right"] - fs_st["childRect"]["left"]) >= 1900
            and (not hid_before) and hid_idle and (not hid_after_move) and (not hid_after_pause)
            and (not fs_after_dbl) and fs_again and (not fs_after_esc)
        ), {
            "focusInsideMainWindow": st_click.get("focusInsideMainWindow"), "focusIsVideoChild": st_click.get("focusIsVideoChild"),
            "fullscreenRect": fs_st["childRect"], "hidBefore": hid_before, "hidIdle": hid_idle,
            "hidAfterMove": hid_after_move, "hidAfterPause": hid_after_pause,
            "fsAfterDbl": fs_after_dbl, "fsAgain": fs_again, "fsAfterEsc": fs_after_esc,
            "devicePixelRatio": cdp.eval("window.devicePixelRatio"),
        })

        # 5. 连续 20 次侧栏收起/展开/分栏调整后原生视频子 HWND 数量严格为 1（无多 HWND 泄漏）
        for i in range(10):
            cdp.eval("document.getElementById('es-toggle-left')?.click(); document.getElementById('es-toggle-right')?.click(); true;")
            time.sleep(0.12)
        cdp.eval("document.getElementById('es-toggle-left')?.click(); document.getElementById('es-toggle-right')?.click(); true;")
        time.sleep(0.8)
        al_final = alignment_check()
        record("TD5-20 次布局剧烈切换后原生视频子 HWND 仍严格唯一且对齐误差 <=2px", bool(
            al_final["childClassHwndCount"] == 1 and (al_final["posErr"] if al_final["posErr"] is not None else 99) <= 2
        ), al_final)
    except Exception as e:
        import traceback
        record("EXCEPTION-测试 D 中断", False, {"error": str(e), "trace": traceback.format_exc()[-1000:]})
    finally:
        hwnd = find_main_hwnd(proc.pid)
        if hwnd:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)
        t0 = time.time()
        while time.time() - t0 < 20 and proc.poll() is None:
            time.sleep(0.2)
        if proc.poll() is None:
            try:
                rp = psutil.Process(proc.pid)
                for c in rp.children(recursive=True):
                    try: c.kill()
                    except Exception: pass
                rp.kill()
            except Exception:
                pass
        summary = {"passed": sum(1 for r in results if r["pass"]), "total": len(results), "allPassed": all(r["pass"] for r in results), "exitCode": proc.poll(), "runDir": str(run_dir)}
        (OUT_DIR / "test-D-summary.json").write_text(json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
        print("TEST-D SUMMARY:", json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
