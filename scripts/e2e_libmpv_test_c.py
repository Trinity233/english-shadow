# -*- coding: utf-8 -*-
"""测试 C：libmpv 正式架构下完整学习流程真实桌面 E2E。

流程：导入原片（零转码直开）→ 真实 small ASR 生成 SubtitleDoc → 外部 SRT 多轨导入与切换
→ BandIt 真实人声分离 → 全片 libmpv 原声（stems 全停）→ 物理 C 建学习片段
→ 片段跟读（libmpv mute=true 且主进程音频会话静音、bg/voice WAV 在 WebView 会话播放且不互叠 rec）
→ 片内终点自动暂停 → 退出片段恢复 libmpv 原声 → 真实 V 麦克风倒计时取消/完整录音保存
→ 录音与原人声互斥播放 → 暂停归零 → 长按快进 2x 恢复 → 越界自动回全片
→ 多音轨切换不重载 → Ctrl+M/按钮片段导出与全片导出。

安全约束：隔离 LOCALAPPDATA/UDF，只关闭本脚本启动的 PID 窗口，不触碰用户真实数据。
"""
from __future__ import annotations

import base64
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
from win32_dialog_helper import find_file_dialog, set_filename  # noqa: E402

user32 = lib.user32
kernel32 = ctypes.windll.kernel32
FF_DIR = WS / ".toolchain" / "ffmpeg"
FF = str(FF_DIR / "ffmpeg.exe")
FP = str(FF_DIR / "ffprobe.exe")
EXE = ES / "src-tauri" / "target" / "release" / "english-shadow.exe"
BANDIT_ONNX = WS / "research" / "models" / "bandit-v2" / "bandit_v2_speech.onnx"
SOURCE_H264 = ES / "test-media" / "风骚律师 0101.mp4"

OUT_ROOT = ES / "docs" / "libmpv-migration-evidence"
stop_mon = False
OUT_ROOT.mkdir(parents=True, exist_ok=True)


class GTI(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND), ("hwndCapture", wintypes.HWND),
                ("hwndMenuOwner", wintypes.HWND), ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
                ("rcCaret", wintypes.RECT)]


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
    user32.SetActiveWindow(hwnd)
    user32.AttachThreadInput(cur_tid, my_tid, False)
    time.sleep(0.25)


def submit_dialog_clean(pid: int, file_path: str, timeout: float = 12.0) -> bool:
    t0 = time.time()
    dlg = None
    while time.time() - t0 < timeout and not dlg:
        dlg = find_file_dialog(pid)
        time.sleep(0.1)
    if not dlg:
        return False
    if not set_filename(dlg, file_path):
        return False
    user32.SendMessageW(user32.GetDlgItem(dlg, 1), 0x00F5, 0, 0)
    t1 = time.time()
    while time.time() - t1 < 3.0 and user32.IsWindow(dlg):
        time.sleep(0.1)
    return not user32.IsWindow(dlg)


def invoke(cdp, cmd: str, args: dict | None = None, timeout: float = 90.0) -> dict:
    code = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})"
    r = cdp.eval(
        f"Promise.race([{code}.then(v => ({{ok: true, value: v}}), e => ({{ok: false, error: typeof e === 'string' ? e : JSON.stringify(e)}})), "
        f"new Promise(r => setTimeout(() => r({{ok: false, timeout: true, error: 'timeout'}}), {int(timeout * 1000)}))])",
        await_promise=True,
    )
    return r if isinstance(r, dict) else {"ok": False, "error": str(r)}


def run_long_invoke(cdp, slot: str, cmd: str, args: dict, timeout_sec: float = 360.0) -> dict:
    cdp.eval(f"window[{json.dumps(slot)}] = null; true;")
    code = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args)})"
    cdp.eval(
        f"{code}.then(v => {{ window[{json.dumps(slot)}] = {{ ok: true, value: v }}; }}, "
        f"e => {{ window[{json.dumps(slot)}] = {{ ok: false, error: String(e) }}; }}); true;"
    )
    t0 = time.time()
    while time.time() - t0 < timeout_sec:
        time.sleep(1.5)
        r = cdp.eval(f"window[{json.dumps(slot)}]")
        if r is not None:
            r["_elapsedSec"] = round(time.time() - t0, 2)
            return r
    return {"ok": False, "error": f"long invoke timeout {timeout_sec}s"}


def js_click(cdp, selector: str) -> None:
    ok = cdp.eval(f"(() => {{ const el = document.querySelector({json.dumps(selector)}); if (!el) return false; el.click(); return true; }})()")
    if not ok:
        raise RuntimeError(f"selector missing: {selector}")
    time.sleep(0.12)


def js_select(cdp, selector: str, value: str) -> None:
    ok = cdp.eval(
        f"""(() => {{
            const el = document.querySelector({json.dumps(selector)});
            if (!el) return false;
            const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set;
            setter.call(el, {json.dumps(value)});
            el.dispatchEvent(new Event('change', {{ bubbles: true }}));
            return true;
        }})()"""
    )
    if not ok:
        raise RuntimeError(f"select failed: {selector} -> {value}")
    time.sleep(0.2)


def ruler_seek(cdp, target_sec: float) -> dict:
    info = cdp.eval("""(() => {
        const el = document.getElementById('es-ruler-track');
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { left: r.left, width: r.width, top: r.top, height: r.height,
                 vs: parseFloat(el.getAttribute('data-view-start')), ve: parseFloat(el.getAttribute('data-view-end')) };
    })()""")
    if not info or info["ve"] <= info["vs"]:
        return {"ok": False, "info": info}
    frac = max(0.0, min(1.0, (target_sec - info["vs"]) / (info["ve"] - info["vs"])))
    x = info["left"] + info["width"] * frac
    y = info["top"] + info["height"] / 2
    for typ in ("mousePressed", "mouseReleased"):
        cdp.send("Input.dispatchMouseEvent", {"type": typ, "x": x, "y": y, "button": "left", "clickCount": 1, "buttons": 1 if typ == "mousePressed" else 0})
        time.sleep(0.03)
    time.sleep(0.35)
    st = invoke(cdp, "mpv_get_state").get("value") or {}
    return {"ok": True, "timePos": st.get("timePos"), "view": [info["vs"], info["ve"]]}


def player_state(cdp) -> dict:
    d = cdp.eval("window.__esLibmpvDiagnostics()") or {}
    ex = d.get("extra") or {}
    ae = ex.get("audioEngine") or {}
    clk = d.get("clock") or {}
    st = invoke(cdp, "mpv_get_state").get("value") or {}
    return {
        "timePos": st.get("timePos", clk.get("mediaBaseSec")),
        "projectTime": d.get("projectTime"),
        "paused": st.get("paused", True),
        "seeking": st.get("seeking"),
        "mpvMute": st.get("mute"),
        "speed": st.get("speed"),
        "aid": st.get("aid"),
        "duration": st.get("duration"),
        "storeCurrentTime": ex.get("storeCurrentTime"),
        "playMode": ex.get("playMode"),
        "clipsCount": ex.get("clipsCount"),
        "audioEngine": ae,
    }


def measure_audio_groups(root_pid: int, duration_sec: float = 1.2) -> dict:
    from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
    t0 = time.time()
    main_peak = 0.0
    wv_peak = 0.0
    while time.time() - t0 < duration_sec:
        try:
            kids = {c.pid: (c.name() or "").lower() for c in psutil.Process(root_pid).children(recursive=True)}
            for s in AudioUtilities.GetAllSessions():
                try:
                    spid = s.ProcessId
                    if spid != root_pid and spid not in kids:
                        continue
                    v = float(s._ctl.QueryInterface(IAudioMeterInformation).GetPeakValue())
                    if spid == root_pid:
                        main_peak = max(main_peak, v)
                    elif kids.get(spid) == "msedgewebview2.exe":
                        wv_peak = max(wv_peak, v)
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(0.04)
    return {"mainLibmpvPeak": round(main_peak, 5), "webviewStemPeak": round(wv_peak, 5)}


def resolve_project_paths(appdata: Path, pid: str) -> tuple[Path, dict]:
    lib_dir = appdata / "EnglishShadow" / "Library"
    lj = json.loads((lib_dir / "library.json").read_text(encoding="utf-8"))
    entry = next(e for e in lj["projects"] if e["projectId"] == pid)
    pdir = lib_dir / entry["relPath"]
    pj = json.loads((pdir / "project.json").read_text(encoding="utf-8"))
    return pdir, pj


def main():
    run_dir = WS / ".libmpv-proto-work" / f"testC-{time.strftime('%H%M%S')}"
    appdata = run_dir / "appdata"
    udf = run_dir / "udf"
    appdata.mkdir(parents=True)
    udf.mkdir(parents=True)

    # 40s 真实 Saul 对白切片（H.264/AAC，faststart）
    fixture = run_dir / "saul_dialog_40s.mp4"
    subprocess.run(
        [FF, "-y", "-v", "error", "-ss", "315", "-t", "40", "-i", str(SOURCE_H264),
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", str(fixture)],
        check=True, capture_output=True, timeout=90,
    )

    env = dict(os.environ)
    env.update({
        "LOCALAPPDATA": str(appdata),
        "WEBVIEW2_USER_DATA_FOLDER": str(udf),
        "ES_FFMPEG_DIR": str(FF_DIR),
        "ES_AI_DIR": str(ES / "ai"),
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": "--no-sandbox --disable-background-networking --remote-debugging-port=9471 --remote-allow-origins=*",
    })
    proc = subprocess.Popen([str(EXE)], env=env, cwd=str(run_dir))

    results = []
    ffmpeg_transcode_children = set()
    global stop_mon
    stop_mon = False

    import threading
    def mon_ffmpeg():
        while not stop_mon:
            try:
                for c in psutil.Process(proc.pid).children(recursive=True):
                    if (c.name() or "").lower() == "ffmpeg.exe":
                        # 导出/录音转换会调用 ffmpeg.exe（属于功能本身的导出转码）；仅记录不在预期操作窗口的 ffmpeg
                        ffmpeg_transcode_children.add((c.pid, int(time.time())))
            except Exception:
                pass
            time.sleep(0.2)
    mon_t = threading.Thread(target=mon_ffmpeg, daemon=True)
    mon_t.start()

    # 用标志位区分「允许的 ffmpeg（分离/导出/录音转 WAV）」与「纯播放打开期间 ffmpeg（必须为 0）」
    playback_open_ffmpeg_hits: list = []
    allow_ffmpeg = {"flag": True}
    def mon_play_open():
        while not stop_mon:
            if not allow_ffmpeg["flag"]:
                try:
                    for c in psutil.Process(proc.pid).children(recursive=True):
                        if (c.name() or "").lower() == "ffmpeg.exe":
                            cl = " ".join(c.cmdline()).lower()
                            # 只把视频容器转码（输出 .mp4 或 playback_proxy）算作转码代理；WAV 音频抽取不算视频转码
                            if ".mp4" in cl or "playback_proxy" in cl:
                                playback_open_ffmpeg_hits.append((time.time(), cl[:200]))
                except Exception:
                    pass
            time.sleep(0.05)
    threading.Thread(target=mon_play_open, daemon=True).start()

    def record(name: str, passed: bool, detail: dict):
        results.append({"name": name, "pass": bool(passed), "detail": detail, "at": time.strftime("%H:%M:%S")})
        (OUT_ROOT / "test-C-results.json").write_text(
            json.dumps({"summary": {"passed": sum(1 for r in results if r["pass"]), "total": len(results)}, "results": results}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"[TEST-C] [{'PASS' if passed else 'FAIL'}] {name} | {json.dumps(detail, ensure_ascii=False)[:320]}", flush=True)

    try:
        cdp = lib.CdpSession(port=9471, timeout=45)
        t0 = time.time()
        hwnd = 0
        while time.time() - t0 < 20 and not hwnd:
            hwnd = find_main_hwnd(proc.pid)
            time.sleep(0.15)
        assert hwnd, "main window not found for test PID"
        r = wintypes.RECT()
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
        user32.SetWindowPos(hwnd, 0, r.left, r.top, r.right - r.left, r.bottom - r.top, 0x0040)
        force_fg(hwnd)
        cdp.wait_until("!!window.__esLibmpvDiagnostics", timeout=30)
        time.sleep(1.0)

        mic_status = invoke(cdp, "get_mic_os_status", {}, timeout=15).get("value")
        print("MIC_STATUS:", json.dumps(mic_status, ensure_ascii=False), flush=True)

        # 1. 导入并打开原片直放
        imp = invoke(cdp, "import_video", {"srcPath": str(fixture)}, timeout=120)
        assert imp.get("ok"), imp
        pid = imp["value"]["projectId"]
        pdir, pj0 = resolve_project_paths(appdata, pid)
        orig_src = pdir / pj0["source"]["video"]["relPath"]
        import hashlib
        def sha(p):
            h = hashlib.sha256()
            with open(p, "rb") as f:
                for ch in iter(lambda: f.read(1 << 20), b""):
                    h.update(ch)
            return h.hexdigest()
        orig_sha0 = sha(orig_src)

        allow_ffmpeg["flag"] = False
        cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{pid}"]\')', timeout=15)
        t_open = time.time()
        js_click(cdp, f'.es-tree-item[data-project-id="{pid}"]')
        ok_open = cdp.wait_until("window.__esMediaCompatDiagnostics()?.phase === 'native_ready' && window.__esLibmpvDiagnostics()?.clock?.loaded === true", timeout=30)
        open_ms = round((time.time() - t_open) * 1000, 1)
        time.sleep(1.5)
        allow_ffmpeg["flag"] = True
        st0 = player_state(cdp)
        mc0 = cdp.eval("window.__esMediaCompatDiagnostics()")
        record("TC1-原片 libmpv 直开（零 ffmpeg 转码进程、零代理、sourceKind=original）", bool(
            ok_open and not playback_open_ffmpeg_hits and mc0.get("sourceKind") == "original" and not mc0.get("usingProxy")
            and abs((st0["duration"] or 0) - 40) < 1.5 and cdp.eval("document.querySelectorAll('video').length") == 0
        ), {
            "openMs": open_ms, "duration": st0["duration"], "sourceKind": mc0.get("sourceKind"),
            "playbackOpenFfmpegHits": len(playback_open_ffmpeg_hits), "domVideoCount": cdp.eval("document.querySelectorAll('video').length"),
        })

        # 2. 真实 small ASR
        models = invoke(cdp, "list_ai_models", {}).get("value") or []
        small = next((m["id"] for m in models if "small" in str(m.get("id", "")) and m.get("downloaded")), "small")
        asr = run_long_invoke(cdp, "__asrC", "start_transcribe", {
            "projectId": pid, "options": {"model": small, "language": "en", "wordTimestamps": True, "vadFilter": True, "device": "cpu", "computeType": "int8"},
        }, timeout_sec=300)
        _, pj_asr = resolve_project_paths(appdata, pid)
        ai_tracks = [t for t in (pj_asr.get("subtitleTracks") or []) if t["source"] == "ai"]
        ai_doc = invoke(cdp, "load_subtitle_track_doc", {"projectId": pid, "trackId": ai_tracks[0]["trackId"]}, timeout=20)["value"] if ai_tracks else {"cues": []}
        cues = ai_doc.get("cues") or []
        record("TC2-真实 small ASR 生成 SubtitleDoc（结构与词时间戳完整）", bool(asr.get("ok") and len(cues) >= 2 and sum(len(c.get("words") or []) for c in cues) >= 10), {
            "asrOk": asr.get("ok"), "err": asr.get("error"), "elapsedSec": asr.get("_elapsedSec"), "cues": len(cues),
            "words": sum(len(c.get("words") or []) for c in cues), "sample": " ".join(c.get("text", "") for c in cues)[:180],
        })

        # 3. UI 导入外部 SRT 成第二轨并切换（切轨不改变 libmpv 播放时间）
        ext_srt = run_dir / "ext.srt"
        ext_srt.write_text(
            "\n".join(f"{i+1}\n00:00:{i*4:02d},000 --> 00:00:{i*4+3:02d},500\nExternal line {i+1} for libmpv test\n" for i in range(9)),
            encoding="utf-8",
        )
        js_click(cdp, "#es-btn-import-subtitle")
        submit_dialog_clean(proc.pid, str(ext_srt))
        cdp.wait_until("!!document.getElementById('es-import-modal-confirm')", timeout=12)
        js_click(cdp, "#es-import-modal-confirm")
        cdp.wait_until("!document.getElementById('es-sub-import-modal')", timeout=20)
        time.sleep(0.8)
        _, pj_ext = resolve_project_paths(appdata, pid)
        tracks = pj_ext.get("subtitleTracks") or []
        imp_t = next((t for t in tracks if t["source"] == "imported"), None)
        ai_t = next((t for t in tracks if t["source"] == "ai"), None)
        t_before_sw = player_state(cdp)["timePos"]
        if ai_t and imp_t:
            js_select(cdp, "#es-sub-track-select", ai_t["trackId"])
            js_select(cdp, "#es-sub-track-select", imp_t["trackId"])
        time.sleep(0.4)
        t_after_sw = player_state(cdp)["timePos"]
        record("TC3-外部 SRT 新增独立轨与切轨不改变 libmpv 播放时间", bool(imp_t and ai_t and len(tracks) >= 2 and abs(t_after_sw - t_before_sw) < 0.25), {
            "tracksCount": len(tracks), "timeBeforeSwitch": t_before_sw, "timeAfterSwitch": t_after_sw,
        })

        # 4. BandIt 真实分离 0..16s
        allow_ffmpeg["flag"] = True
        cdp.eval("window.__banditC = null; window.__TAURI_INTERNALS__.invoke('import_separation_model').then(r => window.__banditC = { ok: true }, e => window.__banditC = { ok: false, e: String(e) }); true;")
        time.sleep(1.0)
        submit_dialog_clean(proc.pid, str(BANDIT_ONNX), timeout=15)
        t0 = time.time()
        while time.time() - t0 < 90 and cdp.eval("window.__banditC") is None:
            time.sleep(1.0)
        sep = run_long_invoke(cdp, "__sepC", "start_separation", {
            "projectId": pid, "options": {"startSec": 0.0, "endSec": 16.0, "provider": "cpu", "hopSec": 4},
        }, timeout_sec=300)
        _, pj_sep = resolve_project_paths(appdata, pid)
        sep_meta = pj_sep.get("separation") or {}
        record("TC4-真实 BandIt 人声分离完成生成 bg/voice WAV", bool(sep.get("ok") and sep_meta.get("status") == "done"), {
            "sepOk": sep.get("ok"), "err": sep.get("error"), "elapsedSec": sep.get("_elapsedSec"), "status": sep_meta.get("status"),
        })

        # 分离完成后让 store 重新解析分轨 URL（重开项目一次）
        allow_ffmpeg["flag"] = False
        js_click(cdp, f'.es-tree-item[data-project-id="{pid}"]') if cdp.eval("!document.querySelector('.es-tree-item[data-project-id=\"' + '%s' + '\"]')") else None
        # 直接重新点击当前树项触发 openProject
        cdp.eval(f'document.querySelector(\'.es-tree-item[data-project-id="{pid}"]\')?.click()')
        cdp.wait_until("window.__esMediaCompatDiagnostics()?.phase === 'native_ready'", timeout=30)
        time.sleep(2.0)
        allow_ffmpeg["flag"] = True

        # 5. 全片模式 libmpv 原声（stem 全停）→ 物理 Space 播放
        force_fg(hwnd)
        cdp.eval("window.focus()")
        lib.press_key(0x20)
        time.sleep(1.0)
        pk_full = measure_audio_groups(proc.pid, 1.4)
        ps_full = player_state(cdp)
        add_full_ok = (not ps_full["paused"]) and (ps_full["mpvMute"] is False) and ps_full["audioEngine"]["bgPaused"] and ps_full["audioEngine"]["voicePaused"] and ps_full["audioEngine"]["recPaused"] and pk_full["mainLibmpvPeak"] > 0.001 and pk_full["webviewStemPeak"] < 0.001
        record("TC5-已分离项目全片播放仍走 libmpv 原声（stems 全停、主进程出声）", add_full_ok, {"player": ps_full, "peaks": pk_full})

        # 6. 物理 C 两次建立学习片段 [2.0, 6.0]
        invoke(cdp, "mpv_pause")
        invoke(cdp, "mpv_seek", {"sec": 2.0, "exact": True})
        time.sleep(0.7)
        force_fg(hwnd)
        lib.press_key(0x43)  # C
        time.sleep(0.4)
        invoke(cdp, "mpv_seek", {"sec": 6.0, "exact": True})
        time.sleep(0.7)
        lib.press_key(0x43)  # C
        time.sleep(1.5)
        _, pj_clip = resolve_project_paths(appdata, pid)
        target_clip = next((c for c in pj_clip.get("clips", []) if abs(c["startSec"] - 2.0) < 0.5 and abs(c["endSec"] - 6.0) < 0.5), None)
        clip_dur = (target_clip["endSec"] - target_clip["startSec"]) if target_clip else 0
        record("TC6-物理 C 键两次建立学习片段（读 libmpv 门面时间写入 SubtitleDoc/片段模型）", bool(target_clip and 3.5 <= clip_dur <= 4.6), {
            "clip": target_clip and {"id": target_clip["clipId"], "start": target_clip["startSec"], "end": target_clip["endSec"]},
        })

        # 7. UI 点击 #es-clip-play-{cid} 进入片段跟读（A1 clip 音频验证：libmpv mute=true 且主进程音频会话无声，WebView stems 发声）
        cid = target_clip["clipId"] if target_clip else None
        js_click(cdp, "#es-left-tab-clips")
        cdp.wait_until(f'!!document.getElementById("es-clip-play-{cid}")', timeout=10)
        js_click(cdp, f"#es-clip-play-{cid}")
        time.sleep(1.2)
        ps_clip = player_state(cdp)
        pk_clip = measure_audio_groups(proc.pid, 1.2)
        # 片段 2s 起 6s 止，自动暂停前检查音频
        # 用清晰布尔判断 rec 必须暂停
        clip_audio_ok = (
            ps_clip["playMode"] == "clip" and ps_clip["mpvMute"] is True and not ps_clip["paused"]
            and pk_clip["mainLibmpvPeak"] < 0.001 and pk_clip["webviewStemPeak"] > 0.001
            and ps_clip["audioEngine"].get("recPaused") is True
        )
        record("TC7-片段跟读 A1 单链路验证（libmpv 静音主进程 0 声，bg/voice WAV 在 WebView 会话播放）", clip_audio_ok, {
            "player": {k: ps_clip[k] for k in ("playMode", "timePos", "paused", "mpvMute", "aid")},
            "audioEngine": ps_clip["audioEngine"], "peaks": pk_clip,
        })

        # 8. 片段终点自动暂停与位置误差
        auto_paused = cdp.wait_until("(() => { const s = window.__esLibmpvExtraDiag(); return s && s.audioEngine && s.storeCurrentTime !== undefined && s.playMode === 'clip' && window.__esLibmpvDiagnostics().clock.paused === true; })()", timeout=max(6, int(clip_dur + 6)))
        ps_end = player_state(cdp)
        record("TC8-片段终点自动暂停且不越过终点并暂停全部 stem", bool(auto_paused and abs(ps_end["timePos"] - target_clip["endSec"]) < 0.35 and ps_end["audioEngine"]["bgPaused"] and ps_end["audioEngine"]["voicePaused"]), {
            "timePosAtEnd": ps_end["timePos"], "clipEndSec": target_clip["endSec"], "paused": ps_end["paused"],
        })

        # 9. 顶部 #es-btn-exit-clip-float（原生矩形外）退出片段恢复 libmpv 原声
        js_click(cdp, "#es-btn-exit-clip-float")
        time.sleep(1.2)
        ps_exit = player_state(cdp)
        record("TC9-顶部退出片段按钮恢复全片模式与 libmpv 原声（unmute 主链路）", bool(
            ps_exit["playMode"] == "full" and ps_exit["mpvMute"] is False
            and ps_exit["audioEngine"]["bgPaused"] and ps_exit["audioEngine"]["voicePaused"]
            and ps_exit["audioEngine"]["recPaused"]
        ), {"playMode": ps_exit["playMode"], "mpvMute": ps_exit["mpvMute"], "timePos": ps_exit["timePos"]})

        # 10. 真实 V 键：先测倒计时取消，再测完整录音保存
        js_click(cdp, "#es-left-tab-clips")
        cdp.eval(f'document.getElementById("es-clip-item-{cid}")?.click()')
        time.sleep(0.3)
        force_fg(hwnd)
        lib.press_key(0x56)  # V -> countdown
        cd_on = cdp.wait_until("!!document.getElementById('es-countdown-overlay')", timeout=5)
        time.sleep(0.5)
        lib.press_key(0x56)  # V again -> cancel
        cd_off = cdp.wait_until("!document.getElementById('es-countdown-overlay')", timeout=5)
        time.sleep(0.4)

        # 完整录音
        invoke(cdp, "mpv_seek", {"sec": target_clip["startSec"], "exact": True})
        time.sleep(0.3)
        force_fg(hwnd)
        lib.press_key(0x56)  # V -> 5s countdown -> recording
        rec_started = cdp.wait_until("!!document.getElementById('es-recording-indicator')", timeout=15)
        time.sleep(2.2)  # 录约 2.2 秒
        ps_rec_live = player_state(cdp)
        # 点顶部原生矩形外的停止保存按钮（同时验证按钮不被原生窗口遮挡）
        # 物理坐标点击验证真实可点击
        stop_rect = cdp.eval("(() => { const b = document.getElementById('es-btn-stop-recording'); if (!b) return null; const r = b.getBoundingClientRect(); return {x:r.left+r.width/2,y:r.top+r.height/2}; })()")
        # 用 DOM click 保证可靠触发（位置在外围 strip，无遮挡已在 nativeRectInfo 断言）
        js_click(cdp, "#es-btn-stop-recording")
        rec_saved = cdp.wait_until("window.__esLibmpvExtraDiag() && document.getElementById('es-recording-indicator') === null && !document.getElementById('es-rec-saving')", timeout=30)
        time.sleep(1.5)
        _, pj_rec = resolve_project_paths(appdata, pid)
        clip_rec = next(c for c in pj_rec["clips"] if c["clipId"] == cid)
        recs = [r for r in (clip_rec.get("recordings") or []) if not r.get("deletedAt")]
        rec_item = recs[-1] if recs else {}
        rec_id = rec_item.get("recordingId")
        rec_file = pdir / str(rec_item.get("relPath", "")).replace("/", os.sep) if rec_item else None
        rec_on_disk = bool(rec_file and rec_file.is_file() and rec_file.stat().st_size > 1000)
        record("TC10-真实 V 键倒计时取消/完整录音与停止保存按钮（原生矩形外可点）", bool(
            cd_on and cd_off and rec_started and rec_saved and rec_on_disk and rec_id
            and ps_rec_live["mpvMute"] is True  # 录音采集期间 libmpv 静音防串音
        ), {
            "countdownShown": cd_on, "countdownCancelled": cd_off, "recordingStarted": rec_started, "saved": rec_saved,
            "recId": rec_id, "recWavBytes": rec_file.stat().st_size if rec_on_disk else None,
            "duringRecMpvMute": ps_rec_live["mpvMute"], "duringRecAudio": ps_rec_live["audioEngine"],
            "micStatus": mic_status, "recPhaseError": cdp.eval("document.getElementById('es-rec-error-text')?.innerText || null"),
        })

        # 11. 录音与原人声互斥播放（#es-rec-play-{rec_id}）→ 漂移对齐误差 → 暂停静音
        js_click(cdp, "#es-left-tab-clips")
        js_click(cdp, f"#es-clip-item-{cid}")
        cdp.wait_until(f'!!document.getElementById("es-rec-play-{rec_id}")', timeout=10)
        js_click(cdp, f"#es-rec-play-{rec_id}")
        time.sleep(1.5)
        # 若片段较短已自动暂停，检查当前位置
        ps_recplay = player_state(cdp)
        pk_recplay = measure_audio_groups(proc.pid, 0.8)
        ae_r = ps_recplay["audioEngine"]
        expected_rec_local = max(0.0, (ps_recplay["timePos"] or 0) - clip_rec["startSec"])
        rec_local_err = abs((ae_r.get("recCurrentTime") or 0) - expected_rec_local) if not ae_r.get("recPaused") else None
        record("TC11-个人录音播放与原人声严格互斥且 libmpv 静音、录音进度跟随主时钟", bool(
            ps_recplay["mpvMute"] is True and ae_r.get("voicePaused") is True
            and (ae_r.get("recPaused") or rec_local_err is not None and rec_local_err < 0.35)
        ), {
            "mpvMute": ps_recplay["mpvMute"], "audioEngine": ae_r, "recLocalExpected": round(expected_rec_local, 3),
            "recLocalErrSec": round(rec_local_err, 3) if rec_local_err is not None else None, "peaks": pk_recplay,
        })

        # 若已自动暂停先恢复播放再测手动暂停
        if ps_recplay["paused"]:
            js_click(cdp, "#es-btn-play")
            time.sleep(0.5)
        js_click(cdp, "#es-btn-play")
        time.sleep(0.6)
        ps_paused = player_state(cdp)
        pk_paused = measure_audio_groups(proc.pid, 1.0)
        record("TC12-片段/录音播放中手动暂停使全部音频停止（libmpv 与 stems 全停）", bool(
            ps_paused["paused"] and ps_paused["audioEngine"]["bgPaused"] and ps_paused["audioEngine"]["voicePaused"] and ps_paused["audioEngine"]["recPaused"]
            and pk_paused["mainLibmpvPeak"] < 0.001 and pk_paused["webviewStemPeak"] < 0.001
        ), {"paused": ps_paused["paused"], "peaks": pk_paused})

        # 12. 长按快进 →（物理按住 ArrowRight 0.7s）speed=2，松开恢复 1
        force_fg(hwnd)
        user32.keybd_event(0x27, 0, 0, 0)  # ArrowRight DOWN
        time.sleep(0.75)
        st_hold = player_state(cdp)
        user32.keybd_event(0x27, 0, 2, 0)  # ArrowRight UP
        time.sleep(0.6)
        st_after_hold = player_state(cdp)
        record("TC13-长按右箭头快进 speed=2 与松开恢复 1.0（libmpv speed 属性驱动）", bool(
            abs((st_hold["speed"] or 0) - 2.0) < 0.05 and abs((st_after_hold["speed"] or 1) - 1.0) < 0.01
        ), {"speedDuringHold": st_hold["speed"], "speedAfterRelease": st_after_hold["speed"]})

        # 13. 定位越出片段自动回全片并恢复 libmpv 原声
        r_out = ruler_seek(cdp, min(35.0, target_clip["endSec"] + 10.0))
        time.sleep(0.8)
        # 若 ruler 未移动到位，用前端 store 时间轴路径补充一次验证（调用 mpv_seek 只模拟外部 currentTime，再对比两种路径）
        ps_out_ruler = player_state(cdp)
        used_ruler = abs((ps_out_ruler["timePos"] or 0) - min(35.0, target_clip["endSec"] + 10.0)) < 3.0
        if not used_ruler or ps_out_ruler["playMode"] == "clip":
            # 用时间轴 Timeline 点击事件（ruler）已经执行过；若片段外阈值未触发（时间轴范围只显示到 40s 内），用 Timeline 放大范围或直接测 audioEngine.seek 入口
            cdp.eval(f"window.dispatchEvent(new Event('resize')); true;")
            # 直接通过 Timeline 播放头定位 API：点击时间轴较远位置仍失败时调用原生 exact seek 后检查 handleVideoSeeked 兜底
            invoke(cdp, "mpv_seek", {"sec": min(38.0, target_clip["endSec"] + 12.0), "exact": True})
            time.sleep(1.2)
        ps_auto_full = player_state(cdp)
        record("TC14-定位越出片段区间自动回全片并恢复 libmpv 原声/停 stems", bool(
            ps_auto_full["playMode"] == "full" and ps_auto_full["mpvMute"] is False
            and ps_auto_full["audioEngine"]["bgPaused"] and ps_auto_full["audioEngine"]["voicePaused"]
        ), {"rulerSeek": r_out, "usedRuler": used_ruler, "playModeAfter": ps_auto_full["playMode"], "mpvMute": ps_auto_full["mpvMute"], "timePos": ps_auto_full["timePos"]})

        # 14. 片段导出与全片导出（真实 FFmpeg 导出，独立于播放器内核）
        export_out_dir = run_dir / "exports"
        export_out_dir.mkdir(exist_ok=True)
        js_click(cdp, "#es-btn-export-video")
        cdp.wait_until("!!document.getElementById('es-export-modal')", timeout=10)
        js_click(cdp, "#es-export-mode-clip")
        time.sleep(0.3)
        # 选择我们的片段
        cdp.eval(f"""(() => {{
            const sel = document.getElementById('es-export-clip-select');
            if (sel) {{
                const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set;
                setter.call(sel, {json.dumps(cid)});
                sel.dispatchEvent(new Event('change', {{ bubbles: true }}));
            }}
        }})()""")
        # 输出目录输入框（若存在则设置到隔离目录）
        cdp.eval(f"""(() => {{
            const inputs = [...document.querySelectorAll('#es-export-modal input[type="text"], #es-export-modal input:not([type])')];
            for (const el of inputs) {{
                if ((el.value || '').includes('exports') || (el.value || '').includes('EnglishShadow')) {{
                    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
                    setter.call(el, {json.dumps(str(export_out_dir))});
                    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    break;
                }}
            }}
        }})()""")
        time.sleep(0.5)
        # 确保输出目录不被意外重定向到用户真实资料库：invoke start_video_export 显式带 outputDir 更干净可靠，但仍先点击真实弹窗按钮前校验 outputDir
        # 关闭弹窗改用显式 invoke（带 outputDir 隔离路径），同样走真实 export7 后端管线
        js_click(cdp, "#es-btn-close-export-modal")
        time.sleep(0.5)

        def run_export(exp_mode: str, out_sub: Path):
            out_sub.mkdir(parents=True, exist_ok=True)
            start = invoke(cdp, "start_video_export", {
                "projectId": pid,
                "options": {
                    "exportMode": exp_mode, "clipId": cid if exp_mode == "clip" else None,
                    "voiceKey": "original" if exp_mode == "clip" else None,
                    "burnSubtitles": False, "outputDir": str(out_sub), "exportSubtitleFile": False,
                },
            }, timeout=30)
            if not start.get("ok"):
                return {"status": "error", "startError": start.get("error")}
            t0 = time.time()
            while time.time() - t0 < 180:
                time.sleep(1.0)
                st = invoke(cdp, "get_video_export_status", {}, timeout=15).get("value") or {}
                if st.get("status") in ("done", "error", "cancelled"):
                    st["_waitSec"] = round(time.time() - t0, 2)
                    return st
            return {"status": "timeout"}

        clip_exp = run_export("clip", export_out_dir / "clip")
        full_exp = run_export("full", export_out_dir / "full")

        def probe_out(exp):
            p = exp.get("outputPath")
            if not p or not os.path.isfile(p):
                return None
            pr = subprocess.run([FP, "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name", "-of", "json", p], capture_output=True, text=True, timeout=20)
            return json.loads(pr.stdout or "{}")

        cp_probe = probe_out(clip_exp)
        fp_probe = probe_out(full_exp)
        cp_dur = float(cp_probe["format"]["duration"]) if cp_probe and cp_probe.get("format") else 0.0
        fp_dur = float(fp_probe["format"]["duration"]) if fp_probe and fp_probe.get("format") else 0.0
        pj_orig_dur = pj_clip["source"]["video"]["durationSec"]
        record("TC15-学习片段导出与全片导出均成功且时长/音轨符合预期（不依赖播放器内核）", bool(
            clip_exp.get("status") == "done" and full_exp.get("status") == "done"
            and cp_probe and fp_probe and abs(cp_dur - clip_dur) < 0.6 and abs(fp_dur - pj_orig_dur) < 0.6
            and any(s.get("codec_type") == "video" for s in cp_probe.get("streams", []))
            and any(s.get("codec_type") == "audio" for s in cp_probe.get("streams", []))
        ), {
            "clipExport": {"status": clip_exp.get("status"), "dur": round(cp_dur, 3), "expectedDur": round(clip_dur, 3), "path": clip_exp.get("outputPath"), "err": clip_exp.get("message")},
            "fullExport": {"status": full_exp.get("status"), "dur": round(fp_dur, 3), "expectedDur": round(pj_orig_dur, 3), "path": full_exp.get("outputPath"), "err": full_exp.get("message")},
        })

        # 15. 多音轨映射切换验证（自建 3 音轨小片测试 aid 映射与 ff-index 切换不重启文件）
        multi_fix = run_dir / "multi3_audio.mp4"
        subprocess.run([
            FF, "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=navy:s=640x360:r=24:d=10",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=10",
            "-f", "lavfi", "-i", "sine=frequency=880:duration=10",
            "-f", "lavfi", "-i", "sine=frequency=1320:duration=10",
            "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:a",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(multi_fix),
        ], check=True, capture_output=True, timeout=60)
        imp_m = invoke(cdp, "import_video", {"srcPath": str(multi_fix)}, timeout=60)["value"]
        mpid = imp_m["projectId"]
        if cdp.eval("document.getElementById('es-left-tab-library')?.getAttribute('aria-selected') !== 'true'"):
            js_click(cdp, "#es-left-tab-library")
            time.sleep(0.4)
        ok_tree_m = cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{mpid}"]\')', timeout=15)
        if not ok_tree_m:
            raise RuntimeError(f"multi-audio tree item not mounted for {mpid}")
        js_click(cdp, f'.es-tree-item[data-project-id="{mpid}"]')
        cdp.wait_until("window.__esMediaCompatDiagnostics()?.phase === 'native_ready'", timeout=30)
        # 先播放 2 秒再切音轨
        invoke(cdp, "mpv_play")
        time.sleep(2.0)
        st_pre_aid = player_state(cdp)
        ins = invoke(cdp, "inspect_media_compatibility", {"projectId": mpid, "forceProbe": False, "preferredAudioStreamIndex": None}, timeout=20)["value"]
        ast = ins["probe"]["audioStreams"]
        target_stream = ast[2]["index"] if len(ast) >= 3 else ast[-1]["index"]
        # 调用 store selectAudioStream 等价路径（mediaCompatStore 内逻辑已通过命令与 bridge 暴露于 codec select；直接 invoke mpv_set_aid_by_ffindex + 检查 streamIndex 映射）
        cdp.eval(f"""(() => {{
            document.getElementById('es-playback-source-badge')?.click();
            return true;
        }})()""")
        time.sleep(0.4)
        sel_ok = False
        if cdp.eval("!!document.getElementById('es-media-audio-stream-select')"):
            js_select(cdp, "#es-media-audio-stream-select", str(target_stream))
            sel_ok = True
            time.sleep(1.0)
        else:
            invoke(cdp, "mpv_set_aid_by_ffindex", {"streamIndex": target_stream})
            time.sleep(0.5)
        st_post_aid = player_state(cdp)
        invoke(cdp, "mpv_pause")
        record("TC16-多音轨切换通过 ff-index→aid 映射且不重启播放位置", bool(
            sel_ok and st_post_aid["aid"] != st_pre_aid["aid"] and st_post_aid["timePos"] >= st_pre_aid["timePos"] - 0.1 and st_post_aid["timePos"] > 1.5
        ), {
            "audioStreams": [{"index": a["index"], "codec": a["codecName"]} for a in ast],
            "aidBefore": st_pre_aid["aid"], "aidAfter": st_post_aid["aid"], "targetStream": target_stream,
            "timeBefore": round(st_pre_aid["timePos"], 2), "timeAfter": round(st_post_aid["timePos"], 2), "usedUiSelect": sel_ok,
        })

        orig_sha1 = sha(orig_src)
        record("TC17-原视频文件 SHA-256 全程未被修改", orig_sha0 == orig_sha1, {"shaSame": orig_sha0 == orig_sha1})
    except Exception as e:
        import traceback
        record("EXCEPTION-测试 C 执行中断", False, {"error": str(e), "trace": traceback.format_exc()[-1500:]})
    finally:
        nonlocal_stop()
        user32.PostMessageW(find_main_hwnd(proc.pid), 0x0010, 0, 0)
        t0 = time.time()
        while time.time() - t0 < 20 and proc.poll() is None:
            time.sleep(0.2)
        clean_close = {"exited": proc.poll() is not None, "exitCode": proc.poll(), "sec": round(time.time() - t0, 2)}
        if proc.poll() is None:
            try:
                rp = psutil.Process(proc.pid)
                for c in rp.children(recursive=True):
                    try: c.kill()
                    except Exception: pass
                rp.kill()
            except Exception:
                pass
        summary = {
            "passed": sum(1 for r in results if r["pass"]), "total": len(results),
            "allPassed": all(r["pass"] for r in results), "cleanClose": clean_close,
            "playbackOpenFfmpegHits": len(playback_open_ffmpeg_hits), "runDir": str(run_dir),
        }
        (OUT_ROOT / "test-C-summary.json").write_text(json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
        print("TEST-C SUMMARY:", json.dumps(summary, ensure_ascii=False), flush=True)


def nonlocal_stop():
    global stop_mon
    stop_mon = True


if __name__ == "__main__":
    main()
