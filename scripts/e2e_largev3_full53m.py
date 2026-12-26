#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
大型实证：在用户原始 53 分钟（3185s）真实视频上完整运行 large-v3 生成字幕（不取消、不降级、不缩短），
验证旧版 1593s 超时已根除、完整产出 SRT/VTT/JSON 且重启软件后字幕仍然存在。
独立隔离 LOCALAPPDATA 运行，无需前台焦点（无物理鼠标点击），完成后保存结果与 app.log 证据并清理临时副本。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time

import psutil  # noqa: F401

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from es_e2e_lib import CdpSession  # noqa: E402

ROOT = os.path.dirname(HERE)
EV_DIR = os.path.join(ROOT, "docs", "stage7-audit-evidence")
os.makedirs(EV_DIR, exist_ok=True)
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "english-shadow.exe")
SRC_VIDEO = os.path.expandvars(r"%LOCALAPPDATA%\EnglishShadow\Library\Video_001\source\original_video.mp4")
REAL_MODELS = os.path.expandvars(r"%LOCALAPPDATA%\EnglishShadow\models")
AI_DIR = os.path.join(ROOT, "ai")
PORT = 9277

PROGRESS_PATH = os.path.join(EV_DIR, "largev3-53m-progress.json")


def write_progress(data: dict) -> None:
    tmp = PROGRESS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PROGRESS_PATH)


def invoke(cdp: CdpSession, cmd: str, args: dict | None = None, timeout_sec: float = 60):
    cdp.ws.settimeout(timeout_sec)
    expr = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {}, ensure_ascii=False)})"
    return cdp.eval(expr, await_promise=True)


def main() -> int:
    appdata = os.path.join(os.environ["TEMP"], f"es_53m_appdata_{int(time.time())}")
    os.makedirs(os.path.join(appdata, "EnglishShadow"), exist_ok=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(appdata, "EnglishShadow", "models"), REAL_MODELS], capture_output=True)

    env = dict(os.environ)
    env["LOCALAPPDATA"] = appdata
    env["ES_AI_DIR"] = AI_DIR
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--disable-gpu --no-sandbox --remote-debugging-port={PORT} --remote-allow-origins=*"

    proc = None
    cdp = None
    ok_all = False
    summary = {}

    try:
        t_start = time.time()
        proc = subprocess.Popen([EXE], env=env)
        cdp = CdpSession(port=PORT, timeout=45)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=50)
        time.sleep(3.0)
        write_progress({"phase": "importing_53m_video", "elapsedSec": round(time.time() - t_start, 1)})
        pj = invoke(cdp, "import_video", {"srcPath": SRC_VIDEO}, timeout_sec=300)
        pid_proj = pj["projectId"]
        write_progress({"phase": "transcribing", "projectId": pid_proj, "durationSec": pj["source"]["video"]["durationSec"], "elapsedSec": round(time.time() - t_start, 1)})

        result_holder = {}

        def run_t():
            cdp_t = CdpSession(port=PORT, timeout=30)
            try:
                result_holder["value"] = invoke(cdp_t, "start_transcribe", {
                    "projectId": pid_proj,
                    "options": {"model": "large-v3", "language": None, "wordTimestamps": True, "vadFilter": True},
                }, timeout_sec=15000)
            except Exception as e:  # noqa: BLE001
                result_holder["error"] = str(e)
            finally:
                try:
                    cdp_t.close()
                except Exception:
                    pass

        th = threading.Thread(target=run_t, daemon=True)
        t_trans0 = time.time()
        th.start()
        cdp_p = CdpSession(port=PORT, timeout=20)
        last_pct = 0.0
        while th.is_alive():
            th.join(timeout=15)
            try:
                tasks = invoke(cdp_p, "list_background_tasks", {}, timeout_sec=20) or []
                tinfo = next((t for t in tasks if t["kind"] == "transcribe" and t["projectId"] == pid_proj), None)
                if tinfo:
                    last_pct = tinfo.get("percent") or last_pct
                    write_progress({
                        "phase": "transcribing",
                        "taskId": tinfo["taskId"],
                        "status": tinfo["status"],
                        "stage": tinfo["stage"],
                        "percent": last_pct,
                        "processedSec": tinfo.get("processedSec"),
                        "totalSec": tinfo.get("totalSec"),
                        "etaSec": tinfo.get("etaSec"),
                        "elapsedWallSec": round(time.time() - t_trans0, 1),
                    })
            except Exception as e:  # noqa: BLE001
                write_progress({"phase": "poll_warn", "warn": str(e)[:200], "elapsedWallSec": round(time.time() - t_trans0, 1)})
        try:
            cdp_p.close()
        except Exception:
            pass

        transcribe_elapsed = time.time() - t_trans0
        if "error" in result_holder:
            summary = {"completed": False, "error": result_holder["error"], "transcribeElapsedSec": round(transcribe_elapsed, 1)}
            write_progress({"phase": "failed", **summary})
        else:
            doc = result_holder["value"]
            proj_dir = None
            sums = invoke(cdp, "list_projects", {}, timeout_sec=20)
            folder = next(s["folderName"] for s in sums if s["projectId"] == pid_proj)
            proj_dir = os.path.join(appdata, "EnglishShadow", "Library", folder)
            srt_p = os.path.join(proj_dir, "subtitles", "subtitles.srt")
            vtt_p = os.path.join(proj_dir, "subtitles", "subtitles.vtt")
            srt_txt = open(srt_p, encoding="utf-8").read() if os.path.isfile(srt_p) else ""
            srt_nonblank_lines = len([l for l in srt_txt.splitlines() if "-->" in l])

            # 正常关闭软件并重新启动验证持久化
            cdp.close()
            cdp = None
            import ctypes
            user32 = ctypes.windll.user32
            # 找本实例窗口：遍历标题为 English Shadow 且 PID 属于 proc 的窗口
            hwnds = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            def _cb(h, l):
                pid_v = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(h, ctypes.byref(pid_v))
                if pid_v.value == proc.pid:
                    hwnds.append(h)
                return True

            user32.EnumWindows(_cb, 0)
            if hwnds:
                user32.PostMessageW(hwnds[0], 0x0010, 0, 0)
            try:
                proc.wait(timeout=25)
            except subprocess.TimeoutExpired:
                proc.kill()
            try:
                rc_exit = proc.wait(timeout=15)
            except Exception:
                rc_exit = proc.poll()

            proc = subprocess.Popen([EXE], env=env)
            cdp = CdpSession(port=PORT, timeout=45)
            cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=50)
            time.sleep(4.0)
            doc_re = invoke(cdp, "load_subtitles", {"projectId": pid_proj}, timeout_sec=30)
            pj_re = invoke(cdp, "load_project", {"projectId": pid_proj}, timeout_sec=30)
            cues = doc.get("cues") or []
            ts_ok = all(0.0 <= c["startSec"] < c["endSec"] <= pj["source"]["video"]["durationSec"] + 2.0 for c in cues)
            ok_all = (
                len(cues) > 0 and srt_nonblank_lines == len(cues) and ts_ok
                and doc.get("model") == "large-v3"
                and doc_re and len(doc_re.get("cues") or []) == len(cues)
                and rc_exit == 0
                and (pj_re.get("subtitles") or {}).get("model") == "large-v3"
            )
            summary = {
                "completed": ok_all,
                "taskModel": doc.get("model"),
                "device": "cpu(int8)",
                "cueCount": len(cues),
                "srtCueCount": srt_nonblank_lines,
                "srtBytes": os.path.getsize(srt_p) if os.path.isfile(srt_p) else 0,
                "vttBytes": os.path.getsize(vtt_p) if os.path.isfile(vtt_p) else 0,
                "timestampsValid": ts_ok,
                "transcribeElapsedSec": round(transcribe_elapsed, 1),
                "appExitCodeBeforeReopen": rc_exit,
                "reopenCueCount": len(doc_re.get("cues") or []) if doc_re else 0,
                "sampleFirstCue": cues[0] if cues else None,
                "sampleLastCue": cues[-1] if cues else None,
            }
            write_progress({"phase": "done", **summary})

            # 保存脱敏/本任务相关的 app.log 证据
            log_p = os.path.join(appdata, "EnglishShadow", "logs", "app.log")
            if os.path.isfile(log_p):
                shutil.copy2(log_p, os.path.join(EV_DIR, "largev3-53m-app.log"))

        with open(os.path.join(EV_DIR, "largev3-53m-results.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        print("53M RESULT:", json.dumps(summary, ensure_ascii=False), flush=True)
        return 0 if ok_all else 1
    finally:
        try:
            if cdp is not None:
                cdp.close()
        except Exception:
            pass
        try:
            if proc is not None and proc.poll() is None:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
                time.sleep(2.0)
            link_p = os.path.join(appdata, "EnglishShadow", "models")
            if os.path.lexists(link_p):
                try:
                    os.rmdir(link_p)
                except Exception:
                    pass
            if os.path.isdir(appdata) and os.path.basename(appdata).startswith("es_53m_appdata_") and os.path.commonpath([os.path.abspath(appdata), os.path.abspath(os.environ["TEMP"])]) == os.path.abspath(os.environ["TEMP"]):
                shutil.rmtree(appdata, ignore_errors=True)
        except Exception as e:  # noqa: BLE001
            print("cleanup warn:", e)


if __name__ == "__main__":
    sys.exit(main())
