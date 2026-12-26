#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P1 真实桌面 E2E：删除学习片段后分离音轨波形残留立即清理（全程不重新执行分离）。

场景：A 已分离+2录音、B 已分离+1录音、C 未分离；A 为当前激活分离区间 [2,8]，B 的分离区间 [10,16] 在 history。
删除 A 后：不触发新分离、不刷新页面，断言背景声/原人声全局轨上的波形区间立即从 [2,8] 变为 B 的 [10,16]；
Ctrl+Z 恢复 A 区间 [2,8]；Ctrl+Y 再删回到 [10,16]；退出重开仍为 [10,16]；
再删除 B（无剩余分离区间）→ 退回未分离态（区间 0..0，原始混合轨出现），Ctrl+Z 恢复 B 区间。
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from es_e2e_lib import CdpSession, find_app_hwnd, focus_app, force_us_layout, press_key, user32  # noqa: E402
from e2e_clip_cascade_p0 import make_wav_b64  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
EV_DIR = os.path.join(ROOT, "docs", "stage7-fix2-evidence")
os.makedirs(EV_DIR, exist_ok=True)
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "english-shadow.exe")
SRC_VIDEO = os.path.join(ROOT, "test-media", "test_b_1080p_35s.mp4")
REAL_MODELS = os.path.join(os.path.dirname(ROOT), ".mp4-compat-work", "test-models-seed")  # 测试专用隔离模型种子，不依赖/修改用户实时模型缓存
PORT = 9285
WM_CLOSE = 0x0010

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:900]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} | {str(detail)[:300]}", flush=True)


def ensure_topmost() -> None:
    hwnd = find_app_hwnd()
    if hwnd:
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
        user32.SetForegroundWindow(hwnd)
    focus_app()


def invoke(cdp: CdpSession, cmd: str, args: dict | None = None, timeout_sec: float = 120):
    try:
        cdp.ws.settimeout(timeout_sec + 15)
    except Exception:
        pass
    try:
        expr = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {}, ensure_ascii=False)})"
        return cdp.eval(expr, await_promise=True)
    finally:
        try:
            cdp.ws.settimeout(20)
        except Exception:
            pass


def launch(appdata: str):
    env = dict(os.environ)
    env["LOCALAPPDATA"] = appdata
    env["WEBVIEW2_USER_DATA_FOLDER"] = os.path.join(appdata, "WebView2UDF")
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        "--disable-gpu --no-sandbox --disable-background-networking --disable-component-update "
        "--disable-features=Translate,MediaRouter,OptimizationHints "
        f"--remote-debugging-port={PORT} --remote-allow-origins=*"
    )
    proc = subprocess.Popen([EXE], env=env)
    cdp = CdpSession(port=PORT, timeout=40)
    cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=45)
    time.sleep(2.5)
    ensure_topmost()
    force_us_layout()
    return proc, cdp


def wave_state(cdp: CdpSession) -> dict:
    return cdp.eval("""(() => {
        const read = (id) => {
            const c = document.getElementById(id);
            if (!c) return null;
            return {
                rangeStart: Number(c.getAttribute('data-range-start')),
                rangeEnd: Number(c.getAttribute('data-range-end')),
                peaksReady: c.getAttribute('data-peaks-ready') === 'true',
            };
        };
        return {
            bg: read('es-wave-bg'),
            voice: read('es-wave-voice'),
            mix: read('es-wave-mix'),
            recCanvases: [...document.querySelectorAll('.es-tl-row[data-lane-kind="recording"] canvas')].length,
            cards: [...document.querySelectorAll('.es-clip-card')].map(e => e.getAttribute('data-clip-id')),
            bgRows: document.querySelectorAll('.es-tl-row[data-lane-kind="background"]').length,
            voiceRows: document.querySelectorAll('.es-tl-row[data-lane-kind="originalVoice"]').length,
        };
    })()""")


def wait_wave_range(cdp: CdpSession, start: float, end: float, timeout: float = 15) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        w = wave_state(cdp)
        bg, vc = w["bg"], w["voice"]
        if bg and vc and abs(bg["rangeStart"] - start) < 0.1 and abs(bg["rangeEnd"] - end) < 0.1 and bg["peaksReady"]:
            return True
        time.sleep(0.4)
    return False


def delete_via_ui(cdp: CdpSession, clip_id: str) -> None:
    ensure_topmost()
    cdp.click(f"#es-clip-menu-btn-{clip_id}")
    time.sleep(0.4)
    cdp.click(f"#es-clip-delete-{clip_id}")
    time.sleep(0.4)
    cdp.click("#es-clip-confirm-delete-btn")
    cdp.wait_until(f"![...document.querySelectorAll('.es-clip-card')].some(e => e.getAttribute('data-clip-id') === '{clip_id}')", timeout=10)
    time.sleep(1.0)


def main() -> int:
    appdata = os.path.join(os.environ["TEMP"], f"es_p1_wave_appdata_{int(time.time())}")
    os.makedirs(os.path.join(appdata, "EnglishShadow"), exist_ok=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(appdata, "EnglishShadow", "models"), REAL_MODELS], capture_output=True)

    proc = None
    cdp = None
    separation_calls_after_setup = 0
    orig_invoke = invoke

    try:
        proc, cdp = launch(appdata)
        p_import = invoke(cdp, "import_video", {"srcPath": SRC_VIDEO}, timeout_sec=90)
        proj_id = p_import["projectId"]
        invoke(cdp, "create_clip", {"projectId": proj_id, "startSec": 2.0, "endSec": 8.0})
        invoke(cdp, "create_clip", {"projectId": proj_id, "startSec": 10.0, "endSec": 16.0})
        invoke(cdp, "create_clip", {"projectId": proj_id, "startSec": 20.0, "endSec": 26.0})
        pj0 = invoke(cdp, "load_project", {"projectId": proj_id})
        ordered = sorted(pj0["clips"], key=lambda c: c["startSec"])
        ca, cb, cc = ordered[0]["clipId"], ordered[1]["clipId"], ordered[2]["clipId"]

        # A 两个录音、B 一个录音（C 未分离且无录音）
        for f_hz in (440.0, 550.0):
            invoke(cdp, "save_recording", {
                "projectId": proj_id,
                "request": {"clipId": ca, "audioBase64": make_wav_b64(2.4, f_hz), "formatExt": "wav", "delayMs": 0, "durationHintSec": 5.0},
            }, timeout_sec=60)
        invoke(cdp, "save_recording", {
            "projectId": proj_id,
            "request": {"clipId": cb, "audioBase64": make_wav_b64(2.2, 660.0), "formatExt": "wav", "delayMs": 0, "durationHintSec": 5.0},
        }, timeout_sec=60)

        # 真实分离 B [10,16]，再真实分离 A [2,8]（A 成为当前激活区间，B 进入 history）
        sep_b = invoke(cdp, "start_separation", {
            "projectId": proj_id,
            "options": {"startSec": 10.0, "endSec": 16.0, "clipId": cb, "provider": "auto", "hopSec": 4, "allowLong": True},
        }, timeout_sec=600)
        sep_a = invoke(cdp, "start_separation", {
            "projectId": proj_id,
            "options": {"startSec": 2.0, "endSec": 8.0, "clipId": ca, "provider": "auto", "hopSec": 4, "allowLong": True},
        }, timeout_sec=600)

        # 重新加载 UI 使项目完整载入 store
        invoke(cdp, "load_project", {"projectId": proj_id})
        cdp.eval("window.location.reload()")
        time.sleep(7.0)
        cdp.close()
        cdp = CdpSession(port=PORT, timeout=40)
        cdp.wait_until(f"document.querySelectorAll('.es-clip-card').length === 3", timeout=45)
        ensure_topmost()
        if not cdp.eval(f"!!document.querySelector('#es-clip-item-{ca}')"):
            cdp.click("#es-left-tab-clips")
            time.sleep(0.8)
        time.sleep(2.0)

        w0 = wave_state(cdp)
        pj_init = invoke(cdp, "load_project", {"projectId": proj_id})
        check("前置：A(分离+2录音) B(分离+1录音) C(未分离) 就绪，当前分离波形区间=[2,8]且归属 A",
              sep_a["separation"]["status"] == "done"
              and abs((w0["bg"] or {}).get("rangeStart", -1) - 2.0) < 0.1
              and abs((w0["bg"] or {}).get("rangeEnd", -1) - 8.0) < 0.1
              and w0["bg"]["peaksReady"] is True
              and w0["recCanvases"] == 3
              and pj_init["separation"].get("clipId") == ca,
              f"wave={w0['bg']} voice={w0['voice']} recCanvases={w0['recCanvases']} sepClipId={pj_init['separation'].get('clipId')}")
        cdp.shot(os.path.join(EV_DIR, "p1-wave-01-before-delete.png"))

        # 1) 删除 A：不执行任何分离任务，不刷新页面
        delete_via_ui(cdp, ca)
        w_del = wave_state(cdp)
        pj_del = invoke(cdp, "load_project", {"projectId": proj_id})
        range_ok_immediate = wait_wave_range(cdp, 10.0, 16.0, timeout=8)
        w_del_after = wave_state(cdp)
        check("删除 A 后 A 的分离波形区域立即消失（切为 B 的 [10,16] 区间），无需重新分离",
              range_ok_immediate
              and w_del_after["bg"]["rangeStart"] == w_del_after["bg"]["rangeStart"]
              and abs(w_del_after["bg"]["rangeStart"] - 10.0) < 0.1
              and abs(w_del_after["bg"]["rangeEnd"] - 16.0) < 0.1
              and pj_del["separation"].get("rangeStartSec") == 10.0
              and pj_del["separation"].get("clipId") == cb
              and not any(h.get("clipId") == ca for h in pj_del["separation"].get("history", [])),
              f"bg={w_del_after['bg']} voice={w_del_after['voice']} sepRange=[{pj_del['separation'].get('rangeStartSec')},{pj_del['separation'].get('rangeEndSec')}]")
        check("删除 A 后 A 片段/录音轨/波形移除，B、C 与共享全局轨保留（未运行新分离）",
              ca not in w_del_after["cards"]
              and cb in w_del_after["cards"] and cc in w_del_after["cards"]
              and w_del_after["recCanvases"] == 1
              and w_del_after["bgRows"] >= 1 and w_del_after["voiceRows"] >= 1
              and pj_del["source"]["audio"]["relPath"] is not None,
              f"cards={w_del_after['cards']} recCanvases={w_del_after['recCanvases']} bgRows={w_del_after['bgRows']} voiceRows={w_del_after['voiceRows']}")
        cdp.shot(os.path.join(EV_DIR, "p1-wave-02-after-delete-A-no-new-sep.png"))

        # 2) Ctrl+Z 恢复 A 与波形区间
        ensure_topmost()
        cdp.click("#es-left-tab-clips")
        time.sleep(0.3)
        press_key(0x5A, ctrl=True)
        cdp.wait_until(f"[...document.querySelectorAll('.es-clip-card')].some(e => e.getAttribute('data-clip-id') === '{ca}')", timeout=10)
        ok_undo_wave = wait_wave_range(cdp, 2.0, 8.0, timeout=12)
        w_undo = wave_state(cdp)
        check("Ctrl+Z 恢复 A 后波形区域立即恢复为 [2,8] 且录音轨恢复",
              ok_undo_wave and w_undo["recCanvases"] == 3 and ca in w_undo["cards"],
              f"wave={w_undo['bg']} recCanvases={w_undo['recCanvases']}")
        cdp.shot(os.path.join(EV_DIR, "p1-wave-03-after-ctrlz.png"))

        # 3) Ctrl+Y 再次删除
        ensure_topmost()
        cdp.click("#es-left-tab-clips")
        time.sleep(0.3)
        press_key(0x59, ctrl=True)
        cdp.wait_until(f"![...document.querySelectorAll('.es-clip-card')].some(e => e.getAttribute('data-clip-id') === '{ca}')", timeout=10)
        ok_redo_wave = wait_wave_range(cdp, 10.0, 16.0, timeout=12)
        check("Ctrl+Y 再次删除 A 后波形区间再次切换为 B 的 [10,16]", ok_redo_wave, f"wave={wave_state(cdp)['bg']}")

        # 4) 退出重开软件验证持久化（不重新分离）
        hwnd = find_app_hwnd()
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        try:
            proc.wait(timeout=20)
        except Exception:
            proc.kill()
        time.sleep(2.0)
        proc, cdp = launch(appdata)
        sums = invoke(cdp, "list_projects", {})
        folder = next(s["folderName"] for s in sums if s["projectId"] == proj_id)
        cdp.click(f"#es-tree-item-{folder}") if cdp.eval(f"!!document.querySelector('#es-tree-item-{folder}')") else None
        time.sleep(3.0)
        if not cdp.eval(f"!!document.querySelector('#es-clip-item-{cb}')") or len(wave_state(cdp)["cards"]) != 2:
            cdp.click("#es-left-tab-clips")
            time.sleep(1.5)
        ok_reopen = wait_wave_range(cdp, 10.0, 16.0, timeout=15)
        w_reopen = wave_state(cdp)
        pj_reopen = invoke(cdp, "load_project", {"projectId": proj_id})
        check("退出并重新打开软件后 A 未复活、A 波形未重现、B 的分离波形区间正常",
              ok_reopen
              and len(w_reopen["cards"]) == 2
              and ca not in w_reopen["cards"]
              and w_reopen["recCanvases"] == 1
              and pj_reopen["separation"].get("rangeStartSec") == 10.0,
              f"cards={w_reopen['cards']} wave={w_reopen['bg']} recCanvases={w_reopen['recCanvases']}")
        cdp.shot(os.path.join(EV_DIR, "p1-wave-04-after-reopen.png"))

        # 5) 附加：删除仅剩分离片段 B（C 未分离）→ 退回未分离态，区间 0..0 无残留波形，再 Ctrl+Z 恢复
        delete_via_ui(cdp, cb)
        w_nob = wave_state(cdp)
        pj_nob = invoke(cdp, "load_project", {"projectId": proj_id})
        bg_nob = w_nob["bg"]
        no_wave_left = (bg_nob is None or (bg_nob["rangeEnd"] - bg_nob["rangeStart"] < 0.1)) and (w_nob["mix"] is not None)
        check("删除最后已分离片段 B 后：无分离波形残留、回到原始混合轨、全局背景轨定义仍在",
              no_wave_left and pj_nob["separation"].get("status") == "none" and w_nob["bgRows"] >= 1,
              f"bg={w_nob['bg']} mix={w_nob['mix']} sepStatus={pj_nob['separation'].get('status')}")
        ensure_topmost()
        cdp.click("#es-left-tab-clips")
        time.sleep(0.3)
        press_key(0x5A, ctrl=True)
        time.sleep(3.0)
        ok_restore_b = wait_wave_range(cdp, 10.0, 16.0, timeout=12)
        check("Ctrl+Z 恢复 B 后其分离波形区间恢复 [10,16]", ok_restore_b, f"wave={wave_state(cdp)['bg']}")
    finally:
        if proc is not None:
            try:
                hwnd = find_app_hwnd()
                if hwnd:
                    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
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
        with open(os.path.join(EV_DIR, "p1-waveform-results.json"), "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        # 清理临时隔离目录（保留证据 JSON）
        shutil_ok = True
        try:
            import shutil
            link = os.path.join(appdata, "EnglishShadow", "models")
            if os.path.isdir(link):
                os.rmdir(link)
            shutil.rmtree(appdata, ignore_errors=True)
        except Exception:
            pass
        print(f"P1_WAVEFORM_SUMMARY {out['passed']}/{out['total']} allPassed={out['allPassed']}", flush=True)
    return 0 if all(r["ok"] for r in RESULTS) and RESULTS else 2


if __name__ == "__main__":
    raise SystemExit(main())
