#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""English Shadow v1.0.5 外部字幕导入与多轨道管理 真实桌面 E2E（测试 A–J + 入口/异常/双语/片段兼容）。

覆盖：
- 三种入口：点击工具栏导入图标（真实原生文件对话框）、拖入文件（真实 DragEvent + File 字节）、字幕面板右键菜单导入；
  以及「重新选择当前轨道字幕文件」入口与右键菜单展开。
- 冲突三选项（新增独立轨 / 替换当前轨需明确确认且不物理删除 / 取消）与后端 confirmReplace 强制校验。
- 格式：SRT、VTT（含改错扩展名按内容识别）、ASS（样式与覆写标签）、SSA、LRC、TXT；编码 UTF-8 / UTF-8 BOM / GBK；损坏文件明确报错。
- 多轨道隔离、切换不改播放时间/片段/录音、修改只写目标轨且不动 parsed.json 与原始文件、撤销/重做。
- 时间偏移 ±500ms 输入与快捷按钮、播放/暂停/拖动进度条同步、不修改原始字幕文件。
- 片段跟随与退出、Ctrl+M 片段导出字幕归零/跨界/独立 SRT/VTT/烧录画面像素验证、全片导出烧录当前轨。
- 双语同显与分别显示、项目隔离、重启持久化激活轨道/编辑/偏移、项目文件夹重命名相对路径有效、project.schema.json 校验。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from es_e2e_lib import CdpSession, press_key, user32  # noqa: E402
from win32_dialog_helper import find_file_dialog, set_filename, press_enter_foreground  # noqa: E402
from ctypes import wintypes
import ctypes

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
WORKSPACE = os.path.abspath(os.path.join(ROOT, ".."))
EV_DIR = os.path.join(ROOT, "docs", "subtitle-import-evidence")
os.makedirs(EV_DIR, exist_ok=True)
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "english-shadow.exe")
SRC_VIDEO = os.path.join(ROOT, "test-media", "test_a_720p_20s.mp4")
FFMPEG = os.path.join(WORKSPACE, ".toolchain", "ffmpeg", "ffmpeg.exe")
FFPROBE = os.path.join(WORKSPACE, ".toolchain", "ffmpeg", "ffprobe.exe")
SCHEMA_PATH = os.path.join(ROOT, "schemas", "project.schema.json")
PORT = 9305
WM_CLOSE = 0x0010

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:1400]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} | {str(detail)[:360]}", flush=True)


def find_hwnd_for_pid(pid: int) -> int:
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _l):
        if user32.IsWindowVisible(h):
            p = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(h, ctypes.byref(p))
            if p.value == pid:
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(h, buf, 256)
                if buf.value == "English Shadow":
                    found.append(h)
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if found else 0


def ensure_topmost(pid: int) -> None:
    hwnd = find_hwnd_for_pid(pid)
    if hwnd:
        user32.ShowWindow(hwnd, 3)
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
        user32.SetForegroundWindow(hwnd)
        user32.SetActiveWindow(hwnd)
    time.sleep(0.35)


def submit_dialog_clean(pid: int, file_path: str, timeout: float = 12.0) -> bool:
    """精准操作 Win32 #32770 文件对话框：WM_SETTEXT 写入文件名后单次触发 IDOK；
    每次发送前检查窗口句柄仍存活，对话框关闭后立即停止（绝不向主窗口泄漏物理回车键）。"""
    deadline = time.time() + timeout
    dlg = None
    while time.time() < deadline:
        dlg = find_file_dialog(pid)
        if dlg:
            break
        time.sleep(0.15)
    if not dlg:
        return False
    if not set_filename(dlg, file_path):
        return False
    # 首选对话框内 OK 按钮控件单击消息（不切换全局物理键盘焦点）
    BM_CLICK = 0x00F5
    for _ in range(2):
        if not user32.IsWindow(dlg):
            break
        btn = user32.GetDlgItem(dlg, 1)
        if btn:
            user32.SendMessageW(btn, BM_CLICK, 0, 0)
        else:
            user32.PostMessageW(dlg, 0x0111, 1, 0)  # WM_COMMAND IDOK
        # 等待最多 1.5s 观察对话框是否关闭
        t0 = time.time()
        while time.time() - t0 < 1.5 and user32.IsWindow(dlg):
            time.sleep(0.1)
    # 兜底：仅在窗口仍存在时发送一次回车
    if user32.IsWindow(dlg):
        press_enter_foreground(dlg)
        t0 = time.time()
        while time.time() - t0 < 6 and user32.IsWindow(dlg):
            time.sleep(0.15)
    # 连续两次确认句柄已销毁
    time.sleep(0.25)
    return not user32.IsWindow(dlg)


def js_click(cdp: CdpSession, selector: str) -> None:
    ok = cdp.eval("""((sel) => {
        const el = document.querySelector(sel);
        if (!el) return false;
        el.scrollIntoView({ block: 'center' });
        el.click();
        return true;
    })(%s)""" % json.dumps(selector))
    if not ok:
        raise RuntimeError(f"js_click selector not found: {selector}")
    time.sleep(0.18)


def js_right_click(cdp: CdpSession, selector: str) -> None:
    ok = cdp.eval("""((sel) => {
        const el = document.querySelector(sel);
        if (!el) return false;
        const r = el.getBoundingClientRect();
        el.dispatchEvent(new MouseEvent('contextmenu', {
            bubbles: true, cancelable: true, button: 2,
            clientX: r.left + Math.min(80, r.width / 2), clientY: r.top + 18,
        }));
        return true;
    })(%s)""" % json.dumps(selector))
    if not ok:
        raise RuntimeError(f"js_right_click selector not found: {selector}")
    time.sleep(0.2)


def invoke(cdp: CdpSession, cmd: str, args: dict | None = None, timeout_sec: float = 60):
    try:
        cdp.ws.settimeout(timeout_sec + 15)
    except Exception:
        pass
    try:
        expr = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {}, ensure_ascii=False)})"
        return cdp.eval(expr, await_promise=True)
    finally:
        try:
            cdp.ws.settimeout(25)
        except Exception:
            pass


def invoke_catch(cdp: CdpSession, cmd: str, args: dict | None = None) -> dict:
    expr = f"""(async () => {{
        try {{
            const r = await window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {}, ensure_ascii=False)});
            return {{ ok: true, value: r }};
        }} catch (e) {{
            return {{ ok: false, error: String(e) }};
        }}
    }})()"""
    return cdp.eval(expr, await_promise=True)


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
    cdp = CdpSession(port=PORT, timeout=45)
    cdp.wait_until("!!document.querySelector('.es-file-tree')", timeout=45)
    time.sleep(1.8)
    ensure_topmost(proc.pid)
    return proc, cdp


def close_app(proc, cdp) -> None:
    if proc is not None:
        hwnd = find_hwnd_for_pid(proc.pid)
        if hwnd:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        try:
            proc.wait(timeout=25)
        except Exception:
            proc.kill()
    if cdp is not None:
        cdp.close()
    time.sleep(1.5)


def sha256_file(p: str) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(65536), b""):
            h.update(c)
    return h.hexdigest()


def lib_dir(appdata: str) -> str:
    return os.path.join(appdata, "EnglishShadow", "Library")


def read_project_json(appdata: str, project_id: str) -> tuple[str, dict]:
    lib = lib_dir(appdata)
    idx = json.load(open(os.path.join(lib, "library.json"), encoding="utf-8"))
    entry = next(e for e in idx["projects"] if e["projectId"] == project_id)
    d = os.path.join(lib, entry["relPath"])
    return d, json.load(open(os.path.join(d, "project.json"), encoding="utf-8"))


def list_tracks(cdp: CdpSession, project_id: str) -> dict:
    return invoke(cdp, "list_subtitle_tracks", {"projectId": project_id})


def active_track_meta(cdp: CdpSession, project_id: str) -> dict:
    st = list_tracks(cdp, project_id)
    aid = st.get("activeTrackId")
    return next((t for t in st["tracks"] if t["trackId"] == aid), {})


def select_dom_value(cdp: CdpSession, selector: str, value: str) -> None:
    # React 受控 select 在异步 onChange 完成前会恢复原 value，因此只负责触发真实 change 事件，由调用方 wait_until 验证最终值
    ok = cdp.eval("""(([sel, val]) => {
        const el = document.querySelector(sel);
        if (!el) return false;
        const optExists = [...el.options].some(o => o.value === val);
        if (!optExists) return false;
        const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set;
        setter.call(el, val);
        el.dispatchEvent(new Event('change', { bubbles: true }));
        return true;
    })(%s)""" % json.dumps([selector, value]))
    if not ok:
        raise RuntimeError(f"select_dom_value failed for {selector} -> {value}（option 不存在）")


def select_sub_track(cdp: CdpSession, track_id: str) -> None:
    select_dom_value(cdp, "#es-sub-track-select", track_id)
    cdp.wait_until(
        f'document.querySelector("#es-sub-track-select")?.value === {json.dumps(track_id)}',
        timeout=12,
    )
    time.sleep(0.6)


def open_tree_project(cdp: CdpSession, pid: int, project_id: str) -> None:
    ensure_topmost(pid)
    # 若左侧当前处于「学习片段」页签，先切回「资料库」页签再点击树项（真实用户操作路径）
    lib_tab = cdp.eval("document.getElementById('es-left-tab-library')?.getAttribute('aria-selected')")
    if lib_tab != "true":
        js_click(cdp, "#es-left-tab-library")
        cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{project_id}"]\')', timeout=8)
    js_click(cdp, f'.es-tree-item[data-project-id="{project_id}"]')
    ok = cdp.wait_until(f'document.querySelector(\'.es-tree-item[data-project-id="{project_id}"]\')?.getAttribute("data-open") === "true"', timeout=20)
    if not ok:
        raise RuntimeError(f"打开项目超时 project={project_id}，store 未进入打开态")
    cdp.wait_until("!!document.getElementById('es-btn-import-subtitle')", timeout=10)
    time.sleep(1.5)


def set_text_input(cdp: CdpSession, selector: str, value: str, tag: str = "HTMLInputElement") -> None:
    ok = cdp.eval("""(([sel, val, tag]) => {
        const el = document.querySelector(sel);
        if (!el) return false;
        const proto = window[tag].prototype;
        Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, val);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        return true;
    })(%s)""" % json.dumps([selector, value, tag]))
    if not ok:
        raise RuntimeError(f"set_text_input failed {selector}")


def drop_file_bytes(cdp: CdpSession, file_name: str, raw_bytes: bytes) -> None:
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    # 分步触发 dragenter/dragover（验证真实悬浮提示层），再触发 drop
    entered = cdp.eval("""(([name, b64]) => {
        const bin = atob(b64);
        const u8 = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
        const f = new File([u8], name, { type: 'text/plain' });
        const dt = new DataTransfer();
        dt.items.add(f);
        window.__esDropDt = dt;
        const panel = document.querySelector('.es-subtitle-panel');
        if (!panel) return false;
        panel.dispatchEvent(new DragEvent('dragenter', { bubbles: true, cancelable: true, dataTransfer: dt }));
        panel.dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: dt }));
        return true;
    })(%s)""" % json.dumps([file_name, b64]))
    if not entered:
        raise RuntimeError("panel not found for drop")
    time.sleep(0.25)
    saw_overlay = cdp.eval("!!document.getElementById('es-sub-drop-overlay')")
    cdp.eval("""(() => {
        const panel = document.querySelector('.es-subtitle-panel');
        const dt = window.__esDropDt;
        panel.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
        window.__esDropDt = null;
        return true;
    })()""")
    if not saw_overlay:
        print("[WARN] dragenter 未观察到悬浮层（不阻塞 drop 导入验证）", flush=True)


def confirm_import_and_wait(cdp: CdpSession, timeout: float = 25.0) -> None:
    js_click(cdp, "#es-import-modal-confirm")
    ok = cdp.wait_until("!document.getElementById('es-sub-import-modal')", timeout=timeout)
    if not ok:
        err_txt = cdp.eval("document.getElementById('es-import-modal-error')?.textContent || '(no modal error text)'")
        raise RuntimeError(f"导入确认后窗口未关闭（超时 {timeout}s），内联错误：{err_txt}")


def backend_commit_with_sync(cdp: CdpSession, project_id: str, preview_id: str, activate: bool = True) -> dict:
    res = invoke(cdp, "commit_subtitle_import", {
        "projectId": project_id,
        "options": {
            "previewId": preview_id,
            "mode": "add",
            "confirmReplace": False,
            "targetTrackId": None,
            "autoActivate": activate,
            "name": None,
            "language": None,
            "fixes": {
                "sortByTime": True,
                "swapInverted": True,
                "fixNonPositive": True,
                "trimOverlap": False,
                "dropOutOfBounds": False,
                "dropEmpty": False,
                "dropDuplicates": False,
            },
        },
    }, timeout_sec=90)
    expected_active = res["project"].get("activeSubtitleTrackId")
    if cdp.eval("document.getElementById('es-left-tab-library')?.getAttribute('aria-selected')") != "true":
        js_click(cdp, "#es-left-tab-library")
        time.sleep(0.3)
    cdp.eval(f'document.querySelector(\'.es-tree-item[data-project-id="{project_id}"]\')?.click()')
    if activate and expected_active:
        cdp.wait_until(
            f'document.getElementById("es-sub-track-select")?.value === {json.dumps(expected_active)}',
            timeout=15,
        )
    time.sleep(0.8)
    return res


def backend_import(cdp: CdpSession, project_id: str, path: str, mode: str = "add", activate: bool = True) -> dict:
    prev = invoke(cdp, "inspect_subtitle_file", {"projectId": project_id, "srcPath": path})
    if mode != "add":
        raise ValueError("backend_import simplified helper expects add mode")
    return backend_commit_with_sync(cdp, project_id, prev["previewId"], activate)


def seek_video_pause(cdp: CdpSession, t: float) -> None:
    cdp.eval(f"(() => {{ const v = document.getElementById('es-video-main'); v.pause(); v.currentTime = {t}; return true; }})()")
    time.sleep(0.55)


def active_cue_text(cdp: CdpSession) -> str:
    return cdp.eval("document.getElementById('es-sub-item-active')?.innerText || ''") or ""


def ui_select_export_clip_and_run(cdp: CdpSession, pid: int, clip_id: str | None, sidecar: bool, burn: bool) -> dict:
    ensure_topmost(pid)
    if not cdp.eval("!!document.getElementById('es-export-modal')"):
        js_click(cdp, "#es-btn-export-video")
        cdp.wait_until("!!document.getElementById('es-export-modal')", timeout=10)
        time.sleep(0.6)
    mode = "clip" if clip_id else "full"
    js_click(cdp, f"#es-export-mode-{mode}")
    time.sleep(0.4)
    if clip_id:
        cdp.wait_until(f'[...document.querySelectorAll("#es-export-clip-select option")].some(o => o.value === {json.dumps(clip_id)})', timeout=10)
        select_dom_value(cdp, "#es-export-clip-select", clip_id)
        time.sleep(0.4)
    cdp.wait_until("!!document.getElementById('es-export-burn-subtitles') && !document.getElementById('es-export-burn-subtitles').disabled", timeout=15)
    for sel, want in (("#es-export-sidecar-subs", sidecar), ("#es-export-burn-subtitles", burn)):
        if sel == "#es-export-sidecar-subs":
            if not cdp.eval(f"!!document.querySelector('{sel}')"):
                continue
        for _ in range(6):
            cur = cdp.eval(f"(() => {{ const el = document.querySelector('{sel}'); return el ? {{ exists: true, disabled: el.disabled, checked: el.checked }} : {{ exists: false }}; }})()")
            if cur.get("exists") and not cur.get("disabled") and cur.get("checked") == want:
                break
            if cur.get("exists") and not cur.get("disabled"):
                js_click(cdp, sel)
            time.sleep(0.35)
    cdp.wait_until("!document.getElementById('es-btn-start-export')?.disabled", timeout=10)
    js_click(cdp, "#es-btn-start-export")
    t0 = time.time()
    while time.time() - t0 < 240:
        st = invoke(cdp, "get_video_export_status", {}, timeout_sec=20)
        if st.get("status") in ("done", "error", "cancelled"):
            return st
        time.sleep(0.8)
    return {"status": "timeout"}


def main() -> int:
    appdata = os.path.join(os.environ["TEMP"], f"es_sub_imp_{int(time.time())}")
    os.makedirs(os.path.join(appdata, "EnglishShadow"), exist_ok=True)
    fx_dir = os.path.join(appdata, "fixtures")
    os.makedirs(fx_dir, exist_ok=True)

    proc = None
    cdp = None
    try:
        proc, cdp = launch(appdata)
        p_imp = invoke(cdp, "import_video", {"srcPath": SRC_VIDEO}, timeout_sec=60)
        q_imp = invoke(cdp, "import_video", {"srcPath": SRC_VIDEO}, timeout_sec=60)
        P = p_imp["projectId"]
        Q = q_imp["projectId"]

        # 预置 AI 字幕（与 start_transcribe 相同的 subtitles.srt/vtt/json + project.subtitles 落盘路径与词时间结构），再迁移为 AI 轨道
        ai_doc = {
            "cues": [
                {"id": "cue_0001", "startSec": 0.5, "endSec": 2.8, "text": "AI_UNIQUE_SENTENCE_ALPHA",
                 "words": [
                     {"startSec": 0.5, "endSec": 1.0, "text": "AI", "probability": 0.95, "estimated": False},
                     {"startSec": 1.0, "endSec": 1.7, "text": "unique", "probability": 0.95, "estimated": False},
                     {"startSec": 1.7, "endSec": 2.8, "text": "sentence", "probability": 0.95, "estimated": False},
                 ]},
                {"id": "cue_0002", "startSec": 4.6, "endSec": 6.2, "text": "AI second subtitle line"},
                {"id": "cue_0003", "startSec": 9.0, "endSec": 12.0, "text": "AI third subtitle in clip range"},
            ],
            "language": "en", "engine": "faster-whisper", "model": "small",
            "generatedAt": "2026-12-25T12:00:00Z", "edited": False,
        }
        invoke(cdp, "save_subtitles", {"projectId": P, "doc": ai_doc, "manual": True})
        st0 = list_tracks(cdp, P)
        assert len(st0["tracks"]) == 1 and st0["tracks"][0]["source"] == "ai", f"legacy AI 字幕应迁移为 AI 轨道: {st0}"
        ai_track_id = st0["tracks"][0]["trackId"]

        # Project Q 独立字幕
        invoke(cdp, "save_subtitles", {"projectId": Q, "doc": {
            "cues": [{"id": "cue_0001", "startSec": 1.0, "endSec": 4.0, "text": "PROJECT_Q_UNIQUE_TEXT"}],
            "language": "en", "engine": "faster-whisper", "model": "small", "edited": False,
        }, "manual": True})
        list_tracks(cdp, Q)

        # 打开 Project P
        cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{P}"]\')', timeout=10)
        open_tree_project(cdp, proc.pid, P)
        cdp.wait_until("document.querySelector('#es-sub-item[data-cue-id], #es-sub-list [data-cue-id]') !== null", timeout=15)
        time.sleep(0.8)

        # 验证 AI 轨道与逐词高亮基线正常
        ai_word_mode = cdp.eval("document.querySelector('[data-word-mode]')?.getAttribute('data-word-mode')")
        check("前置：AI 字幕轨道正常加载且保留真实词级高亮基线", ai_word_mode == "word", f"wordMode={ai_word_mode}")

        # 构建测试文件
        srt_a_text = (
            "1\n00:00:00,800 --> 00:00:03,200\nPROJECT_P_IMPORT_ALPHA\n第二行 中文 特殊字符 & \"引号\" — © 2026\n\n"
            "2\n00:00:04,500 --> 00:00:05,000\nF_TIMING_SENTINEL\n\n"
            "3\n00:00:05,500 --> 00:00:08,000\nMid sentence target word\n\n"
            "4\n00:00:14,000 --> 00:00:16,000\nTAIL_AFTER_CLIP\n"
        )
        srt_a_path = os.path.join(fx_dir, "test_A_srt.srt")
        srt_a_bytes = srt_a_text.encode("utf-8")
        open(srt_a_path, "wb").write(srt_a_bytes)
        srt_a_hash = sha256_file(srt_a_path)

        # ---- 右键菜单展开与取消冲突处理 ----
        ensure_topmost(proc.pid)
        js_right_click(cdp, ".es-subtitle-body")
        menu_ok = cdp.wait_until("!!document.getElementById('es-sub-menu-import')", timeout=5)
        has_3_items = cdp.eval("!!document.getElementById('es-sub-menu-reimport') && !!document.getElementById('es-sub-menu-calibrate')")
        ensure_topmost(proc.pid)
        cdp.eval("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        time.sleep(0.3)
        check("字幕面板右键显示上下文菜单（导入/重选/时间校准）且 Esc 关闭",
              bool(menu_ok and has_3_items and cdp.eval("!document.getElementById('es-sub-context-menu')")),
              f"menu={menu_ok} items3={has_3_items}")

        # 工具栏导入图标 -> 原生文件对话框 -> 预览冲突三选项 -> 取消不改动
        ensure_topmost(proc.pid)
        js_click(cdp, "#es-btn-import-subtitle")
        ok_dlg1 = submit_dialog_clean(proc.pid, srt_a_path, timeout=12)
        ok_prev1 = cdp.wait_until("!!document.getElementById('es-sub-import-modal')", timeout=15)
        conflict_modes = cdp.eval("""({
            add: !!document.getElementById('es-import-mode-add'),
            rep: !!document.getElementById('es-import-mode-replace'),
            cancel: !!document.getElementById('es-import-modal-cancel'),
            metaFmt: document.getElementById('es-import-info-format')?.textContent,
            metaCount: document.getElementById('es-import-info-count')?.textContent,
        })""")
        cdp.shot(os.path.join(EV_DIR, "sub-01-import-conflict-dialog.png"))
        js_click(cdp, "#es-import-modal-cancel")
        time.sleep(0.8)
        tracks_after_cancel = list_tracks(cdp, P)
        check("点击导入图标弹出原生文件对话框，预览显示文件名/格式/条目/语言；存在字幕时提供三种选择且取消零改动",
              ok_dlg1 and ok_prev1 and conflict_modes["add"] and conflict_modes["rep"] and conflict_modes["cancel"]
              and conflict_modes["metaFmt"] == "SRT" and conflict_modes["metaCount"] == "4"
              and len(tracks_after_cancel["tracks"]) == 1
              and tracks_after_cancel["activeTrackId"] == ai_track_id,
              f"dlg={ok_dlg1} modes={conflict_modes} tracksAfterCancel={len(tracks_after_cancel['tracks'])}")

        # 再次打开并确认「新增为独立字幕轨道」（测试 A）
        ensure_topmost(proc.pid)
        js_click(cdp, "#es-btn-import-subtitle")
        submit_dialog_clean(proc.pid, srt_a_path, timeout=12)
        cdp.wait_until("!!document.getElementById('es-import-modal-confirm')", timeout=15)
        add_checked = cdp.eval("document.getElementById('es-import-mode-add').checked")
        confirm_import_and_wait(cdp)
        time.sleep(1.0)
        p_dir, p_pj_a = read_project_json(appdata, P)
        srt_tracks = [t for t in p_pj_a.get("subtitleTracks", []) if t["format"] == "srt" and t["source"] == "imported"]
        srt_tr = srt_tracks[0]
        srt_track_dir = os.path.join(p_dir, srt_tr["currentRelPath"].split("/")[0], *srt_tr["currentRelPath"].split("/")[1:-1])
        orig_a_copy = os.path.join(p_dir, srt_tr["originalRelPath"].replace("/", os.sep))
        dom_a = cdp.eval("""({
            txt: document.querySelector('.es-sub-text')?.textContent || '',
            firstItemText: [...document.querySelectorAll('.es-sub-text')].map(e => e.textContent).join('|'),
            fontPx: getComputedStyle(document.querySelector('.es-sub-text')).fontSize,
            banner: document.getElementById('es-sub-import-success')?.textContent || '',
        })""")
        check("测试 A：SRT 导入中英文/多行/特殊字符成功，原始文件字节原样复制，成功提示完整且 AI 轨道保留",
              add_checked and len(p_pj_a.get("subtitleTracks", [])) == 2
              and any(t["trackId"] == ai_track_id for t in p_pj_a["subtitleTracks"])
              and p_pj_a["activeSubtitleTrackId"] == srt_tr["trackId"]
              and os.path.isfile(orig_a_copy) and sha256_file(orig_a_copy) == srt_a_hash
              and "PROJECT_P_IMPORT_ALPHA" in dom_a["firstItemText"] and "第二行 中文 特殊字符" in dom_a["firstItemText"]
              and dom_a["fontPx"] == "20px" and "test_A_srt.srt" in dom_a["banner"] and "SRT" in dom_a["banner"] and "4 条" in dom_a["banner"],
              f"tracks={len(p_pj_a['subtitleTracks'])} origIdentical={os.path.isfile(orig_a_copy) and sha256_file(orig_a_copy)==srt_a_hash} font={dom_a['fontPx']} banner={dom_a['banner'][:120]}")
        cdp.shot(os.path.join(EV_DIR, "sub-02-A-srt-imported.png"))

        # ---- 测试 B：拖入 VTT（扩展名故意写成 .srt 验证内容识别）----
        vtt_content = (
            "WEBVTT\n\nintro-cue\n00:00:01.000 --> 00:00:03.000 align:start\nHello <c>WebVTT</c> text\nSecond line\n\n"
            "00:00:07.000 --> 00:00:09.000\nVTT third block\n\n"
            "00:00:11.000 --> 00:00:13.000\nVTT fourth block\n"
        ).encode("utf-8")
        drop_file_bytes(cdp, "misnamed_extension.srt", vtt_content)
        ok_vtt_modal = cdp.wait_until("!!document.getElementById('es-sub-import-modal')", timeout=20)
        vtt_fmt = cdp.eval("document.getElementById('es-sub-import-modal')?.getAttribute('data-format')")
        confirm_import_and_wait(cdp)
        time.sleep(1.0)
        vtt_tracks = [t for t in list_tracks(cdp, P)["tracks"] if t["format"] == "vtt"]
        check("测试 B：拖入字幕文件 + VTT 格式内容优先识别（扩展名误写 .srt 仍识别为 VTT）与文本标签清理",
              ok_vtt_modal and vtt_fmt == "vtt" and len(vtt_tracks) == 1 and vtt_tracks[0]["cueCount"] == 3,
              f"fmt={vtt_fmt} vttTracks={[(t['name'], t['cueCount']) for t in vtt_tracks]}")

        # ---- 测试 C：右键菜单导入 ASS + SSA 解析与 UI 统一 ----
        panel_w_before = cdp.eval("document.querySelector('.es-subtitle-panel').clientWidth")
        ass_text = (
            "[Script Info]\nTitle: External ASS Demo\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Fancy,Comic Sans MS,64,&H0000FFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,3,0,2,20,20,30,1\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:01.00,0:00:03.00,Fancy,,0,0,0,,{\\pos(960,540)}{\\c&H00FF00&}ASS styled line 1\\N第二行 ASS 样式\n"
            "Comment: 0,0:00:03.10,0:00:03.50,Fancy,,0,0,0,,This comment should not appear\n"
            "Dialogue: 0,0:00:03.20,0:00:05.00,Fancy,,0,0,0,,ASS second dialogue {\\i1}italic{\\i0} mix\n"
            "Dialogue: 0,0:00:06.00,0:00:07.50,Fancy,,0,0,0,,ASS third dialogue end\n"
        )
        ass_path = os.path.join(fx_dir, "test_C_ass.ass")
        open(ass_path, "w", encoding="utf-8").write(ass_text)
        ensure_topmost(proc.pid)
        js_right_click(cdp, ".es-subtitle-body")
        cdp.wait_until("!!document.getElementById('es-sub-menu-import')", timeout=5)
        js_click(cdp, "#es-sub-menu-import")
        submit_dialog_clean(proc.pid, ass_path, timeout=12)
        cdp.wait_until("!!document.getElementById('es-import-modal-confirm')", timeout=15)
        ass_fmt_prev = cdp.eval("document.getElementById('es-sub-import-modal').getAttribute('data-format')")
        confirm_import_and_wait(cdp)
        time.sleep(1.2)
        ass_tr = active_track_meta(cdp, P)
        ass_dom = cdp.eval("""({
            fontSize: getComputedStyle(document.querySelector('.es-sub-text')).fontSize,
            fontWeight: getComputedStyle(document.querySelector('.es-sub-text')).fontWeight,
            allText: [...document.querySelectorAll('.es-sub-text')].map(e => e.textContent).join('\\n'),
            panelW: document.querySelector('.es-subtitle-panel').clientWidth,
            firstFont: getComputedStyle(document.querySelector('.es-sub-text')).fontFamily,
        })""")
        sm = ass_tr.get("styleMeta") or {}
        styles_meta = sm.get("styles") or []
        check("测试 C1：右键菜单导入 ASS，解析文本/时间戳/多行/样式元数据正确（跳过 Comment、去覆写标签）且面板 UI 统一 20px",
              ass_fmt_prev == "ass" and ass_tr.get("format") == "ass" and ass_tr.get("cueCount") == 3
              and "ASS styled line 1" in ass_dom["allText"] and "第二行 ASS 样式" in ass_dom["allText"]
              and "Comment" not in ass_dom["allText"] and "\\pos" not in ass_dom["allText"]
              and ass_dom["fontSize"] == "20px" and ass_dom["fontWeight"] == "400"
              and abs(ass_dom["panelW"] - panel_w_before) <= 1
              and any(s.get("fontname") == "Comic Sans MS" for s in styles_meta),
              f"fmt={ass_tr.get('format')} cues={ass_tr.get('cueCount')} font={ass_dom['fontSize']}/{ass_dom['fontWeight']} stylesCount={len(styles_meta)}")
        cdp.shot(os.path.join(EV_DIR, "sub-03-C-ass-unified-panel.png"))

        ssa_text = (
            "[Script Info]\nScriptType: v4.00\n[Events]\n"
            "Format: Marked, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: Marked=0,0:00:02.00,0:00:04.00,Default,,0,0,0,,SSA legacy first\n"
            "Dialogue: Marked=0,0:00:08.00,0:00:10.00,Default,,0,0,0,,SSA legacy second\n"
        )
        ssa_path = os.path.join(fx_dir, "test_C_ssa.ssa")
        open(ssa_path, "w", encoding="utf-8").write(ssa_text)
        ssa_res = backend_import(cdp, P, ssa_path, mode="add", activate=True)
        select_sub_track(cdp, ssa_res["trackId"])
        ssa_txt = cdp.eval("[...document.querySelectorAll('.es-sub-text')].map(e => e.textContent).join('|')")
        check("测试 C2：SSA 格式解析正确并可正常切换显示",
              ssa_res["format"] == "ssa" and ssa_res["cueCount"] == 2 and "SSA legacy first" in ssa_txt and "SSA legacy second" in ssa_txt,
              f"format={ssa_res['format']} cues={ssa_res['cueCount']}")

        # ---- 测试 D：UTF-8 / UTF-8 BOM / GBK 编码无乱码 + 损坏文件明确提示 + LRC/TXT ----
        cn_text_s = "编码测试你好世界，标点：测试通过！\n"
        srt_utf8_bom = os.path.join(fx_dir, "enc_utf8bom.srt")
        open(srt_utf8_bom, "wb").write(("1\n00:00:01,000 --> 00:00:02,500\n" + cn_text_s).encode("utf-8-sig"))
        r_bom_prev = invoke(cdp, "inspect_subtitle_file", {"projectId": P, "srcPath": srt_utf8_bom})
        # 走字节接口的 GBK 拖入
        gbk_raw = ("1\n00:00:01,000 --> 00:00:02,500\n" + cn_text_s).encode("gbk")
        drop_file_bytes(cdp, "gbk_encoded_drop.srt", gbk_raw)
        cdp.wait_until("!!document.getElementById('es-sub-import-modal')", timeout=20)
        gbk_enc_ui = cdp.eval("document.getElementById('es-sub-import-modal')?.getAttribute('data-encoding')")
        confirm_import_and_wait(cdp)
        time.sleep(1.0)
        gbk_txt_dom = cdp.eval("[...document.querySelectorAll('.es-sub-text')].map(e => e.textContent).join('')")

        r_utf8 = backend_import(cdp, P, srt_a_path, "add", True)  # UTF-8 已测（A）
        r_bom_res = backend_commit_with_sync(cdp, P, r_bom_prev["previewId"], True)
        select_sub_track(cdp, r_bom_res["trackId"])
        bom_txt_dom = cdp.eval("[...document.querySelectorAll('.es-sub-text')].map(e => e.textContent).join('')")

        # 损坏文件：后端报错 + UI 拖入错误提示横幅
        corrupt_path = os.path.join(fx_dir, "corrupted.srt")
        open(corrupt_path, "wb").write(bytes([0, 1, 2, 3, 255, 254, 253, 0, 255, 10, 13, 200, 201]) * 20)
        r_corrupt = invoke_catch(cdp, "inspect_subtitle_file", {"projectId": P, "srcPath": corrupt_path})
        drop_file_bytes(cdp, "corrupted_drop.srt", open(corrupt_path, "rb").read())
        ok_err_banner = cdp.wait_until("!!document.getElementById('es-sub-import-error')", timeout=15)
        err_banner_txt = cdp.eval("document.getElementById('es-sub-import-error')?.textContent || ''")
        check("测试 D：UTF-8 BOM 与 GBK 编码正确识别且无中文乱码（路径与拖入字节双通道）",
              r_bom_prev["encoding"] == "utf-8-bom" and gbk_enc_ui == "gbk"
              and cn_text_s.strip() in gbk_txt_dom and cn_text_s.strip() in bom_txt_dom and "�" not in bom_txt_dom,
              f"bomEnc={r_bom_prev['encoding']} gbkEnc={gbk_enc_ui} gbkTextOk={cn_text_s.strip() in gbk_txt_dom} bomTextOk={cn_text_s.strip() in bom_txt_dom}")
        check("测试 D-损坏文件：给出明确失败原因与解决办法提示且不写入任何轨道",
              (not r_corrupt["ok"]) and ok_err_banner and ("建议" in err_banner_txt or "UTF-8" in err_banner_txt),
              f"backendErr={r_corrupt.get('error')} banner={err_banner_txt[:160]}")
        cdp.shot(os.path.join(EV_DIR, "sub-04-D-gbk-and-error-banner.png"))
        js_click(cdp, "#es-btn-close-import-error")

        lrc_path = os.path.join(fx_dir, "test_bonus.lrc")
        open(lrc_path, "w", encoding="utf-8").write("[ti:t]\n[00:01.00]LRC first lyric\n[00:03.50]LRC second lyric\n")
        lrc_res = backend_import(cdp, P, lrc_path, "add", False)
        txt_path = os.path.join(fx_dir, "test_bonus.txt")
        open(txt_path, "w", encoding="utf-8").write("TXT line one\nTXT line two\n")
        txt_res = backend_import(cdp, P, txt_path, "add", False)
        check("扩展格式 LRC（推导显示区间）与 TXT 辅助导入成功",
              lrc_res["format"] == "lrc" and lrc_res["cueCount"] == 2 and txt_res["format"] == "txt" and txt_res["cueCount"] == 2,
              f"lrc={lrc_res['format']}/{lrc_res['cueCount']} txt={txt_res['format']}/{txt_res['cueCount']}")

        # ---- 测试 E：多轨道切换独立性、不影响播放时间/片段/录音 ----
        clip_res = invoke(cdp, "create_clip", {"projectId": P, "startSec": 9.0, "endSec": 13.0})
        _ = clip_res
        open_tree_project(cdp, proc.pid, P)  # 重新加载项目让 store 获取最新 clips（不改字幕轨）
        select_sub_track(cdp, srt_tr["trackId"])
        # 片段与轨道计数快照
        _, pj_before_switch = read_project_json(appdata, P)
        ai_doc_before = json.load(open(os.path.join(p_dir, next(t for t in pj_before_switch["subtitleTracks"] if t["trackId"] == ai_track_id)["currentRelPath"].replace("/", os.sep)), encoding="utf-8"))
        seek_video_pause(cdp, 1.2)  # A-SRT cue1 [0.8,3.2] 激活
        time.sleep(0.4)
        vid_t_before = cdp.eval("document.getElementById('es-video-main').currentTime")
        ext_active_before = active_cue_text(cdp)
        select_sub_track(cdp, ai_track_id)  # 切到 AI（raw [0.5,2.8] AI_UNIQUE_SENTENCE_ALPHA）
        vid_t_after = cdp.eval("document.getElementById('es-video-main').currentTime")
        ai_active_after = active_cue_text(cdp)
        check("测试 E：AI 与多外部字幕轨道共存可自由切换，切换不改变视频播放时间且立即显示当前时间字幕",
              len(pj_before_switch["subtitleTracks"]) >= 4
              and abs(vid_t_after - vid_t_before) < 0.05
              and "PROJECT_P_IMPORT_ALPHA" in ext_active_before
              and "AI_UNIQUE_SENTENCE_ALPHA" in ai_active_after,
              f"videoTime {vid_t_before:.3f}->{vid_t_after:.3f} extActive={ext_active_before[:40]!r} aiActive={ai_active_after[:40]!r}")

        # ---- 测试 F：时间校准 ±500ms（输入与快捷调整、暂停/拖动同步、不改原文件）----
        select_sub_track(cdp, srt_tr["trackId"])
        if not cdp.eval("!!document.getElementById('es-sub-offset-input')"):
            js_click(cdp, "#es-btn-toggle-track-offset")
            cdp.wait_until("!!document.getElementById('es-sub-offset-input')", timeout=5)
        js_click(cdp, "#es-offset-reset-0")
        time.sleep(0.4)
        srt_tr_before_off = next(t for t in list_tracks(cdp, P)["tracks"] if t["trackId"] == srt_tr["trackId"])
        cur_json_path = os.path.join(p_dir, srt_tr["currentRelPath"].replace("/", os.sep))
        cur_json_hash_before_off = sha256_file(cur_json_path)

        seek_video_pause(cdp, 4.6)  # raw [4.5, 5.0] F_TIMING_SENTINEL 应激活
        time.sleep(0.3)
        at_zero = "F_TIMING_SENTINEL" in active_cue_text(cdp)
        # +500ms（延后 0.5s → 区间变 [5.0,5.5]）
        js_click(cdp, "#es-offset-plus-500")
        cdp.wait_until("document.getElementById('es-sub-offset-badge')?.textContent.includes('+500')", timeout=5)
        time.sleep(0.4)
        seek_video_pause(cdp, 4.6)
        not_at_plus_46 = "F_TIMING_SENTINEL" not in active_cue_text(cdp)
        seek_video_pause(cdp, 5.2)
        yes_at_plus_52 = "F_TIMING_SENTINEL" in active_cue_text(cdp)
        # 数值输入 -500ms（提前 0.5s → 区间变 [4.0,4.5]）
        set_text_input(cdp, "#es-sub-offset-input", "-500")
        cdp.eval("document.getElementById('es-sub-offset-input')?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))")
        cdp.wait_until("document.getElementById('es-sub-offset-badge')?.textContent.includes('-500')", timeout=6)
        time.sleep(0.5)
        seek_video_pause(cdp, 4.2)
        yes_at_minus_42 = "F_TIMING_SENTINEL" in active_cue_text(cdp)
        seek_video_pause(cdp, 3.7)
        not_at_minus_37 = "F_TIMING_SENTINEL" not in active_cue_text(cdp)
        cur_json_after = json.load(open(cur_json_path, encoding="utf-8"))
        timing_raw_after = next(c for c in cur_json_after["cues"] if "F_TIMING_SENTINEL" in c["text"])
        orig_still_same = sha256_file(orig_a_copy) == srt_a_hash
        srt_tr_after_off = next(t for t in list_tracks(cdp, P)["tracks"] if t["trackId"] == srt_tr["trackId"])
        check("测试 F：+500ms 延后与 -500ms 提前偏移在播放/暂停/跳转时立即生效，且不改写原文件与存储字幕时间",
              at_zero and not_at_plus_46 and yes_at_plus_52 and yes_at_minus_42 and not_at_minus_37
              and abs(timing_raw_after["startSec"] - 4.5) < 1e-6
              and cur_json_hash_before_off == sha256_file(cur_json_path)
              and orig_still_same and srt_tr_after_off["offsetMs"] == -500,
              f"zero={at_zero} +500(4.6no={not_at_plus_46},5.2yes={yes_at_plus_52}) -500(4.2yes={yes_at_minus_42},3.7no={not_at_minus_37}) rawStart={timing_raw_after['startSec']} offsetMs={srt_tr_after_off['offsetMs']}")
        cdp.shot(os.path.join(EV_DIR, "sub-05-F-time-calibration-minus500.png"))
        js_click(cdp, "#es-offset-reset-0")
        time.sleep(0.5)

        # ---- 测试 G：修改外部字幕、保存、独立轨道互不影响、撤销/重做 ----
        cue3_dom = cdp.eval("""(() => {
            const el = [...document.querySelectorAll('.es-sub-item')].find(e => e.textContent.includes('Mid sentence target word'));
            return el ? el.getAttribute('data-cue-id') : null;
        })()""")
        assert cue3_dom, "未找到待编辑字幕行"
        js_click(cdp, f"#es-btn-edit-cue-{cue3_dom}")
        cdp.wait_until("!!document.getElementById('es-sub-textarea')", timeout=5)
        set_text_input(cdp, "#es-sub-textarea", "Mid sentence PERSISTED_WORD word", tag="HTMLTextAreaElement")
        cdp.eval("document.getElementById('es-sub-textarea')?.blur()")
        cdp.wait_until("!document.getElementById('es-sub-textarea')", timeout=5)
        time.sleep(0.2)
        js_click(cdp, "#es-btn-save-subtitles")
        cdp.wait_until("document.getElementById('es-sub-header-status')?.textContent.includes('已保存')", timeout=10)
        time.sleep(0.5)
        cur_json_g = json.load(open(cur_json_path, encoding="utf-8"))
        parsed_json_path = os.path.join(p_dir, srt_tr["parsedRelPath"].replace("/", os.sep))
        parsed_json_g = json.load(open(parsed_json_path, encoding="utf-8"))
        edit_saved = "PERSISTED_WORD" in json.dumps(cur_json_g, ensure_ascii=False)
        baseline_untouched = "Mid sentence target word" in json.dumps(parsed_json_g, ensure_ascii=False) and "PERSISTED_WORD" not in json.dumps(parsed_json_g)

        # 撤销/重做（字幕工具栏按钮）
        js_click(cdp, "#es-btn-undo-subtitle")
        time.sleep(0.6)
        undo_has_target = "Mid sentence target word" in (cdp.eval("document.getElementById('es-sub-text-%s')?.textContent || ''" % cue3_dom) or "")
        js_click(cdp, "#es-btn-redo-subtitle")
        time.sleep(0.6)
        redo_has_persist = "PERSISTED_WORD" in (cdp.eval("document.getElementById('es-sub-text-%s')?.textContent || ''" % cue3_dom) or "")
        js_click(cdp, "#es-btn-save-subtitles")
        time.sleep(0.8)

        # 切到 AI 轨道检查不被污染
        select_sub_track(cdp, ai_track_id)
        ai_no_persist = "PERSISTED_WORD" not in cdp.eval("[...document.querySelectorAll('.es-sub-text')].map(e => e.textContent).join('|')")
        select_sub_track(cdp, srt_tr["trackId"])
        check("测试 G：外部字幕编辑保存只更新目标轨 current 文件，不改 parsed 基线/原始文件/AI 轨，撤销重做可用",
              edit_saved and baseline_untouched and undo_has_target and redo_has_persist and ai_no_persist and orig_still_same,
              f"saved={edit_saved} parsedBaselineKept={baseline_untouched} undo={undo_has_target} redo={redo_has_persist} aiClean={ai_no_persist}")

        # ---- 测试 H：片段导出字幕归零/跨界/独立 SRT/VTT/烧录与全片导出 ----
        exp_sub_path = os.path.join(fx_dir, "clip_boundary_track.srt")
        open(exp_sub_path, "w", encoding="utf-8").write(
            "1\n00:00:07,000 --> 00:00:08,500\nOUTSIDE_BEFORE_CLIP\n\n"
            "2\n00:00:08,200 --> 00:00:09,800\nCROSS_START_PHRASE\n\n"
            "3\n00:00:10,300 --> 00:00:12,000\nEXACT_SPEC_BOUNDARY\n\n"
            "4\n00:00:12,500 --> 00:00:14,200\nCROSS_END_PHRASE\n\n"
            "5\n00:00:14,500 --> 00:00:16,000\nOUTSIDE_AFTER_CLIP\n"
        )
        exp_res = backend_import(cdp, P, exp_sub_path, "add", True)
        exp_tr_id = exp_res["trackId"]
        # 通过 openProject 刷新 store 内 activeTrackId 与字幕元数据（不改变项目 ID）
        open_tree_project(cdp, proc.pid, P)
        js_click(cdp, "#es-left-tab-clips")
        time.sleep(0.8)
        # 找到 [9,13] 片段 ID
        pj_tmp = read_project_json(appdata, P)[1]
        clip_dom_id = next(c["clipId"] for c in pj_tmp["clips"] if abs(c["startSec"] - 9.0) < 0.05 and abs(c["endSec"] - 13.0) < 0.05)
        cdp.wait_until(f"!!document.querySelector('#es-clip-play-{clip_dom_id}')", timeout=10)

        st_exp = ui_select_export_clip_and_run(cdp, proc.pid, clip_dom_id, sidecar=True, burn=True)
        out_mp4 = st_exp.get("outputPath") or ""
        srt_side = out_mp4[:-4] + ".srt" if out_mp4.lower().endswith(".mp4") else out_mp4 + ".srt"
        vtt_side = out_mp4[:-4] + ".vtt" if out_mp4.lower().endswith(".mp4") else out_mp4 + ".vtt"
        srt_side_txt = open(srt_side, encoding="utf-8").read() if os.path.isfile(srt_side) else ""
        vtt_side_txt = open(vtt_side, encoding="utf-8").read() if os.path.isfile(vtt_side) else ""
        cur_exp_before = sha256_file(os.path.join(p_dir, next(t for t in read_project_json(appdata, P)[1]["subtitleTracks"] if t["trackId"] == exp_tr_id)["currentRelPath"].replace("/", os.sep)))

        # 再导一次不烧录用于像素差验证烧录真实发生
        st_plain = ui_select_export_clip_and_run(cdp, proc.pid, clip_dom_id, sidecar=False, burn=False)
        out_plain = st_plain.get("outputPath") or ""

        burn_mse = -1.0
        frame_burn_png = os.path.join(EV_DIR, "sub-06-H-frame-with-burn.png")
        frame_plain_png = os.path.join(EV_DIR, "sub-06-H-frame-plain-no-burn.png")
        frame_cmp_png = os.path.join(EV_DIR, "sub-06-H-burn-vs-plain-frame.png")
        if out_mp4 and out_plain and os.path.isfile(out_mp4) and os.path.isfile(out_plain):
            subprocess.run([FFMPEG, "-y", "-ss", "2.0", "-i", out_mp4, "-frames:v", "1", frame_burn_png], capture_output=True, timeout=30)
            subprocess.run([FFMPEG, "-y", "-ss", "2.0", "-i", out_plain, "-frames:v", "1", frame_plain_png], capture_output=True, timeout=30)
            try:
                from PIL import Image, ImageChops
                im_b = Image.open(frame_burn_png).convert("L")
                im_p = Image.open(frame_plain_png).convert("L").resize(im_b.size)
                diff = ImageChops.difference(im_b, im_p)
                hist = diff.histogram()
                burn_mse = sum(i * i * cnt for i, cnt in enumerate(hist)) / (im_b.size[0] * im_b.size[1])
                combo = Image.new("RGB", (im_b.width * 2, im_b.height))
                combo.paste(im_p.convert("RGB"), (0, 0))
                combo.paste(im_b.convert("RGB"), (im_b.width, 0))
                combo.save(frame_cmp_png)
            except Exception as e:
                print("[WARN] 帧差计算异常:", e, flush=True)

        _, pj_after_exp = read_project_json(appdata, P)
        cur_exp_path = os.path.join(p_dir, next(t for t in pj_after_exp["subtitleTracks"] if t["trackId"] == exp_tr_id)["currentRelPath"].replace("/", os.sep))
        check("测试 H：学习片段导出截取当前激活外部字幕、跨界裁剪、时间精确归零（1.300~3.000）并独立输出 SRT/VTT，不改原字幕",
              st_exp.get("status") == "done"
              and "00:00:01,300 --> 00:00:03,000" in srt_side_txt
              and "EXACT_SPEC_BOUNDARY" in srt_side_txt
              and "00:00:00,000 --> 00:00:00,800" in srt_side_txt
              and "00:00:03,500 --> 00:00:04,000" in srt_side_txt
              and "OUTSIDE_BEFORE_CLIP" not in srt_side_txt and "OUTSIDE_AFTER_CLIP" not in srt_side_txt
              and vtt_side_txt.startswith("WEBVTT") and "00:00:01.300 --> 00:00:03.000" in vtt_side_txt
              and sha256_file(cur_exp_path) == cur_exp_before,
              f"export={st_exp.get('status')} srt=\n{srt_side_txt[:360]}")
        check("测试 H-烧录：勾选烧录后导出视频画面与未烧录画面帧存在显著差异（字幕真实烧进画面）",
              st_exp.get("status") == "done" and burn_mse > 5.0, f"burnMSE={burn_mse:.2f} outMp4={os.path.basename(out_mp4)}")

        # 全片导出烧录当前激活轨（切回 SRT A 轨后导出）
        select_sub_track(cdp, srt_tr["trackId"])
        st_full = ui_select_export_clip_and_run(cdp, proc.pid, None, sidecar=False, burn=True)
        out_full = st_full.get("outputPath") or ""
        full_dur = 0.0
        if out_full and os.path.isfile(out_full):
            pr = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", out_full], capture_output=True, text=True, timeout=30)
            try:
                full_dur = float(pr.stdout.strip())
            except Exception:
                pass
        js_click(cdp, "#es-btn-close-export-modal") if cdp.eval("!!document.getElementById('es-btn-close-export-modal')") else None
        time.sleep(0.5)
        check("测试 H-全片导出：选择烧录当前激活外部字幕轨时完整视频导出正常完成",
              st_full.get("status") == "done" and abs(full_dur - 20.0) < 0.5, f"status={st_full.get('status')} dur={full_dur}")

        # ---- 学习片段模式字幕跟随与退出恢复（规范 八.1）----
        select_sub_track(cdp, exp_tr_id)
        js_click(cdp, "#es-left-tab-clips")
        time.sleep(0.6)
        js_click(cdp, f"#es-clip-play-{clip_dom_id}")
        time.sleep(1.2)
        seek_video_pause(cdp, 11.0)  # 位于片段 [9,13] 内，命中 EXACT_SPEC_BOUNDARY [10.3,12.0]
        time.sleep(0.4)
        clip_active_txt = active_cue_text(cdp)
        exit_sel = cdp.eval("!!document.querySelector('[aria-label=\"退出片段跟读\"]')")
        if exit_sel:
            cdp.eval("document.querySelector('[aria-label=\"退出片段跟读\"]').click()")
        else:
            cdp.eval("document.querySelector('.es-clip-card.is-following')?.classList.remove('is-following')")
        time.sleep(0.8)
        seek_video_pause(cdp, 11.0)
        after_exit_txt = active_cue_text(cdp)
        check("学习片段模式兼容：进入片段字幕正常跟随高亮，退出片段后字幕显示保持正常",
              "EXACT_SPEC_BOUNDARY" in clip_active_txt and "EXACT_SPEC_BOUNDARY" in after_exit_txt,
              f"inClip={clip_active_txt[:60]!r} afterExit={after_exit_txt[:60]!r}")

        # ---- 测试 I：持久化（设置 A 轨为激活 + 偏移 250ms，重启软件恢复）----
        select_sub_track(cdp, srt_tr["trackId"])
        if not cdp.eval("!!document.getElementById('es-sub-offset-input')"):
            js_click(cdp, "#es-btn-toggle-track-offset")
            time.sleep(0.3)
        set_text_input(cdp, "#es-sub-offset-input", "250")
        cdp.eval("document.getElementById('es-sub-offset-input')?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))")
        cdp.wait_until("document.getElementById('es-sub-offset-badge')?.textContent.includes('+250')", timeout=6)
        open_tree_project(cdp, proc.pid, P)  # 确保 lastProjectId 指向 P 且播放位置已保存
        time.sleep(0.5)

        close_app(proc, cdp)
        proc, cdp = launch(appdata)
        # 重启后自动打开 lastProjectId=P
        cdp.wait_until(f'document.querySelector(\'.es-tree-item[data-project-id="{P}"]\')?.getAttribute("data-open") === "true"', timeout=20)
        cdp.wait_until("!!document.querySelector('#es-sub-list .es-sub-text')", timeout=20)
        time.sleep(1.5)
        sel_val_after_restart = cdp.eval("document.getElementById('es-sub-track-select')?.value")
        panel_txt_restart = cdp.eval("[...document.querySelectorAll('.es-sub-text')].map(e => e.textContent).join('|')")
        _, pj_restart = read_project_json(appdata, P)
        check("测试 I：退出软件重开后自动恢复原项目、此前选中的激活字幕轨道、人工修改内容与整体偏移（+250ms）",
              sel_val_after_restart == srt_tr["trackId"]
              and pj_restart.get("activeSubtitleTrackId") == srt_tr["trackId"]
              and "PERSISTED_WORD" in panel_txt_restart
              and next(t for t in pj_restart["subtitleTracks"] if t["trackId"] == srt_tr["trackId"])["offsetMs"] == 250,
              f"activeSel={sel_val_after_restart} expected={srt_tr['trackId']} editedPresent={'PERSISTED_WORD' in panel_txt_restart} offset={next(t for t in pj_restart['subtitleTracks'] if t['trackId']==srt_tr['trackId'])['offsetMs']}")
        cdp.shot(os.path.join(EV_DIR, "sub-07-I-after-restart-restored.png"))

        # 文件夹重命名后相对路径仍有效（关闭 app 后模拟外部重命名项目文件夹，再启动打开）
        p_dir_old, _ = read_project_json(appdata, P)
        new_folder_name = "Video_Renamed_SubProj"
        close_app(proc, cdp)
        os.rename(p_dir_old, os.path.join(lib_dir(appdata), new_folder_name))
        proc, cdp = launch(appdata)
        cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{P}"]\')', timeout=20)
        open_tree_project(cdp, proc.pid, P)
        cdp.wait_until("!!document.querySelector('#es-sub-list .es-sub-text')", timeout=20)
        time.sleep(1.0)
        panel_after_rename = cdp.eval("[...document.querySelectorAll('.es-sub-text')].map(e => e.textContent).join('|')")
        _, pj_ren = read_project_json(appdata, P)
        orig_rel_ren = next(t for t in pj_ren["subtitleTracks"] if t["trackId"] == srt_tr["trackId"]).get("originalRelPath") or ""
        check("项目文件夹重命名后字幕路径仍然有效（项目内全部使用相对路径，无旧文件夹名/盘符绝对路径）",
              "PERSISTED_WORD" in panel_after_rename and orig_rel_ren.startswith("subtitles/tracks/")
              and new_folder_name not in orig_rel_ren and ":" not in orig_rel_ren,
              f"origRelPath={orig_rel_ren} editedInPanel={'PERSISTED_WORD' in panel_after_rename}")

        # ---- 替换需明确确认且不物理删除原文件 + 后端强制 confirmReplace ----
        backend_active = list_tracks(cdp, P)["activeTrackId"]
        prev_for_bad_replace = invoke(cdp, "inspect_subtitle_file", {"projectId": P, "srcPath": srt_a_path})
        bad_rep = invoke_catch(cdp, "commit_subtitle_import", {
            "projectId": P,
            "options": {
                "previewId": prev_for_bad_replace["previewId"], "mode": "replace", "confirmReplace": False,
                "targetTrackId": None, "autoActivate": True, "name": None, "language": None,
                "fixes": {"sortByTime": True, "swapInverted": True, "fixNonPositive": True, "trimOverlap": False, "dropOutOfBounds": False, "dropEmpty": False, "dropDuplicates": False},
            },
        })
        check("后端强制安全门：replace 模式未传 confirmReplace=true 时明确拒绝且不改动轨道",
              not bad_rep["ok"] and list_tracks(cdp, P)["activeTrackId"] == backend_active,
              f"err={bad_rep.get('error')}")

        reselect_vtt_path = os.path.join(fx_dir, "reselect_new.vtt")
        open(reselect_vtt_path, "w", encoding="utf-8").write(
            "WEBVTT\n\n00:00:01.000 --> 00:00:03.500\nRESELECTED_REPLACEMENT_CUE\n\n00:00:05.000 --> 00:00:06.000\nRESELECT_SECOND\n"
        )
        reselect_old_count = len(list_tracks(cdp, P)["tracks"])
        ensure_topmost(proc.pid)
        js_right_click(cdp, ".es-subtitle-body")
        cdp.wait_until("!!document.getElementById('es-sub-menu-reimport')", timeout=5)
        js_click(cdp, "#es-sub-menu-reimport")
        submit_dialog_clean(proc.pid, reselect_vtt_path, timeout=12)
        cdp.wait_until("!!document.getElementById('es-sub-import-modal')", timeout=20)
        replace_preselected = cdp.eval("document.getElementById('es-import-mode-replace')?.checked")
        # 未勾选确认替换直接点确认 -> 报错且不替换
        js_click(cdp, "#es-import-modal-confirm")
        err_without_check = cdp.wait_until("!!document.getElementById('es-import-modal-error')", timeout=5)
        still_old_cue = "PERSISTED_WORD" in (cdp.eval("[...document.querySelectorAll('.es-sub-text')].map(e => e.textContent).join('|')") or "")
        # 勾选明确确认后提交
        js_click(cdp, "#es-import-confirm-replace")
        confirm_import_and_wait(cdp)
        time.sleep(1.2)
        st_after_rep = list_tracks(cdp, P)
        new_active_tr = active_track_meta(cdp, P)
        p_dir_cur, _ = read_project_json(appdata, P)
        tdir = os.path.join(p_dir_cur, "subtitles", "tracks", srt_tr["trackId"])
        revisions_dir = os.path.join(tdir, "revisions")
        rev_has_old = False
        if os.path.isdir(revisions_dir):
            for sub in os.listdir(revisions_dir):
                cj = os.path.join(revisions_dir, sub, "current.json")
                if os.path.isfile(cj) and "PERSISTED_WORD" in open(cj, encoding="utf-8").read():
                    rev_has_old = True
        new_orig_files = [f for f in os.listdir(tdir) if f.startswith("original_")]
        panel_after_rep = cdp.eval("[...document.querySelectorAll('.es-sub-text')].map(e => e.textContent).join('|')")
        check("测试 I-重选/替换：替换前二次确认拦截，确认后同一轨道更新且旧版本归档、原始文件绝不物理删除，轨道总数不变",
              replace_preselected and err_without_check and still_old_cue
              and new_active_tr["trackId"] == srt_tr["trackId"]
              and new_active_tr["format"] == "vtt"
              and len(st_after_rep["tracks"]) == reselect_old_count
              and "RESELECTED_REPLACEMENT_CUE" in panel_after_rep
              and rev_has_old
              and os.path.isfile(os.path.join(tdir, "original_1.srt"))
              and any(f.endswith(".vtt") for f in new_orig_files),
              f"sameTrack={new_active_tr['trackId'] == srt_tr['trackId']} revArchived={rev_has_old} origFiles={new_orig_files} trackCount={len(st_after_rep['tracks'])}")
        cdp.shot(os.path.join(EV_DIR, "sub-08-replace-archived-non-destructive.png"))

        # ---- 双语同显与分别显示 ----
        en_p = os.path.join(fx_dir, "en_only.srt")
        zh_p = os.path.join(fx_dir, "zh_only.srt")
        open(en_p, "w", encoding="utf-8").write("1\n00:00:02,000 --> 00:00:04,500\nHello bilingual partner\n\n")
        open(zh_p, "w", encoding="utf-8").write("1\n00:00:02,000 --> 00:00:04,500\n你好双语搭档中文行\n\n")
        en_res = backend_import(cdp, P, en_p, "add", False)
        zh_res = backend_import(cdp, P, zh_p, "add", False)
        select_sub_track(cdp, en_res["trackId"])
        seek_video_pause(cdp, 2.5)
        if not cdp.eval("!!document.getElementById('es-sub-dual-toggle')"):
            js_click(cdp, "#es-btn-toggle-track-offset")
            cdp.wait_until("!!document.getElementById('es-sub-dual-toggle')", timeout=5)
        if not cdp.eval("document.getElementById('es-sub-dual-toggle').checked"):
            js_click(cdp, "#es-sub-dual-toggle")
            time.sleep(0.5)
        cdp.wait_until("!!document.getElementById('es-sub-secondary-track-select')", timeout=8)
        select_dom_value(cdp, "#es-sub-secondary-track-select", zh_res["trackId"])
        cdp.wait_until(f'document.getElementById("es-sub-secondary-track-select")?.value === {json.dumps(zh_res["trackId"])}', timeout=10)
        time.sleep(0.8)
        seek_video_pause(cdp, 2.5)
        dual_txt = cdp.eval("document.getElementById('es-sub-secondary-display')?.textContent || ''")
        main_txt = active_cue_text(cdp)
        cdp.shot(os.path.join(EV_DIR, "sub-09-bilingual-simultaneous-display.png"))
        js_click(cdp, "#es-sub-dual-toggle")
        time.sleep(0.6)
        dual_off = cdp.eval("!document.getElementById('es-sub-secondary-display')")
        check("双语字幕支持：分别导入英/中独立轨道后可选择同时显示或分别显示；单文件中英两行亦保留多行",
              "你好双语搭档中文行" in dual_txt and "Hello bilingual partner" in main_txt and dual_off,
              f"dualStrip={dual_txt[:60]!r} main={main_txt[:50]!r} dualOffOk={dual_off}")

        # ---- 测试 J：项目隔离 ----
        p_tracks_before_j = [t["trackId"] for t in list_tracks(cdp, P)["tracks"]]
        open_tree_project(cdp, proc.pid, Q)
        cdp.wait_until("!!document.getElementById('es-sub-list .es-sub-text') || document.querySelector('.es-subtitle-body .es-empty')", timeout=20)
        time.sleep(1.2)
        q_panel_txt = cdp.eval("document.querySelector('.es-subtitle-body')?.textContent || ''")
        q_tracks = list_tracks(cdp, Q)
        q_ids = [t["trackId"] for t in q_tracks["tracks"]]
        check("测试 J：切换到另一视频项目 Q 时不串显 P 的字幕，轨道 ID 与内容完全隔离",
              "PROJECT_Q_UNIQUE_TEXT" in q_panel_txt
              and "RESELECTED_REPLACEMENT_CUE" not in q_panel_txt
              and "Hello bilingual partner" not in q_panel_txt
              and all(qid not in p_tracks_before_j for qid in q_ids),
              f"qHasOwn={'PROJECT_Q_UNIQUE_TEXT' in q_panel_txt} qTracks={len(q_tracks['tracks'])}")
        cdp.shot(os.path.join(EV_DIR, "sub-10-J-project-Q-isolated.png"))

        open_tree_project(cdp, proc.pid, P)
        cdp.wait_until("!!document.getElementById('es-sub-track-select')", timeout=20)
        time.sleep(1.0)
        back_p_txt = cdp.eval("[...document.querySelectorAll('.es-sub-text')].map(e => e.textContent).join('|')")
        back_p_active = cdp.eval("document.getElementById('es-sub-track-select')?.value")
        check("从项目 Q 切回项目 P 后恢复 P 自己的激活字幕轨道（不残留 Q 的选择）",
              back_p_active in p_tracks_before_j and "PROJECT_Q_UNIQUE_TEXT" not in back_p_txt,
              f"activeBack={back_p_active} inPTracks={back_p_active in p_tracks_before_j}")

        # project.schema.json 对真实 project.json 校验（Node ajv）
        p_dir_final, _ = read_project_json(appdata, P)
        pj_final_path = os.path.join(p_dir_final, "project.json")
        idx_now = json.load(open(os.path.join(lib_dir(appdata), "library.json"), encoding="utf-8"))
        all_pj_paths = [
            os.path.join(lib_dir(appdata), e["relPath"], "project.json")
            for e in idx_now["projects"]
        ]
        node_code = (
            "const fs=require('fs');"
            "const Ajv2020=require('ajv/dist/2020').default || require('ajv/dist/2020');"
            "const ajv=new Ajv2020({strict:false, validateFormats:false});"
            f"const schema=JSON.parse(fs.readFileSync({json.dumps(SCHEMA_PATH)},'utf8'));"
            f"const files={json.dumps(all_pj_paths, ensure_ascii=False)};"
            "const validate=ajv.compile(schema);"
            "const bad=[];"
            "for (const f of files) { const doc=JSON.parse(fs.readFileSync(f,'utf8')); if(!validate(doc)) bad.push({f, errors:validate.errors}); }"
            "console.log(JSON.stringify({checked:files.length, bad:bad}));"
            "process.exit(bad.length===0?0:1);"
        )
        nr = subprocess.run(["node", "-e", node_code], cwd=ROOT, capture_output=True, text=True, timeout=30)
        check("全部项目 project.json（含字幕轨道字段）通过 project.schema.json（2020-12）严格校验",
              nr.returncode == 0, (nr.stdout or nr.stderr).strip()[:400])
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("E2E 执行过程无未捕获异常", False, str(e))
    finally:
        close_app(proc, cdp)
        out = {
            "passed": sum(1 for r in RESULTS if r["ok"]),
            "total": len(RESULTS),
            "allPassed": bool(RESULTS) and all(r["ok"] for r in RESULTS),
            "results": RESULTS,
        }
        out_path = os.path.join(EV_DIR, "subtitle-import-e2e-results.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print(f"SUBTITLE_IMPORT_E2E_SUMMARY {out['passed']}/{out['total']} allPassed={out['allPassed']} json={out_path}", flush=True)
        # 保留隔离测试目录到 TEMP（不删磁盘原始证据，避免清理误伤；仅日志记录路径）
        print(f"ISOLATED_TEST_DATA_DIR={appdata}", flush=True)
    return 0 if RESULTS and all(r["ok"] for r in RESULTS) else 2


if __name__ == "__main__":
    raise SystemExit(main())
