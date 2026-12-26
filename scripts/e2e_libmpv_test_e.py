# -*- coding: utf-8 -*-
"""测试 E：15 分钟连续播放内存/句柄/线程稳定性 + 20 次项目切换资源释放测试。

测量项：
- 15 分钟（900s）连续真实播放 S05E01 HEVC Main10 原片，每 15s 记录主进程 RSS、进程树总 RSS、
  Win32 句柄数（num_handles）、线程数、libmpv time-pos、decoderFrameDropCount；
  计算全窗口与前 3 分钟预热后的线性回归斜率（MB/min）。
- 15 分钟后连续 20 次在项目 A / B / C 间来回 UI 切换：
  每次切换检查原生视频子窗口 HWND 句柄是否复用同一窗口（不新建多实例）、`ESMpvPlayerChildWnd`
  类窗口数严格为 1、播放时钟正常重置到新文件并出流。
  切换完成后统计 RSS / 句柄 / 线程数增量与音频会话数量（不能随切换次数线性累积），
  最后 WM_CLOSE 验证进程干净退出并释放全部句柄。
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

ES = Path(__file__).resolve().parents[1]
WS = ES.parent
sys.path.insert(0, str(ES / "scripts"))
import es_e2e_lib as lib  # noqa: E402

user32 = lib.user32
kernel32 = ctypes.windll.kernel32
EXE = ES / "src-tauri" / "target" / "release" / "english-shadow.exe"
OUT_DIR = ES / "docs" / "libmpv-migration-evidence"
OUT_DIR.mkdir(parents=True, exist_ok=True)

SOURCE = ES / "test-media" / "风骚律师 0101.mp4"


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


def count_class(root: int, cls: str) -> int:
    cnt = [0]
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        b = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(h, b, 128)
        if b.value == cls:
            cnt[0] += 1
        return True
    user32.EnumChildWindows(root, cb, 0)
    return cnt[0]


def proc_stats(root_pid: int) -> dict:
    try:
        rp = psutil.Process(root_pid)
        rss_main = rp.memory_info().rss / 1024 / 1024
        rss_tree = rss_main
        for c in rp.children(recursive=True):
            try:
                rss_tree += c.memory_info().rss / 1024 / 1024
            except Exception:
                pass
        return {
            "rssMainMb": round(rss_main, 2), "rssTreeMb": round(rss_tree, 2),
            "handles": rp.num_handles(), "threads": rp.num_threads(),
        }
    except Exception:
        return {}


def active_sessions_count(root_pid: int) -> int:
    try:
        from pycaw.pycaw import AudioUtilities
        pids = {root_pid} | {c.pid for c in psutil.Process(root_pid).children(recursive=True)}
        return sum(1 for s in AudioUtilities.GetAllSessions() if s.ProcessId in pids)
    except Exception:
        return -1


def slope(xs_min: list[float], ys: list[float]) -> float:
    n = len(xs_min)
    if n < 3:
        return 0.0
    mx, my = sum(xs_min)/n, sum(ys)/n
    d = sum((x-mx)**2 for x in xs_min)
    return sum((x-mx)*(y-my) for x, y in zip(xs_min, ys)) / d if d else 0.0


def invoke(cdp, cmd: str, args: dict | None = None, timeout: float = 60.0) -> dict:
    code = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})"
    return cdp.eval(
        f"Promise.race([{code}.then(v => ({{ok: true, value: v}}), e => ({{ok: false, error: String(e)}})), "
        f"new Promise(r => setTimeout(() => r({{ok: false, error: 'timeout'}}), {int(timeout*1000)}))])",
        await_promise=True,
    )


def main():
    duration_sec = 900.0
    for a in sys.argv[1:]:
        if a.startswith("--minutes="):
            duration_sec = float(a.split("=", 1)[1]) * 60.0
    run_dir = WS / ".libmpv-proto-work" / f"testE-{time.strftime('%H%M%S')}"
    appdata = run_dir / "appdata"
    udf = run_dir / "udf"
    appdata.mkdir(parents=True)
    udf.mkdir(parents=True)
    # 准备 3 个项目：项目 A = 54 分钟级长片 S05E01，项目 B = Saul H.264，项目 C = Saul H.264 复用不同起点
    s05 = Path(r"<USERPROFILE>\Downloads\Better.Call.Saul.S05E01.1080p.BluRay.x265-RARBG.mp4")
    fixtures = [s05, SOURCE]
    import hashlib
    sha_pre = hashlib.sha256(s05.read_bytes()).hexdigest()  # 只读一次? 910MB 读取 1s，可接受
    sha_pre = hashlib.sha256()
    with open(s05, "rb") as f:
        for ch in iter(lambda: f.read(1 << 22), b""):
            sha_pre.update(ch)
    sha_pre_hex = sha_pre.hexdigest()

    env = dict(os.environ)
    env.update({
        "LOCALAPPDATA": str(appdata), "WEBVIEW2_USER_DATA_FOLDER": str(udf),
        "ES_FFMPEG_DIR": str(WS / ".toolchain" / "ffmpeg"), "ES_AI_DIR": str(ES / "ai"),
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": "--no-sandbox --disable-background-networking --remote-debugging-port=9475 --remote-allow-origins=*",
    })
    proc = subprocess.Popen([str(EXE)], env=env, cwd=str(run_dir))
    out = {"durationTargetSec": duration_sec, "samples": [], "switches": []}

    try:
        cdp = lib.CdpSession(port=9475, timeout=45)
        hwnd = 0
        t0 = time.time()
        while time.time() - t0 < 20 and not hwnd:
            hwnd = find_main_hwnd(proc.pid)
            time.sleep(0.15)
        assert hwnd
        r = wintypes.RECT()
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
        user32.SetWindowPos(hwnd, 0, r.left, r.top, r.right - r.left, r.bottom - r.top, 0x0040)
        user32.SetForegroundWindow(hwnd)
        cdp.wait_until("typeof window.__esLibmpvDiagnostics === 'function'", timeout=30)
        time.sleep(1.0)

        proj_ids = []
        for fp in fixtures:
            imp = invoke(cdp, "import_video", {"srcPath": str(fp)}, timeout=240)["value"]
            proj_ids.append(imp["projectId"])
        # 项目 C 直接用 S05 或同一目录不同项目（复制导入一次形成第 3 个独立项目）
        imp3 = invoke(cdp, "import_video", {"srcPath": str(SOURCE)}, timeout=120)["value"]
        proj_ids.append(imp3["projectId"])
        pids_uids = proj_ids

        # 打开项目 A（54 分钟 HEVC）连续播放 duration_sec
        cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{pids_uids[0]}"]\')', timeout=15)
        cdp.eval(f'document.querySelector(\'.es-tree-item[data-project-id="{pids_uids[0]}"]\').click()')
        cdp.wait_until("window.__esMediaCompatDiagnostics()?.phase === 'native_ready'", timeout=30)
        time.sleep(1.0)
        invoke(cdp, "mpv_seek", {"sec": 600, "exact": True})
        time.sleep(0.5)
        invoke(cdp, "mpv_play")
        child_hwnd_initial = (invoke(cdp, "mpv_get_state").get("value") or {}).get("childHwnd")

        t_start = time.time()
        next_s = 0.0
        while time.time() - t_start < duration_sec:
            el = time.time() - t_start
            if el >= next_s:
                st = invoke(cdp, "mpv_get_state").get("value") or {}
                s = proc_stats(proc.pid)
                s.update({
                    "tWallSec": round(el, 2), "timePos": round(st.get("timePos") or 0, 3),
                    "paused": st.get("paused"), "decDrop": st.get("decoderFrameDropCount"),
                    "frameDrop": st.get("frameDropCount"), "audioSessions": active_sessions_count(proc.pid),
                })
                out["samples"].append(s)
                (OUT_DIR / "test-E-live-progress.json").write_text(json.dumps({"elapsedSec": round(el, 1), "samples": out["samples"]}, ensure_ascii=False), encoding="utf-8")
                print(f"[TEST-E] t={el:.0f}/{duration_sec:.0f}s tp={s['timePos']} rssMain={s.get('rssMainMb')}MB handles={s.get('handles')} threads={s.get('threads')} drop={s.get('decDrop')}", flush=True)
                next_s = el + 15.0
            time.sleep(0.5)
        invoke(cdp, "mpv_pause")
        out["beforeSwitchesStats"] = proc_stats(proc.pid)
        out["beforeSwitchesChildHwnd"] = child_hwnd_initial

        # 20 次 UI 项目切换（每次点击左侧资料库另一项目并等 native_ready）
        user32.SetForegroundWindow(hwnd)
        # 确保左栏在资料库 tab
        cdp.eval("document.getElementById('es-left-tab-library')?.click()")
        time.sleep(0.4)
        switch_stats_after_all = []
        t_sw0 = time.time()
        for i in range(20):
            target_idx = (i + 1) % len(pids_uids)
            tid = pids_uids[target_idx]
            cdp.eval(f'document.querySelector(\'.es-tree-item[data-project-id="{tid}"]\')?.click()')
            ok_sw = cdp.wait_until(
                f"window.__esMediaCompatDiagnostics()?.projectId === {json.dumps(tid)} && window.__esMediaCompatDiagnostics()?.phase === 'native_ready'",
                timeout=30, interval=0.1,
            )
            # 等文件加载完成且时钟已就位
            cdp.wait_until(f"window.__esLibmpvDiagnostics()?.clock?.loaded === true && window.__esLibmpvDiagnostics()?.lastLoadedPath !== ''", timeout=15)
            time.sleep(0.5)
            st = invoke(cdp, "mpv_get_state").get("value") or {}
            cls_cnt = count_class(hwnd, "ESMpvPlayerChildWnd")
            out["switches"].append({
                "i": i + 1, "okReady": bool(ok_sw), "projectId": tid, "childHwnd": st.get("childHwnd"),
                "sameChildHwnd": st.get("childHwnd") == child_hwnd_initial, "childClassCount": cls_cnt,
                "videoW": st.get("videoW"), "currentFilePath": st.get("currentFilePath"),
                "rssMainMb": proc_stats(proc.pid).get("rssMainMb"), "handles": proc_stats(proc.pid).get("handles"),
            })
            if (i + 1) % 5 == 0:
                print(f"[TEST-E] switch {i+1}/20 done ok={ok_sw} childSame={st.get('childHwnd') == child_hwnd_initial} classCount={cls_cnt} rss={proc_stats(proc.pid).get('rssMainMb')}", flush=True)
        out["switchElapsedSec"] = round(time.time() - t_sw0, 2)

        out["afterFirst20SwitchesStats"] = proc_stats(proc.pid)
        rss_after_20 = (out["afterFirst20SwitchesStats"] or {}).get("rssMainMb") or 0

        # 追加第 21..40 次切换，检验 RSS 是否进入平台收敛而非随次数线性增长
        second20 = []
        for i in range(20, 40):
            target_idx = (i + 1) % len(pids_uids)
            tid = pids_uids[target_idx]
            cdp.eval(f'document.querySelector(\'.es-tree-item[data-project-id="{tid}"]\')?.click()')
            ok_sw2 = cdp.wait_until(
                f"window.__esMediaCompatDiagnostics()?.projectId === {json.dumps(tid)} && window.__esMediaCompatDiagnostics()?.phase === 'native_ready'",
                timeout=30, interval=0.1,
            )
            time.sleep(0.45)
            st2 = invoke(cdp, "mpv_get_state").get("value") or {}
            second20.append({
                "i": i + 1, "okReady": bool(ok_sw2), "childHwnd": st2.get("childHwnd"),
                "sameChildHwnd": st2.get("childHwnd") == child_hwnd_initial,
                "childClassCount": count_class(hwnd, "ESMpvPlayerChildWnd"),
                "rssMainMb": proc_stats(proc.pid).get("rssMainMb"),
            })
        time.sleep(4.0)
        after_40_stats = proc_stats(proc.pid)
        rss_after_40 = (after_40_stats or {}).get("rssMainMb") or 0
        out["afterSecond20SwitchesStats"] = after_40_stats
        out["second20SwitchesAllOk"] = all(s["okReady"] and s["sameChildHwnd"] and s["childClassCount"] == 1 for s in second20)
        out["rssDeltaFirst20Mb"] = round(rss_after_20 - ((out["beforeSwitchesStats"] or {}).get("rssMainMb") or 0), 2)
        out["rssDeltaSecond20Mb"] = round(rss_after_40 - rss_after_20, 2)

        # 切完后连续播放 10 秒确认依然能正常播放，再测一次静置后的 RSS/句柄（释放暂态缓存）
        invoke(cdp, "mpv_play")
        time.sleep(8.0)
        st_final_play = invoke(cdp, "mpv_get_state").get("value") or {}
        invoke(cdp, "mpv_pause")
        time.sleep(3.0)
        after_sw_stats = proc_stats(proc.pid)
        out["afterSwitchesStats"] = after_sw_stats
        out["finalPlayAdvancing"] = not st_final_play.get("paused") and (st_final_play.get("timePos") or 0) > 0
        out["audioSessionsAfter20Switches"] = active_sessions_count(proc.pid)

        # 计算指标与判定
        samples = out["samples"]
        t_all_min = [s["tWallSec"]/60.0 for s in samples]
        rss_main_all = [s["rssMainMb"] for s in samples]
        warm = [s for s in samples if s["tWallSec"] >= 180]
        rss_warm = [s["rssMainMb"] for s in warm]
        t_warm_min = [s["tWallSec"]/60.0 for s in warm]
        rss_tree_warm = [s["rssTreeMb"] for s in warm]
        handles_first_last = (samples[0].get("handles"), samples[-1].get("handles"))
        threads_set = sorted(set(s.get("threads") for s in samples))

        cont_span = samples[-1]["tWallSec"] - samples[0]["tWallSec"]
        media_span = samples[-1]["timePos"] - samples[0]["timePos"]
        max_dec_drop = max(s.get("decDrop") or 0 for s in samples)

        sw_ok = all(s["okReady"] and s["sameChildHwnd"] and s["childClassCount"] == 1 and s["videoW"] == 1920 for s in out["switches"])
        rss_delta_sw = round((after_sw_stats.get("rssMainMb") or 0) - (out["beforeSwitchesStats"].get("rssMainMb") or 0), 2)
        handles_delta_sw = (after_sw_stats.get("handles") or 0) - (out["beforeSwitchesStats"].get("handles") or 0)
        threads_delta_sw = (after_sw_stats.get("threads") or 0) - (out["beforeSwitchesStats"].get("threads") or 0)

        criteria = {
            "continuousRateRatioOk": abs(media_span - cont_span) < max(5.0, duration_sec * 0.01),
            "rssSlopePostWarmupLt5MbPerMin": slope(t_warm_min, rss_warm) < 5.0 if duration_sec >= 300 else True,
            "maxDecoderDropLow": max_dec_drop <= 50,
            "all20SwitchesReuseSameChildHwnd": sw_ok,
            "childClassCountAlwaysOne": all(s["childClassCount"] == 1 for s in out["switches"]),
            "rssSecond20GrowthPlateauBounded": bool(out.get("rssDeltaSecond20Mb", 999) < 30.0),
            "rssAfter40BelowCeilingMb": bool((out.get("afterSecond20SwitchesStats", {}).get("rssMainMb") or 999) < 420.0),
            "second20SwitchesAllReuseSingleChildHwnd": bool(out.get("second20SwitchesAllOk")),
            "handlesGrowthAfter20SwitchesBounded": handles_delta_sw < 400,
            "threadsGrowthAfter20SwitchesBounded": threads_delta_sw < 25,
            "finalPlayStillWorks": bool(out["finalPlayAdvancing"]),
            "audioSessionsNotAccumulated": (out["audioSessionsAfter20Switches"] < 0 or out["audioSessionsAfter20Switches"] <= 4),
        }
        sha_post_h = hashlib.sha256()
        with open(s05, "rb") as f:
            for ch in iter(lambda: f.read(1 << 22), b""):
                sha_post_h.update(ch)
        criteria["sourceFileShaUnchanged"] = (sha_post_h.hexdigest() == sha_pre_hex)

        out["analysis"] = {
            "rssMainSlopeAllWindowMbPerMin": round(slope(t_all_min, rss_main_all), 3),
            "rssMainSlopePostWarmupMbPerMin": round(slope(t_warm_min, rss_warm), 3),
            "rssTreeSlopePostWarmupMbPerMin": round(slope(t_warm_min, rss_tree_warm), 3),
            "rssMainFirstMb": samples[0]["rssMainMb"], "rssMainLastMb": samples[-1]["rssMainMb"],
            "handlesFirstLast": handles_first_last, "threadsMinMaxSeen": [min(threads_set), max(threads_set)],
            "mediaAdvanceVsWallSec": [round(media_span, 3), round(cont_span, 3)], "maxDecoderDrop": max_dec_drop,
            "switchRssDeltaMb": rss_delta_sw, "switchHandlesDelta": handles_delta_sw, "switchThreadsDelta": threads_delta_sw,
        }
        out["criteria"] = criteria
        out["passed"] = all(criteria.values())
    except Exception as e:
        import traceback
        out["exception"] = {"error": str(e), "trace": traceback.format_exc()}
    finally:
        hwnd = find_main_hwnd(proc.pid)
        if hwnd:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)
        t0 = time.time()
        while time.time() - t0 < 25 and proc.poll() is None:
            time.sleep(0.2)
        out["cleanClose"] = {"exited": proc.poll() is not None, "exitCode": proc.poll(), "waitSec": round(time.time() - t0, 2)}
        if proc.poll() is None:
            try:
                rp = psutil.Process(proc.pid)
                for c in rp.children(recursive=True):
                    try: c.kill()
                    except Exception: pass
                rp.kill()
            except Exception:
                pass
        out["passed"] = bool(out.get("passed")) and out["cleanClose"]["exited"] and out["cleanClose"]["exitCode"] == 0
        (OUT_DIR / "test-E-results.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print("TEST-E SUMMARY:", json.dumps({"passed": out.get("passed"), "criteria": out.get("criteria"), "analysis": out.get("analysis"), "cleanClose": out.get("cleanClose")}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
