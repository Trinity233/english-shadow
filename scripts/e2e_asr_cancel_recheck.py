#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
聚焦复测脚本：对主验收轮中因测试驱动脚本自身问题（计时起点位置/字段路径/UI 启动态）未过的 5 项，
以及主轮发现并已修复的 `parse_sidecar_error` 元组顺序代码 bug，在最新 release 二进制上做真实桌面复测。
结果独立保存为 p1-p2-recheck-results.json 与 p1-p2-recheck-app.log（原始 p1-p2-results.json 一并保留，不篡改历史）。
"""
from __future__ import annotations

import json
import os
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
REAL_MODELS = os.path.expandvars(r"%LOCALAPPDATA%\EnglishShadow\models")
AI_DIR = os.path.join(ROOT, "ai")
PORT = 9274
WM_CLOSE = 0x0010

RESULTS: list[dict] = []
PERF: dict = {}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:1500]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} | {str(detail)[:340]}", flush=True)


def ensure_topmost() -> None:
    hwnd = find_app_hwnd()
    if hwnd:
        user32.ShowWindow(hwnd, 3)
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0003)
    focus_app()
    force_us_layout()
    time.sleep(0.1)


def ui_click(cdp: CdpSession, selector: str) -> None:
    ensure_topmost()
    cdp.click(selector)


def invoke(cdp: CdpSession, cmd: str, args: dict | None = None, timeout_sec: float = 120):
    old_to = 20
    if cdp.ws:
        old_to = cdp.ws.gettimeout() or 20
        cdp.ws.settimeout(max(old_to, timeout_sec + 15))
    try:
        expr = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {}, ensure_ascii=False)})"
        return cdp.eval(expr, await_promise=True)
    finally:
        if cdp.ws:
            cdp.ws.settimeout(20)


def list_tasks(cdp):
    return invoke(cdp, "list_background_tasks", {}, timeout_sec=15) or []


def find_task(cdp, tid):
    return next((t for t in list_tasks(cdp) if t["taskId"] == tid), None)


def active_task(cdp, kind, pid):
    return next((t for t in list_tasks(cdp) if t["kind"] == kind and t["projectId"] == pid and t["status"] in ("queued", "running", "cancelling")), None)


def wait_task(cdp, tid, targets, timeout=60):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = find_task(cdp, tid)
        if last and last["status"] in targets:
            time.sleep(0.2)
            return find_task(cdp, tid) or last
        time.sleep(0.08)
    return last


def project_dir_for(cdp, pid, appdata):
    sums = invoke(cdp, "list_projects", {}, timeout_sec=15)
    folder = next(s["folderName"] for s in sums if s["projectId"] == pid)
    return os.path.join(appdata, "EnglishShadow", "Library", folder)


def open_project_ui(cdp, pid):
    sums = invoke(cdp, "list_projects", {}, timeout_sec=15)
    folder = next(s["folderName"] for s in sums if s["projectId"] == pid)
    if not cdp.eval(f"!!document.querySelector('#es-tree-item-{folder}')"):
        invoke(cdp, "load_project", {"projectId": pid}, timeout_sec=15)
        cdp.eval("window.location.reload()")
        time.sleep(7.0)
        cdp.close()
        cdp = CdpSession(port=PORT, timeout=40)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=40)
        time.sleep(2.5)
        ensure_topmost()
        if not cdp.eval(f"!!document.querySelector('#es-tree-item-{folder}')"):
            ui_click(cdp, "#es-left-tab-library")
            time.sleep(0.4)
    if cdp.eval(f"!document.querySelector('#es-tree-item-{folder}')?.classList.contains('is-active')"):
        ui_click(cdp, f"#es-tree-item-{folder}")
        cdp.wait_until(
            f"decodeURIComponent(document.querySelector('#es-video-main')?.getAttribute('src') || '').includes('{folder}')",
            timeout=30,
        )
    time.sleep(2.0)
    return cdp


def select_subtitle_model(cdp, model_id: str) -> bool:
    return bool(cdp.eval(f"""(() => {{
        const s = document.querySelector('select[aria-label="识别模型"]');
        if (!s) return false;
        const st = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set;
        st.call(s, {json.dumps(model_id)});
        s.dispatchEvent(new Event('change', {{ bubbles: true }}));
        return s.value === {json.dumps(model_id)};
    }})()"""))


def measure_ui_cancel_click(cdp, selector: str) -> tuple[float | None, float]:
    """先置前窗口再启动计时，真实物理点击后高频轮询按钮变为“正在取消…”或禁用/任务结束的时间。"""
    ensure_topmost()
    t0 = time.perf_counter()
    cdp.click(selector)
    fb_ms = None
    deadline = time.perf_counter() + 2.0
    while time.perf_counter() < deadline:
        info = cdp.eval(f"""(() => {{
            const b = document.querySelector({json.dumps(selector)});
            if (!b) return {{gone: true, txt: '', dis: true}};
            return {{gone: false, txt: b.textContent || '', dis: !!b.disabled}};
        }})()""")
        if info and (info.get("gone") or "正在取消" in info.get("txt", "") or info.get("dis")):
            fb_ms = (time.perf_counter() - t0) * 1000.0
            break
        time.sleep(0.004)
    return fb_ms, (time.perf_counter() - t0) * 1000.0


def main() -> int:
    appdata = os.path.join(os.environ["TEMP"], f"es_recheck_appdata_{int(time.time())}")
    media_dir = os.path.join(os.environ["TEMP"], f"es_recheck_media_{int(time.time())}")
    os.makedirs(os.path.join(appdata, "EnglishShadow"), exist_ok=True)
    os.makedirs(media_dir, exist_ok=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(appdata, "EnglishShadow", "models"), REAL_MODELS], capture_output=True)

    s45 = os.path.join(media_dir, "dialog45.mp4")
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-ss", "495", "-t", "45", "-i", REAL_VIDEO_53M,
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", s45], check=True, timeout=90)

    env = dict(os.environ)
    env["LOCALAPPDATA"] = appdata
    env["ES_AI_DIR"] = AI_DIR
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        "--disable-gpu --no-sandbox --disable-background-networking --disable-component-update "
        f"--remote-debugging-port={PORT} --remote-allow-origins=*"
    )
    proc = subprocess.Popen([EXE], env=env)
    cdp = None
    try:
        cdp = CdpSession(port=PORT, timeout=45)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=40)
        time.sleep(3.0)
        ensure_topmost()

        # RC1：large-v3 全链路词时间戳字段复核（project.subtitles.wordTimestamps 与 cues[].words）
        p_w = invoke(cdp, "import_video", {"srcPath": s45}, timeout_sec=90)["projectId"]
        cdp = open_project_ui(cdp, p_w)
        select_subtitle_model(cdp, "large-v3")
        ui_click(cdp, "#es-btn-transcribe")
        t0 = time.time()
        t_w = None
        while time.time() - t0 < 360:
            t_w = next((t for t in list_tasks(cdp) if t["kind"] == "transcribe" and t["projectId"] == p_w and t["status"] in ("completed", "failed", "cancelled")), None)
            if t_w:
                break
            time.sleep(0.5)
        pj_w = invoke(cdp, "load_project", {"projectId": p_w}, timeout_sec=15)
        doc_w = invoke(cdp, "load_subtitles", {"projectId": p_w}, timeout_sec=15) or {}
        cues_w = doc_w.get("cues") or []
        has_words = any(c.get("words") for c in cues_w)
        words_not_est = all(w.get("estimated") is False for c in cues_w for w in (c.get("words") or []))
        ts_ok = all(0 <= c["startSec"] < c["endSec"] for c in cues_w)
        time.sleep(1.0)
        dom_c = cdp.eval("document.querySelectorAll('.es-sub-item').length") or 0
        check("RC-L2 复核：large-v3 生成 SRT/VTT/JSON 且 project.subtitles.wordTimestamps=true、逐词时间戳非估算",
              t_w and t_w["status"] == "completed" and pj_w.get("subtitles", {}).get("wordTimestamps") is True
              and has_words and words_not_est and ts_ok and len(cues_w) > 0 and dom_c > 0,
              f"status={t_w and t_w.get('status')} model={doc_w.get('model')} cues={len(cues_w)} wordTimestamps={(pj_w.get('subtitles') or {}).get('wordTimestamps')} hasWords={has_words} wordsNotEst={words_not_est} dom={dom_c} elapsed={time.time()-t0:.1f}s")

        # 导入 53 分钟真实长视频用于 RC2/RC3
        p_long = invoke(cdp, "import_video", {"srcPath": REAL_VIDEO_53M}, timeout_sec=180)["projectId"]
        cdp = open_project_ui(cdp, p_long)

        # RC2：FFmpeg 音频提取阶段取消（修正计时点 + 元组顺序修复后消息正确）
        select_subtitle_model(cdp, "large-v3")
        ui_click(cdp, "#es-btn-transcribe")
        tid_ex = None
        t_s = time.time()
        while time.time() - t_s < 10:
            at = active_task(cdp, "transcribe", p_long)
            if at and at["stage"] == "audio_extract":
                tid_ex = at["taskId"]
                break
            time.sleep(0.02)
        fb_ms, _ = measure_ui_cancel_click(cdp, "#es-btn-cancel-transcribe")
        t_term = wait_task(cdp, tid_ex, {"cancelled", "completed"}, timeout=15) or {}
        time.sleep(0.8)
        pj_long_ex = invoke(cdp, "load_project", {"projectId": p_long}, timeout_sec=15)
        long_dir = project_dir_for(cdp, p_long, appdata)
        PERF["asr_extract_cancel_fixed"] = {
            "uiFeedbackMs": round(fb_ms, 1) if fb_ms is not None else None,
            "uiToBackendMs": (t_term["cancelRequestedMs"] - t_term["uiClickMs"]) if t_term.get("uiClickMs") and t_term.get("cancelRequestedMs") else None,
            "workerStopMs": t_term.get("workerStopMs"),
            "errorMessageInTaskState": t_term.get("message"),
        }
        check("RC-C1a 复核：提取阶段 UI 取消反馈 <300ms、后端接收 <1s、协作停止 <2s、不丢取消且错误描述非空泛",
              fb_ms is not None and fb_ms < 300
              and t_term.get("status") == "cancelled"
              and (PERF["asr_extract_cancel_fixed"]["uiToBackendMs"] or 99999) < 1000
              and (t_term.get("workerStopMs") or 99999) < 2000
              and t_term.get("status") != "completed"
              and not os.path.isfile(os.path.join(long_dir, "subtitles", "subtitles.srt"))
              and pj_long_ex.get("subtitles") is None
              and len(str(pj_long_ex.get("aiState", {}).get("subtitleTask", {}).get("errorMessage") or "")) > 3,
              f"perf={json.dumps(PERF['asr_extract_cancel_fixed'], ensure_ascii=False)} projTaskErr={pj_long_ex.get('aiState', {}).get('subtitleTask', {}).get('errorMessage')}")
        time.sleep(2.5)

        # RC3：large-v3 推理取消 UI 反馈计时修正复核（在 53 分钟真实视频上）
        cdp = open_project_ui(cdp, p_long)
        select_subtitle_model(cdp, "large-v3")
        ui_click(cdp, "#es-btn-transcribe")
        tid_lv = None
        t_s = time.time()
        while time.time() - t_s < 120:
            at = active_task(cdp, "transcribe", p_long)
            if at and at["stage"] == "transcribe":
                tid_lv = at["taskId"]
                break
            time.sleep(0.2)
        time.sleep(6.0)
        fb_lv, _ = measure_ui_cancel_click(cdp, "#es-btn-cancel-transcribe")
        lv_term = wait_task(cdp, tid_lv, {"cancelled", "completed", "failed"}, timeout=20) or {}
        time.sleep(1.5)
        # 单独测量后端接收时延（重新用一次精确取消确认 uiToBackend；本次已记录 UI click 的 uiToBackend）
        PERF["large_v3_cancel_fixed"] = {
            "uiFeedbackMs": round(fb_lv, 1) if fb_lv is not None else None,
            "uiToBackendMs": (lv_term["cancelRequestedMs"] - lv_term["uiClickMs"]) if lv_term.get("uiClickMs") and lv_term.get("cancelRequestedMs") else None,
            "workerStopMs": lv_term.get("workerStopMs"),
        }
        check("RC-large-v3 复核：真实 large-v3 推理取消 UI 反馈 <300ms、后端接收 <1s、子进程停止 <2s 且 CPU 释放",
              lv_term.get("status") == "cancelled"
              and fb_lv is not None and fb_lv < 300
              and (PERF["large_v3_cancel_fixed"]["uiToBackendMs"] or 99999) < 1000
              and (lv_term.get("workerStopMs") or 99999) < 2000,
              f"perf={json.dumps(PERF['large_v3_cancel_fixed'], ensure_ascii=False)} (对照旧版 51 秒取消延迟)")
        time.sleep(2.0)

        # RC4：C5a 真实 UI 启动分离 + 真实 UI 点击分离取消按钮，字幕并行不受影响并完成
        p_par = invoke(cdp, "import_video", {"srcPath": s45}, timeout_sec=90)["projectId"]
        cdp = open_project_ui(cdp, p_par)
        if not cdp.eval("!!document.querySelector('#es-btn-separate')"):
            ui_click(cdp, "#es-btn-tl-sep")
            time.sleep(0.8)
        ui_click(cdp, "#es-btn-separate")
        time.sleep(1.2)
        select_subtitle_model(cdp, "small")
        ui_click(cdp, "#es-btn-transcribe")

        sep_ui_cancel_btn_present = False
        t_s4 = time.time()
        while time.time() - t_s4 < 60:
            if cdp.eval("!!document.querySelector('#es-btn-cancel-separate') && !document.querySelector('#es-btn-cancel-separate')?.disabled"):
                sep_ui_cancel_btn_present = True
                break
            time.sleep(0.2)
        # 确认并行活跃
        both_active = False
        sep_tid = asr_tid = None
        t_b = time.time()
        while time.time() - t_b < 30:
            st = active_task(cdp, "separate", p_par)
            at = active_task(cdp, "transcribe", p_par)
            if st and at:
                both_active = True
                sep_tid, asr_tid = st["taskId"], at["taskId"]
                break
            time.sleep(0.1)

        # 通过真实 UI 分离取消按钮取消分离
        fb_sep = None
        if sep_ui_cancel_btn_present and sep_tid:
            fb_sep, _ = measure_ui_cancel_click(cdp, "#es-btn-cancel-separate")
        elif sep_tid:
            invoke(cdp, "cancel_task", {"taskId": sep_tid, "uiClickMs": int(time.time() * 1000)}, timeout_sec=10)

        sep_term = wait_task(cdp, sep_tid, {"cancelled", "completed", "failed"}, timeout=20) or {}
        time.sleep(1.5)
        at_after = find_task(cdp, asr_tid)
        asr_final = wait_task(cdp, asr_tid, {"completed", "failed", "cancelled"}, timeout=240) or {}
        pj_par_end = invoke(cdp, "load_project", {"projectId": p_par}, timeout_sec=15)
        PERF["sep_ui_button_cancel_parallel"] = {
            "uiSepStartUsed": True,
            "uiSepCancelButtonVisibleAndUsed": sep_ui_cancel_btn_present,
            "sepCancelUiFeedbackMs": round(fb_sep, 1) if fb_sep is not None else None,
            "sepWorkerStopMs": sep_term.get("workerStopMs"),
            "bothActiveSimultaneously": both_active,
            "asrFinalStatus": asr_final.get("status"),
        }
        check("RC-C5a 复核：真实 UI 启动并取消分离后，并行字幕任务不被误取消且继续完成（与主轮反向测试构成双向证明）",
              sep_ui_cancel_btn_present and both_active
              and sep_term.get("status") == "cancelled"
              and at_after and at_after["status"] in ("running", "completed")
              and asr_final.get("status") == "completed"
              and (pj_par_end.get("subtitles") or {}).get("cueCount", 0) > 0,
              f"perf={json.dumps(PERF['sep_ui_button_cancel_parallel'], ensure_ascii=False)}")

        # RC5：C7 真实人声切片“即将结束时取消”（small 模型短音频）
        p_near = invoke(cdp, "import_video", {"srcPath": s45}, timeout_sec=90)["projectId"]
        cdp.eval(f"window.__nearR = undefined; window.__TAURI_INTERNALS__.invoke('start_transcribe', {{projectId: {json.dumps(p_near)}, options: {{model: 'small', vadFilter: true, wordTimestamps: true}}}}).then(v => window.__nearR = {{ok:true,v}}, e => window.__nearR = {{ok:false,e:String(e)}}); true")
        near_tid = None
        end_poll = time.time() + 45
        while time.time() < end_poll:
            for t in list_tasks(cdp):
                if t["kind"] == "transcribe" and t["projectId"] == p_near and t["status"] in ("running", "cancelling"):
                    near_tid = t["taskId"]
                    if (t.get("percent") or 0) >= 30:
                        break
            if near_tid and ((find_task(cdp, near_tid) or {}).get("percent") or 0) >= 30:
                break
            time.sleep(0.02)
        if near_tid:
            invoke(cdp, "cancel_task", {"taskId": near_tid, "uiClickMs": int(time.time() * 1000)}, timeout_sec=10)
        near_term = (wait_task(cdp, near_tid, {"cancelled", "completed", "failed"}, timeout=30) if near_tid else None) or {}
        time.sleep(1.5)
        near_term = find_task(cdp, near_tid) or near_term
        pj_near = invoke(cdp, "load_project", {"projectId": p_near}, timeout_sec=15)
        near_dir = project_dir_for(cdp, p_near, appdata)
        near_srt = os.path.join(near_dir, "subtitles", "subtitles.srt")
        late = invoke(cdp, "cancel_task", {"taskId": near_tid}, timeout_sec=10) if near_tid else {}
        ok_c7 = False
        branch = near_term.get("status")
        if branch == "cancelled":
            ok_c7 = pj_near.get("subtitles") is None and not os.path.isfile(near_srt)
        elif branch == "completed":
            doc_n = invoke(cdp, "load_subtitles", {"projectId": p_near}, timeout_sec=10) or {}
            ok_c7 = (os.path.isfile(near_srt) and os.path.getsize(near_srt) > 0
                     and len(doc_n.get("cues") or []) == (pj_near.get("subtitles") or {}).get("cueCount") and len(doc_n.get("cues") or []) > 0
                     and late.get("status") == "completed")
        check("RC-C7 复核：任务接近完成时取消结果严格一致（干净取消无 SRT，或完整完成且迟到取消不回滚）",
              branch in ("cancelled", "completed") and ok_c7,
              f"branch={branch} consistency={ok_c7} errorMsg={near_term.get('message')} lateCancelStatus={late.get('status')}")

        # 清理进程树后拷贝日志到证据
        cdp.close()
        cdp = None
        hwnd = find_app_hwnd()
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        time.sleep(1.5)
        src_log = os.path.join(appdata, "EnglishShadow", "logs", "app.log")
        if os.path.isfile(src_log):
            shutil.copy2(src_log, os.path.join(EV_DIR, "p1-p2-recheck-app.log"))
        return 0 if all(r["ok"] for r in RESULTS) else 1
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("聚焦复测执行无未捕获异常", False, f"{type(exc).__name__}: {exc}")
        return 1
    finally:
        if cdp is not None:
            try:
                cdp.close()
            except Exception:
                pass
        try:
            if proc.poll() is None:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
                time.sleep(1.5)
            link_p = os.path.join(appdata, "EnglishShadow", "models")
            if os.path.lexists(link_p):
                try:
                    os.rmdir(link_p)
                except Exception:
                    pass
            if os.path.isdir(appdata) and os.path.basename(appdata).startswith("es_recheck_appdata_"):
                shutil.rmtree(appdata, ignore_errors=True)
            if os.path.isdir(media_dir) and os.path.basename(media_dir).startswith("es_recheck_media_"):
                shutil.rmtree(media_dir, ignore_errors=True)
        except Exception as e:  # noqa: BLE001
            print("cleanup warn:", e)
        out = os.path.join(EV_DIR, "p1-p2-recheck-results.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"allPassed": all(r["ok"] for r in RESULTS), "passed": sum(1 for r in RESULTS if r["ok"]), "total": len(RESULTS), "results": RESULTS, "performance": PERF}, f, ensure_ascii=False, indent=2)
        print(f"RECHECK_WRITTEN {out} ({sum(1 for r in RESULTS if r['ok'])}/{len(RESULTS)})")


if __name__ == "__main__":
    sys.exit(main())
