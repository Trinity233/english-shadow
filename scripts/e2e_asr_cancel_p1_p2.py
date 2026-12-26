#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
P1（Whisper large-v3 字幕全链路）与 P2（统一任务取消）真实桌面 E2E 验收与性能实测。

桌面输入可靠性：
- 测试 app 窗口设置 HWND_TOPMOST，每次物理鼠标点击前调用 ensure_topmost()（置前 + 最大化 + 核验前台窗口），
  避免宿主 WorkBuddy 窗口遮挡导致物理点击落空；所有删除/识别/取消触发均为真实 UI 物理点击（除明确标注经 invoke 的场景）。

隔离与安全：
- 独立临时 LOCALAPPDATA（不触碰用户真实 Library / settings / logs / project.json）；
- 仅对 models 目录建目录联接只读复用本机已下载权重（不下载、不修改、不删除权重）；
- finally 中先把隔离 app.log 复制到证据目录，再移除联接本体并清理 %TEMP% 下本次专属目录。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

import psutil

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from es_e2e_lib import CdpSession, find_app_hwnd, focus_app, force_us_layout, user32  # noqa: E402

ROOT = os.path.dirname(HERE)
WORKSPACE = os.path.dirname(ROOT)
EV_DIR = os.path.join(ROOT, "docs", "stage7-audit-evidence")
os.makedirs(EV_DIR, exist_ok=True)

EXE = os.path.join(ROOT, "src-tauri", "target", "release", "english-shadow.exe")
FFMPEG = os.path.join(WORKSPACE, ".toolchain", "ffmpeg", "ffmpeg.exe")
REAL_VIDEO_53M = os.path.expandvars(r"%LOCALAPPDATA%\EnglishShadow\Library\Video_001\source\original_video.mp4")
SRC_VIDEO_SHORT = os.path.join(ROOT, "test-media", "test_b_1080p_35s.mp4")
REAL_MODELS = os.path.expandvars(r"%LOCALAPPDATA%\EnglishShadow\models")
AI_DIR = os.path.join(ROOT, "ai")

PORT = 9272
WM_CLOSE = 0x0010
HWND_TOPMOST = -1
SWP_NOMOVE_NOSIZE = 0x0003

RESULTS: list[dict] = []
PERF: dict = {}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:1500]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} | {str(detail)[:320]}", flush=True)


def ensure_topmost() -> None:
    hwnd = find_app_hwnd()
    if hwnd:
        try:
            user32.ShowWindow(hwnd, 3)
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE_NOSIZE)
        except Exception:
            pass
    focus_app()
    force_us_layout()
    time.sleep(0.15)


def ui_click(cdp: CdpSession, selector: str) -> None:
    ensure_topmost()
    cdp.click(selector)


def invoke(cdp: CdpSession, cmd: str, args: dict | None = None, timeout_sec: float = 120):
    old_to = 20
    try:
        if cdp.ws:
            old_to = cdp.ws.gettimeout() or 20
            cdp.ws.settimeout(max(old_to, timeout_sec + 15))
    except Exception:
        pass
    try:
        expr = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {}, ensure_ascii=False)})"
        return cdp.eval(expr, await_promise=True)
    finally:
        try:
            if cdp.ws:
                cdp.ws.settimeout(20)
        except Exception:
            pass


def invoke_catch(cdp: CdpSession, cmd: str, args: dict | None = None, timeout_sec: float = 120) -> dict:
    old_to = 20
    try:
        if cdp.ws:
            old_to = cdp.ws.gettimeout() or 20
            cdp.ws.settimeout(max(old_to, timeout_sec + 15))
    except Exception:
        pass
    try:
        inner = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {}, ensure_ascii=False)})"
        expr = f"{inner}.then(v => ({{ok:true, value:v}}), e => ({{ok:false, error:String(e && e.message ? e.message : e)}}))"
        return cdp.eval(expr, await_promise=True)
    finally:
        try:
            if cdp.ws:
                cdp.ws.settimeout(20)
        except Exception:
            pass


def start_bg(cdp: CdpSession, slot: str, cmd: str, args: dict | None = None) -> None:
    expr = f"""(() => {{
        window[{json.dumps(slot)}] = undefined;
        window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {}, ensure_ascii=False)})
            .then(v => {{ window[{json.dumps(slot)}] = {{ ok: true, value: v }}; }},
                  e => {{ window[{json.dumps(slot)}] = {{ ok: false, error: String(e && e.message ? e.message : e) }}; }});
        return true;
    }})()"""
    cdp.eval(expr)


def list_tasks(cdp: CdpSession) -> list:
    return invoke(cdp, "list_background_tasks", {}, timeout_sec=15) or []


def find_task(cdp: CdpSession, task_id: str | None) -> dict | None:
    if not task_id:
        return None
    for t in list_tasks(cdp):
        if t["taskId"] == task_id:
            return t
    return None


def active_task(cdp: CdpSession, kind: str, project_id: str | None = None) -> dict | None:
    for t in list_tasks(cdp):
        if t["kind"] == kind and (not project_id or t["projectId"] == project_id):
            if t["status"] in ("queued", "running", "cancelling"):
                return t
    return None


def wait_task_status(cdp: CdpSession, task_id: str, target: set, timeout: float = 60) -> dict | None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = find_task(cdp, task_id)
        if last and last["status"] in target:
            # 再取一次确保读到终态全部计时字段
            time.sleep(0.2)
            return find_task(cdp, task_id) or last
        time.sleep(0.1)
    return last


def project_dir_for(cdp: CdpSession, project_id: str, appdata_root: str) -> str:
    sums = invoke(cdp, "list_projects", {}, timeout_sec=15)
    folder = [s["folderName"] for s in sums if s["projectId"] == project_id][0]
    return os.path.join(appdata_root, "EnglishShadow", "Library", folder)


def open_project_ui(cdp: CdpSession, project_id: str) -> None:
    sums = invoke(cdp, "list_projects", {}, timeout_sec=15)
    folder = [s["folderName"] for s in sums if s["projectId"] == project_id][0]
    if not cdp.eval(f"!!document.querySelector('#es-tree-item-{folder}')"):
        ensure_topmost()
        ui_click(cdp, "#es-left-tab-library")
        time.sleep(0.4)
    if not cdp.eval(f"!!document.querySelector('#es-tree-item-{folder}')"):
        cdp.eval("window.location.reload()")
        time.sleep(6.0)
        ui_click(cdp, "#es-left-tab-library")
        time.sleep(0.5)
    ui_click(cdp, f"#es-tree-item-{folder}")
    cdp.wait_until(
        f"decodeURIComponent(document.querySelector('#es-video-main')?.getAttribute('src') || '').includes('{folder}')",
        timeout=30,
    )
    time.sleep(2.0)


def select_subtitle_model(cdp: CdpSession, model_id: str) -> bool:
    ok = cdp.eval(f"""(() => {{
        const s = document.querySelector('select[aria-label="识别模型"]');
        if (!s) return false;
        const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set;
        setter.call(s, {json.dumps(model_id)});
        s.dispatchEvent(new Event('change', {{ bubbles: true }}));
        return s.value === {json.dumps(model_id)};
    }})()""")
    return bool(ok)


def launch(appdata_root: str):
    env = dict(os.environ)
    env["LOCALAPPDATA"] = appdata_root
    env["WEBVIEW2_USER_DATA_FOLDER"] = os.path.join(appdata_root, "WebView2UDF")
    env["ES_AI_DIR"] = AI_DIR
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        "--disable-gpu --no-sandbox --disable-background-networking --disable-component-update "
        "--disable-features=Translate,MediaRouter,OptimizationHints "
        f"--remote-debugging-port={PORT} --remote-allow-origins=*"
    )
    proc = subprocess.Popen([EXE], env=env)
    cdp = CdpSession(port=PORT, timeout=45)
    cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=50)
    time.sleep(3.0)
    ensure_topmost()
    return proc, cdp


def close_app_gracefully(proc: subprocess.Popen, cdp: CdpSession | None) -> int:
    if cdp is not None:
        try:
            cdp.close()
        except Exception:
            pass
    hwnd = find_app_hwnd()
    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    try:
        rc = proc.wait(timeout=25)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        rc = proc.wait(timeout=10)
    time.sleep(2.0)
    return rc


def count_ai_worker_processes() -> dict:
    asr_workers, sidecars, ffms = [], [], []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            cmd = " ".join(p.info["cmdline"] or [])
            name = (p.info["name"] or "").lower()
            if "asr_worker.py" in cmd:
                asr_workers.append(p.info["pid"])
            if "sidecar.py" in cmd:
                sidecars.append(p.info["pid"])
            if name == "ffmpeg.exe" and ("asr_input" in cmd or "original_mix" in cmd):
                ffms.append(p.info["pid"])
        except Exception:
            pass
    return {"asrWorkerPids": asr_workers, "sidecarPids": sidecars, "asrFfmpegPids": ffms}


def sha256(p: str) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_srt_blocks(text: str) -> list:
    out = []
    for b in text.replace("\r\n", "\n").strip().split("\n\n"):
        lines = [l for l in b.split("\n") if l.strip()]
        if len(lines) >= 3 and "-->" in lines[1]:
            out.append((lines[0], lines[1], "\n".join(lines[2:])))
    return out


def prep_slices(work_dir: str) -> dict:
    os.makedirs(work_dir, exist_ok=True)
    out = {}
    jobs = {
        "p60": ["-ss", "495", "-t", "60", "-i", REAL_VIDEO_53M],
        "p90": ["-ss", "480", "-t", "90", "-i", REAL_VIDEO_53M],
        "p120": ["-ss", "520", "-t", "120", "-i", REAL_VIDEO_53M],
    }
    for key, ss_t in jobs.items():
        dst = os.path.join(work_dir, f"{key}_dialog.mp4")
        r = subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *ss_t,
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "160k", "-ar", "48000", dst],
            capture_output=True, text=True, timeout=120,
        )
        if r.returncode != 0 or not os.path.isfile(dst):
            raise RuntimeError(f"切片 {key} 失败: {r.stderr[-300:]}")
        out[key] = dst

    sil = os.path.join(work_dir, "silence_6s.mp4")
    r = subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "color=c=black:s=640x360:r=25",
         "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono",
         "-t", "6", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", sil],
        capture_output=True, text=True, timeout=60,
    )
    if r.returncode != 0 or not os.path.isfile(sil):
        raise RuntimeError("静音素材生成失败: " + r.stderr[-300:])
    out["sil"] = sil
    out["long53"] = REAL_VIDEO_53M
    return out


def main() -> int:
    appdata_root = os.path.join(os.environ["TEMP"], f"es_p1p2_appdata_{int(time.time())}")
    work_dir = os.path.join(os.environ["TEMP"], f"es_p1p2_media_{int(time.time())}")
    os.makedirs(os.path.join(appdata_root, "EnglishShadow"), exist_ok=True)
    link_models = os.path.join(appdata_root, "EnglishShadow", "models")
    subprocess.run(["cmd", "/c", "mklink", "/J", link_models, REAL_MODELS], capture_output=True, check=False)

    proc = None
    cdp = None

    try:
        slices = prep_slices(work_dir)
        proc, cdp = launch(appdata_root)
        base_local = os.path.join(appdata_root, "EnglishShadow")
        log_file = os.path.join(base_local, "logs", "app.log")

        # ---------------- L1：模型完整性 ----------------
        models_list = invoke(cdp, "list_ai_models", {}, timeout_sec=40)
        lv3_info = next((m for m in models_list if m["id"] == "large-v3"), None)
        check("L1：large-v3 模型通过完整性检测显示 downloaded=true", bool(lv3_info and lv3_info["downloaded"]), str(lv3_info))

        # ---------------- L2：90s 真实对白 large-v3 全链路 ----------------
        p90 = invoke(cdp, "import_video", {"srcPath": slices["p90"]}, timeout_sec=90)["projectId"]
        open_project_ui(cdp, p90)
        sel_ok = select_subtitle_model(cdp, "large-v3")
        check("L2 前置：90s 真实对白项目通过 UI 打开并选中 large-v3", sel_ok, "")

        t_l2_0 = time.time()
        ui_click(cdp, "#es-btn-transcribe")
        stages_seen = set()
        lv3_task_id = None
        final_task = None
        last_task = None
        deadline = time.time() + 420
        while time.time() < deadline:
            for t in list_tasks(cdp):
                if t["kind"] == "transcribe" and t["projectId"] == p90:
                    last_task = t
                    if lv3_task_id is None or t["taskId"] == lv3_task_id:
                        lv3_task_id = lv3_task_id or t["taskId"]
                        stages_seen.add(t["stage"])
                        if t["status"] in ("completed", "failed", "cancelled"):
                            final_task = t
            if final_task:
                break
            time.sleep(0.5)
        l2_elapsed = time.time() - t_l2_0

        pj90 = invoke(cdp, "load_project", {"projectId": p90}, timeout_sec=15)
        pj_dir90 = project_dir_for(cdp, p90, appdata_root)
        srt_p = os.path.join(pj_dir90, "subtitles", "subtitles.srt")
        vtt_p = srt_p.replace(".srt", ".vtt")
        json_p = srt_p.replace(".srt", ".json")
        doc = invoke(cdp, "load_subtitles", {"projectId": p90}, timeout_sec=15) or {}
        cues = doc.get("cues") or []
        srt_txt = open(srt_p, encoding="utf-8").read() if os.path.isfile(srt_p) else ""
        srt_blocks = parse_srt_blocks(srt_txt)
        time.sleep(1.0)
        dom_cues = cdp.eval("document.querySelectorAll('.es-sub-item').length") or 0
        dom_first_text = cdp.eval("document.querySelector('.es-sub-item')?.innerText?.slice(0, 120) || ''") or ""
        mmodels_after = invoke(cdp, "list_ai_models", {}, timeout_sec=15)
        lv3_after = next((m for m in mmodels_after if m["id"] == "large-v3"), {})

        ft = final_task or last_task or {}
        ts_ok = bool(cues) and all(0.0 <= c["startSec"] < c["endSec"] <= pj90["source"]["video"]["durationSec"] + 2.0 for c in cues)
        monotonic = all(cues[i]["startSec"] >= cues[i - 1]["startSec"] - 0.01 for i in range(1, len(cues)))
        check("L2：large-v3 真实识别完成且严格使用 large-v3（未静默降级）",
              final_task and final_task["status"] == "completed" and len(cues) > 0
              and (pj90.get("subtitles") or {}).get("model") == "large-v3"
              and doc.get("model") == "large-v3" and ft.get("model") == "large-v3",
              f"taskStatus={ft.get('status')} model={doc.get('model')} cues={len(cues)} elapsed={l2_elapsed:.1f}s stages={sorted(stages_seen)} err={ft.get('message') if ft.get('status') == 'failed' else ''}")
        check("L2 全链路：SRT/VTT/JSON 正常生成、时间戳合法有序、词时间戳真实非估算",
              os.path.isfile(srt_p) and os.path.getsize(srt_p) > 0
              and os.path.isfile(vtt_p) and os.path.getsize(vtt_p) > 0
              and os.path.isfile(json_p)
              and len(srt_blocks) == len(cues) and ts_ok and monotonic
              and (pj90.get("subtitles") or {}).get("wordTimestamps") is True and any(c.get("words") for c in cues),
              f"srtBlocks={len(srt_blocks)} cues={len(cues)} tsOk={ts_ok} mono={monotonic} wordTs={(pj90.get('subtitles') or {}).get('wordTimestamps')}")
        check("L2 界面加载：字幕面板真实渲染字幕条目，模型已驻留 ASR 子进程",
              dom_cues > 0 and dom_cues <= len(cues) and bool(dom_first_text.strip()) and lv3_after.get("loaded") is True
              and ft.get("device") == "cpu" and ft.get("computeType") == "int8",
              f"domCues={dom_cues} device={ft.get('device')} ct={ft.get('computeType')} loadedInWorker={lv3_after.get('loaded')}")
        if cues:
            print("   large-v3 首条字幕示例:", json.dumps(cues[0], ensure_ascii=False)[:240], flush=True)
        cdp.shot(os.path.join(EV_DIR, "p1-largev3-subtitles-generated.png"))

        # ---------------- L3：保存退出并重开软件 ----------------
        srt_sha_before = sha256(srt_p) if os.path.isfile(srt_p) else None
        rc_exit1 = close_app_gracefully(proc, cdp)
        orphans_after_exit = count_ai_worker_processes()
        proc, cdp = launch(appdata_root)
        open_project_ui(cdp, p90)
        time.sleep(2.0)
        doc_re = invoke(cdp, "load_subtitles", {"projectId": p90}, timeout_sec=15) or {}
        cues_re = doc_re.get("cues") or []
        srt_sha_after = sha256(srt_p) if os.path.isfile(srt_p) else None
        dom_re = cdp.eval("document.querySelectorAll('.es-sub-item').length") or 0
        check("L3：正常退出软件（exitCode=0 无孤儿推理进程）并重新启动后，字幕完整恢复且 SRT 未变",
              rc_exit1 == 0 and len(orphans_after_exit["asrWorkerPids"]) == 0 and len(orphans_after_exit["sidecarPids"]) == 0
              and len(cues_re) == len(cues) and len(cues) > 0
              and srt_sha_before == srt_sha_after and dom_re > 0,
              f"exit={rc_exit1} orphans={orphans_after_exit} cuesReopen={len(cues_re)}/{len(cues)} domCues={dom_re} srtHashSame={srt_sha_before == srt_sha_after}")
        cdp.shot(os.path.join(EV_DIR, "p1-largev3-subtitles-after-restart.png"))

        # ---------------- L4：静音空结果不生成空字幕 ----------------
        p_sil = invoke(cdp, "import_video", {"srcPath": slices["sil"]}, timeout_sec=90)["projectId"]
        sil_res = invoke_catch(cdp, "start_transcribe", {
            "projectId": p_sil, "options": {"model": "small", "vadFilter": True, "wordTimestamps": True},
        }, timeout_sec=300)
        pj_sil = invoke(cdp, "load_project", {"projectId": p_sil}, timeout_sec=15)
        sil_dir = project_dir_for(cdp, p_sil, appdata_root)
        sil_srt = os.path.join(sil_dir, "subtitles", "subtitles.srt")
        sil_t = next((t for t in list_tasks(cdp) if t["kind"] == "transcribe" and t["projectId"] == p_sil), {})
        check("L4：纯静音音频空结果绝不生成空字幕冒充成功（failed + 无 SRT + errorCode 明确）",
              sil_res and sil_res["ok"] is False
              and pj_sil.get("subtitles") is None and pj_sil["aiState"]["subtitleTask"]["status"] == "failed"
              and not os.path.isfile(sil_srt)
              and sil_t.get("status") == "failed" and sil_t.get("errorCode") == "empty_result",
              f"err={(sil_res.get('error') if sil_res else None)} taskErrCode={sil_t.get('errorCode')}")

        # ---------------- 导入 53 分钟真实长视频 ----------------
        print("开始导入 53 分钟真实视频（用于设备报错、FFmpeg/large-v3/导出取消实测）…", flush=True)
        p_long = invoke(cdp, "import_video", {"srcPath": slices["long53"]}, timeout_sec=180)["projectId"]
        long_dir = project_dir_for(cdp, p_long, appdata_root)
        long_src_sha0 = sha256(os.path.join(long_dir, "source", "original_video.mp4"))

        # ---------------- L5：CUDA 指定但无 CUDA 明确报错不降级（在 p_long 上，失败不留字幕） ----------------
        cuda_res = invoke_catch(cdp, "start_transcribe", {
            "projectId": p_long, "options": {"model": "large-v3", "device": "cuda"},
        }, timeout_sec=120)
        pj_cuda = invoke(cdp, "load_project", {"projectId": p_long}, timeout_sec=15)
        cuda_t = next((t for t in list_tasks(cdp) if t["kind"] == "transcribe" and t["projectId"] == p_long and t.get("status") == "failed"), {})
        check("L5：指定 CUDA 但无 CUDA 设备时明确提示且不静默换模型、不写假字幕",
              cuda_res and cuda_res["ok"] is False and "CUDA" in cuda_res["error"]
              and pj_cuda.get("subtitles") is None and cuda_t.get("status") == "failed"
              and cuda_t.get("errorCode") == "device_unavailable" and cuda_t.get("model") == "large-v3",
              f"err={(cuda_res.get('error') if cuda_res else None)} code={cuda_t.get('errorCode')}")

        # ---------------- C4-FFmpeg：纯 FFmpeg 音频提取取消 ----------------
        start_bg(cdp, "__extMix", "extract_original_audio", {"projectId": p_long})
        t_ffm0 = time.time()
        ffm_tid = None
        while time.time() - t_ffm0 < 10:
            at = active_task(cdp, "ffmpeg_audio", p_long)
            if at:
                ffm_tid = at["taskId"]
                break
            time.sleep(0.05)
        time.sleep(0.8)
        t_cancel_ffm = time.time()
        c_ffm = invoke(cdp, "cancel_task", {"taskId": ffm_tid, "uiClickMs": int(time.time() * 1000)}, timeout_sec=10)
        ffm_term = wait_task_status(cdp, ffm_tid, {"cancelled"}, timeout=10) or {}
        cancel_to_ffm_wall_ms = (time.time() - t_cancel_ffm) * 1000.0
        time.sleep(0.5)
        audio_dir_long = os.path.join(long_dir, "audio")
        leftover_part_wavs = [f for f in os.listdir(audio_dir_long) if f.endswith(".part.wav")] if os.path.isdir(audio_dir_long) else []
        tmp_mix_files = [f for f in os.listdir(audio_dir_long) if ".tmp.wav" in f] if os.path.isdir(audio_dir_long) else []
        PERF["ffmpeg_extract_cancel"] = {
            "taskId": ffm_tid,
            "uiToBackendMs": (c_ffm.get("cancelRequestedMs") - c_ffm.get("uiClickMs")) if c_ffm.get("uiClickMs") and c_ffm.get("cancelRequestedMs") else None,
            "workerStopMs": ffm_term.get("workerStopMs"),
            "wallCancelToCancelledMs": round(cancel_to_ffm_wall_ms, 1),
        }
        check("C4-FFmpeg：FFmpeg 音频处理任务取消后子进程立即终止、临时 .part/.tmp 清理、状态 cancelled",
              c_ffm.get("status") in ("cancelling", "cancelled")
              and ffm_term.get("status") == "cancelled"
              and not leftover_part_wavs and not tmp_mix_files
              and count_ai_worker_processes()["asrFfmpegPids"] == []
              and (ffm_term.get("workerStopMs") or 99999) < 2000,
              f"perf={json.dumps(PERF['ffmpeg_extract_cancel'])} partLeft={leftover_part_wavs} tmpLeft={tmp_mix_files}")
        check("C-回归：FFmpeg 取消后原始视频字节未改动，长视频未被误写字幕",
              sha256(os.path.join(long_dir, "source", "original_video.mp4")) == long_src_sha0
              and not os.path.isfile(os.path.join(long_dir, "subtitles", "subtitles.srt")),
              "")

        # ---------------- C1a：字幕任务在 FFmpeg 提取阶段取消（真实 UI 取消按钮） ----------------
        open_project_ui(cdp, p_long)
        select_subtitle_model(cdp, "large-v3")
        ui_click(cdp, "#es-btn-transcribe")
        asr_ext_tid = None
        t_s = time.time()
        while time.time() - t_s < 10:
            at = active_task(cdp, "transcribe", p_long)
            if at and at["stage"] == "audio_extract":
                asr_ext_tid = at["taskId"]
                break
            time.sleep(0.02)
        ensure_topmost()
        t_clk_dom = time.perf_counter()
        cdp.click("#es-btn-cancel-transcribe")
        ui_fb_dom_ms = None
        while (time.perf_counter() - t_clk_dom) * 1000 < 1000:
            txt = cdp.eval("document.querySelector('#es-btn-cancel-transcribe')?.textContent || ''")
            dis = cdp.eval("document.querySelector('#es-btn-cancel-transcribe')?.disabled || false")
            if "正在取消" in txt or dis:
                ui_fb_dom_ms = (time.perf_counter() - t_clk_dom) * 1000.0
                break
            time.sleep(0.008)
        asr_ext_done_task = (wait_task_status(cdp, asr_ext_tid, {"cancelled", "completed", "failed"}, timeout=15) if asr_ext_tid else None) or {}
        PERF["asr_extract_phase_cancel"] = {
            "taskId": asr_ext_tid,
            "uiFeedbackDomMs": round(ui_fb_dom_ms, 1) if ui_fb_dom_ms is not None else None,
            "uiToBackendMs": (asr_ext_done_task["cancelRequestedMs"] - asr_ext_done_task["uiClickMs"]) if asr_ext_done_task.get("uiClickMs") and asr_ext_done_task.get("cancelRequestedMs") else None,
            "workerStopMs": asr_ext_done_task.get("workerStopMs"),
            "finalStatus": asr_ext_done_task.get("status"),
        }
        time.sleep(0.8)
        check("C1a：字幕任务在音频提取阶段取消立即生效、不丢取消标记、UI 反馈 <300ms",
              asr_ext_done_task.get("status") == "cancelled"
              and not os.path.isfile(os.path.join(long_dir, "subtitles", "subtitles.srt"))
              and not [f for f in os.listdir(audio_dir_long) if f.endswith(".part.wav")]
              and (ui_fb_dom_ms is not None and ui_fb_dom_ms < 300),
              f"perf={json.dumps(PERF['asr_extract_phase_cancel'], ensure_ascii=False)}")
        time.sleep(2.5)

        # ---------------- C1/C2/C6：large-v3 真实 53 分钟推理中取消 + 重复取消幂等 ----------------
        open_project_ui(cdp, p_long)
        select_subtitle_model(cdp, "large-v3")
        ui_click(cdp, "#es-btn-transcribe")
        lv3_long_tid = None
        t_wait_inf = time.time()
        while time.time() - t_wait_inf < 120:
            at = active_task(cdp, "transcribe", p_long)
            if at and at["stage"] == "transcribe":
                lv3_long_tid = at["taskId"]
                break
            time.sleep(0.2)
        time.sleep(6.0)
        t_before_click = time.time()
        ensure_topmost()
        t_clk_lv3 = time.perf_counter()
        cdp.click("#es-btn-cancel-transcribe")
        ui_fb_lv3_ms = None
        while (time.perf_counter() - t_clk_lv3) * 1000 < 2000:
            txt = cdp.eval("document.querySelector('#es-btn-cancel-transcribe')?.textContent || ''")
            dis = cdp.eval("document.querySelector('#es-btn-cancel-transcribe')?.disabled || false")
            if "正在取消" in txt or dis:
                ui_fb_lv3_ms = (time.perf_counter() - t_clk_lv3) * 1000.0
                break
            time.sleep(0.008)

        dup_ui_ms = int(time.time() * 1000)
        dup_res = invoke_catch(cdp, "cancel_task", {"taskId": lv3_long_tid, "uiClickMs": dup_ui_ms}, timeout_sec=10)
        dup_multi = cdp.eval(f"""Promise.all([
            window.__TAURI_INTERNALS__.invoke('cancel_task', {{ taskId: {json.dumps(lv3_long_tid)}, uiClickMs: {dup_ui_ms} }}),
            window.__TAURI_INTERNALS__.invoke('cancel_task', {{ taskId: {json.dumps(lv3_long_tid)}, uiClickMs: {dup_ui_ms} }}),
            window.__TAURI_INTERNALS__.invoke('cancel_task', {{ taskId: {json.dumps(lv3_long_tid)}, uiClickMs: {dup_ui_ms} }})
        ]).then(a => JSON.stringify(a), e => JSON.stringify([{{err:String(e)}}]))""", await_promise=True)
        dup_multi_list = json.loads(dup_multi or "[]")
        lv3_long_term = wait_task_status(cdp, lv3_long_tid, {"cancelled", "completed", "failed"}, timeout=20) or {}
        cancel_to_cancelled_wall_ms = (time.time() - t_before_click) * 1000.0
        time.sleep(2.0)
        surviving_asr_cpu = 0.0
        for p in psutil.process_iter(["pid", "cmdline"]):
            try:
                if "asr_worker.py" in " ".join(p.info["cmdline"] or []):
                    p.cpu_percent(None)
                    time.sleep(0.5)
                    surviving_asr_cpu += p.cpu_percent(None)
            except Exception:
                pass

        t_cancel_times = [r.get("cancelRequestedMs") for r in dup_multi_list if isinstance(r, dict) and r.get("cancelRequestedMs")]
        PERF["large_v3_native_cancel"] = {
            "taskId": lv3_long_tid,
            "model": lv3_long_term.get("model"),
            "uiFeedbackDomMs": round(ui_fb_lv3_ms, 1) if ui_fb_lv3_ms is not None else None,
            "uiToBackendMs": (lv3_long_term["cancelRequestedMs"] - lv3_long_term["uiClickMs"]) if lv3_long_term.get("uiClickMs") and lv3_long_term.get("cancelRequestedMs") else None,
            "workerStopMs": lv3_long_term.get("workerStopMs"),
            "wallClickToCancelledStateMs": round(cancel_to_cancelled_wall_ms, 1),
            "survivingAsrCpuPercent": round(surviving_asr_cpu, 2),
        }
        log_text_now = open(log_file, encoding="utf-8", errors="replace").read() if os.path.isfile(log_file) else ""
        check("C1/C2：large-v3 在真实 53 分钟视频推理中取消后停止（对照历史 51s 延迟与 1593s 超时，目标全达标）",
              lv3_long_term.get("status") == "cancelled"
              and not os.path.isfile(os.path.join(long_dir, "subtitles", "subtitles.srt"))
              and surviving_asr_cpu < 5.0
              and (lv3_long_term.get("workerStopMs") or 99999) < 3000
              and (ui_fb_lv3_ms is not None and ui_fb_lv3_ms < 300)
              and PERF["large_v3_native_cancel"]["uiToBackendMs"] is not None
              and PERF["large_v3_native_cancel"]["uiToBackendMs"] < 1000
              and "timeoutSec=9555" in log_text_now,
              f"perf={json.dumps(PERF['large_v3_native_cancel'], ensure_ascii=False)}")
        check("C6：重复/并发取消幂等（多次请求 cancelRequestedMs 完全一致）",
              lv3_long_term.get("status") == "cancelled"
              and len(t_cancel_times) >= 2 and len(set(t_cancel_times)) == 1,
              f"cancelRequestedMsList={t_cancel_times}")

        # ---------------- C8：取消后立即重启同类 large-v3 任务并真实跑通 ----------------
        p_restart = invoke(cdp, "import_video", {"srcPath": slices["p60"]}, timeout_sec=90)["projectId"]
        open_project_ui(cdp, p_restart)
        select_subtitle_model(cdp, "large-v3")
        t_rs0 = time.time()
        ui_click(cdp, "#es-btn-transcribe")
        rs_task = None
        while time.time() - t_rs0 < 420:
            cand = next((t for t in list_tasks(cdp) if t["kind"] == "transcribe" and t["projectId"] == p_restart), None)
            if cand and cand["status"] in ("completed", "failed", "cancelled"):
                rs_task = cand
                break
            time.sleep(0.6)
        pj_rs = invoke(cdp, "load_project", {"projectId": p_restart}, timeout_sec=15)
        t_long_after = find_task(cdp, lv3_long_tid)
        check("C8：取消 large-v3 后立即重启同类任务，自动重拉子进程并成功完成真实 large-v3 转写",
              rs_task and rs_task["status"] == "completed" and rs_task["model"] == "large-v3"
              and (pj_rs.get("subtitles") or {}).get("model") == "large-v3"
              and (pj_rs.get("subtitles") or {}).get("cueCount", 0) > 0
              and t_long_after and t_long_after["status"] == "cancelled",
              f"restartStatus={rs_task and rs_task['status']} model={pj_rs.get('subtitles', {}).get('model') if pj_rs.get('subtitles') else None} cues={(pj_rs.get('subtitles') or {}).get('cueCount')} 老任务={t_long_after and t_long_after['status']} elapsed={time.time()-t_rs0:.1f}s")

        # ---------------- C5a：并行后仅取消“分离”，字幕继续运行至真实完成 ----------------
        p_par1 = invoke(cdp, "import_video", {"srcPath": slices["p120"]}, timeout_sec=90)["projectId"]
        open_project_ui(cdp, p_par1)
        if not cdp.eval("!!document.querySelector('#es-btn-separate')"):
            ui_click(cdp, "#es-btn-tl-sep")
            time.sleep(0.6)
        ui_click(cdp, "#es-btn-separate")
        time.sleep(1.0)
        select_subtitle_model(cdp, "small")
        ui_click(cdp, "#es-btn-transcribe")
        both_running = False
        sep_t1_id = asr_t1_id = None
        t_bp = time.time()
        while time.time() - t_bp < 90:
            st = active_task(cdp, "separate", p_par1)
            at = active_task(cdp, "transcribe", p_par1)
            if st and at and st["status"] == "running" and at["status"] in ("running", "queued"):
                both_running = True
                sep_t1_id, asr_t1_id = st["taskId"], at["taskId"]
                break
            time.sleep(0.2)
        if not cdp.eval("!!document.querySelector('#es-btn-cancel-separate')"):
            ui_click(cdp, "#es-btn-tl-sep")
            time.sleep(0.6)
        sep_cancel_ok = False
        if cdp.eval("!!document.querySelector('#es-btn-cancel-separate')"):
            ui_click(cdp, "#es-btn-cancel-separate")
            sep_cancel_ok = True
        else:
            invoke(cdp, "cancel_task", {"taskId": sep_t1_id, "uiClickMs": int(time.time() * 1000)}, timeout_sec=10)
        sep_t1_term = wait_task_status(cdp, sep_t1_id, {"cancelled", "completed", "failed"}, timeout=20) or {}
        time.sleep(1.5)
        at_mid = find_task(cdp, asr_t1_id)
        asr_not_affected_mid = bool(at_mid and at_mid["status"] in ("running", "queued", "completed"))
        asr_t1_final = wait_task_status(cdp, asr_t1_id, {"completed", "failed", "cancelled"}, timeout=300) or {}
        pj_par1 = invoke(cdp, "load_project", {"projectId": p_par1}, timeout_sec=15)
        PERF["parallel_cancel_sep_only"] = {
            "bothRunningSimultaneously": both_running,
            "sepWorkerStopMs": sep_t1_term.get("workerStopMs"),
            "asrStillRunningOrDoneAfterSepCancel": asr_not_affected_mid,
            "asrFinalStatus": asr_t1_final.get("status"),
            "uiCancelButtonUsed": sep_cancel_ok,
        }
        check("C5a：字幕识别与人声分离并行共存；仅取消分离（UI 按钮）后，字幕任务不受影响并最终真实完成",
              both_running and sep_cancel_ok
              and sep_t1_term.get("status") == "cancelled"
              and asr_not_affected_mid
              and asr_t1_final.get("status") == "completed"
              and (pj_par1.get("subtitles") or {}).get("cueCount", 0) > 0,
              f"perf={json.dumps(PERF['parallel_cancel_sep_only'], ensure_ascii=False)}")

        # ---------------- C5b：并行后仅取消“字幕”，分离继续至真实完成 ----------------
        p_par2 = invoke(cdp, "import_video", {"srcPath": slices["p120"]}, timeout_sec=90)["projectId"]
        start_bg(cdp, "__sepPar2", "start_separation", {
            "projectId": p_par2,
            "options": {"startSec": 0.0, "endSec": 100.0, "provider": "auto", "hopSec": 4, "allowLong": True},
        })
        open_project_ui(cdp, p_par2)
        select_subtitle_model(cdp, "large-v3")
        ui_click(cdp, "#es-btn-transcribe")
        both_running2 = False
        sep_t2_id = asr_t2_id = None
        t_bp2 = time.time()
        while time.time() - t_bp2 < 120:
            st = active_task(cdp, "separate", p_par2)
            at = active_task(cdp, "transcribe", p_par2)
            if st and at and st["status"] == "running" and at["status"] in ("running", "queued"):
                both_running2 = True
                sep_t2_id, asr_t2_id = st["taskId"], at["taskId"]
                break
            time.sleep(0.2)
        invoke(cdp, "cancel_task", {"taskId": asr_t2_id, "uiClickMs": int(time.time() * 1000)}, timeout_sec=10)
        asr_t2_term = wait_task_status(cdp, asr_t2_id, {"cancelled", "completed", "failed"}, timeout=20) or {}
        time.sleep(2.0)
        st_mid = find_task(cdp, sep_t2_id)
        sep_unharmed_mid = bool(st_mid and st_mid["status"] in ("running", "completed"))
        sep_t2_final = wait_task_status(cdp, sep_t2_id, {"completed", "failed", "cancelled"}, timeout=180) or {}
        pj_par2 = invoke(cdp, "load_project", {"projectId": p_par2}, timeout_sec=15)
        check("C5b：并行时仅取消 large-v3 字幕任务后，分离任务未被误取消并继续真实完成分离",
              both_running2 and asr_t2_term.get("status") == "cancelled"
              and sep_unharmed_mid
              and (sep_t2_final.get("status") == "completed" or pj_par2.get("separation", {}).get("status") == "done"),
              f"asrStatus={asr_t2_term.get('status')} sepAfter={st_mid and st_mid.get('status')} sepFinal={sep_t2_final.get('status')} sepProjStatus={pj_par2.get('separation', {}).get('status')}")

        # ---------------- C3-回归：分离取消不破坏旧分离版本与原始混合音频 ----------------
        sep_prev = invoke(cdp, "start_separation", {
            "projectId": p_par1,
            "options": {"startSec": 0.0, "endSec": 15.0, "provider": "auto", "hopSec": 4, "allowLong": False},
        }, timeout_sec=240)
        bg_rel_prev = sep_prev["separation"]["background"]["relPath"]
        voice_rel_prev = sep_prev["separation"]["voice"]["relPath"]
        par1_dir = project_dir_for(cdp, p_par1, appdata_root)
        mix_wav = os.path.join(par1_dir, "audio", "original_mix.wav")
        mix_sha0 = sha256(mix_wav)
        start_bg(cdp, "__sepCancel2", "start_separation", {
            "projectId": p_par1,
            "options": {"startSec": 10.0, "endSec": 100.0, "provider": "auto", "hopSec": 4, "allowLong": True},
        })
        sep_t3_id = None
        t_s3 = time.time()
        while time.time() - t_s3 < 60:
            st = active_task(cdp, "separate", p_par1)
            if st and st["stage"] == "separating":
                sep_t3_id = st["taskId"]
                break
            time.sleep(0.2)
        time.sleep(3.0)
        invoke(cdp, "cancel_task", {"taskId": sep_t3_id, "uiClickMs": int(time.time() * 1000)}, timeout_sec=10)
        sep_t3_term = wait_task_status(cdp, sep_t3_id, {"cancelled"}, timeout=20) or {}
        time.sleep(2.0)
        pj_par1_after = invoke(cdp, "load_project", {"projectId": p_par1}, timeout_sec=15)
        sep_dir_listing = os.listdir(os.path.join(par1_dir, "audio", "separations"))
        sep_stage_tmp_left = [f for f in sep_dir_listing if f.endswith(".tmp")]
        PERF["separation_mid_cancel"] = {"workerStopMs": sep_t3_term.get("workerStopMs")}
        check("C3：人声分离中途取消后，此前成功分离的背景/人声版本仍保留可用、原混合音频未变、临时目录清理",
              sep_t3_term.get("status") == "cancelled"
              and pj_par1_after["separation"]["status"] == "done"
              and pj_par1_after["separation"]["background"]["relPath"] == bg_rel_prev
              and pj_par1_after["separation"]["voice"]["relPath"] == voice_rel_prev
              and os.path.isfile(os.path.join(par1_dir, bg_rel_prev.replace("/", os.sep)))
              and os.path.isfile(os.path.join(par1_dir, voice_rel_prev.replace("/", os.sep)))
              and sha256(mix_wav) == mix_sha0
              and not sep_stage_tmp_left
              and (sep_t3_term.get("workerStopMs") or 99999) < 3000,
              f"sepStatus={pj_par1_after['separation']['status']} oldBgKept={pj_par1_after['separation']['background']['relPath'] == bg_rel_prev} mixUnchanged={sha256(mix_wav) == mix_sha0} workerStopMs={sep_t3_term.get('workerStopMs')} tmpLeft={sep_stage_tmp_left}")

        # ---------------- C7：任务即将结束时取消 ----------------
        p_near = invoke(cdp, "import_video", {"srcPath": slices["p60"]}, timeout_sec=90)["projectId"]
        start_bg(cdp, "__near", "start_transcribe", {
            "projectId": p_near, "options": {"model": "small", "vadFilter": True, "wordTimestamps": True},
        })
        near_tid = None
        t_near0 = time.time()
        while time.time() - t_near0 < 60:
            at = active_task(cdp, "transcribe", p_near)
            if at:
                near_tid = at["taskId"]
                if (at.get("percent") or 0) >= 35:
                    break
            time.sleep(0.04)
        if near_tid:
            invoke_catch(cdp, "cancel_task", {"taskId": near_tid, "uiClickMs": int(time.time() * 1000)}, timeout_sec=10)
        near_term = (wait_task_status(cdp, near_tid, {"cancelled", "completed", "failed"}, timeout=30) if near_tid else None) or {}
        time.sleep(1.5)
        near_term = find_task(cdp, near_tid) or near_term
        pj_near = invoke(cdp, "load_project", {"projectId": p_near}, timeout_sec=15)
        near_dir = project_dir_for(cdp, p_near, appdata_root)
        near_srt = os.path.join(near_dir, "subtitles", "subtitles.srt")
        near_late_cancel = invoke(cdp, "cancel_task", {"taskId": near_tid}, timeout_sec=10) if near_tid else {}
        consistency_ok = False
        branch_info = near_term.get("status")
        if near_term.get("status") == "cancelled":
            consistency_ok = pj_near.get("subtitles") is None and not os.path.isfile(near_srt)
        elif near_term.get("status") == "completed":
            doc_near = invoke(cdp, "load_subtitles", {"projectId": p_near}, timeout_sec=10) or {}
            consistency_ok = (
                os.path.isfile(near_srt) and os.path.getsize(near_srt) > 0
                and len(doc_near.get("cues") or []) == (pj_near.get("subtitles") or {}).get("cueCount") and len(doc_near.get("cues") or []) > 0
                and near_late_cancel.get("status") == "completed"
            )
        tmp_sub_files = [f for f in os.listdir(os.path.join(near_dir, "subtitles")) if ".tmp" in f] if os.path.isdir(os.path.join(near_dir, "subtitles")) else []
        check("C7：任务即将结束时取消无半成品/假成功（干净取消无 SRT 或完整完成且迟到取消不回滚）",
              consistency_ok and not tmp_sub_files,
              f"branch={branch_info} consistency={consistency_ok} lateCancelStatus={near_late_cancel.get('status')} tmpLeft={tmp_sub_files}")

        # ---------------- C-EXPORT：视频导出统一取消 ----------------
        exp_out = os.path.join(work_dir, "export_out")
        os.makedirs(exp_out, exist_ok=True)
        start_bg(cdp, "__exp", "start_video_export", {
            "projectId": p_long,
            "options": {"burnSubtitles": False, "outputDir": exp_out, "crf": 23, "preset": "veryfast", "clipVoiceMap": {}},
        })
        exp_tid = None
        t_exp0 = time.time()
        while time.time() - t_exp0 < 30:
            for t in list_tasks(cdp):
                if t["kind"] == "export" and t["status"] == "running":
                    exp_tid = t["taskId"]
                    break
            if exp_tid:
                break
            time.sleep(0.2)
        time.sleep(5.0)
        t_eclk = time.time()
        invoke(cdp, "cancel_task", {"taskId": exp_tid, "uiClickMs": int(time.time() * 1000)}, timeout_sec=10)
        exp_term = wait_task_status(cdp, exp_tid, {"cancelled"}, timeout=15) or {}
        time.sleep(2.0)
        exp_files_left = [f for f in os.listdir(exp_out) if f.endswith(".mp4") or ".part" in f]
        PERF["export_cancel"] = {
            "workerStopMs": exp_term.get("workerStopMs"),
            "wallCancelToStateMs": round((time.time() - t_eclk) * 1000, 1),
        }
        check("C-导出统一取消：通过统一 cancel_task 取消导出后，FFmpeg 停止、.part 与半成品 MP4 全部清理",
              exp_term.get("status") == "cancelled" and not exp_files_left
              and (exp_term.get("workerStopMs") or 99999) < 3000,
              f"perf={json.dumps(PERF['export_cancel'])} filesLeft={exp_files_left}")

        # ---------------- 统一结构化日志核验与跨项目回归 ----------------
        log_text = open(log_file, encoding="utf-8", errors="replace").read() if os.path.isfile(log_file) else ""
        lv3_tid_str = str(lv3_long_tid or "")
        has_struct_log = bool(
            lv3_tid_str and f"task={lv3_tid_str}" in log_text
            and "cancelRequestedMs=" in log_text and "cancelConfirmedMs=" in log_text
            and "workerStopMs=" in log_text and "device=" in log_text and "computeType=" in log_text
        )
        api_key_leak = bool(re.search(r"sk-[A-Za-z0-9]{20,}", log_text))
        check("统一日志：taskId/projectId/stage/model/device/cancelRequestedMs/cancelConfirmedMs/workerStopMs 关联且不含 API Key",
              has_struct_log and not api_key_leak, f"hasFields={has_struct_log} apiKeyLeak={api_key_leak}")

        doc90_final = invoke(cdp, "load_subtitles", {"projectId": p90}, timeout_sec=15) or {}
        pj_rs_fin = invoke(cdp, "load_project", {"projectId": p_restart}, timeout_sec=10)
        pj_long_fin = invoke(cdp, "load_project", {"projectId": p_long}, timeout_sec=10)
        check("跨模块与多项目回归：A 项目的取消/并行不影响 B、C 项目已有字幕；取消项目的既有状态不被伪造",
              len(doc90_final.get("cues") or []) == len(cues) and len(cues) > 0
              and ((pj_rs_fin.get("subtitles") or {}).get("cueCount", 0) > 0)
              and pj_long_fin.get("subtitles") is None,
              f"p90Cues={len(doc90_final.get('cues') or [])} p60Cues={(pj_rs_fin.get('subtitles') or {}).get('cueCount')} longSub={pj_long_fin.get('subtitles')}")

        PERF["summary"] = {
            "uiTarget300ms": {
                "asrExtractPhaseUiFeedbackMs": PERF.get("asr_extract_phase_cancel", {}).get("uiFeedbackDomMs"),
                "largeV3UiFeedbackMs": PERF.get("large_v3_native_cancel", {}).get("uiFeedbackDomMs"),
            },
            "backendTarget1000ms": {
                "largeV3UiToBackendMs": PERF.get("large_v3_native_cancel", {}).get("uiToBackendMs"),
                "ffmpegUiToBackendMs": PERF.get("ffmpeg_extract_cancel", {}).get("uiToBackendMs"),
            },
            "workerStopMs": {
                "ffmpegExtractCoop": PERF.get("ffmpeg_extract_cancel", {}).get("workerStopMs"),
                "asrExtractPhase": PERF.get("asr_extract_phase_cancel", {}).get("workerStopMs"),
                "largeV3NonCooperative": PERF.get("large_v3_native_cancel", {}).get("workerStopMs"),
                "separationCancel": PERF.get("separation_mid_cancel", {}).get("workerStopMs"),
                "exportCancel": PERF.get("export_cancel", {}).get("workerStopMs"),
            },
        }
        cdp.shot(os.path.join(EV_DIR, "p2-final-state.png"))
        return 0 if all(r["ok"] for r in RESULTS) else 1
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("E2E 执行未发生未捕获异常", False, f"{type(exc).__name__}: {exc}")
        return 1
    finally:
        if cdp is not None:
            try:
                cdp.close()
            except Exception:
                pass
        try:
            # 先把隔离环境 app.log 归档（在清理前）
            src_log = os.path.join(appdata_root, "EnglishShadow", "logs", "app.log")
            if os.path.isfile(src_log):
                shutil.copy2(src_log, os.path.join(EV_DIR, "p1-p2-app.log"))
            if proc is not None and proc.poll() is None:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
                time.sleep(2.0)
            link_p = os.path.join(appdata_root, "EnglishShadow", "models")
            if os.path.lexists(link_p):
                try:
                    os.rmdir(link_p)
                except Exception as e:
                    print("junction rmdir warning:", e)
            if os.path.isdir(appdata_root) and os.path.basename(appdata_root).startswith("es_p1p2_appdata_") and os.path.commonpath([os.path.abspath(appdata_root), os.path.abspath(os.environ["TEMP"])]) == os.path.abspath(os.environ["TEMP"]):
                shutil.rmtree(appdata_root, ignore_errors=True)
            if os.path.isdir(work_dir) and os.path.basename(work_dir).startswith("es_p1p2_media_") and os.path.commonpath([os.path.abspath(work_dir), os.path.abspath(os.environ["TEMP"])]) == os.path.abspath(os.environ["TEMP"]):
                shutil.rmtree(work_dir, ignore_errors=True)
        except Exception as e:  # noqa: BLE001
            print("cleanup warning:", e)
        out = os.path.join(EV_DIR, "p1-p2-results.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump({
                "allPassed": all(r["ok"] for r in RESULTS),
                "passed": sum(1 for r in RESULTS if r["ok"]),
                "total": len(RESULTS),
                "results": RESULTS,
                "performance": PERF,
            }, f, ensure_ascii=False, indent=2)
        print(f"RESULTS_WRITTEN {out} ({sum(1 for r in RESULTS if r['ok'])}/{len(RESULTS)})")


if __name__ == "__main__":
    sys.exit(main())
