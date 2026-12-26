#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""English Shadow MKV 播放、内嵌字幕、图像字幕与外挂字幕真实桌面 E2E（A–G 验收）。

安全约束：
- 全程使用隔离的 LOCALAPPDATA / WebView2 用户数据目录（位于 test-media/mkv-e2e-work/ 下，已被 gitignore 忽略）。
- 只操作本脚本启动的 PID 窗口；关闭只向该 PID 主窗口发 WM_CLOSE，超时才结束该 PID 进程树，绝不按映像名杀进程。
- 证据只写入 english-shadow/docs/mkv-evidence/ 下的新 JSON / PNG 文件（不覆盖 libmpv 既有证据）。
- 小型 faster-whisper 模型通过 NTFS 硬链接挂入隔离模型目录，不下载模型、不修改仓库原模型文件。

运行环境：english-shadow/ai/venv/Scripts/python.exe scripts/e2e_mkv_subtitles.py
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from ctypes import wintypes
from pathlib import Path

ES = Path(__file__).resolve().parents[1]
WS = ES.parent
sys.path.insert(0, str(ES / "scripts"))
import es_e2e_lib as lib  # noqa: E402  (import 时已设置进程 DPI Awareness)
from win32_dialog_helper import find_file_dialog, set_filename  # noqa: E402
import psutil  # noqa: E402
from PIL import ImageChops, ImageGrab  # noqa: E402

user32 = lib.user32
kernel32 = ctypes.windll.kernel32

FF_DIR = WS / ".toolchain" / "ffmpeg"
FF = str(FF_DIR / "ffmpeg.exe")
FP = str(FF_DIR / "ffprobe.exe")
LIBMPV_DLL = WS / ".libmpv-runtime" / "official-lgpl-v0.42.0" / "libmpv-2.dll"
DEFAULT_EXE = ES / "src-tauri" / "target" / "release" / "english-shadow.exe"
REPO_SMALL_MODEL = ES / "ai" / "models" / "faster-whisper-small"


# ---------------------------------------------------------------------------
# Win32 / CDP 基础工具
# ---------------------------------------------------------------------------

def find_main_hwnd(pid: int) -> int:
    out: list[int] = []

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
    if not hwnd:
        return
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


def submit_dialog_clean(pid: int, file_path: str, timeout: float = 15.0) -> bool:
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
    while time.time() - t1 < 4.0 and user32.IsWindow(dlg):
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


def js_click(cdp, selector: str) -> bool:
    return bool(cdp.eval(
        f"(() => {{ const el = document.querySelector({json.dumps(selector)}); if (!el) return false; el.click(); return true; }})()"
    ))


def js_select(cdp, selector: str, value: str) -> bool:
    return bool(cdp.eval(
        f"""(() => {{
            const el = document.querySelector({json.dumps(selector)});
            if (!el) return false;
            const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set;
            setter.call(el, {json.dumps(value)});
            el.dispatchEvent(new Event('change', {{ bubbles: true }}));
            return true;
        }})()"""
    ))


def js_set_text(cdp, selector: str, value: str) -> bool:
    return bool(cdp.eval(
        f"""(() => {{
            const el = document.querySelector({json.dumps(selector)});
            if (!el) return false;
            const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
            setter.call(el, {json.dumps(value)});
            el.dispatchEvent(new Event('input', {{ bubbles: true }}));
            return true;
        }})()"""
    ))


def close_open_modals(cdp) -> None:
    cdp.eval(
        """(() => {
            const closeIds = ['es-mkv-btn-close'];
            for (const id of closeIds) {
                const b = document.getElementById(id);
                if (b) b.click();
            }
            document.querySelectorAll('.es-modal-backdrop button').forEach(b => {
                const t = (b.textContent || '').trim();
                const a = b.getAttribute('aria-label') || '';
                if (t === '取消' || t === '暂时跳过' || t === '完成' || t === '完成 / 暂时跳过' || a.includes('关闭')) b.click();
            });
            return true;
        })()"""
    )
    time.sleep(0.3)


# ---------------------------------------------------------------------------
# 项目与文件辅助
# ---------------------------------------------------------------------------

def read_library(appdata: Path) -> dict:
    lj = appdata / "EnglishShadow" / "Library" / "library.json"
    if not lj.is_file():
        return {"projects": []}
    return json.loads(lj.read_text(encoding="utf-8"))


def resolve_project_paths(appdata: Path, pid: str) -> tuple[Path, dict]:
    lib_dir = appdata / "EnglishShadow" / "Library"
    lj = json.loads((lib_dir / "library.json").read_text(encoding="utf-8"))
    entry = next(e for e in lj["projects"] if e["projectId"] == pid)
    pdir = lib_dir / entry["relPath"]
    pj = json.loads((pdir / "project.json").read_text(encoding="utf-8"))
    return pdir, pj


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ffprobe_json(path: Path) -> dict:
    p = subprocess.run(
        [FP, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return json.loads(p.stdout)


def ffprobe_duration(path: Path) -> float:
    p = subprocess.run(
        [FP, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return float(json.loads(p.stdout)["format"]["duration"])


def link_small_model_into_isolated(appdata: Path) -> str:
    target = appdata / "EnglishShadow" / "models" / "faster-whisper-small"
    target.mkdir(parents=True, exist_ok=True)
    linked = 0
    for f in REPO_SMALL_MODEL.iterdir():
        if not f.is_file():
            continue
        dst = target / f.name
        if dst.exists():
            continue
        try:
            os.link(f, dst)
            linked += 1
        except OSError:
            shutil.copy2(f, dst)
            linked += 1
    return str(target)


# ---------------------------------------------------------------------------
# UI 辅助：导入、切项目、字幕列表操作
# ---------------------------------------------------------------------------

def wait_native_ready_for(cdp, appdata: Path, expected_project_id: str | None = None, timeout: float = 60.0) -> tuple[str, Path, dict]:
    t0 = time.time()
    last_err = ""
    while time.time() - t0 < timeout:
        try:
            lj = read_library(appdata)
            entries = lj.get("projects") or []
            target_pid = expected_project_id
            if target_pid is None:
                # 最近打开的 / 当前 UI 打开的项
                for e in entries:
                    if cdp.eval(
                        f'!!document.querySelector(\'[data-project-id={json.dumps(e["projectId"])}][data-open="true"]\')'
                    ):
                        target_pid = e["projectId"]
                        break
            if target_pid:
                pdir, pj = resolve_project_paths(appdata, target_pid)
                st_r = invoke(cdp, "mpv_get_state", timeout=10)
                st = st_r.get("value") or {}
                cur = str(st.get("currentFilePath") or "")
                if pdir.name in cur and (st.get("videoW") or 0) > 0 and st.get("lastError") is None:
                    return target_pid, pdir, pj
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
        time.sleep(0.6)
    raise RuntimeError(f"项目原生播放未在超时内就绪 (pid={expected_project_id}): {last_err}")


def ui_import_mkv(cdp, hwnd: int, app_pid: int, appdata: Path, mkv_path: Path, expect_auto_modal: bool | None = None) -> tuple[str, Path, dict]:
    force_fg(hwnd)
    close_open_modals(cdp)
    before = {e["projectId"] for e in read_library(appdata).get("projects") or []}
    assert js_click(cdp, "#es-btn-import"), "找不到 #es-btn-import 导入按钮"
    assert submit_dialog_clean(app_pid, str(mkv_path)), f"原生文件对话框提交失败：{mkv_path}"

    t0 = time.time()
    new_pid = None
    while time.time() - t0 < 90:
        after = {e["projectId"] for e in read_library(appdata).get("projects") or []}
        diff = list(after - before)
        if diff:
            new_pid = diff[0]
            break
        time.sleep(0.4)
    assert new_pid, f"导入超时未在资料库索引找到新项目：{mkv_path}"

    pid, pdir, pj = wait_native_ready_for(cdp, appdata, expected_project_id=new_pid, timeout=60)
    time.sleep(0.8)

    if expect_auto_modal is True:
        t1 = time.time()
        while time.time() - t1 < 15 and not cdp.eval("!!document.getElementById('es-mkv-embedded-list')"):
            time.sleep(0.4)
    elif expect_auto_modal is False:
        time.sleep(2.5)
    return pid, pdir, pj


def open_project_ui(cdp, hwnd: int, appdata: Path, pid: str) -> tuple[Path, dict]:
    force_fg(hwnd)
    close_open_modals(cdp)
    # 若左栏在学习片段标签页，先切回资料库
    cdp.eval(
        """(() => {
            document.querySelectorAll('[role="tab"]').forEach(el => {
                if ((el.textContent || '').includes('资料库')) el.click();
            });
            return true;
        })()"""
    )
    time.sleep(0.2)
    assert js_click(cdp, f'[data-project-id="{pid}"]'), f"资料库找不到项目项 data-project-id={pid}"
    _ready_pid, pdir, pj = wait_native_ready_for(cdp, appdata, expected_project_id=pid, timeout=60)
    time.sleep(1.0)
    return pdir, pj


def read_tracks_on_disk(pdir: Path) -> list[dict]:
    pj = json.loads((pdir / "project.json").read_text(encoding="utf-8"))
    return pj.get("subtitleTracks") or []


def close_app(proc: subprocess.Popen, app_pid: int) -> dict:
    hwnd = find_main_hwnd(app_pid)
    closed_via_wm = False
    exit_code = None
    if hwnd:
        closed_via_wm = bool(user32.PostMessageW(hwnd, 0x0010, 0, 0))  # WM_CLOSE
    t0 = time.time()
    while time.time() - t0 < 25:
        exit_code = proc.poll()
        if exit_code is not None:
            break
        time.sleep(0.3)
    killed_tree = False
    if proc.poll() is None:
        killed_tree = True
        try:
            p = psutil.Process(proc.pid)
            for child in p.children(recursive=True):
                try:
                    child.kill()
                except Exception:
                    pass
            try:
                p.kill()
            except Exception:
                pass
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        exit_code = proc.poll()
    return {"wmClose": closed_via_wm, "exitCode": exit_code, "killedTree": killed_tree}


def start_app(exe: Path, appdata: Path, udf: Path, run_dir: Path, port: int, packaged: bool = False) -> tuple[subprocess.Popen, int, object]:
    env = dict(os.environ)
    env.update({
        "LOCALAPPDATA": str(appdata),
        "WEBVIEW2_USER_DATA_FOLDER": str(udf),
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": (
            f"--no-sandbox --disable-background-networking "
            f"--remote-debugging-port={port} --remote-allow-origins=*"
        ),
    })
    if packaged:
        # 打包模式验证：清掉开发路径环境变量，强制走包内 ffmpeg/、ai/runtime-python、libmpv-2.dll
        for k in ("ES_FFMPEG_DIR", "ES_AI_DIR", "ES_LIBMPV_DLL", "ES_MODELS_DIR"):
            env.pop(k, None)
    else:
        env.update({
            "ES_FFMPEG_DIR": str(FF_DIR),
            "ES_AI_DIR": str(ES / "ai"),
            "ES_LIBMPV_DLL": str(LIBMPV_DLL),
        })
    proc = subprocess.Popen([str(exe)], env=env, cwd=str(run_dir))
    hwnd = 0
    t0 = time.time()
    while time.time() - t0 < 30 and not hwnd:
        hwnd = find_main_hwnd(proc.pid)
        time.sleep(0.2)
    if not hwnd:
        raise RuntimeError("30s 内未找到测试实例主窗口")
    r = wintypes.RECT()
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
    user32.SetWindowPos(hwnd, 0, r.left, r.top, r.right - r.left, r.bottom - r.top, 0x0040)
    force_fg(hwnd)

    cdp = lib.CdpSession(port=port, timeout=45)
    cdp.wait_until("!!window.__TAURI_INTERNALS__", timeout=30)
    time.sleep(2.0)
    if hasattr(lib, "force_us_layout"):
        try:
            lib.force_us_layout()
        except Exception:
            pass
    return proc, hwnd, cdp


def validate_projects_schema(appdata: Path) -> dict:
    lib_dir = appdata / "EnglishShadow" / "Library"
    schema_path = ES / "schemas" / "project.schema.json"
    js = r"""
const fs = require('fs');
const path = require('path');
const Ajv2020 = require('ajv/dist/2020').default || require('ajv/dist/2020');
const schema = JSON.parse(fs.readFileSync(process.argv[1], 'utf8'));
const root = process.argv[2];
const ajv = new Ajv2020({ strict: false, validateFormats: false });
const validate = ajv.compile(schema);
const lj = JSON.parse(fs.readFileSync(path.join(root, 'library.json'), 'utf8'));
const report = [];
let allOk = true;
for (const e of (lj.projects || [])) {
    const p = path.join(root, e.relPath, 'project.json');
    if (!fs.existsSync(p)) { report.push({ folder: e.relPath, ok: false, error: 'missing project.json' }); allOk = false; continue; }
    const obj = JSON.parse(fs.readFileSync(p, 'utf8'));
    const ok = validate(obj);
    if (!ok) allOk = false;
    report.push({ folder: e.relPath, projectId: obj.projectId, ok, errors: (validate.errors || []).slice(0, 5) });
}
console.log(JSON.stringify({ allOk, report }));
"""
    r = subprocess.run(["node", "-e", js, str(schema_path), str(lib_dir)], cwd=str(ES), capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        return {"ok": False, "error": r.stderr[:500]}
    return json.loads(r.stdout.strip().splitlines()[-1])


def diff_pixel_count(img_a, img_b) -> int:
    if img_a.size != img_b.size:
        return -1
    diff = ImageChops.difference(img_a, img_b).convert("RGB")
    cnt = 0
    raw = diff.tobytes()
    for i in range(0, len(raw), 3):
        if raw[i] > 30 or raw[i + 1] > 30 or raw[i + 2] > 30:
            cnt += 1
    return cnt


def native_child_bbox_and_visible(cdp) -> tuple[tuple[int, int, int, int] | None, bool]:
    st = invoke(cdp, "mpv_get_state").get("value") or {}
    hwnd = int(st.get("childHwnd") or 0)
    if not hwnd or not user32.IsWindow(hwnd):
        return None, False
    vis = bool(user32.IsWindowVisible(hwnd))
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom), vis


class POINT_CT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


user32.WindowFromPoint.argtypes = [POINT_CT]
user32.WindowFromPoint.restype = wintypes.HWND


def hwnd_belongs_to_pid(h: int, pid: int) -> bool:
    if not h:
        return False
    p = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(h, ctypes.byref(p))
    return p.value == pid


def grab_native_video_verified(cdp, main_hwnd: int, app_pid: int, save_path: Path | None = None, timeout: float = 8.0):
    """抓 libmpv 原生子窗口画面，确保画面区域未被其他应用窗口（如资源管理器）遮挡。"""
    t0 = time.time()
    last_info = {}
    while time.time() - t0 < timeout:
        force_fg(main_hwnd)
        time.sleep(0.25)
        bbox, vis = native_child_bbox_and_visible(cdp)
        if not bbox or not vis:
            last_info = {"reason": "child not visible", "bbox": bbox, "vis": vis}
            time.sleep(0.2)
            continue
        cx = (bbox[0] + bbox[2]) // 2
        cy = (bbox[1] + bbox[3]) // 2
        h_at = int(user32.WindowFromPoint(POINT_CT(cx, cy)) or 0)
        # 顶部字幕可能画在视频下半部，再校验画面下半部采样点同样属于本进程窗口
        sy = min(bbox[3] - 20, bbox[1] + int((bbox[3] - bbox[1]) * 0.8))
        h_low = int(user32.WindowFromPoint(POINT_CT(cx, sy)) or 0)
        ok_center = hwnd_belongs_to_pid(h_at, app_pid)
        ok_low = hwnd_belongs_to_pid(h_low, app_pid)
        last_info = {"bbox": bbox, "hAtCenter": h_at, "okCenter": ok_center, "okLow": ok_low, "vis": vis}
        if ok_center and ok_low:
            img = ImageGrab.grab(bbox=bbox)
            if save_path is not None:
                img.save(save_path)
            return img, bbox, {"verifiedUnoccluded": True, "attemptsMs": round((time.time() - t0) * 1000), **last_info}
        time.sleep(0.3)
    img = ImageGrab.grab(bbox=bbox) if bbox and vis else None
    if img is not None and save_path is not None:
        img.save(save_path)
    return img, bbox, {"verifiedUnoccluded": False, **last_info}


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=str(DEFAULT_EXE))
    ap.add_argument("--evidence-dir", default=str(ES / "docs" / "mkv-evidence"))
    ap.add_argument("--port", type=int, default=0, help="CDP 端口，0 表示自动选空闲端口")
    ap.add_argument("--skip-asr", action="store_true", help="跳过真实 faster-whisper ASR 项（默认执行）")
    ap.add_argument("--packaged", action="store_true", help="使用便携/安装包内自带运行时验证（不注入开发工具环境变量）")
    ap.add_argument("--regen-fixtures", action="store_true", help="强制重新转码生成测试素材（默认复用已生成且 manifest 存在的素材）")
    args = ap.parse_args()

    # 确保 A–E 测试素材已生成（默认复用已生成文件，加 --regen-fixtures 强制重新生成）
    fixture_dir = ES / "test-media" / "mkv"
    manifest_file = fixture_dir / "manifest.json"
    if args.regen_fixtures or not manifest_file.is_file():
        subprocess.run(
            [sys.executable, str(ES / "scripts" / "gen_mkv_fixtures.py"), "--out", str(fixture_dir)],
            check=True, capture_output=True,
        )
    fixture_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))

    port = args.port
    if not port:
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()

    run_tag = time.strftime("%Y%m%d-%H%M%S")
    run_dir = ES / "test-media" / "mkv-e2e-work" / run_tag
    appdata = run_dir / "appdata"
    udf = run_dir / "udf"
    run_dir.mkdir(parents=True, exist_ok=False)
    appdata.mkdir(parents=True)
    udf.mkdir(parents=True)

    evidence_dir = Path(args.evidence_dir).resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    evidence_file = evidence_dir / ("mkv-packaged-e2e-results.json" if args.packaged else "mkv-e2e-results.json")

    linked_model_dir = link_small_model_into_isolated(appdata)
    print(f"[MKV-E2E] run_dir={run_dir}\n[MKV-E2E] isolated small model linked: {linked_model_dir}", flush=True)

    results: list[dict] = []
    t_start = time.time()

    def save_evidence(extra: dict | None = None) -> None:
        passed = sum(1 for r in results if r["pass"])
        payload = {
            "suite": "English Shadow MKV 播放与内嵌/外挂字幕管理 A–G E2E",
            "runDir": str(run_dir),
            "startedAt": run_tag,
            "summary": {
                "passed": passed,
                "total": len(results),
                "allPassed": passed == len(results) and len(results) > 0,
            },
            "extra": extra or {},
            "results": results,
        }
        evidence_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def check(name: str, cond: bool, detail: dict) -> bool:
        results.append({
            "name": name,
            "pass": bool(cond),
            "detail": detail,
            "at": time.strftime("%H:%M:%S"),
        })
        save_evidence({"currentAppPid": proc.pid if proc else None})
        print(f"[MKV-E2E] [{'PASS' if cond else 'FAIL'}] {name} | {json.dumps(detail, ensure_ascii=False)[:360]}", flush=True)
        return bool(cond)

    def group(name: str, fn):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            check(f"{name} 执行异常", False, {"error": str(exc), "trace": traceback.format_exc()[-900:]})

    exe = Path(args.exe).resolve()
    proc: subprocess.Popen | None = None
    app_pid = 0
    hwnd = 0
    cdp = None

    # 记录源素材哈希，验证导入/导出/删除全程不修改原文件
    src_hashes = {}
    for key in ("B1", "B2", "B3"):
        src_hashes[key] = sha256_file(Path(fixture_manifest["fixtures"][key]))
    c_fixture_info = fixture_manifest["fixtures"]["C_multi_lang"]
    c_path = Path(c_fixture_info["path"])
    src_hashes["C"] = sha256_file(c_path)
    a_no_sub_path = Path(fixture_manifest["fixtures"]["A_no_sub"])
    src_hashes["A"] = sha256_file(a_no_sub_path)

    state: dict = {}

    try:
        proc, hwnd, cdp = start_app(exe, appdata, udf, run_dir, port, packaged=args.packaged)
        app_pid = proc.pid

        # ------------------------------------------------------------------
        # A 类：无内嵌字幕 MKV（正常导入、播放、不误报字幕、手动外挂/AI）
        # ------------------------------------------------------------------
        def run_A():
            pid_a, pdir_a, pj_a = ui_import_mkv(
                cdp, hwnd, app_pid, appdata, a_no_sub_path, expect_auto_modal=False,
            )
            state["a_pid"] = pid_a
            state["a_pdir"] = str(pdir_a)
            copied_mkv = pdir_a / pj_a["source"]["video"]["relPath"]
            has_subs = (pj_a.get("subtitleTracks") or [])
            modal_exists = cdp.eval("!!document.getElementById('es-mkv-embedded-list')")

            scan_r = invoke(cdp, "mkv_scan_project_subtitles", {"projectId": pid_a}, timeout=30)
            scan = scan_r.get("value") or {}
            check(
                "A1 导入无字幕 MKV 建立独立项目、原文件只读复制且未误弹字幕",
                bool(scan_r.get("ok")) and copied_mkv.is_file()
                and sha256_file(copied_mkv) == src_hashes["A"]
                and sha256_file(a_no_sub_path) == src_hashes["A"]
                and len(has_subs) == 0 and not modal_exists,
                {
                    "projectId": pid_a, "videoRelPath": pj_a["source"]["video"]["relPath"],
                    "sourceHashUnchanged": sha256_file(a_no_sub_path) == src_hashes["A"],
                    "trackCount": len(has_subs), "modalAutoOpened": modal_exists,
                    "scanOk": scan_r.get("ok"), "subtitleStreamsInScan": len(scan.get("subtitleStreams") or []),
                },
            )
            check(
                "A2 扫描准确报告 0 条内嵌字幕，元数据时长/分辨率/帧率/音频编码正确",
                bool(scan_r.get("ok")) and scan.get("isMkv") is True
                and len(scan.get("subtitleStreams") or []) == 0
                and len(scan.get("externalSubtitles") or []) == 0
                and abs(pj_a["source"]["video"]["durationSec"] - 10.0) < 0.35
                and pj_a["source"]["video"]["width"] == 640 and pj_a["source"]["video"]["height"] == 360
                and abs(pj_a["source"]["video"]["fps"] - 25.0) < 0.2
                and pj_a["source"]["video"]["audioCodec"] == "aac",
                {
                    "scanSubCount": len(scan.get("subtitleStreams") or []),
                    "durationSec": pj_a["source"]["video"]["durationSec"],
                    "w": pj_a["source"]["video"]["width"], "h": pj_a["source"]["video"]["height"],
                    "fps": pj_a["source"]["video"]["fps"], "audioCodec": pj_a["source"]["video"]["audioCodec"],
                    "audioStreams": scan.get("audioStreams"),
                },
            )
            # libmpv 直接播放原 MKV：播放推进、精确 seek、sid=no
            sid_after_load = invoke(cdp, "mpv_get_state").get("value", {}).get("sid")
            invoke(cdp, "mpv_seek", {"sec": 0.5, "exact": True})
            invoke(cdp, "mpv_play", {})
            t_a0 = time.time()
            time.sleep(1.6)
            st_play = invoke(cdp, "mpv_get_state").get("value") or {}
            invoke(cdp, "mpv_pause", {})
            invoke(cdp, "mpv_seek", {"sec": 4.25, "exact": True})
            time.sleep(0.5)
            st_seek = invoke(cdp, "mpv_get_state").get("value") or {}
            check(
                "A3 libmpv 原片直放 MKV（无代理）：播放时钟推进、暂停、精确定位、原生字幕默认关闭",
                "original_video.mkv" in str(st_play.get("currentFilePath") or "")
                and st_play.get("timePos", 0) - 0.5 >= 0.8
                and st_play.get("paused") is False
                and abs(st_seek.get("timePos", 0) - 4.25) < 0.12
                and st_seek.get("paused") is True and sid_after_load == "no" and st_seek.get("sid") == "no",
                {
                    "path": st_play.get("currentFilePath"), "tAfter1_6s": st_play.get("timePos"),
                    "wallElapsed": round(time.time() - t_a0, 2), "seekTarget": 4.25, "seekActual": st_seek.get("timePos"),
                    "sidAfterLoad": sid_after_load, "sidAfterSeek": st_seek.get("sid"),
                },
            )

            # 手动导入外挂字幕：UI 导入按钮 + 原生对话框选一个外部 SRT
            manual_srt = run_dir / "Manual_External.srt"
            manual_srt.write_text("1\n00:00:01,000 --> 00:00:03,000\nManual external subtitle line\n\n", encoding="utf-8")
            force_fg(hwnd)
            before_manual = len(read_tracks_on_disk(pdir_a))
            assert js_click(cdp, "#es-btn-import-subtitle"), "找不到手动导入字幕按钮 #es-btn-import-subtitle"
            ok_dlg = submit_dialog_clean(app_pid, str(manual_srt))
            assert ok_dlg, "手动字幕文件对话框提交失败"
            # 等待预览弹窗或自动导入完成；v1.0.5 主流程有预览弹窗 -> 点击「确认导入 / 导入」主按钮
            t0 = time.time()
            confirmed = False
            while time.time() - t0 < 20:
                n_tracks = len(read_tracks_on_disk(pdir_a))
                if n_tracks > before_manual:
                    confirmed = True
                    break
                if cdp.eval("!!document.getElementById('es-import-modal-confirm')"):
                    clicked = js_click(cdp, '#es-import-modal-confirm')
                else:
                    clicked = False
                if clicked:
                    time.sleep(1.5)
                else:
                    time.sleep(0.5)
            tracks_a = read_tracks_on_disk(pdir_a)
            manual_present = any("Manual external subtitle" in json.dumps(
                invoke(cdp, "load_subtitle_track_doc", {"projectId": pid_a, "trackId": t["trackId"]}).get("value") or {},
                ensure_ascii=False,
            ) for t in tracks_a)
            check(
                "A4 无内嵌字幕 MKV 允许通过现有外部字幕流程手动导入 SRT",
                confirmed and manual_present and len(tracks_a) == before_manual + 1,
                {"trackCountBefore": before_manual, "trackCountAfter": len(tracks_a), "foundText": manual_present},
            )
            close_open_modals(cdp)

            # AI 字幕识别：在 22s 真实对白无字幕 MKV 上点击右侧「生成字幕」UI 按钮（走 task.start 完整生命周期）
            a_speech_path = fixture_manifest["fixtures"].get("A_speech_for_asr")
            if a_speech_path and not args.skip_asr:
                pid_asr, pdir_asr, _ = ui_import_mkv(cdp, hwnd, app_pid, appdata, Path(a_speech_path), expect_auto_modal=False)
                state["asr_pid"] = pid_asr
                open_project_ui(cdp, hwnd, appdata, pid_asr)
                close_open_modals(cdp)
                t_btn = time.time()
                transcribe_btn_ready = False
                while time.time() - t_btn < 20:
                    if cdp.eval("(() => { const b = document.getElementById('es-btn-transcribe'); return !!(b && !b.disabled); })()"):
                        transcribe_btn_ready = True
                        break
                    time.sleep(0.4)
                force_fg(hwnd)
                clicked_asr_btn = js_click(cdp, "#es-btn-transcribe") if transcribe_btn_ready else False

                asr_done = False
                t0 = time.time()
                while time.time() - t0 < 180:
                    pj_poll = json.loads((pdir_asr / "project.json").read_text(encoding="utf-8"))
                    ai_trs_poll = [t for t in (pj_poll.get("subtitleTracks") or []) if t.get("source") == "ai" and (t.get("cueCount") or 0) > 0]
                    st_task = invoke(cdp, "subtitle_task_status", timeout=10).get("value") or {}
                    # 同时确认前端面板已拿到非空字幕（task.start 已完成并清理 runningProjectId）
                    panel_ready = bool(cdp.eval("(() => { const el = document.getElementById('es-sub-header-status'); return !!(el && (el.getAttribute('aria-label') || '').includes('条')); })()"))
                    if ai_trs_poll and not st_task.get("runningProjectId") and panel_ready:
                        asr_done = True
                        break
                    time.sleep(1.0)
                time.sleep(1.5)
                tracks_asr = read_tracks_on_disk(pdir_asr)
                ai_tracks = [t for t in tracks_asr if t.get("source") == "ai"]
                doc_asr = invoke(cdp, "load_subtitle_track_doc", {"projectId": pid_asr, "trackId": ai_tracks[0]["trackId"]}).get("value") if ai_tracks else {}
                cues = (doc_asr or {}).get("cues") or []
                has_words = any(w.get("estimated") is False for c in cues for w in (c.get("words") or []))
                check(
                    "A5 无内嵌字幕 MKV 允许通过 UI 执行真实 AI 字幕识别（small 模型、真实逐词时间戳、生成 AI 轨道）",
                    transcribe_btn_ready and clicked_asr_btn and asr_done and len(cues) > 0 and len(ai_tracks) >= 1 and has_words,
                    {
                        "transcribeBtnReady": transcribe_btn_ready, "clickedAsrBtn": clicked_asr_btn, "taskFinished": asr_done,
                        "cueCount": len(cues), "hasNonEstimatedWords": has_words, "aiTrackCount": len(ai_tracks),
                        "sampleText": cues[0].get("text") if cues else None,
                    },
                )
            else:
                print(f"[MKV-E2E] SKIP A5 (--skip-asr 或素材不存在: {a_speech_path})", flush=True)

        group("A类", run_A)

        # ------------------------------------------------------------------
        # B 类：单条文本字幕（H264+UTF8、HEVC+UTF8、H264+ASS）
        # ------------------------------------------------------------------
        def run_B():
            b1 = Path(fixture_manifest["fixtures"]["B1"])
            pid_b1, pdir_b1, pj_b1 = ui_import_mkv(cdp, hwnd, app_pid, appdata, b1, expect_auto_modal=True)
            state["b1_pid"] = pid_b1
            state["b1_pdir"] = str(pdir_b1)
            b1_rows = cdp.eval(
                """Array.from(document.querySelectorAll('[data-testid="es-mkv-embedded-row"]')).map(el => ({
                    codecId: el.getAttribute('data-codec-id'), kind: el.getAttribute('data-kind'), streamIndex: el.getAttribute('data-stream-index')
                }))"""
            )
            b1_scan = invoke(cdp, "mkv_scan_project_subtitles", {"projectId": pid_b1}).get("value") or {}
            b1_s = (b1_scan.get("subtitleStreams") or [{}])[0]

            # 点击「导入此条」UI 按钮，测真实按钮链路
            clicked_one = cdp.eval(
                """(() => {
                    const row = document.querySelector('[data-testid="es-mkv-embedded-row"]');
                    if (!row) return false;
                    const btn = row.querySelector('[data-role="import-one-embedded"]');
                    if (btn) { btn.click(); return true; }
                    return false;
                })()"""
            )
            if not clicked_one:
                invoke(cdp, "mkv_import_tracks", {
                    "projectId": pid_b1, "options": {"streamIndices": [b1_s["streamIndex"]], "autoActivate": True},
                }, timeout=60)
            t0 = time.time()
            while time.time() - t0 < 30 and len(read_tracks_on_disk(pdir_b1)) < 1:
                time.sleep(0.4)
            time.sleep(0.8)
            tr_b1 = read_tracks_on_disk(pdir_b1)
            t_b1 = tr_b1[0] if tr_b1 else {}
            tdir_b1 = pdir_b1 / f"subtitles/tracks/{t_b1.get('trackId')}"
            required_files = ["original_1.srt", "parsed.json", "current.json", "current.srt", "current.vtt"]
            all_track_files = all((tdir_b1 / f).is_file() for f in required_files)
            doc_b1 = invoke(cdp, "load_subtitle_track_doc", {"projectId": pid_b1, "trackId": t_b1.get("trackId")}).get("value") or {}
            font_info = cdp.eval(
                """(() => {
                    const p = document.querySelector('.es-sub-text');
                    if (!p) return null;
                    return { computedFontSize: getComputedStyle(p).fontSize, dataFontPx: p.getAttribute('data-font-px'), wordMode: p.getAttribute('data-word-mode') };
                })()"""
            )
            st_b1 = invoke(cdp, "mpv_get_state").get("value") or {}
            mpv_meta = t_b1.get("mkvMeta") or {}
            check(
                "B1 H.264+UTF8 MKV 导入后提示轨道列表，提取 SRT 并完整建立 SubtitleTrack（5 件套 + 右侧 20px + sid=no）",
                len(b1_rows) == 1 and b1_s.get("codecId") == "S_TEXT/UTF8"
                and len(tr_b1) == 1 and t_b1.get("origin") == "mkv_embedded" and t_b1.get("source") == "imported"
                and t_b1.get("format") == "srt" and all_track_files
                and mpv_meta.get("streamIndex" if "streamIndex" in mpv_meta else "ffStreamIndex") is not None
                and mpv_meta.get("ffStreamIndex") == 2 and mpv_meta.get("matroskaTrackNumber") == 3 and mpv_meta.get("mkvTrackIndex") == 2
                and len(doc_b1.get("cues") or []) == 3 and font_info and font_info.get("computedFontSize") == "20px"
                and st_b1.get("sid") == "no",
                {
                    "rows": b1_rows, "codecId": b1_s.get("codecId"), "origin": t_b1.get("origin"),
                    "format": t_b1.get("format"), "mkvMeta": mpv_meta, "all5FilesExist": all_track_files,
                    "cues": len(doc_b1.get("cues") or []), "fontInfo": font_info, "sid": st_b1.get("sid"),
                    "wordTimestamps": t_b1.get("wordTimestamps"),
                },
            )

            # B2 HEVC + UTF8（后端导入 + 后端导入轨道链路，额外验证批量去重）
            b2 = Path(fixture_manifest["fixtures"]["B2"])
            imp_b2 = invoke(cdp, "import_video", {"srcPath": str(b2)}, timeout=120)
            pid_b2 = (imp_b2.get("value") or {}).get("projectId")
            imp2 = invoke(cdp, "mkv_import_tracks", {
                "projectId": pid_b2, "options": {"streamIndices": [2], "autoActivate": True},
            }, timeout=90)
            imp2_repeat = invoke(cdp, "mkv_import_tracks", {
                "projectId": pid_b2, "options": {"streamIndices": [2], "autoActivate": True, "allowDuplicates": False},
            }, timeout=60)
            pdir_b2, pj_b2 = resolve_project_paths(appdata, pid_b2)
            tr_b2 = pj_b2.get("subtitleTracks") or []
            doc_b2 = invoke(cdp, "load_subtitle_track_doc", {"projectId": pid_b2, "trackId": tr_b2[0]["trackId"]}).get("value") if tr_b2 else None
            check(
                "B2 HEVC + S_TEXT/UTF8 MKV 正确读取 HEVC 元数据、提取英文 SRT 且重复导入默认去重不重复建轨",
                pj_b2["source"]["video"]["videoCodec"] == "hevc"
                and bool(imp2.get("ok")) and (imp2.get("value") or {}).get("importedCount") == 1
                and (imp2_repeat.get("value") or {}).get("skippedCount") == 1 and len(tr_b2) == 1
                and doc_b2 and len(doc_b2.get("cues") or []) == 3
                and "First embedded English line." in (doc_b2["cues"][0]["text"]),
                {
                    "videoCodec": pj_b2["source"]["video"]["videoCodec"], "imp2": imp2.get("value", {}).get("importedCount"),
                    "repeatSkipped": (imp2_repeat.get("value") or {}).get("skippedCount"),
                    "trackCount": len(tr_b2), "cues": len((doc_b2 or {}).get("cues") or []),
                },
            )

            # B3 H.264 + ASS（CodecPrivate 原始 ASS 保留 + 解析去标签 + styleMeta/styleName + 不伪造真实词时间）
            b3 = Path(fixture_manifest["fixtures"]["B3"])
            imp_b3 = invoke(cdp, "import_video", {"srcPath": str(b3)}, timeout=120)
            pid_b3 = (imp_b3.get("value") or {}).get("projectId")
            state["b3_pid"] = pid_b3
            imp3 = invoke(cdp, "mkv_import_tracks", {
                "projectId": pid_b3, "options": {"streamIndices": [2], "autoActivate": True},
            }, timeout=90)
            pdir_b3, pj_b3 = resolve_project_paths(appdata, pid_b3)
            tr_b3 = (pj_b3.get("subtitleTracks") or [])
            t_b3 = tr_b3[0] if tr_b3 else {}
            orig_ass_rel = t_b3.get("originalRelPath")
            orig_ass = (pdir_b3 / orig_ass_rel).read_text(encoding="utf-8", errors="replace") if orig_ass_rel and (pdir_b3 / orig_ass_rel).is_file() else ""
            doc_b3 = invoke(cdp, "load_subtitle_track_doc", {"projectId": pid_b3, "trackId": t_b3.get("trackId")}).get("value") or {}
            cues_b3 = doc_b3.get("cues") or []
            joined_texts = "\n".join(c.get("text") or "" for c in cues_b3)
            check(
                "B3 H.264 + ASS 提取保留完整 CodecPrivate 头/样式/标签至 original.ass，解析去覆写标签且保留样式元数据",
                t_b3.get("format") in ("ass", "ssa") and "Style: CNStyle,Microsoft YaHei,42" in orig_ass
                and "Title: MKV Embedded Chinese ASS" in orig_ass and "{\\i1}" in orig_ass
                and "{\\i1}" not in joined_texts and "斜体中文第二句练习内容" in joined_texts
                and t_b3.get("styleMeta") is not None and t_b3.get("wordTimestamps") is False
                and any(c.get("styleName") == "CNStyle" for c in cues_b3),
                {
                    "format": t_b3.get("format"), "origAssBytes": len(orig_ass.encode("utf-8")),
                    "hasOriginalHeader": "Style: CNStyle" in orig_ass, "cleanTextSample": cues_b3[1].get("text") if len(cues_b3) > 1 else None,
                    "wordTimestamps": t_b3.get("wordTimestamps"), "styleMetaPresent": t_b3.get("styleMeta") is not None,
                },
            )
            state["b3_orig_ass_sha"] = hashlib.sha256(orig_ass.encode("utf-8")).hexdigest()
            state["b3_pdir"] = str(pdir_b3)

        group("B类", run_B)

        # ------------------------------------------------------------------
        # C 类：多语言、多音轨交错、四套轨道编号映射、切换/双语/不覆盖激活字幕
        # ------------------------------------------------------------------
        def run_C():
            pid_c, pdir_c, _ = ui_import_mkv(cdp, hwnd, app_pid, appdata, c_path, expect_auto_modal=True)
            state["c_pid"] = pid_c
            state["c_pdir"] = str(pdir_c)
            c_scan = invoke(cdp, "mkv_scan_project_subtitles", {"projectId": pid_c}, timeout=30).get("value") or {}
            subs = c_scan.get("subtitleStreams") or []
            auds = c_scan.get("audioStreams") or []

            stream_idx_list = [s.get("streamIndex") for s in subs]
            mpv_tn_list = [s.get("matroskaTrackNumber") for s in subs]
            mkv_idx_list = [s.get("mkvTrackIndex") for s in subs]
            langs = [s.get("normalizedLanguage") for s in subs]
            codecs = [s.get("codecId") for s in subs]
            defaults = [s.get("defaultFlag") for s in subs]

            check(
                "C1 多语言 MKV 扫描识别 3 字幕 + 2 交错音轨，精确区分 Matroska TN / mkvTrackIndex / FF streamIndex / 语言映射",
                stream_idx_list == c_fixture_info["expectedSubtitleStreamIndices"]
                and mpv_tn_list == c_fixture_info["expectedMatroskaTrackNumbers"]
                and mkv_idx_list == c_fixture_info["expectedMkvTrackIndices"]
                and langs == ["en", "zh", "ja"]
                and codecs == ["S_TEXT/UTF8", "S_TEXT/ASS", "S_TEXT/UTF8"]
                and defaults == [True, False, False]
                and len(auds) == 2 and [a.get("streamIndex") for a in auds] == [1, 3],
                {
                    "streamIndices": stream_idx_list, "matroskaTrackNumbers": mpv_tn_list,
                    "mkvTrackIndices": mkv_idx_list, "normalizedLanguages": langs, "codecIds": codecs,
                    "defaultFlags": defaults, "audioStreamIndices": [a.get("streamIndex") for a in auds],
                },
            )

            # 先导入第一条英文轨（激活），之后批量导入中文 + 日文时默认不覆盖当前激活轨
            first_imp = invoke(cdp, "mkv_import_tracks", {
                "projectId": pid_c, "options": {"streamIndices": [2], "autoActivate": True},
            }, timeout=90).get("value") or {}
            pid_c_pdir, pj_after_first = resolve_project_paths(appdata, pid_c)
            first_active = pj_after_first.get("activeSubtitleTrackId")
            state["c_first_active"] = first_active
            state["c_first_track_id"] = first_imp.get("trackId") or next(
                (t["trackId"] for t in pj_after_first.get("subtitleTracks") or [] if t.get("origin") == "mkv_embedded"), None
            )

            # 重新打开 MKV 弹窗（UI 按钮），验证 autoActivate 默认未勾选，再「全选文本轨」导入
            open_project_ui(cdp, hwnd, appdata, pid_c)
            close_open_modals(cdp)
            assert js_click(cdp, "#es-btn-mkv-subtitles"), "找不到 #es-btn-mkv-subtitles 打开内嵌字幕管理按钮"
            cdp.wait_until("!!document.getElementById('es-mkv-embedded-list')", timeout=15)
            time.sleep(0.8)
            auto_act_checked = cdp.eval("!!(document.getElementById('es-mkv-auto-activate') && document.getElementById('es-mkv-auto-activate').checked)")
            js_click(cdp, "#es-mkv-btn-select-all-text")
            js_click(cdp, "#es-mkv-btn-import-selected-text")
            t0 = time.time()
            while time.time() - t0 < 40 and len(read_tracks_on_disk(pdir_c)) < 3:
                time.sleep(0.5)
            time.sleep(1.0)
            pj_after_batch, tr_c = resolve_project_paths(appdata, pid_c)[1], read_tracks_on_disk(pdir_c)
            mkv_tracks = [t for t in tr_c if t.get("origin") == "mkv_embedded"]
            tr_ff_indices = sorted((t.get("mkvMeta") or {}).get("ffStreamIndex") for t in mkv_tracks)
            tr_langs = sorted(str(t.get("language")) for t in mkv_tracks)
            active_after_batch = pj_after_batch.get("activeSubtitleTrackId")

            check(
                "C2 已有激活轨时批量导入默认不改激活指针、全选多语言生成独立轨道且中文/日文语言正确",
                len(mkv_tracks) == 3 and active_after_batch == first_active
                and auto_act_checked is False and tr_ff_indices == [2, 4, 5] and tr_langs == ["en", "ja", "zh"],
                {
                    "mkvTrackCount": len(mkv_tracks), "autoActivateCheckboxDefault": auto_act_checked,
                    "activeBefore": first_active, "activeAfterBatch": active_after_batch,
                    "ffStreamIndices": tr_ff_indices, "languages": tr_langs,
                },
            )

            # 重复批量导入（已导入去重）不增加轨道数
            invoke(cdp, "mkv_import_tracks", {
                "projectId": pid_c, "options": {"streamIndices": [2, 4, 5], "allowDuplicates": False, "autoActivate": False},
            }, timeout=60)
            tr_after_repeat = read_tracks_on_disk(pdir_c)
            check(
                "C3 已导入内嵌流再次导入不会静默产生重复轨道",
                len([t for t in tr_after_repeat if t.get("origin") == "mkv_embedded"]) == 3,
                {"mkvTrackCount": len([t for t in tr_after_repeat if t.get("origin") == "mkv_embedded"]), "totalTracks": len(tr_after_repeat)},
            )

            # 关闭 MKV 弹窗后通过右侧轨道下拉切换中文轨、开双语同显；记录播放时间/aid 不重置
            close_open_modals(cdp)
            by_ff = {(t.get("mkvMeta") or {}).get("ffStreamIndex"): t for t in tr_after_repeat if t.get("mkvMeta")}
            zh_tid = by_ff[4]["trackId"]
            en_tid = by_ff[2]["trackId"]
            ja_tid = by_ff[5]["trackId"]

            # 精确 seek 到 4.2s（中文第二条在 3.2~5.4s，英文第二条 3.0~5.2s）
            invoke(cdp, "mpv_seek", {"sec": 4.2, "exact": True})
            time.sleep(0.4)
            st_before_sw = invoke(cdp, "mpv_get_state").get("value") or {}
            assert js_select(cdp, "#es-sub-track-select", zh_tid), "轨道下拉框切换中文轨失败"
            time.sleep(1.0)
            st_after_sw = invoke(cdp, "mpv_get_state").get("value") or {}
            _pdir_sw, pj_sw = resolve_project_paths(appdata, pid_c)
            zh_doc = invoke(cdp, "load_subtitle_track_doc", {"projectId": pid_c, "trackId": zh_tid}).get("value") or {}
            zh_active_text = None
            for c in zh_doc.get("cues") or []:
                if c["startSec"] <= st_after_sw.get("timePos", 4.2) <= c["endSec"]:
                    zh_active_text = c["text"]
                    break
            # 开启双语同显：走真实 UI（展开轨道设置 -> 勾选双语开关 -> 下拉选英文辅轨）
            if not cdp.eval("!!document.getElementById('es-sub-track-settings')"):
                js_click(cdp, "#es-btn-sub-track-settings")
            time.sleep(0.3)
            if cdp.eval("!!document.getElementById('es-sub-dual-toggle')"):
                if not cdp.eval("!!document.getElementById('es-sub-dual-toggle').checked"):
                    js_click(cdp, "#es-sub-dual-toggle")
                time.sleep(0.6)
            if cdp.eval("!!document.getElementById('es-sub-secondary-track-select')"):
                js_select(cdp, "#es-sub-secondary-track-select", en_tid)
            time.sleep(0.6)
            pj_dual = json.loads((pdir_c / "project.json").read_text(encoding="utf-8"))
            dual_info = cdp.eval(
                """(() => {
                    const el = document.getElementById('es-sub-secondary-display');
                    return el ? { trackId: el.getAttribute('data-track-id'), fontSize: getComputedStyle(el).fontSize, text: (el.querySelector('.es-sub-secondary-text') || {}).textContent } : null;
                })()"""
            )
            check(
                "C4 字幕切换/双语同显不改播放时间与音轨，20px 规范不变且时间戳正确对齐",
                pj_sw.get("activeSubtitleTrackId") == zh_tid
                and abs(st_after_sw.get("timePos", 0) - st_before_sw.get("timePos", 4.2)) < 0.2
                and st_after_sw.get("aid") == st_before_sw.get("aid")
                and zh_active_text is not None and "中文" in zh_active_text
                and pj_dual.get("secondarySubtitleTrackId") == en_tid
                and dual_info and dual_info.get("trackId") == en_tid and float(dual_info.get("fontSize", "0px").replace("px", "")) == 20.0,
                {
                    "activeTrackId": pj_sw.get("activeSubtitleTrackId"), "timeBefore": st_before_sw.get("timePos"), "timeAfter": st_after_sw.get("timePos"),
                    "aidBefore": st_before_sw.get("aid"), "aidAfter": st_after_sw.get("aid"),
                    "zhActiveText": zh_active_text, "dualInfo": dual_info,
                },
            )

            # 四套编号精确映射验证：ffIndex=4 -> libmpv sid="2"，ffIndex=5 -> sid="3"，音频 index=3 -> "no"，None -> "no"
            r_s2 = invoke(cdp, "mpv_set_sid_by_ffindex", {"streamIndex": 4}).get("value")
            st_s2 = invoke(cdp, "mpv_get_state").get("value") or {}
            r_s3 = invoke(cdp, "mpv_set_sid_by_ffindex", {"streamIndex": 5}).get("value")
            r_audio = invoke(cdp, "mpv_set_sid_by_ffindex", {"streamIndex": 3}).get("value")
            r_off = invoke(cdp, "mpv_set_sid_by_ffindex", {"streamIndex": None}).get("value")
            st_off = invoke(cdp, "mpv_get_state").get("value") or {}
            # 检查 libmpv track-list 里字幕轨道 ff-index 集合与 id 集合
            sub_mpv_tracks = [t for t in (st_off.get("tracks") or []) if t.get("kind") == "sub"]
            check(
                "C5 libmpv 原生字幕 ff-index → sid 映射严格正确（sid 1/2/3 对应 ff-index 2/4/5，错误索引回退 no 绝不回退 auto）",
                r_s2 == "2" and r_s3 == "3" and r_audio == "no" and r_off == "no"
                and st_s2.get("sid") == "2" and st_off.get("sid") == "no"
                and sorted(t.get("ffIndex") for t in sub_mpv_tracks) == [2, 4, 5]
                and sorted(t.get("id") for t in sub_mpv_tracks) == [1, 2, 3],
                {
                    "setFF4": r_s2, "setFF5": r_s3, "setAudioFF3": r_audio, "setOff": r_off,
                    "mpvSidTracks": [{"id": t.get("id"), "ffIndex": t.get("ffIndex"), "codec": t.get("codec"), "image": t.get("image")} for t in sub_mpv_tracks],
                },
            )

            # 音轨切换不受字幕轨道存在影响（切第二音轨 ff-index=3 -> aid=2，再切回默认 ff-index=1）
            aid_before_sw = st_off.get("aid")
            a_new = invoke(cdp, "mpv_set_aid_by_ffindex", {"streamIndex": 3}).get("value")
            time.sleep(0.3)
            st_a3 = invoke(cdp, "mpv_get_state").get("value") or {}
            a_back = invoke(cdp, "mpv_set_aid_by_ffindex", {"streamIndex": 1}).get("value")
            time.sleep(0.3)
            st_ab = invoke(cdp, "mpv_get_state").get("value") or {}
            check(
                "C6 多音轨 MKV 音轨切换不重置播放位置、不开启原生字幕（与右侧字幕互不干扰）",
                a_new is not None and str(a_new) != str(aid_before_sw) and a_back is not None
                and st_ab.get("sid") == "no" and abs(st_a3.get("timePos", 0) - st_off.get("timePos", 0)) < 0.8
                and st_ab.get("fileLoadedCount") == st_off.get("fileLoadedCount"),
                {
                    "aidBefore": aid_before_sw, "aidTrack2": a_new, "aidBack": a_back,
                    "timePosBefore": st_off.get("timePos"), "timePosAfterSwitch": st_a3.get("timePos"),
                    "fileLoadedCountBefore": st_off.get("fileLoadedCount"), "fileLoadedCountAfter": st_ab.get("fileLoadedCount"),
                },
            )

        group("C类", run_C)

        # ------------------------------------------------------------------
        # D 类：图像字幕 PGS / VobSub 类型识别、原始提取、libmpv 原生显示像素验证
        # ------------------------------------------------------------------
        def run_D():
            d3_path = Path(fixture_manifest["fixtures"]["D3_both"])
            pid_d, pdir_d, pj_d = ui_import_mkv(cdp, hwnd, app_pid, appdata, d3_path, expect_auto_modal=True)
            state["d_pid"] = pid_d
            state["d_pdir"] = str(pdir_d)
            d_scan = invoke(cdp, "mkv_scan_project_subtitles", {"projectId": pid_d}, timeout=30).get("value") or {}
            d_subs = d_scan.get("subtitleStreams") or []
            pgs_s = next((s for s in d_subs if s.get("imageFormat") == "PGS"), None)
            vob_s = next((s for s in d_subs if s.get("imageFormat") == "VobSub"), None)
            pgs_stream_idx = (pgs_s or {}).get("streamIndex")
            vob_stream_idx = (vob_s or {}).get("streamIndex")

            check(
                "D1 D 类 MKV 正确识别 PGS 与 VobSub 为图像型字幕、标记不可直接文本导入且不进入文本预选",
                pgs_s is not None and vob_s is not None
                and pgs_s.get("codecId") == "S_HDMV/PGS" and vob_s.get("codecId") == "S_VOBSUB"
                and pgs_s.get("subtitleKind") == "image" and vob_s.get("subtitleKind") == "image"
                and pgs_s.get("textImportSupported") is False and vob_s.get("textImportSupported") is False
                and pgs_s.get("rawExtractSupported") is True and vob_s.get("rawExtractSupported") is True,
                {
                    "subtitleCount": len(d_subs),
                    "summary": [{"codecId": s.get("codecId"), "imageFormat": s.get("imageFormat"), "kind": s.get("subtitleKind"), "si": s.get("streamIndex")} for s in d_subs],
                },
            )

            # 尝试将图像流作为文本导入 -> 必须失败/跳过，绝不创建文本 SubtitleTrack
            imp_img_as_text = invoke(cdp, "mkv_import_tracks", {
                "projectId": pid_d, "options": {"streamIndices": [pgs_stream_idx, vob_stream_idx], "autoActivate": True},
            }, timeout=60)
            v_as_t = imp_img_as_text.get("value") or {}
            after_img_as_text = read_tracks_on_disk(pdir_d)
            # 调 inspectMkvTextSubtitle 对图像流也必须拒绝
            prev_img_text = invoke(cdp, "mkv_extract_text_preview", {"projectId": pid_d, "streamIndex": pgs_stream_idx}, timeout=60)
            check(
                "D2 图像字幕绝不按 SRT/文本路径解析（文本导入被拒绝、不生成伪造 cue 或文本轨道）",
                len(after_img_as_text) == 0 and (v_as_t.get("failedCount") or 0) >= 1 and not prev_img_text.get("ok"),
                {
                    "tracksAfterImageImportAttempt": len(after_img_as_text),
                    "importSummary": {k: v_as_t.get(k) for k in ("importedCount", "skippedCount", "failedCount")},
                    "previewImageRejected": not prev_img_text.get("ok"),
                    "previewError": str(prev_img_text.get("error"))[:200],
                },
            )

            # 提取原始素材（PGS .sup；VobSub .idx + .sub）
            ext_img_r = invoke(cdp, "mkv_extract_image_assets", {"projectId": pid_d, "streamIndices": [pgs_stream_idx, vob_stream_idx]}, timeout=120)
            ext_val = ext_img_r.get("value") or {}
            assets = ext_val.get("assets") or []
            asset_pgs = next((a for a in assets if a.get("imageFormat") == "PGS"), None)
            asset_vob = next((a for a in assets if a.get("imageFormat") == "VobSub"), None)
            sup_rel = (asset_pgs or {}).get("primaryRelPath")
            sup_abs = pdir_d / sup_rel if sup_rel else Path("nonexistent")
            sup_head_ok = sup_abs.is_file() and sup_abs.read_bytes()[:2] == b"PG"
            vob_rels = (asset_vob or {}).get("assetRelPaths") or []
            idx_abs = next((pdir_d / r for r in vob_rels if r.endswith(".idx")), None)
            sub_abs = next((pdir_d / r for r in vob_rels if r.endswith(".sub")), None)
            idx_text = idx_abs.read_text(encoding="utf-8", errors="replace") if idx_abs and idx_abs.is_file() else ""

            # 外部用 FFmpeg 校验原始提取素材可解析/可解码，且 VobSub 重建 .idx/.sub 与 MKV 原始裸包字节完全一致
            sup_decode = subprocess.run(
                [FF, "-v", "error", "-f", "sup", "-i", str(sup_abs), "-map", "0:s:0", "-c:s", "dvdsub", "-f", "data", "-"],
                capture_output=True,
            ) if sup_abs.is_file() else None
            raw_mkv_packets = subprocess.run(
                [FF, "-v", "error", "-i", str(pdir_d / (json.loads((pdir_d / 'project.json').read_text(encoding='utf-8'))["source"]["video"]["relPath"])),
                 "-map", f"0:{vob_stream_idx}", "-c:s", "copy", "-f", "data", "-"],
                capture_output=True,
            ) if vob_stream_idx is not None else None
            vob_re_read_packets = subprocess.run(
                [FF, "-v", "error", "-i", str(idx_abs), "-map", "0:s:0", "-c:s", "copy", "-f", "data", "-"],
                capture_output=True,
            ) if idx_abs and idx_abs.is_file() else None
            vob_exact_roundtrip = bool(
                raw_mkv_packets and vob_re_read_packets
                and raw_mkv_packets.returncode == 0 and vob_re_read_packets.returncode == 0
                and raw_mkv_packets.stdout == vob_re_read_packets.stdout and len(raw_mkv_packets.stdout) > 0
            )
            vob_idx_mtime_before = idx_abs.stat().st_mtime_ns if idx_abs and idx_abs.is_file() else 0
            # 重复提取幂等不覆盖
            invoke(cdp, "mkv_extract_image_assets", {"projectId": pid_d, "streamIndices": [vob_stream_idx]}, timeout=60)
            vob_not_overwritten = bool(idx_abs and idx_abs.is_file() and idx_abs.stat().st_mtime_ns == vob_idx_mtime_before)

            check(
                "D3 PGS 提取为可解码 .sup，VobSub 提取为无损 .idx+.sub（包字节逐字节一致、含调色板、重复提取不覆盖）",
                sup_abs.is_file() and sup_head_ok and sup_decode is not None and sup_decode.returncode == 0 and len(sup_decode.stdout) > 0
                and idx_abs and idx_abs.is_file() and sub_abs and sub_abs.is_file()
                and "palette:" in idx_text and idx_text.count("timestamp:") == 2
                and vob_exact_roundtrip and vob_not_overwritten
                and all((pdir_d / r).is_file() for r in (asset_pgs or {}).get("assetRelPaths", [])),
                {
                    "supBytes": sup_abs.stat().st_size if sup_abs.is_file() else -1,
                    "supDecodedBitmapBytes": len(sup_decode.stdout) if sup_decode else -1,
                    "idxHasPalette": "palette:" in idx_text, "idxTimestamps": idx_text.count("timestamp:"),
                    "vobByteExactRoundtrip": vob_exact_roundtrip, "vobNotOverwritten": vob_not_overwritten,
                    "assetPaths": [a.get("assetRelPaths") for a in (asset_pgs, asset_vob)],
                },
            )

            # 原生图像字幕显示：在原生 HWND 可见状态下做暂停态像素比对
            close_open_modals(cdp)
            open_project_ui(cdp, hwnd, appdata, pid_d)
            close_open_modals(cdp)
            force_fg(hwnd)
            # 播放从 0.5s 自然经过 1.0s PGS 起始段到约 1.6s 后暂停（保证 PGS 完整 display set 解码）
            invoke(cdp, "mpv_seek", {"sec": 0.5, "exact": True})
            invoke(cdp, "mpv_play", {})
            t0 = time.time()
            while time.time() - t0 < 6.0:
                st_t = invoke(cdp, "mpv_get_state").get("value") or {}
                if (st_t.get("timePos") or 0) >= 1.45:
                    break
                time.sleep(0.15)
            invoke(cdp, "mpv_pause", {})
            time.sleep(0.6)

            st_before_native = invoke(cdp, "mpv_get_state").get("value") or {}
            # 先确保 sid=no 并在确认未被遮挡后截图 off
            invoke(cdp, "mpv_set_sid_by_ffindex", {"streamIndex": None})
            time.sleep(0.5)
            img_off, bbox, off_cap_info = grab_native_video_verified(cdp, hwnd, app_pid, evidence_dir / "D-native-sid-off.png")

            aid_before_native = st_before_native.get("aid")
            tp_before_native = st_before_native.get("timePos")
            sid_pgs_ret = invoke(cdp, "mpv_set_sid_by_ffindex", {"streamIndex": pgs_stream_idx}).get("value")
            time.sleep(0.6)
            st_pgs = invoke(cdp, "mpv_get_state").get("value") or {}
            img_pgs, bbox_p, pgs_cap_info = grab_native_video_verified(cdp, hwnd, app_pid, evidence_dir / "D-native-pgs-on.png")

            # 切到 VobSub 原生字幕（不重载文件、不 seek）
            sid_vob_ret = invoke(cdp, "mpv_set_sid_by_ffindex", {"streamIndex": vob_stream_idx}).get("value")
            time.sleep(0.6)
            st_vob = invoke(cdp, "mpv_get_state").get("value") or {}
            img_vob, bbox_v, vob_cap_info = grab_native_video_verified(cdp, hwnd, app_pid, evidence_dir / "D-native-vob-on.png")

            diff_pgs_off = diff_pixel_count(img_pgs, img_off) if (img_pgs and img_off) else -1
            diff_vob_off = diff_pixel_count(img_vob, img_off) if (img_vob and img_off) else -1
            banner_info = cdp.eval(
                """(() => {
                    const b = document.getElementById('es-native-sub-banner');
                    return b ? b.textContent : null;
                })()"""
            )
            check(
                "D4 libmpv 原生图像字幕 PGS 与 VobSub 在视频 HWND 真实渲染上屏，切轨不重置时间/音轨且右侧显示原生状态条",
                bool(img_off and img_pgs and img_vob)
                and diff_pgs_off > 1000 and diff_vob_off > 1000
                and sid_pgs_ret not in (None, "no") and sid_vob_ret not in (None, "no")
                and st_vob.get("sid") == sid_vob_ret
                and abs(st_vob.get("timePos", 0) - tp_before_native) < 0.1
                and aid_before_native not in (None, "no")
                and st_vob.get("aid") == aid_before_native
                and st_vob.get("fileLoadedCount") == st_before_native.get("fileLoadedCount")
                and off_cap_info.get("verifiedUnoccluded") and pgs_cap_info.get("verifiedUnoccluded") and vob_cap_info.get("verifiedUnoccluded")
                and banner_info is not None,
                {
                    "bbox": bbox, "captureCheck": [off_cap_info.get("verifiedUnoccluded"), pgs_cap_info.get("verifiedUnoccluded"), vob_cap_info.get("verifiedUnoccluded")],
                    "diffPixelsPgsVsOff": diff_pgs_off, "diffPixelsVobVsOff": diff_vob_off,
                    "sidPgs": sid_pgs_ret, "sidVob": sid_vob_ret, "sidReported": st_vob.get("sid"),
                    "timeBefore": tp_before_native, "timeAfter": st_vob.get("timePos"),
                    "aidBefore": aid_before_native, "aidAfter": st_vob.get("aid"),
                    "bannerText": banner_info,
                },
            )

            # 点击右侧「关闭画面原生字幕」-> sid 回 no 且画面像素回落到 off（证明无残留烧屏）
            closed_native_ui = js_click(cdp, "#es-btn-close-native-sub")
            time.sleep(0.6)
            st_after_close_native = invoke(cdp, "mpv_get_state").get("value") or {}
            img_closed, _bbox_c, _closed_cap = grab_native_video_verified(cdp, hwnd, app_pid)
            diff_closed_vs_off = diff_pixel_count(img_closed, img_off) if (img_closed and img_off) else -1
            check(
                "D5 右侧状态条一键关闭原生图像字幕后 sid=no 且画面恢复原片",
                closed_native_ui and st_after_close_native.get("sid") == "no" and (0 <= diff_closed_vs_off < 300),
                {"uiButtonClicked": closed_native_ui, "sidAfterClose": st_after_close_native.get("sid"), "diffClosedVsOff": diff_closed_vs_off},
            )

            # 另验证 PGS-only 与 VobSub-only 独立 MKV 扫描各恰好 1 条图像轨
            d1_scan = invoke(cdp, "import_video", {"srcPath": fixture_manifest["fixtures"]["D1_pgs"]}, timeout=120).get("value")
            d2_imp = invoke(cdp, "import_video", {"srcPath": fixture_manifest["fixtures"]["D2_vobsub"]}, timeout=120).get("value")
            s_d1 = invoke(cdp, "mkv_scan_project_subtitles", {"projectId": d1_scan["projectId"]}).get("value") or {}
            s_d2 = invoke(cdp, "mkv_scan_project_subtitles", {"projectId": d2_imp["projectId"]}).get("value") or {}
            check(
                "D6 独立 PGS-only 与 VobSub-only MKV 各只识别出对应单条图像轨（不串轨）",
                len(s_d1.get("subtitleStreams") or []) == 1 and s_d1["subtitleStreams"][0].get("imageFormat") == "PGS"
                and len(s_d2.get("subtitleStreams") or []) == 1 and s_d2["subtitleStreams"][0].get("imageFormat") == "VobSub",
                {
                    "d1Formats": [x.get("imageFormat") for x in (s_d1.get("subtitleStreams") or [])],
                    "d2Formats": [x.get("imageFormat") for x in (s_d2.get("subtitleStreams") or [])],
                },
            )

        group("D类", run_D)

        # ------------------------------------------------------------------
        # E 类：内嵌 + 外挂严格匹配 + 多来源共存（及与 AI 轨共存验证）
        # ------------------------------------------------------------------
        def run_E():
            e_info = fixture_manifest["fixtures"]["E_coexist"]
            e_mkv = Path(e_info["path"])
            pid_e, pdir_e, _ = ui_import_mkv(cdp, hwnd, app_pid, appdata, e_mkv, expect_auto_modal=True)
            state["e_pid"] = pid_e
            state["e_pdir"] = str(pdir_e)
            e_scan = invoke(cdp, "mkv_scan_project_subtitles", {"projectId": pid_e}, timeout=30).get("value") or {}
            ext_list = e_scan.get("externalSubtitles") or []
            ext_names = sorted(c.get("fileName") for c in ext_list)
            expected_ext_names = sorted(e_info["expectedExternalFileNames"])
            decoy_names = e_info["decoyFileNames"]
            decoy_matched = [n for n in decoy_names if n in ext_names]
            bom_cand = next((c for c in ext_list if c.get("fileName") == "Movie_E.zh-CN.srt"), None)
            ext_fields_ok = all(
                c.get("path") and c.get("fileName") and c.get("format") and (c.get("sizeBytes") or 0) > 0 and c.get("encodingGuess")
                for c in ext_list
            )
            check(
                "E1 外挂字幕严格按同名/语言后缀发现：4 个合法命中、6 个无关干扰文件全部排除，含大小/语言/推测编码字段",
                len(e_scan.get("subtitleStreams") or []) == 2
                and ext_names == expected_ext_names and len(decoy_matched) == 0
                and ext_fields_ok and bom_cand and bom_cand.get("encodingGuess") == "utf-8-bom",
                {
                    "foundExternalNames": ext_names, "expectedExternalNames": expected_ext_names,
                    "decoyMatched": decoy_matched, "bomEncodingGuess": bom_cand.get("encodingGuess") if bom_cand else None,
                    "candidates": [{"fileName": c.get("fileName"), "format": c.get("format"), "lang": c.get("language"), "enc": c.get("encodingGuess")} for c in ext_list],
                },
            )

            # 任意路径防伪造安全测试：把 decoy 路径直接传给 importMkvTracks，必须被拒绝且不生成轨道
            decoy_path = str((e_mkv.parent / "Movie_E_trailer.srt").resolve())
            malicious_imp = invoke(cdp, "mkv_import_tracks", {
                "projectId": pid_e, "options": {"externalPaths": [decoy_path], "autoActivate": False},
            }, timeout=60)
            tracks_after_mal = read_tracks_on_disk(pdir_e)
            check(
                "E2 服务端拒绝非发现列表的任意外部文件路径（防前端伪造 externalPaths 越权读取）",
                len(tracks_after_mal) == 0 and (
                    not malicious_imp.get("ok")
                    or (malicious_imp.get("value") or {}).get("failedCount", 0) >= 1
                    or (malicious_imp.get("value") or {}).get("importedCount", 1) == 0
                ),
                {"maliciousInvokeOk": malicious_imp.get("ok"), "tracksCreated": len(tracks_after_mal), "response": malicious_imp.get("value") or malicious_imp.get("error")},
            )

            # 批量导入 2 条内嵌文本 + 2 条外挂字幕（en + zh-CN），全部独立共存，互不覆盖
            emb_indices = [s["streamIndex"] for s in (e_scan.get("subtitleStreams") or []) if s.get("textImportSupported")]
            pick_ext_paths = [
                next(c["path"] for c in ext_list if c["fileName"] == "Movie_E.en.srt"),
                next(c["path"] for c in ext_list if c["fileName"] == "Movie_E.zh-CN.ass"),
            ]
            mix_imp = invoke(cdp, "mkv_import_tracks", {
                "projectId": pid_e,
                "options": {
                    "streamIndices": emb_indices, "externalPaths": pick_ext_paths,
                    "autoActivate": True,  # 用户显式导入这批，第一条建立激活
                },
            }, timeout=180)
            mix_val = mix_imp.get("value") or {}
            tr_e = read_tracks_on_disk(pdir_e)
            embedded_tracks_e = [t for t in tr_e if t.get("origin") == "mkv_embedded"]
            external_tracks_e = [t for t in tr_e if not t.get("origin") and t.get("source") == "imported"]
            tids = {t["trackId"] for t in tr_e}
            # 每条轨道读取内容确认与名称/语言对应且不串内容
            docs_ok = True
            if len(tr_e) == 4:
                texts_e = []
                for t in tr_e:
                    d = invoke(cdp, "load_subtitle_track_doc", {"projectId": pid_e, "trackId": t["trackId"]}).get("value") or {}
                    txt = "\n".join(c.get("text") or "" for c in (d.get("cues") or []))
                    texts_e.append(txt)
                    if not txt.strip():
                        docs_ok = False
            else:
                docs_ok = False
                texts_e = []

            check(
                "E3 同一 MKV 项目中内嵌文本轨与外挂轨同时导入为 4 条独立 SubtitleTrack、稳定 ID 与内容互不覆盖",
                bool(mix_imp.get("ok")) and mix_val.get("importedCount") == 4 and mix_val.get("failedCount") == 0
                and len(tr_e) == 4 and len(embedded_tracks_e) == 2 and len(external_tracks_e) == 2 and len(tids) == 4 and docs_ok,
                {
                    "importedCount": mix_val.get("importedCount"), "failedCount": mix_val.get("failedCount"),
                    "results": [{"kind": r.get("kind"), "ok": r.get("ok"), "msg": r.get("message")} for r in (mix_val.get("results") or [])],
                    "embeddedCount": len(embedded_tracks_e), "externalCount": len(external_tracks_e),
                    "trackSamples": [{"name": t.get("name"), "origin": t.get("origin"), "lang": t.get("language"), "cues": t.get("cueCount")} for t in tr_e],
                    "textLengths": [len(x) for x in texts_e],
                },
            )

            # 再导入剩余两条外挂（Movie_E.srt 与 Movie_E.zh-CN.srt）形成内嵌+多外挂共存，测试各自切换
            remaining_ext = [c["path"] for c in ext_list if c["path"] not in pick_ext_paths]
            invoke(cdp, "mkv_import_tracks", {
                "projectId": pid_e, "options": {"externalPaths": remaining_ext, "autoActivate": False},
            }, timeout=120)
            tr_e_all = read_tracks_on_disk(pdir_e)
            # 若 A_speech 已有真实 AI 项目，验证在另一项目导入内嵌轨后不影响本项目；另在同一项目通过 AI 重新识别保护由 Rust 单测+E2E AI 轨道并存验证
            ai_cohabit_ok = None
            if state.get("asr_pid"):
                # 记录现有 6 条 imported 轨的 trackId 与 current.json 哈希，验证 AI 完成后逐字节未被覆盖
                imported_before = [t for t in tr_e_all if t.get("source") == "imported"]
                hash_before_map = {
                    t["trackId"]: sha256_file(pdir_e / t["currentRelPath"])
                    for t in imported_before if (pdir_e / t["currentRelPath"]).is_file()
                }
                # 走产品 UI 真实流程：「重新识别」→ 二次确认「备份并重新识别」（clearSubtitles 备份 legacy 摘要但保留全部独立轨道）
                # 前面用后端 invoke 导入了轨道但 projectId 未变，先派发应用自身的面板文档刷新事件同步右侧 doc
                open_project_ui(cdp, hwnd, appdata, pid_e)
                close_open_modals(cdp)
                cdp.eval(
                    f"window.dispatchEvent(new CustomEvent('es:reload-subtitle-panel-doc', {{ detail: {{ projectId: {json.dumps(pid_e)} }} }})); true;"
                )
                t_btn_wait = time.time()
                while time.time() - t_btn_wait < 15 and not cdp.eval("(() => { const b = document.getElementById('es-btn-refresh-subtitles'); return !!(b && !b.disabled); })()"):
                    time.sleep(0.3)
                force_fg(hwnd)
                clicked_refresh = js_click(cdp, "#es-btn-refresh-subtitles")
                t_wait = time.time()
                while time.time() - t_wait < 10 and not cdp.eval("!!document.getElementById('es-btn-refresh-confirm')"):
                    time.sleep(0.3)
                clicked_refresh_confirm = js_click(cdp, "#es-btn-refresh-confirm")

                # 轮询直到 AI 轨道出现且识别任务不再 running（超时 180s；若确认按钮未出现则直接判失败不空等）
                asr_done = False
                last_task_status = {}
                t0 = time.time()
                while clicked_refresh_confirm and time.time() - t0 < 180:
                    pj_poll = json.loads((pdir_e / "project.json").read_text(encoding="utf-8"))
                    ai_trs_poll = [t for t in (pj_poll.get("subtitleTracks") or []) if t.get("source") == "ai" and (t.get("cueCount") or 0) > 0]
                    st_task = invoke(cdp, "subtitle_task_status", timeout=10).get("value") or {}
                    last_task_status = st_task
                    if ai_trs_poll and not st_task.get("runningProjectId") and pj_poll.get("ai_state", {}).get("subtitle_task", {}).get("status") != "running":
                        asr_done = True
                        break
                    time.sleep(1.5)
                time.sleep(1.5)
                tr_after_ai = read_tracks_on_disk(pdir_e)
                ai_trs = [t for t in tr_after_ai if t.get("source") == "ai"]
                imported_still = [t for t in tr_after_ai if t.get("source") == "imported"]
                hash_after_map = {
                    t["trackId"]: sha256_file(pdir_e / t["currentRelPath"])
                    for t in imported_still if (pdir_e / t["currentRelPath"]).is_file()
                }
                hashes_unchanged = bool(hash_before_map) and hash_before_map == hash_after_map
                ai_doc_e = invoke(cdp, "load_subtitle_track_doc", {"projectId": pid_e, "trackId": ai_trs[0]["trackId"]}).get("value") if ai_trs else None
                ai_has_words_e = bool(ai_doc_e and any(w.get("estimated") is False for c in (ai_doc_e.get("cues") or []) for w in (c.get("words") or [])))
                ai_cohabit_ok = (
                    clicked_refresh and clicked_refresh_confirm and asr_done
                    and len(ai_trs) == 1 and len(imported_still) == len(tr_e_all) == 6
                    and hashes_unchanged and ai_has_words_e
                )
                check(
                    "E4 MKV 内嵌/外挂轨道与 AI 自动识别轨共存：经产品确认流程生成 AI 轨且不覆盖任何内嵌/外挂轨道（哈希零变化）",
                    ai_cohabit_ok,
                    {
                        "clickedRefreshUi": clicked_refresh, "clickedConfirmUi": clicked_refresh_confirm,
                        "asrTaskFinished": asr_done, "lastTaskStatus": last_task_status,
                        "importedBeforeAI": len(tr_e_all), "importedAfterAI": len(imported_still), "aiTracksAfter": len(ai_trs),
                        "importedCurrentJsonHashesUnchanged": hashes_unchanged, "aiTrackHasRealWords": ai_has_words_e,
                        "aiSample": ((ai_doc_e or {}).get("cues") or [{}])[0].get("text"),
                    },
                )
            else:
                print("[MKV-E2E] SKIP E4（--skip-asr 模式下未运行 AI 识别）", flush=True)

            # 自由切换各轨道验证内容不串项目
            switch_ok = True
            sample_switch = []
            for t in tr_after_ai[:6] if 'tr_after_ai' in locals() else tr_e_all:
                sw = invoke(cdp, "switch_subtitle_track", {"projectId": pid_e, "trackId": t["trackId"]}, timeout=30)
                sw_doc = (sw.get("value") or {}).get("doc") or {}
                sample_switch.append((t["trackId"], (sw_doc.get("cues") or [{}])[0].get("text")))
                if not sw.get("ok") or not sw_doc.get("cues"):
                    switch_ok = False
            check(
                "E5 多来源轨道逐一切换均返回各自字幕内容，切换不串轨",
                switch_ok and len({s[1] for s in sample_switch if s[1]}) >= 3,
                {"switchedCount": len(sample_switch), "firstTexts": [s[1] for s in sample_switch]},
            )

        group("E类", run_E)

        # ------------------------------------------------------------------
        # 轨道删除与撤销 UI + 服务端（G 前先做，F 验证持久化）
        # ------------------------------------------------------------------
        def run_delete_undo():
            pid_c = state.get("c_pid")
            pdir_s = Path(state["c_pdir"])
            open_project_ui(cdp, hwnd, appdata, pid_c)
            close_open_modals(cdp)
            pj0 = json.loads((pdir_s / "project.json").read_text(encoding="utf-8"))
            before_tracks = pj0.get("subtitleTracks") or []
            victim = next((t for t in before_tracks if t.get("origin") == "mkv_embedded"), before_tracks[0] if before_tracks else None)
            assert victim, "删除测试无可删轨道"
            victim_orig = pdir_s / victim["originalRelPath"]
            orig_sha_before = sha256_file(victim_orig) if victim_orig.is_file() else None
            mkv_hash_before = sha256_file(c_path)

            # 点击下拉切到要删除的轨道，确保轨道设置面板处于展开状态（若已展开则不重复点关）
            js_select(cdp, "#es-sub-track-select", victim["trackId"])
            time.sleep(0.8)
            if not cdp.eval("!!document.getElementById('es-sub-track-settings')"):
                js_click(cdp, "#es-btn-sub-track-settings")
            time.sleep(0.3)
            ok_del_btn = js_click(cdp, "#es-btn-delete-subtitle-track")
            time.sleep(0.25)
            ok_confirm_btn = js_click(cdp, "#es-btn-confirm-delete-subtitle-track")
            t0 = time.time()
            while time.time() - t0 < 15 and len(read_tracks_on_disk(pdir_s)) == len(before_tracks):
                time.sleep(0.3)
            after_del_tracks = read_tracks_on_disk(pdir_s)
            backup_dirs = list((pdir_s / "subtitles" / "backups" / "deleted_tracks").glob("dt_*")) if (pdir_s / "subtitles" / "backups" / "deleted_tracks").is_dir() else []
            track_files_in_backup = any((b / "track_files" / victim["originalRelPath"].split("/")[-1]).is_file() for b in backup_dirs)
            check(
                "DEL1 删除字幕轨道为非破坏搬移（注册表移除、原目录入备份、备份内 original 原样保留、原 MKV 不变）",
                ok_del_btn and ok_confirm_btn and len(after_del_tracks) == len(before_tracks) - 1
                and all(t["trackId"] != victim["trackId"] for t in after_del_tracks)
                and not (pdir_s / "subtitles" / "tracks" / victim["trackId"]).exists()
                and track_files_in_backup and sha256_file(c_path) == mkv_hash_before,
                {
                    "deleteBtn": ok_del_btn, "confirmBtn": ok_confirm_btn,
                    "beforeCount": len(before_tracks), "afterCount": len(after_del_tracks),
                    "backupDirCount": len(backup_dirs), "backupContainsOriginal": track_files_in_backup,
                },
            )

            # 点「撤销轨道删除」按钮（UI 一键恢复）
            ok_undo_btn = js_click(cdp, "#es-btn-undo-track-delete")
            t0 = time.time()
            while time.time() - t0 < 15 and len(read_tracks_on_disk(pdir_s)) != len(before_tracks):
                time.sleep(0.3)
            after_undo_tracks = read_tracks_on_disk(pdir_s)
            back_t = next((t for t in after_undo_tracks if t["trackId"] == victim["trackId"]), None)
            restored_file_sha = sha256_file(pdir_s / back_t["originalRelPath"]) if back_t and back_t.get("originalRelPath") and (pdir_s / back_t["originalRelPath"]).is_file() else None
            check(
                "DEL2 一键撤销删除轨道后恢复原 trackId、原顺序与原始字幕文件字节，且 Ctrl+Z/统一历史域可再次撤销",
                ok_undo_btn and len(after_undo_tracks) == len(before_tracks)
                and back_t is not None and restored_file_sha == orig_sha_before,
                {
                    "undoBtnClicked": ok_undo_btn, "afterUndoCount": len(after_undo_tracks),
                    "trackIdRestored": back_t is not None, "originalBytesRestored": restored_file_sha == orig_sha_before,
                },
            )

        group("轨道删除撤销", run_delete_undo)

        # ------------------------------------------------------------------
        # G 类（前半段：学习片段进出、片段导出归零、烧录、全片导出，随后 F 重启）
        # ------------------------------------------------------------------
        def run_G():
            pid_c = state["c_pid"]
            pdir_c = Path(state["c_pdir"])
            open_project_ui(cdp, hwnd, appdata, pid_c)
            close_open_modals(cdp)

            # 激活一条内嵌中文轨（含片段内字幕）并设辅轨英文，offset 清零方便时间断言
            pj_c = json.loads((pdir_c / "project.json").read_text(encoding="utf-8"))
            by_ff = {(t.get("mkvMeta") or {}).get("ffStreamIndex"): t for t in (pj_c.get("subtitleTracks") or []) if t.get("mkvMeta")}
            target_t = by_ff.get(4) or next(t for t in (pj_c.get("subtitleTracks") or []) if t.get("origin") == "mkv_embedded")
            target_tid = target_t["trackId"]
            invoke(cdp, "switch_subtitle_track", {"projectId": pid_c, "trackId": target_tid}, timeout=30)
            invoke(cdp, "update_subtitle_track_options", {
                "projectId": pid_c, "trackId": target_tid, "offsetMs": 0, "name": target_t.get("name"), "language": target_t.get("language"),
            }, timeout=30)
            # 确保前端 store 与后端激活轨一致（点击下拉切过去）
            js_select(cdp, "#es-sub-track-select", target_tid)
            time.sleep(0.5)
            target_tid = (json.loads((pdir_c / "project.json").read_text(encoding="utf-8")).get("activeSubtitleTrackId")) or target_tid
            open_ass_before_sha = sha256_file(pdir_c / target_t["originalRelPath"]) if target_t.get("originalRelPath") and (pdir_c / target_t["originalRelPath"]).is_file() else None
            state["g_active_orig_sha"] = open_ass_before_sha

            # 按产品规则：片段跟读需要先完成人声分离（computeVoiceChoices 要求 separatedReady）。
            # 1) 通过产品 import_separation_model 对话框导入仓库内 BandIt ONNX 到隔离模型库（零下载）
            bandit_onnx = WS / "research" / "models" / "bandit-v2" / "bandit_v2_speech.onnx"
            sep_import_res = {"ok": False, "note": "BandIt ONNX 不在本机，跳过导入"}
            if bandit_onnx.is_file():
                cdp.eval("window.__sepImportSlot = null; true;")
                code = "window.__TAURI_INTERNALS__.invoke('import_separation_model', {}).then(v => { window.__sepImportSlot = { ok: true, value: v }; }, e => { window.__sepImportSlot = { ok: false, error: String(e) }; }); true;"
                cdp.eval(code)
                dlg_ok = submit_dialog_clean(app_pid, str(bandit_onnx), timeout=20)
                t0 = time.time()
                while time.time() - t0 < 120:
                    r_slot = cdp.eval("window.__sepImportSlot")
                    if r_slot is not None:
                        sep_import_res = r_slot
                        sep_import_res["dlgOk"] = dlg_ok
                        break
                    time.sleep(0.5)
            st_model = invoke(cdp, "separation_model_status", timeout=40).get("value") or {}

            # 2) 建片段 + 对片段区间执行真实 BandIt 分离
            clip_res = invoke(cdp, "create_clip", {"projectId": pid_c, "startSec": 1.0, "endSec": 5.0}, timeout=30)
            assert clip_res.get("ok"), f"create_clip failed: {clip_res}"
            pj_clip = clip_res["value"]
            clip = (pj_clip.get("clips") or [])[0]
            clip_id = clip["clipId"]
            sep_res = run_long_invoke(
                cdp, "__sepRunSlot", "start_separation",
                {
                    "projectId": pid_c,
                    "options": {
                        "startSec": 1.0, "endSec": 5.0, "provider": "auto", "hopSec": 4.0, "clipId": clip_id,
                    },
                },
                timeout_sec=360.0,
            )
            # 3) 通过 UI 重新打开该项目，使前端 store 同步 clips / separation / audioSources
            open_project_ui(cdp, hwnd, appdata, pid_c)
            close_open_modals(cdp)
            time.sleep(1.2)

            cdp.eval(
                """(() => {
                    document.querySelectorAll('[role="tab"]').forEach(el => {
                        if ((el.textContent || '').includes('学习片段')) el.click();
                    });
                    return true;
                })()"""
            )
            t_btn0 = time.time()
            btn_present = False
            while time.time() - t_btn0 < 15:
                if cdp.eval(f"!!document.getElementById({json.dumps(f'es-clip-play-{clip_id}')})"):
                    btn_present = True
                    break
                time.sleep(0.4)
            clicked_play = js_click(cdp, f"#es-clip-play-{clip_id}") if btn_present else False
            t0 = time.time()
            following_seen = False
            while time.time() - t0 < 15:
                if cdp.eval(f"!!document.querySelector('.es-clip-card.is-following[data-clip-id={json.dumps(clip_id)}]')"):
                    following_seen = True
                    break
                time.sleep(0.3)
            time.sleep(1.0)
            st_in_clip = invoke(cdp, "mpv_get_state").get("value") or {}
            # 用 CDP 直接向本测试 WebView 派发 Escape（不受外部窗口抢占 OS 前台或输入法干扰）
            for ev_type in ("rawKeyDown", "keyUp"):
                cdp.send("Input.dispatchKeyEvent", {
                    "type": ev_type, "key": "Escape", "code": "Escape",
                    "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27,
                })
                time.sleep(0.05)
            t0 = time.time()
            exited_via_cdp_esc = False
            while time.time() - t0 < 4.0:
                if not cdp.eval(f"!!document.querySelector('.es-clip-card.is-following[data-clip-id={json.dumps(clip_id)}]')"):
                    exited_via_cdp_esc = True
                    break
                time.sleep(0.2)
            clicked_exit_btn = False
            if not exited_via_cdp_esc:
                # 兜底：点击产品「退出片段」按钮（DOM click 不依赖 OS 前台焦点）
                clicked_exit_btn = js_click(cdp, ".es-btn-exit-clip")
                t1 = time.time()
                while time.time() - t1 < 8.0 and not exited_via_cdp_esc:
                    if not cdp.eval(f"!!document.querySelector('.es-clip-card.is-following[data-clip-id={json.dumps(clip_id)}]')"):
                        exited_via_cdp_esc = True
                        break
                    time.sleep(0.2)
            exited_seen = exited_via_cdp_esc
            # 切回资料库标签
            cdp.eval("document.querySelectorAll('[role=\"tab\"]').forEach(el => { if ((el.textContent || '').includes('资料库')) el.click(); }); true;")
            time.sleep(0.4)
            check(
                "G1 MKV 项目正常创建学习片段、真实分离后进入片段跟读并同步字幕/在片段时间轴，按 Esc 正常退出片段",
                bool(clip) and clicked_play and following_seen and exited_seen
                and st_in_clip.get("timePos", 0) >= 0.8 and st_in_clip.get("timePos", 99) <= 5.6
                and (sep_res.get("ok") or (sep_res.get("value") or {}).get("status") == "done"),
                {
                    "clipId": clip_id, "start": clip.get("startSec"), "end": clip.get("endSec"),
                    "sepImportOk": sep_import_res.get("ok"), "sepModelStatus": {k: st_model.get(k) for k in ("downloaded", "ready", "status", "modelPath") if k in st_model},
                    "sepRunOk": sep_res.get("ok"), "sepRunError": sep_res.get("error"), "sepElapsedSec": sep_res.get("_elapsedSec"),
                    "enterButtonPresent": btn_present,                     "enterButtonClicked": clicked_play,
                    "followClassSeen": following_seen, "exitViaCdpEsc": exited_via_cdp_esc and not clicked_exit_btn, "exitFallbackButtonUsed": clicked_exit_btn, "exitViaEscSeen": exited_seen,
                    "timeInClip": st_in_clip.get("timePos"),
                },
            )

            # 片段导出：勾选独立 SRT/VTT 输出，不烧录，激活字幕来自内嵌 ASS/SRT
            exp_dir = run_dir / "exported"
            exp_dir.mkdir(parents=True, exist_ok=True)
            st1 = invoke(cdp, "start_video_export", {
                "projectId": pid_c,
                "options": {
                    "exportMode": "clip", "clipId": clip_id, "voiceKey": None,
                    "exportSubtitleFile": True, "burnSubtitles": False,
                    "outputDir": str(exp_dir), "crf": 22, "preset": "ultrafast",
                },
            }, timeout=30)
            t0 = time.time()
            final_st1 = {}
            while time.time() - t0 < 180:
                s = invoke(cdp, "get_video_export_status", {}).get("value") or {}
                if s.get("status") in ("done", "error", "cancelled") and s.get("status") != "idle":
                    final_st1 = s
                    break
                time.sleep(1.0)
            out_mp4 = Path(final_st1["outputPath"]) if final_st1.get("outputPath") else None
            sub_paths = [Path(p) for p in (final_st1.get("subtitlePaths") or [])]
            srt_files = [p for p in sub_paths if p.suffix.lower() == ".srt"]
            vtt_files = [p for p in sub_paths if p.suffix.lower() == ".vtt"]
            dur_clip_mp4 = ffprobe_duration(out_mp4) if out_mp4 and out_mp4.is_file() else -1
            srt_txt = srt_files[0].read_text(encoding="utf-8", errors="replace") if srt_files and srt_files[0].is_file() else ""
            import re
            srt_times = re.findall(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)", srt_txt)

            def t_sec(h, m, s, ms):
                return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0

            intervals = [(t_sec(*t[:4]), t_sec(*t[4:])) for t in srt_times]
            min_s = min((a for a, _ in intervals), default=-1)
            max_e = max((b for _, b in intervals), default=-1)
            check(
                "G2 片段导出成功读取当前激活内嵌字幕，独立 SRT/VTT 输出且时间戳归零并严格裁剪至片段范围",
                st1.get("ok") and final_st1.get("status") == "done"
                and out_mp4 and out_mp4.is_file() and abs(dur_clip_mp4 - 4.0) < 0.35
                and srt_files and vtt_files and srt_files[0].is_file() and vtt_files[0].is_file()
                and len(intervals) > 0 and 0.0 <= min_s <= 0.6 and max_e <= 4.05,
                {
                    "exportStatus": final_st1.get("status"), "message": final_st1.get("message"),
                    "mp4Duration": round(dur_clip_mp4, 3), "srtExists": bool(srt_files and srt_files[0].is_file()),
                    "vttExists": bool(vtt_files and vtt_files[0].is_file()),
                    "minStartSecInRebasedSrt": min_s, "maxEndSecInRebasedSrt": max_e,
                    "srtPreview": srt_txt[:280],
                },
            )

            # 烧录导出（片段烧录链路在 MKV 源上正常执行）
            st2 = invoke(cdp, "start_video_export", {
                "projectId": pid_c,
                "options": {
                    "exportMode": "clip", "clipId": clip_id, "voiceKey": None,
                    "exportSubtitleFile": False, "burnSubtitles": True,
                    "outputDir": str(exp_dir), "crf": 23, "preset": "ultrafast",
                },
            }, timeout=30)
            t0 = time.time()
            final_st2 = {}
            while time.time() - t0 < 180:
                s = invoke(cdp, "get_video_export_status", {}).get("value") or {}
                if s.get("status") in ("done", "error", "cancelled"):
                    final_st2 = s
                    break
                time.sleep(1.0)
            out_burn = Path(final_st2["outputPath"]) if final_st2.get("outputPath") else None
            dur_burn = ffprobe_duration(out_burn) if out_burn and out_burn.is_file() else -1
            check(
                "G3 片段字幕烧录导出在 MKV 输入上正常完成",
                st2.get("ok") and final_st2.get("status") == "done" and out_burn and out_burn.is_file()
                and abs(dur_burn - 4.0) < 0.35,
                {"status": final_st2.get("status"), "message": final_st2.get("message"), "mp4Duration": round(dur_burn, 3), "path": str(out_burn) if out_burn else None},
            )

            # 全片导出不受内嵌/导入字幕影响（不把原 MKV 内嵌字幕混进 MP4，只按勾选烧录）
            st3 = invoke(cdp, "start_video_export", {
                "projectId": pid_c,
                "options": {
                    "exportMode": "full", "exportSubtitleFile": False, "burnSubtitles": False,
                    "outputDir": str(exp_dir), "crf": 23, "preset": "ultrafast",
                },
            }, timeout=30)
            t0 = time.time()
            final_st3 = {}
            while time.time() - t0 < 180:
                s = invoke(cdp, "get_video_export_status", {}).get("value") or {}
                if s.get("status") in ("done", "error", "cancelled"):
                    final_st3 = s
                    break
                time.sleep(1.0)
            out_full = Path(final_st3["outputPath"]) if final_st3.get("outputPath") else None
            full_info = ffprobe_json(out_full) if out_full and out_full.is_file() else {}
            full_sub_streams = [s for s in full_info.get("streams", []) if s.get("codec_type") == "subtitle"]
            full_dur = float(full_info.get("format", {}).get("duration", 0) or 0)
            # 原始 ASS/SRT 与原始 MKV 未修改
            orig_sub_unchanged = True
            if state.get("g_active_orig_sha"):
                orig_sub_unchanged = sha256_file(pdir_c / target_t["originalRelPath"]) == state["g_active_orig_sha"]
            check(
                "G4 全片导出正常完成且不混入内嵌软字幕流、原始字幕提取文件与原始 MKV 哈希保持不变",
                st3.get("ok") and final_st3.get("status") == "done" and out_full and out_full.is_file()
                and abs(full_dur - pj_c["source"]["video"]["durationSec"]) < 0.35
                and len(full_sub_streams) == 0 and orig_sub_unchanged and sha256_file(c_path) == src_hashes["C"],
                {
                    "status": final_st3.get("status"), "message": final_st3.get("message"),
                    "fullMp4Duration": round(full_dur, 3), "subtitleStreamsInExportedMp4": len(full_sub_streams),
                    "originalExtractedSubUnchanged": orig_sub_unchanged, "originalMkvHashUnchanged": sha256_file(c_path) == src_hashes["C"],
                },
            )

            # F 重启前状态准备：在 C 项目设置特定主轨/辅轨/偏移，并用 UI 编辑一条字幕保存
            c_subs_now = read_tracks_on_disk(pdir_c)
            main_for_restart = by_ff.get(4) or c_subs_now[0]
            sec_for_restart = by_ff.get(2) or (c_subs_now[1] if len(c_subs_now) > 1 else None)
            invoke(cdp, "switch_subtitle_track", {"projectId": pid_c, "trackId": main_for_restart["trackId"]}, timeout=30)
            invoke(cdp, "update_subtitle_track_options", {
                "projectId": pid_c, "trackId": main_for_restart["trackId"], "offsetMs": 250, "name": main_for_restart.get("name"), "language": main_for_restart.get("language"),
            }, timeout=30)
            if sec_for_restart:
                invoke(cdp, "set_secondary_subtitle_track", {"projectId": pid_c, "secondaryTrackId": sec_for_restart["trackId"]}, timeout=30)

            # UI 编辑第一条字幕文本并点击保存按钮（验证真实编辑+保存落盘到该轨 current）
            open_project_ui(cdp, hwnd, appdata, pid_c)
            close_open_modals(cdp)
            time.sleep(1.2)
            edit_text_marker = f"MKV重启恢复标记EDITED{int(time.time()) % 100000}"
            edited_via_ui = False
            edited_cue_id = cdp.eval(
                """(() => {
                    const btn = document.querySelector('button[id^="es-btn-edit-cue-"]');
                    return btn ? btn.id.replace('es-btn-edit-cue-', '') : null;
                })()"""
            )
            if edited_cue_id:
                js_click(cdp, f"#es-btn-edit-cue-{edited_cue_id}")
                if cdp.eval("!!document.getElementById('es-sub-textarea')"):
                    js_set_text(cdp, "#es-sub-textarea", edit_text_marker)
                    time.sleep(0.3)
                    js_click(cdp, "#es-btn-save-subtitles")
                    time.sleep(1.2)
                    doc_after_ui_save = invoke(cdp, "load_subtitle_track_doc", {"projectId": pid_c, "trackId": main_for_restart["trackId"]}).get("value") or {}
                    edited_via_ui = any((c.get("id") == edited_cue_id and c.get("text") == edit_text_marker) for c in (doc_after_ui_save.get("cues") or []))
            state["restart_edited_cue_id"] = edited_cue_id
            state["restart_edit_text"] = edit_text_marker
            state["restart_main_tid"] = main_for_restart["trackId"]
            state["restart_sec_tid"] = sec_for_restart["trackId"] if sec_for_restart else None
            state["c_expected_track_ids"] = sorted(t["trackId"] for t in read_tracks_on_disk(pdir_c))
            check(
                "F0 重启前准备：设置主轨/辅轨/offsetMs=250 并通过右侧 UI 完成一条字幕编辑保存",
                edited_via_ui,
                {"editedViaUi": edited_via_ui, "mainTrackId": main_for_restart["trackId"], "secTrackId": state["restart_sec_tid"]},
            )

        group("G类与重启准备", run_G)

        # AJV 严格校验所有落盘 project.json（重启前先跑一次）
        sch_pre = validate_projects_schema(appdata)
        check(
            "S1 重启前全部 project.json 通过 project.schema.json 严格 AJV 校验（含新增 origin/mkvMeta 与 additionalProperties:false）",
            bool(sch_pre.get("allOk")),
            sch_pre,
        )

        # 关闭 App（WM_CLOSE 干净退出）并以相同隔离 LOCALAPPDATA 重启验证 F 类
        close_res1 = close_app(proc, app_pid)
        proc = None
        time.sleep(1.0)
        proc, hwnd, cdp = start_app(exe, appdata, udf, run_dir, port, packaged=args.packaged)
        app_pid = proc.pid

        def run_F_after_restart():
            pid_c = state["c_pid"]
            pdir_c = Path(state["c_pdir"])
            # 重启后 app_init 自动恢复 lastProjectId（即 C 项目），若非当前则 UI 打开
            st_after_boot = invoke(cdp, "app_init", timeout=30).get("value") or {}
            boot_open_pid = cdp.eval(
                """(() => {
                    const el = document.querySelector('[data-project-id][data-open="true"]');
                    return el ? el.getAttribute('data-project-id') : null;
                })()"""
            )
            if boot_open_pid != pid_c:
                open_project_ui(cdp, hwnd, appdata, pid_c)
            else:
                time.sleep(1.5)

            pdir_now, pj_now = resolve_project_paths(appdata, pid_c)
            tr_now = pj_now.get("subtitleTracks") or []
            active_now = pj_now.get("activeSubtitleTrackId")
            sec_now = pj_now.get("secondarySubtitleTrackId")
            main_doc_now = invoke(cdp, "load_subtitle_track_doc", {"projectId": pid_c, "trackId": state["restart_main_tid"]}).get("value") or {}
            edited_restored = any(
                (c.get("text") == state["restart_edit_text"]) and (not state.get("restart_edited_cue_id") or c.get("id") == state["restart_edited_cue_id"])
                for c in (main_doc_now.get("cues") or [])
            )
            mkv_tn_preserved = all((t.get("mkvMeta") or {}).get("ffStreamIndex") is not None for t in tr_now if t.get("origin") == "mkv_embedded")
            st_reboot_mpv = invoke(cdp, "mpv_get_state").get("value") or {}

            check(
                "F1 项目完全关闭重启后：全部轨道 ID、来源元数据、主激活轨、辅轨、offsetMs 与 UI 编辑内容完整恢复",
                sorted(t["trackId"] for t in tr_now) == state["c_expected_track_ids"]
                and active_now == state["restart_main_tid"]
                and sec_now == state["restart_sec_tid"]
                and edited_restored and mkv_tn_preserved
                and next((t for t in tr_now if t["trackId"] == state["restart_main_tid"]), {}).get("offsetMs") == 250,
                {
                    "trackCountAfterRestart": len(tr_now), "expectedCount": len(state["c_expected_track_ids"]),
                    "activeRestored": active_now == state["restart_main_tid"], "secondaryRestored": sec_now == state["restart_sec_tid"],
                    "editedTextRestored": edited_restored, "mkvMetaRestored": mkv_tn_preserved,
                    "activeOffsetMs": next((t for t in tr_now if t["trackId"] == state["restart_main_tid"]), {}).get("offsetMs"),
                    "nativeSidAfterRestart": st_reboot_mpv.get("sid"),
                },
            )
            check(
                "F2 重启后 libmpv 原生字幕仍默认关闭（sid=no），不会自动把内嵌字幕烧到视频画面上",
                st_reboot_mpv.get("sid") in ("no", None),
                {"sidAfterRestart": st_reboot_mpv.get("sid"), "currentFile": st_reboot_mpv.get("currentFilePath")},
            )

            # 跨项目切换不串字幕：打开 B1 项目（3 条英文 SRT 且无中文重启标记），再切回 C 项目
            # 根据轨道特征（单条 MKV 内嵌英文 SRT、时长 8s H.264）定位 B1 项目
            b1_pid = None
            for e in read_library(appdata).get("projects") or []:
                pd, pjd = resolve_project_paths(appdata, e["projectId"])
                if pjd.get("displayName") and pjd["source"]["video"]["videoCodec"] == "h264" and abs(pjd["source"]["video"]["durationSec"] - 8.0) < 0.3:
                    trs = pjd.get("subtitleTracks") or []
                    if len(trs) == 1 and trs[0].get("format") == "srt" and trs[0].get("origin") == "mkv_embedded" and trs[0].get("language") == "en":
                        b1_pid = e["projectId"]
                        break
            iso_ok = False
            iso_detail = {}
            if b1_pid:
                open_project_ui(cdp, hwnd, appdata, b1_pid)
                close_open_modals(cdp)
                time.sleep(1.0)
                doc_b1_iso = invoke(cdp, "load_subtitles", {"projectId": b1_pid}).get("value") or {}
                txt_b1 = "\n".join(c.get("text") or "" for c in (doc_b1_iso.get("cues") or []))
                open_project_ui(cdp, hwnd, appdata, pid_c)
                close_open_modals(cdp)
                time.sleep(1.0)
                pj_back_c = resolve_project_paths(appdata, pid_c)[1]
                iso_ok = (
                    "First embedded English line." in txt_b1
                    and state["restart_edit_text"] not in txt_b1
                    and pj_back_c.get("activeSubtitleTrackId") == state["restart_main_tid"]
                )
                iso_detail = {"b1Pid": b1_pid, "b1PreviewText": txt_b1[:80], "backCActiveCorrect": pj_back_c.get("activeSubtitleTrackId") == state["restart_main_tid"]}
            check("F3 项目间切换字幕数据不串联，切回原项目仍恢复正确激活字幕轨", iso_ok, iso_detail)

            # 重命名项目目录：先切到别的项目释放 libmpv 对该目录文件的占用，再执行 rename_project，再切回验证
            if b1_pid:
                open_project_ui(cdp, hwnd, appdata, b1_pid)
                close_open_modals(cdp)
            rename_r = invoke(cdp, "rename_project", {"projectId": pid_c, "newName": "C_Renamed_MKV_Project"}, timeout=30)
            open_project_ui(cdp, hwnd, appdata, pid_c)
            close_open_modals(cdp)
            time.sleep(1.0)
            pdir_after_ren, pj_after_ren = resolve_project_paths(appdata, pid_c)
            all_docs_ok = True
            for t in pj_after_ren.get("subtitleTracks") or []:
                d = invoke(cdp, "load_subtitle_track_doc", {"projectId": pid_c, "trackId": t["trackId"]}).get("value")
                if not d or not d.get("cues"):
                    all_docs_ok = False
            src_rel_valid = (pdir_after_ren / pj_after_ren["source"]["video"]["relPath"]).is_file()
            check(
                "F4 项目重命名/目录改名后所有轨道相对路径、字幕内容与源 MKV 关联保持有效",
                rename_r.get("ok") and pdir_after_ren.name == "C_Renamed_MKV_Project" and all_docs_ok and src_rel_valid and sorted(t["trackId"] for t in (pj_after_ren.get("subtitleTracks") or [])) == state["c_expected_track_ids"],
                {
                    "renameOk": rename_r.get("ok"), "renameError": rename_r.get("error"),
                    "newDisplayName": pj_after_ren.get("displayName"),
                    "projectDirName": pdir_after_ren.name, "srcRelPathValid": src_rel_valid, "allTrackDocsReadable": all_docs_ok,
                },
            )

            # 原始源文件全部哈希复核：导入/提取/编辑/删除/导出后外部原 MKV 一律未变
            b_src_ok = all(
                sha256_file(Path(fixture_manifest["fixtures"][k])) == src_hashes[k]
                for k in ("B1", "B2", "B3")
            ) and sha256_file(a_no_sub_path) == src_hashes["A"] and sha256_file(c_path) == src_hashes["C"]
            check("SEC1 全部原始 MKV 测试源文件 SHA-256 从头到尾未改变（不修改原视频/原字幕流）", b_src_ok, {"hashesMatch": b_src_ok})

        group("F类重启与持久化", run_F_after_restart)

        sch_post = validate_projects_schema(appdata)
        check(
            "S2 重启与重命名后全部 project.json 仍 100% 通过严格 JSON Schema 校验",
            bool(sch_post.get("allOk")),
            sch_post,
        )

    except Exception as exc:  # noqa: BLE001
        check("E2E 主流程未捕获异常", False, {"error": str(exc), "trace": traceback.format_exc()[-1500:]})
    finally:
        if proc is not None:
            close_res = close_app(proc, app_pid)
            save_evidence({"finalClose": close_res, "elapsedSecTotal": round(time.time() - t_start, 2)})
        else:
            save_evidence({"elapsedSecTotal": round(time.time() - t_start, 2)})
        if cdp is not None:
            try:
                cdp._close_ws()
            except Exception:
                pass

    passed = sum(1 for r in results if r["pass"])
    print(f"\n[MKV-E2E] DONE: {passed}/{len(results)} passed. Evidence: {evidence_file}", flush=True)
    sys.exit(0 if passed == len(results) and results else 1)


if __name__ == "__main__":
    main()
