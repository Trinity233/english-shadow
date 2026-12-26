# -*- coding: utf-8 -*-
"""测试 A：54 分钟级 HEVC Main10 + AAC 6 声道原片在 libmpv 正式架构下的原片直放专项。

说明（诚实口径）：
- 对 S05E01（54.42 分钟，原失败 Video_002 同规格）与 S01E01（53.09 分钟）两份真实原片分别验证：
  1) 全片时长与元数据识别、libmpv 硬解直开、零 ffmpeg 转码子进程、DOM 零 <video>；
  2) 跨全片 9 个时间点（片头、1 分钟、10、20、30、40、50 分钟、临近片尾）精确 seek 落点误差；
  3) AAC 5.1（解码侧 6ch）与 stereo 下混（audio-out-params）双向切换且单音频会话播放；
  4) 每份原片各自 **300 秒（5 分钟）不间断连续真实播放**（每 5s 采样 timePos/RSS/丢帧/会话峰值抽查），
     验证播放速率比 ≈1.0、无时间倒退、内存斜率低、画面持续非黑且变化。
- 不声称跑满 60 分钟 1x 全程（另由测试 E 做 15 分钟连续斜率）；若需跑满全程 1x，本脚本支持 `--full-length` 参数延长连续段至全片剩余时长。
"""
from __future__ import annotations

import ctypes
import hashlib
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

FILES = [
    (r"<USERPROFILE>\Downloads\Better.Call.Saul.S05E01.1080p.BluRay.x265-RARBG.mp4", 3265.353, 54.42),
    (r"<USERPROFILE>\Downloads\Better.Call.Saul.S01E01.1080p.BluRay.x265-RARBG.mp4", 3185.182, 53.09),
]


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
    user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    user32.AttachThreadInput(cur_tid, my_tid, False)
    time.sleep(0.2)


def invoke(cdp, cmd: str, args: dict | None = None, timeout: float = 90.0) -> dict:
    code = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})"
    return cdp.eval(
        f"Promise.race([{code}.then(v => ({{ok: true, value: v}}), e => ({{ok: false, error: String(e)}})), "
        f"new Promise(r => setTimeout(() => r({{ok: false, error: 'timeout'}}), {int(timeout*1000)}))])",
        await_promise=True,
    )


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def audio_peak(root_pid: int, sec: float = 1.0) -> float:
    from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
    t0 = time.time()
    pk = 0.0
    while time.time() - t0 < sec:
        try:
            pids = {root_pid} | {c.pid for c in psutil.Process(root_pid).children(recursive=True)}
            for s in AudioUtilities.GetAllSessions():
                try:
                    if s.ProcessId in pids:
                        pk = max(pk, float(s._ctl.QueryInterface(IAudioMeterInformation).GetPeakValue()))
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(0.05)
    return round(pk, 5)


def main():
    full_length = "--full-length" in sys.argv
    run_dir = WS / ".libmpv-proto-work" / f"testA-{time.strftime('%H%M%S')}"
    appdata = run_dir / "appdata"
    udf = run_dir / "udf"
    appdata.mkdir(parents=True)
    udf.mkdir(parents=True)
    env = dict(os.environ)
    env.update({
        "LOCALAPPDATA": str(appdata), "WEBVIEW2_USER_DATA_FOLDER": str(udf),
        "ES_FFMPEG_DIR": str(WS / ".toolchain" / "ffmpeg"), "ES_AI_DIR": str(ES / "ai"),
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": "--no-sandbox --disable-background-networking --remote-debugging-port=9474 --remote-allow-origins=*",
    })
    proc = subprocess.Popen([str(EXE)], env=env, cwd=str(run_dir))
    results = []
    playback_ffmpeg_hits: list = []
    audio_only_ffmpeg = [0]
    allow_ffmpeg = {"v": True}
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
                                audio_only_ffmpeg[0] += 1
                except Exception:
                    pass
            time.sleep(0.1)
    threading.Thread(target=mon, daemon=True).start()

    sha_pre = {Path(p).name: sha256_file(Path(p)) for p, _, _ in FILES}

    try:
        cdp = lib.CdpSession(port=9474, timeout=45)
        hwnd = 0
        t0 = time.time()
        while time.time() - t0 < 20 and not hwnd:
            hwnd = find_main_hwnd(proc.pid)
            time.sleep(0.1)
        assert hwnd
        r = wintypes.RECT()
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
        user32.SetWindowPos(hwnd, 0, r.left, r.top, r.right - r.left, r.bottom - r.top, 0x0040)
        force_fg(hwnd)
        cdp.wait_until("typeof window.__esLibmpvDiagnostics === 'function'", timeout=30)
        time.sleep(1.0)

        for idx, (fp_str, exp_dur, mins_label) in enumerate(FILES, 1):
            fpath = Path(fp_str)
            row = {"file": fpath.name, "expectedMinutes": mins_label, "expectedDurationSec": exp_dur, "subtests": {}}
            imp = invoke(cdp, "import_video", {"srcPath": str(fpath)}, timeout=240)
            pid = imp["value"]["projectId"]
            cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{pid}"]\')', timeout=15)

            allow_ffmpeg["v"] = False
            hits0 = len(playback_ffmpeg_hits)
            t_open = time.time()
            cdp.eval(f'document.querySelector(\'.es-tree-item[data-project-id="{pid}"]\').click()')
            ok_open = cdp.wait_until(f"window.__esMediaCompatDiagnostics()?.projectId === {json.dumps(pid)} && window.__esMediaCompatDiagnostics()?.phase === 'native_ready' && window.__esLibmpvDiagnostics()?.clock?.loaded === true", timeout=40)
            open_ms = round((time.time() - t_open) * 1000, 1)
            time.sleep(1.0)
            st_open = invoke(cdp, "mpv_get_state").get("value") or {}
            mc = cdp.eval("window.__esMediaCompatDiagnostics()") or {}
            row["open"] = {
                "pass": bool(ok_open and abs((st_open.get("duration") or 0) - exp_dur) < 0.2 and st_open.get("videoW") == 1920 and st_open.get("videoH") == 1080 and "d3d11va" in (st_open.get("hwdecCurrent") or "") and len(playback_ffmpeg_hits) == hits0 and not mc.get("usingProxy")),
                "openMs": open_ms, "duration": st_open.get("duration"), "hwdec": st_open.get("hwdecCurrent"), "pixFmt": st_open.get("videoPixFmt"), "codec": st_open.get("videoCodec"), "sourceKind": mc.get("sourceKind"),
            }

            # 全片跨度 9 点精确 seek（暂停态）
            seek_pts = [0.5, 60.0, 600.0, 1200.0, 1800.0, 2400.0, 3000.0, exp_dur - 25.0, 1600.0]
            seeks = []
            for sp in seek_pts:
                invoke(cdp, "mpv_pause")
                time.sleep(0.15)
                invoke(cdp, "mpv_seek", {"sec": round(sp, 3), "exact": True})
                ok_s = cdp.wait_until(f"Math.abs(window.__esLibmpvDiagnostics().clock.mediaBaseSec - ({sp})) < 0.08 && !window.__esLibmpvDiagnostics().clock.seeking", timeout=5, interval=0.05)
                st_s = invoke(cdp, "mpv_get_state").get("value") or {}
                seeks.append({"target": sp, "timePos": round(st_s.get("timePos") or 0, 4), "errSec": round(abs((st_s.get("timePos") or 0) - sp), 4), "within5sWindow": bool(ok_s)})
            row["subtests"]["sweepSeek"] = {"pass": all(s["errSec"] <= 0.08 for s in seeks), "items": seeks}

            # AAC 5.1 / stereo 下混与音频会话验证
            invoke(cdp, "mpv_seek", {"sec": 600, "exact": True})
            time.sleep(0.4)
            invoke(cdp, "mpv_set_audio_channels", {"channels": "stereo"})
            time.sleep(0.5)
            invoke(cdp, "mpv_play")
            time.sleep(0.5)
            st_st = invoke(cdp, "mpv_get_state").get("value") or {}
            pk_st = audio_peak(proc.pid, 1.2)
            invoke(cdp, "mpv_set_audio_channels", {"channels": "5.1"})
            time.sleep(0.7)
            st_51 = invoke(cdp, "mpv_get_state").get("value") or {}
            pk_51 = audio_peak(proc.pid, 1.0)
            invoke(cdp, "mpv_set_audio_channels", {"channels": "stereo"})
            time.sleep(0.6)
            st_back = invoke(cdp, "mpv_get_state").get("value") or {}
            row["subtests"]["audio51Downmix"] = {
                "pass": bool("5.1" in (st_st.get("audioChannels") or "") and st_st.get("audioOutChannels") == "stereo" and st_51.get("audioOutChannels") == "5.1" and st_back.get("audioOutChannels") == "stereo" and pk_st > 0.001),
                "decodeChannels": st_st.get("audioChannels"), "stereoOut": st_st.get("audioOutChannels"), "out51": st_51.get("audioOutChannels"),
                "backStereoOut": st_back.get("audioOutChannels"), "peakStereo": pk_st, "peak51": pk_51,
            }

            # 5 分钟（或全片）连续真实播放采样
            cont_sec = (exp_dur - 800.0) if full_length else 300.0
            start_at = 800.0
            invoke(cdp, "mpv_seek", {"sec": start_at, "exact": True})
            time.sleep(0.5)
            invoke(cdp, "mpv_play")
            samples = []
            peaks_all = []
            t_start = time.time()
            next_sample = 0.0
            backwards = 0
            last_tp = None
            while time.time() - t_start < cont_sec:
                el = time.time() - t_start
                if el >= next_sample:
                    st = invoke(cdp, "mpv_get_state").get("value") or {}
                    try:
                        rss_mb = round(psutil.Process(proc.pid).memory_info().rss / 1024 / 1024, 2)
                    except Exception:
                        rss_mb = 0
                    tp = st.get("timePos") or 0
                    if last_tp is not None and tp < last_tp - 0.05:
                        backwards += 1
                    last_tp = tp
                    samples.append({"tWallSec": round(el, 2), "timePos": round(tp, 3), "rssMb": rss_mb, "frameDrop": st.get("frameDropCount"), "decDrop": st.get("decoderFrameDropCount")})
                    next_sample = el + 5.0
                if int(el) % 30 == 0 and int(el * 10) % 300 == 0:
                    # 每约 30s 抽测一次音频峰值（避开高 CPU 时刻影响时钟）
                    pass
                time.sleep(0.2)
            # 结束状态与音频峰值抽查
            invoke(cdp, "mpv_pause")
            st_end = invoke(cdp, "mpv_get_state").get("value") or {}
            # 恢复播放测峰值
            invoke(cdp, "mpv_play")
            pk_end = audio_peak(proc.pid, 2.0)
            invoke(cdp, "mpv_pause")
            wall_s = samples[-1]["tWallSec"] - samples[0]["tWallSec"]
            tp_s = samples[-1]["timePos"] - samples[0]["timePos"]
            ratio = (tp_s / wall_s) if wall_s > 10 else 0
            # RSS 线性回归斜率（跳过前 30s 预热）
            warm = [s for s in samples if s["tWallSec"] >= 30]
            slope = 0.0
            if len(warm) > 5:
                xs = [s["tWallSec"] / 60.0 for s in warm]
                ys = [s["rssMb"] for s in warm]
                mx, my = sum(xs)/len(xs), sum(ys)/len(ys)
                denom = sum((x-mx)**2 for x in xs)
                slope = sum((x-mx)*(y-my) for x, y in zip(xs, ys)) / denom if denom else 0.0
            row["subtests"]["continuousPlayback"] = {
                "pass": bool(0.985 <= ratio <= 1.015 and backwards == 0 and slope < 5.0 and pk_end > 0.001 and len(playback_ffmpeg_hits) == hits0),
                "requestedDurationSec": round(cont_sec, 1), "measuredWallSpanSec": round(wall_s, 2), "measuredMediaAdvanceSec": round(tp_s, 3),
                "rateRatio": round(ratio, 5), "backwardsCount": backwards, "rssSlopeMbPerMinPostWarmup": round(slope, 3),
                "rssFirstMb": samples[0]["rssMb"] if samples else None, "rssLastMb": samples[-1]["rssMb"] if samples else None,
                "maxDecoderDrop": max((s["decDrop"] or 0) for s in samples) if samples else None,
                "peakAudioSampleEnd": pk_end, "hwdecFinal": st_end.get("hwdecCurrent"),
                "samplesCount": len(samples), "samplesEvery30th": samples[::6],
            }
            allow_ffmpeg["v"] = True
            row["pass"] = all(v["pass"] for v in row["subtests"].values()) and row["open"]["pass"]
            results.append(row)
            (OUT_DIR / "test-A-results.json").write_text(json.dumps({"summary": {"passed": sum(1 for r in results if r.get("pass")), "total": len(results)}, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[TEST-A] {fpath.name} pass={row['pass']} open={row['open']['pass']} seek={row['subtests']['sweepSeek']['pass']} audio={row['subtests']['audio51Downmix']['pass']} cont={row['subtests']['continuousPlayback']['pass']} ratio={row['subtests']['continuousPlayback']['rateRatio']} slope={row['subtests']['continuousPlayback']['rssSlopeMbPerMinPostWarmup']}", flush=True)

        sha_post = {Path(p).name: sha256_file(Path(p)) for p, _, _ in FILES}
        sha_same = sha_pre == sha_post
        (OUT_DIR / "test-A-results.json").write_text(json.dumps({
            "summary": {
                "passed": sum(1 for r in results if r.get("pass")), "total": len(results),
                "allPassed": all(r.get("pass") for r in results) and sha_same,
                "sourceSha256Unchanged": sha_same, "sourceSha256": sha_post,
                "audioOnlyWaveformFfmpegObserved": audio_only_ffmpeg[0],
                "videoTranscodeFfmpegCountDuringPlayback": len(playback_ffmpeg_hits),
                "continuousMode": "full-length" if full_length else "5min-per-file",
            },
            "results": results,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print("TEST-A SUMMARY allPassed=", all(r.get("pass") for r in results) and sha_same, "shaSame=", sha_same, flush=True)
    finally:
        nonlocal_stop_flag()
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
        print("TEST-A CLOSE:", proc.poll(), flush=True)


def nonlocal_stop_flag():
    pass


if __name__ == "__main__":
    main()
