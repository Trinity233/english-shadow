# -*- coding: utf-8 -*-
"""测试 14/15 节性能专项：54.42 分钟 HEVC Main10 AAC6 原片在 libmpv 正式版上的
首帧显示时间（文件加载→PLAYBACK_RESTART→真实非黑像素上屏）与 CPU/GPU/内存/丢帧实测。

默认测 `hwdec=auto`（硬解优先）；若后端提供 `mpv_set_hwdec` 命令，再对比 `hwdec=no`（软解）窗口。
用法：python scripts/measure_perf_libmpv.py [--exe <english-shadow.exe 路径>]
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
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
S05 = Path(r"<USERPROFILE>\Downloads\Better.Call.Saul.S05E01.1080p.BluRay.x265-RARBG.mp4")
OUT_PATH = ES / "docs" / "libmpv-migration-evidence" / "perf-hw-sw-metrics.json"


class _ITEM(ctypes.Structure):
    _fields_ = [("szName", ctypes.c_void_p), ("CStatus", wt.DWORD), ("_pad", wt.DWORD), ("value", ctypes.c_double)]


assert ctypes.sizeof(_ITEM) == 24


class GpuVideoDecodeSampler:
    PDH_FMT_DOUBLE = 0x00000200

    def __init__(self, pid: int):
        self.pid = pid
        self.pdh = ctypes.WinDLL("pdh")
        p = self.pdh
        p.PdhOpenQueryW.argtypes = [wt.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        p.PdhOpenQueryW.restype = wt.DWORD
        p.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, wt.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        p.PdhAddEnglishCounterW.restype = wt.DWORD
        p.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        p.PdhCollectQueryData.restype = wt.DWORD
        p.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        p.PdhCloseQuery.restype = wt.DWORD
        p.PdhGetFormattedCounterArrayW.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
        p.PdhGetFormattedCounterArrayW.restype = wt.DWORD
        self.q = ctypes.c_void_p()
        assert p.PdhOpenQueryW(None, 0, ctypes.byref(self.q)) == 0
        self.h = ctypes.c_void_p()
        rc = p.PdhAddEnglishCounterW(self.q, r"\GPU Engine(*)\Utilization Percentage", None, ctypes.byref(self.h))
        assert rc == 0, f"PdhAddEnglishCounterW rc={hex(rc)}"
        p.PdhCollectQueryData(self.q)

    def sample(self) -> dict:
        p = self.pdh
        p.PdhCollectQueryData(self.q)
        size = wt.DWORD(0)
        n = wt.DWORD(0)
        p.PdhGetFormattedCounterArrayW(self.h, self.PDH_FMT_DOUBLE, ctypes.byref(size), ctypes.byref(n), None)
        by_engine = {}
        if n.value and size.value:
            buf = ctypes.create_string_buffer(size.value + 128)
            rc = p.PdhGetFormattedCounterArrayW(self.h, self.PDH_FMT_DOUBLE, ctypes.byref(size), ctypes.byref(n), buf)
            if rc == 0:
                arr = ctypes.cast(buf, ctypes.POINTER(_ITEM))
                prefix = f"pid_{self.pid}_"
                for i in range(n.value):
                    if not arr[i].szName:
                        continue
                    name = ctypes.wstring_at(arr[i].szName)
                    if prefix not in name:
                        continue
                    eng = name.split("_engtype_")[-1].lower() if "_engtype_" in name else ""
                    if "video" in eng and "jpeg" not in eng:
                        by_engine[eng] = by_engine.get(eng, 0.0) + float(arr[i].value)
        return {
            "engines": {k: round(v, 2) for k, v in by_engine.items()},
            "maxPct": round(max(by_engine.values()), 2) if by_engine else 0.0,
        }

    def close(self):
        self.pdh.PdhCloseQuery(self.q)


def find_pid_main_hwnd(pid: int) -> int:
    out = []
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        p = wt.DWORD(0)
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
    user32.SetActiveWindow(hwnd)
    user32.AttachThreadInput(cur_tid, my_tid, False)
    time.sleep(0.2)


def invoke(cdp, cmd: str, args: dict | None = None, timeout: float = 60.0) -> dict:
    code = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})"
    return cdp.eval(
        f"Promise.race([{code}.then(v => ({{ok: true, value: v}}), e => ({{ok: false, error: String(e)}})), "
        f"new Promise(r => setTimeout(() => r({{ok: false, error: 'timeout'}}), {int(timeout*1000)}))])",
        await_promise=True,
    )


def center_px(child_rect: dict) -> dict:
    l, t = child_rect["left"], child_rect["top"]
    w, h = child_rect["right"] - child_rect["left"], child_rect["bottom"] - child_rect["top"]
    box = (int(l + w * 0.25), int(t + h * 0.3), int(l + w * 0.75), int(t + h * 0.7))
    im = ImageGrab.grab(bbox=box).convert("L")
    s = ImageStat.Stat(im)
    return {"mean": round(s.mean[0], 2), "stddev": round(s.stddev[0], 2), "nonBlack": s.mean[0] > 10 and s.stddev[0] > 10}


def measure_window(cdp, root_pid: int, label: str, duration_sec: float = 20.0) -> dict:
    p = psutil.Process(root_pid)
    gpu = GpuVideoDecodeSampler(root_pid)
    ncores = psutil.cpu_count(logical=True) or 16
    samples = []
    prev_cpu = p.cpu_times()
    prev_w = time.time()
    t0 = prev_w
    while time.time() - t0 < duration_sec:
        time.sleep(0.5)
        now = time.time()
        cur_cpu = p.cpu_times()
        dt = max(0.001, now - prev_w)
        # 单核等效 % 与全机 % 同时给出（避免把 100% 含义混淆）
        cpu_single_eq = ((cur_cpu.user + cur_cpu.system) - (prev_cpu.user + prev_cpu.system)) / dt * 100.0
        prev_cpu = cur_cpu
        prev_w = now
        g = gpu.sample()
        rss = p.memory_info().rss / 1024 / 1024
        st = invoke(cdp, "mpv_get_state").get("value") or {}
        samples.append({
            "t": round(now - t0, 2), "cpuSingleCoreEqPct": round(cpu_single_eq, 2), "cpuTotalMachinePct": round(cpu_single_eq / ncores, 3),
            "gpuVideoCodecPct": g["maxPct"], "rssMb": round(rss, 2),
            "hwdec": st.get("hwdecCurrent"), "timePos": st.get("timePos"),
            "decDrop": st.get("decoderFrameDropCount"), "frameDrop": st.get("frameDropCount"),
        })
    gpu.close()
    cpu_s = [x["cpuSingleCoreEqPct"] for x in samples]
    cpu_m = [x["cpuTotalMachinePct"] for x in samples]
    gpu_s = [x["gpuVideoCodecPct"] for x in samples]
    return {
        "label": label,
        "hwdecReported": samples[-1]["hwdec"] if samples else None,
        "durationSec": duration_sec,
        "samplesCount": len(samples),
        "cpuSingleCoreEqMeanPct": round(sum(cpu_s) / len(cpu_s), 2) if cpu_s else None,
        "cpuSingleCoreEqMaxPct": round(max(cpu_s), 2) if cpu_s else None,
        "cpuTotalMachineMeanPct": round(sum(cpu_m) / len(cpu_m), 3) if cpu_m else None,
        "gpuVideoCodecMeanPct": round(sum(gpu_s) / len(gpu_s), 2) if gpu_s else None,
        "gpuVideoCodecMaxPct": round(max(gpu_s), 2) if gpu_s else None,
        "gpuActiveSampleFraction": round(sum(1 for v in gpu_s if v > 0.5) / len(gpu_s), 3) if gpu_s else None,
        "rssMeanMb": round(sum(x["rssMb"] for x in samples) / len(samples), 2) if samples else None,
        "rssMaxMb": max((x["rssMb"] for x in samples), default=None),
        "decDropDelta": (samples[-1]["decDrop"] or 0) - (samples[0]["decDrop"] or 0) if samples else None,
        "samplesEvery2s": samples[::4],
    }


def main():
    exe = ES / "src-tauri" / "target" / "release" / "english-shadow.exe"
    for i, a in enumerate(sys.argv):
        if a == "--exe" and i + 1 < len(sys.argv):
            exe = Path(sys.argv[i + 1])
    assert exe.is_file(), f"exe not found: {exe}"

    run_dir = WS / ".libmpv-proto-work" / f"perf-{time.strftime('%H%M%S')}"
    appdata = run_dir / "appdata"
    udf = run_dir / "udf"
    appdata.mkdir(parents=True)
    udf.mkdir(parents=True)
    env = dict(os.environ)
    env.update({
        "LOCALAPPDATA": str(appdata), "WEBVIEW2_USER_DATA_FOLDER": str(udf),
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": "--no-sandbox --disable-background-networking --remote-debugging-port=9485 --remote-allow-origins=*",
    })
    proc = subprocess.Popen([str(exe)], cwd=str(run_dir), env=env)
    out = {"exe": str(exe), "file": S05.name, "nCores": psutil.cpu_count(logical=True)}
    try:
        cdp = lib.CdpSession(port=9485, timeout=60)
        hwnd = 0
        t0 = time.time()
        while time.time() - t0 < 25 and not hwnd:
            hwnd = find_pid_main_hwnd(proc.pid)
            time.sleep(0.15)
        assert hwnd
        r = wt.RECT()
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
        user32.SetWindowPos(hwnd, 0, r.left, r.top, r.right - r.left, r.bottom - r.top, 0x0040)
        force_fg(hwnd)
        cdp.wait_until("typeof window.__esLibmpvDiagnostics === 'function'", timeout=40)
        time.sleep(1.0)

        imp = invoke(cdp, "import_video", {"srcPath": str(S05)}, timeout=300)["value"]
        pid = imp["projectId"]
        cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{pid}"]\')', timeout=15)
        t_click = time.time()
        cdp.eval(f'document.querySelector(\'.es-tree-item[data-project-id="{pid}"]\').click()')
        ok_native = cdp.wait_until("window.__esMediaCompatDiagnostics()?.phase === 'native_ready' && window.__esLibmpvDiagnostics()?.clock?.loaded === true", timeout=40, interval=0.05)
        ui_ready_ms = round((time.time() - t_click) * 1000, 1)

        # 跳到亮场景并测首帧非黑真实屏幕时间
        invoke(cdp, "mpv_seek", {"sec": 420.0, "exact": True})
        time.sleep(0.8)
        st_pre = invoke(cdp, "mpv_get_state").get("value") or {}
        prev_restart_count = st_pre.get("playbackRestartCount") or 0
        prev_loaded = st_pre.get("fileLoadedCount") or 0

        # 冷开测一次重新 loadfile（同一文件 replace 以 t_open 精确计时到 restart 与非黑）
        # 用前端 invoke 精确 performance.now() 计时 loadFile 到 state restart 事件
        res_t = cdp.eval(
            f"""(async () => {{
                const mod = window.__TAURI_INTERNALS__;
                const t0 = performance.now();
                await mod.invoke('mpv_load_file', {{
                    generation: 0, nativePath: {json.dumps(str(S05))}, startSec: 420.0,
                    preferredStreamIndex: null, autoplay: true, initialMute: false, audioChannels: 'stereo'
                }});
                const tAfterCmd = performance.now();
                // 等 PLAYBACK_RESTART（seeking=false 且时间推进）
                let restartMs = null;
                const startWall = Date.now();
                while (performance.now() - t0 < 15000) {{
                    const st = await mod.invoke('mpv_get_state');
                    if (st.playbackRestartCount > {prev_restart_count} && !st.seeking && st.timePos >= 419.5) {{
                        restartMs = performance.now() - t0;
                        break;
                    }}
                    await new Promise(r => setTimeout(r, 15));
                }}
                return {{loadFileCmdResolveMs: tAfterCmd - t0, toPlaybackRestartMs: restartMs}};
            }})()""",
            await_promise=True,
        )
        # 屏幕非黑帧测量（直到中心像素非黑且与上一帧有变化）
        first_nonblack_ms = None
        t_px0 = time.time()
        while time.time() - t_px0 < 10:
            st = invoke(cdp, "mpv_get_state").get("value") or {}
            px = center_px(st["childRect"])
            if px["nonBlack"] and not st.get("seeking"):
                first_nonblack_ms = round((time.time() - t_px0) * 1000, 1)
                break
            time.sleep(0.05)
        st_now = invoke(cdp, "mpv_get_state").get("value") or {}

        out["firstFrame"] = {
            "uiClickToNativeReadyMs": ui_ready_ms,
            "loadFileInvokeToCommandResolveMs": round(res_t.get("loadFileCmdResolveMs"), 1) if res_t else None,
            "loadFileInvokeToPlaybackRestartMs": round(res_t.get("toPlaybackRestartMs"), 1) if res_t and res_t.get("toPlaybackRestartMs") is not None else None,
            "seekTargetSceneNonBlackScreenMs": first_nonblack_ms,
            "hwdec": st_now.get("hwdecCurrent"), "videoW": st_now.get("videoW"), "videoH": st_now.get("videoH"),
            "duration": st_now.get("duration"), "pixFmt": st_now.get("videoPixFmt"),
        }

        # 硬解性能窗口（默认 hwdec=auto）
        invoke(cdp, "mpv_seek", {"sec": 600.0, "exact": True})
        time.sleep(0.5)
        invoke(cdp, "mpv_play")
        time.sleep(1.0)
        out["hwAutoWindow"] = measure_window(cdp, proc.pid, "hwdec=auto 默认（硬解 d3d11va 优先）", duration_sec=20.0)

        # 软解对比（若后端支持 mpv_set_hwdec）
        has_hw_cmd = invoke(cdp, "mpv_set_hwdec", {"hwdec": "no"}, timeout=10)
        if has_hw_cmd.get("ok"):
            invoke(cdp, "mpv_seek", {"sec": 620.0, "exact": True})
            time.sleep(0.8)
            invoke(cdp, "mpv_play")
            time.sleep(1.5)
            out["swNoWindow"] = measure_window(cdp, proc.pid, "hwdec=no（软解回退对比）", duration_sec=20.0)
            invoke(cdp, "mpv_set_hwdec", {"hwdec": "auto"}, timeout=10)
        else:
            out["swNoWindow"] = {"skipped": True, "reason": "当前后端未提供 mpv_set_hwdec 命令（hwdec=no 回退出画已在原型与 vo=null 报告验证）", "detail": has_hw_cmd}

        OUT_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print("PERF OUT:", json.dumps({k: v for k, v in out.items() if k not in ("swNoWindow",)}, ensure_ascii=False, indent=2)[:3500])
        print("SW WINDOW:", json.dumps(out.get("swNoWindow"), ensure_ascii=False)[:1200], flush=True)

        hwnd = find_pid_main_hwnd(proc.pid)
        if hwnd:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)
        t_c = time.time()
        while time.time() - t_c < 20 and proc.poll() is None:
            time.sleep(0.2)
        out["cleanClose"] = {"exited": proc.poll() is not None, "exitCode": proc.poll()}
        OUT_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        if proc.poll() is None:
            try:
                rp = psutil.Process(proc.pid)
                for c in rp.children(recursive=True):
                    try: c.kill()
                    except Exception: pass
                rp.kill()
            except Exception:
                pass


if __name__ == "__main__":
    main()
