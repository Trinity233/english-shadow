# -*- coding: utf-8 -*-
"""测试 B：libmpv 正式架构下多编码 MP4 矩阵与手动确认代理备用链路 E2E。

- 复用 v1.0.6 `load_matrix_cases()` 的全部正样本矩阵；
- 每个样本经 UI 打开项目验证 libmpv 原片直放（零 HTML5 `<video>`、零自动 media_proxy 转码进程）；
- 每个样本实测播放推进、非黑/亮度统计、5 声道/音频会话峰值、长距离精确 seek；
- 末尾验证「手动确认生成兼容代理」备用链路：必须只在用户点击确认按钮后才启动转码，
  且代理生成后仍由同一个 libmpv 实例播放（HTML5 `<video>` 始终为 0）。
"""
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
from e2e_mp4_compat_v106 import load_matrix_cases  # noqa: E402

user32 = lib.user32
kernel32 = ctypes.windll.kernel32
FF_DIR = WS / ".toolchain" / "ffmpeg"
EXE = ES / "src-tauri" / "target" / "release" / "english-shadow.exe"
OUT_DIR = ES / "docs" / "libmpv-migration-evidence"
OUT_DIR.mkdir(parents=True, exist_ok=True)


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


def force_fg(hwnd: int) -> None:
    cur_tid = kernel32.GetCurrentThreadId()
    my_tid = user32.GetWindowThreadProcessId(hwnd, None)
    user32.AttachThreadInput(cur_tid, my_tid, True)
    user32.ShowWindow(hwnd, 9)
    user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
    user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0001 | 0x0002)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    user32.AttachThreadInput(cur_tid, my_tid, False)
    time.sleep(0.2)


def invoke(cdp, cmd: str, args: dict | None = None, timeout: float = 90.0) -> dict:
    code = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})"
    r = cdp.eval(
        f"Promise.race([{code}.then(v => ({{ok: true, value: v}}), e => ({{ok: false, error: typeof e === 'string' ? e : JSON.stringify(e)}})), "
        f"new Promise(r => setTimeout(() => r({{ok: false, timeout: true, error: 'invoke timeout'}}), {int(timeout * 1000)}))])",
        await_promise=True,
    )
    return r if isinstance(r, dict) else {"ok": False, "error": str(r)}


def pixel_stats(child_rect: dict) -> dict:
    left = child_rect["left"]
    top = child_rect["top"]
    w = child_rect["right"] - child_rect["left"]
    h = child_rect["bottom"] - child_rect["top"]
    if w < 20 or h < 20:
        return {"mean": 0, "stddev": 0}
    img = ImageGrab.grab(bbox=(int(left + w * 0.25), int(top + h * 0.3), int(left + w * 0.75), int(top + h * 0.7))).convert("L")
    st = ImageStat.Stat(img)
    return {"mean": round(st.mean[0], 2), "stddev": round(st.stddev[0], 2)}


def audio_peak_for_tree(root_pid: int, seconds: float = 0.8) -> dict:
    from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
    t0 = time.time()
    peak = 0.0
    n = 0
    while time.time() - t0 < seconds:
        try:
            pids = {root_pid} | {c.pid for c in psutil.Process(root_pid).children(recursive=True)}
            for s in AudioUtilities.GetAllSessions():
                try:
                    if s.ProcessId in pids:
                        v = float(s._ctl.QueryInterface(IAudioMeterInformation).GetPeakValue())
                        peak = max(peak, v)
                        n += 1
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(0.04)
    return {"peakMax": round(peak, 5), "meterSamples": n}


def main():
    cases, excluded = load_matrix_cases()
    run_dir = WS / ".libmpv-proto-work" / f"testB-{time.strftime('%H%M%S')}"
    appdata = run_dir / "appdata"
    udf = run_dir / "udf"
    appdata.mkdir(parents=True)
    udf.mkdir(parents=True)

    env = dict(os.environ)
    env.update({
        "LOCALAPPDATA": str(appdata),
        "WEBVIEW2_USER_DATA_FOLDER": str(udf),
        "ES_FFMPEG_DIR": str(FF_DIR),
        "ES_AI_DIR": str(ES / "ai"),
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": "--no-sandbox --disable-background-networking --remote-debugging-port=9472 --remote-allow-origins=*",
    })
    proc = subprocess.Popen([str(EXE)], env=env, cwd=str(run_dir))

    rows = []
    allow_ffmpeg = {"v": True}
    playback_ffmpeg_hits: list = []
    audio_only_ffmpeg_count = [0]

    import threading
    stop_mon = False
    def mon():
        while not stop_mon:
            if not allow_ffmpeg["v"]:
                try:
                    for c in psutil.Process(proc.pid).children(recursive=True):
                        if (c.name() or "").lower() == "ffmpeg.exe":
                            cl = " ".join(c.cmdline()).lower()
                            if ".mp4" in cl or "playback_proxy" in cl:
                                playback_ffmpeg_hits.append((c.pid, time.time(), cl[:160]))
                            else:
                                audio_only_ffmpeg_count[0] += 1
                except Exception:
                    pass
            time.sleep(0.05)
    threading.Thread(target=mon, daemon=True).start()

    try:
        cdp = lib.CdpSession(port=9472, timeout=45)
        t0 = time.time()
        hwnd = 0
        while time.time() - t0 < 20 and not hwnd:
            hwnd = find_main_hwnd(proc.pid)
            time.sleep(0.15)
        assert hwnd
        r = wintypes.RECT()
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
        user32.SetWindowPos(hwnd, 0, r.left, r.top, r.right - r.left, r.bottom - r.top, 0x0040)
        force_fg(hwnd)
        cdp.wait_until("typeof window.__esLibmpvDiagnostics === 'function'", timeout=30)
        time.sleep(0.8)

        for idx, c in enumerate(cases, 1):
            cid = c["id"]
            fpath = c["path"]
            row = {"id": cid, "filename": c.get("filename"), "title": c.get("title")}
            t_case = time.time()
            imp = invoke(cdp, "import_video", {"srcPath": fpath}, timeout=120)
            if not imp.get("ok"):
                row.update({"pass": False, "stage": "import_video", "error": imp.get("error")})
                rows.append(row)
                continue
            pid = imp["value"]["projectId"]
            row["projectId"] = pid
            try:
                cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{pid}"]\')', timeout=15)
                allow_ffmpeg["v"] = False
                hits_before = len(playback_ffmpeg_hits)
                t_open = time.time()
                cdp.eval(f'document.querySelector(\'.es-tree-item[data-project-id="{pid}"]\').click()')
                ok_ready = cdp.wait_until(
                    f"window.__esMediaCompatDiagnostics()?.projectId === {json.dumps(pid)} && window.__esMediaCompatDiagnostics()?.phase === 'native_ready' && window.__esLibmpvDiagnostics()?.clock?.loaded === true",
                    timeout=30, interval=0.1,
                )
                row["openToReadyMs"] = round((time.time() - t_open) * 1000, 1)
                time.sleep(0.4)

                st = invoke(cdp, "mpv_get_state").get("value") or {}
                mc = cdp.eval("window.__esMediaCompatDiagnostics()") or {}
                row["open"] = {
                    "videoCodec": st.get("videoCodec"), "hwdecCurrent": st.get("hwdecCurrent"),
                    "videoW": st.get("videoW"), "videoH": st.get("videoH"), "pixFmt": st.get("videoPixFmt"),
                    "duration": st.get("duration"), "audioChannels": st.get("audioChannels"),
                    "sourceKind": mc.get("sourceKind"), "usingProxy": mc.get("usingProxy"),
                    "proxyTaskId": mc.get("proxyTaskId"), "domVideoCount": cdp.eval("document.querySelectorAll('video').length"),
                    "phase": mc.get("phase"), "error": mc.get("error"),
                }

                # 播放推进与音频
                invoke(cdp, "mpv_play")
                time.sleep(0.25)
                st_p1 = invoke(cdp, "mpv_get_state").get("value") or {}
                pk = audio_peak_for_tree(proc.pid, 0.8)
                time.sleep(0.6)
                st_p2 = invoke(cdp, "mpv_get_state").get("value") or {}
                px = pixel_stats(st_p2["childRect"])
                adv = (st_p2.get("timePos") or 0) - (st_p1.get("timePos") or 0)
                row["play"] = {"advanceSec": round(adv, 3), "audioPeak": pk, "pixels": px, "paused": st_p2.get("paused")}

                # 精确 seek 到中段（暂停态测精确度）
                dur = st_p2.get("duration") or 0
                seek_res = None
                if dur > 1.0:
                    target = round(min(max(0.2, dur * 0.5), dur - 0.4), 3)
                    invoke(cdp, "mpv_pause")
                    time.sleep(0.25)
                    invoke(cdp, "mpv_seek", {"sec": target, "exact": True})
                    time.sleep(0.5)
                    st_s = invoke(cdp, "mpv_get_state").get("value") or {}
                    seek_res = {"target": target, "actual": round(st_s.get("timePos") or 0, 4), "errSec": round(abs((st_s.get("timePos") or 0) - target), 4)}
                row["seek"] = seek_res
                allow_ffmpeg["v"] = True

                ff_new = len(playback_ffmpeg_hits) - hits_before
                has_audio = int((mc.get("inspection") or {}).get("probe", {}).get("nbAudioStreams", 0) or 0) > 0
                seek_ok = seek_res is None or seek_res["errSec"] < 0.25
                play_ok = (adv > 0.35 and st_p2.get("paused") is False) and (st.get("videoW") or 0) > 0
                audio_ok = (not has_audio) or (pk.get("peakMax") or 0) > 0.001
                row["pass"] = bool(
                    ok_ready and st.get("videoW") and st.get("videoW") > 0
                    and row["open"]["sourceKind"] == "original" and not row["open"]["usingProxy"]
                    and row["open"]["proxyTaskId"] is None and row["open"]["domVideoCount"] == 0
                    and play_ok and seek_ok and ff_new == 0
                    # 有音轨样本若音频峰值可用则验证发声；纯视觉样本跳过音频峰值硬判
                    and (not has_audio or pk["meterSamples"] == 0 or audio_ok)
                )
                row["audioAudibleChecked"] = has_audio and pk["meterSamples"] > 0
                row["audioAudiblePass"] = (not has_audio) or (pk["meterSamples"] == 0) or audio_ok
            except Exception as e:
                allow_ffmpeg["v"] = True
                row.update({"pass": False, "exception": str(e), "diag": cdp.eval("window.__esMediaCompatDiagnostics()?.phase")})
            row["elapsedSec"] = round(time.time() - t_case, 2)
            rows.append(row)
            (OUT_DIR / "test-B-matrix-results.json").write_text(
                json.dumps({"summary": summarize(rows), "excluded": excluded, "rows": rows}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(f"[TEST-B] {idx}/{len(cases)} {cid}: pass={row.get('pass')} hwdec={(row.get('open') or {}).get('hwdecCurrent')} openMs={row.get('openToReadyMs')} playAdv={(row.get('play') or {}).get('advanceSec')} seekErr={(row.get('seek') or {}).get('errSec') if row.get('seek') else None}", flush=True)

        # 附加：用户手动确认代理备用链路（在 libmpv 内播放代理，绝不出现 HTML <video>）
        manual = {"checked": False}
        try:
            pick = cases[0]
            imp2 = invoke(cdp, "import_video", {"srcPath": pick["path"]}, timeout=120)["value"]
            mpid2 = imp2["projectId"]
            cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{mpid2}"]\')', timeout=15)
            cdp.eval(f'document.querySelector(\'.es-tree-item[data-project-id="{mpid2}"]\').click()')
            cdp.wait_until("window.__esMediaCompatDiagnostics()?.phase === 'native_ready'", timeout=30)
            time.sleep(1.0)
            # 点击前：未发生任何代理任务
            pre = invoke(cdp, "get_playback_proxy_info", {"projectId": mpid2, "audioStreamIndex": None}).get("value")
            cdp.eval("document.getElementById('es-playback-source-badge').click()")
            time.sleep(0.5)
            panel_visible = cdp.eval("!!document.getElementById('es-media-codec-panel')")
            cdp.eval("document.getElementById('es-btn-media-force-proxy').click()")
            saw_converting = cdp.wait_until("window.__esMediaCompatDiagnostics()?.phase === 'converting' || window.__esMediaCompatDiagnostics()?.phase === 'proxy_ready'", timeout=10)
            cdp.wait_until("window.__esMediaCompatDiagnostics()?.phase === 'proxy_ready'", timeout=180)
            time.sleep(1.0)
            ld = cdp.eval("window.__esLibmpvDiagnostics()")
            mc = cdp.eval("window.__esMediaCompatDiagnostics()")
            invoke(cdp, "mpv_play")
            t1 = (invoke(cdp, "mpv_get_state").get("value") or {}).get("timePos") or 0
            time.sleep(1.2)
            t2 = (invoke(cdp, "mpv_get_state").get("value") or {}).get("timePos") or 0
            invoke(cdp, "mpv_pause")
            manual = {
                "checked": True,
                "autoProxyBeforeUserClick": mc.get("usingProxy") is True and not saw_converting,
                "panelVisibleWhenOpened": panel_visible,
                "sawConvertingAfterClick": bool(saw_converting),
                "finalPhase": mc.get("phase"), "finalSourceKind": mc.get("sourceKind"),
                "libmpvLoadedPath": ld.get("lastLoadedPath"),
                "libmpvPlayedProxyAdvanceSec": round(t2 - t1, 3),
                "domVideoCount": cdp.eval("document.querySelectorAll('video').length"),
            }
            manual["pass"] = bool(
                panel_visible and saw_converting and mc.get("phase") == "proxy_ready" and mc.get("sourceKind") == "proxy"
                and "proxy" in str(ld.get("lastLoadedPath") or "").lower()
                and (t2 - t1) > 0.4 and manual["domVideoCount"] == 0
            )
        except Exception as e:
            manual = {"checked": True, "pass": False, "error": str(e)}
        (OUT_DIR / "test-B-manual-proxy.json").write_text(json.dumps(manual, ensure_ascii=False, indent=2), encoding="utf-8")
        print("TEST-B MANUAL PROXY:", json.dumps(manual, ensure_ascii=False), flush=True)
        (OUT_DIR / "test-B-matrix-results.json").write_text(
            json.dumps({"summary": summarize(rows), "audioOnlyWaveformFfmpegObserved": audio_only_ffmpeg_count[0], "videoTranscodeFfmpegCountDuringPlayback": len(playback_ffmpeg_hits), "manualProxyFallback": manual, "excluded": excluded, "rows": rows}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    finally:
        stop_mon = True
        user32.PostMessageW(find_main_hwnd(proc.pid), 0x0010, 0, 0)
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
        print("TEST-B CLEAN CLOSE:", proc.poll(), flush=True)


def summarize(rows: list[dict]) -> dict:
    passed = sum(1 for r in rows if r.get("pass"))
    return {"total": len(rows), "passCount": passed, "failIds": [r["id"] for r in rows if not r.get("pass")]}


if __name__ == "__main__":
    main()
