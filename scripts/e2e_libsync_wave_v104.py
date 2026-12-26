#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.0.4 真实桌面 E2E：
1. 左侧资料库文件列表：右键菜单删除（取消/确认）、非当前项删除不动当前播放、当前打开项删除自动就近切换并清理选中，
   项目文件夹真实移入 Windows 回收站（读取 $Recycle.Bin $I 元数据佐证），外部导入原始视频文件不删；
   模拟资源管理器直接删除非当前项文件夹、当前打开项文件夹、残留目录 project.json 时列表自动同步且不残留选中；
   拷入/还原有效项目文件夹自动出现；源视频文件被外部删除标记 broken 仍可右键清理。
2. 历史视频项目遗留音轨波形清理：
   - 复刻真实 Video_005（clips 空、clipId=None 激活区间精确匹配墓碑、history 匹配墓碑、软删人声轨残留 relPath、trk_bg 选中）→ 打开即清理且不显示波形；
   - 激活区间属于已删片段但 history 有存活片段 B 的合法分离 → 切换到 B 并渲染 [10,16] 真实波形；
   - 无匹配墓碑的手动区间分离（如真实 Video_001/004）→ 不误删，正常渲染；
   - 退出重开软件持久化验证，外部删除已清理项目后 lastProjectId 同步清理。
"""
from __future__ import annotations

import ctypes
import glob
import json
import os
import shutil
import subprocess
import sys
import time
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from es_e2e_lib import CdpSession, press_key, user32  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
WORKSPACE = os.path.abspath(os.path.join(ROOT, ".."))
EV_DIR = os.path.join(ROOT, "docs", "stage7-fix3-evidence")
os.makedirs(EV_DIR, exist_ok=True)
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "english-shadow.exe")
SRC_VIDEO = os.path.join(ROOT, "test-media", "test_a_720p_20s.mp4")
REAL_MODELS = os.path.expandvars(r"%LOCALAPPDATA%\EnglishShadow\models")
FFMPEG = os.path.join(WORKSPACE, ".toolchain", "ffmpeg", "ffmpeg.exe")
PORT = 9293
WM_CLOSE = 0x0010

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:1200]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} | {str(detail)[:320]}", flush=True)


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
        user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
        user32.SetForegroundWindow(hwnd)
        user32.SetActiveWindow(hwnd)
    time.sleep(0.35)


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.USHORT),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def recycle_to_bin(path: str) -> tuple[int, bool, bool]:
    """以与 Windows 资源管理器相同的方式将文件/目录送入系统回收站。"""
    p = os.path.abspath(path)
    wide = p + "\x00\x00"
    buf = ctypes.create_unicode_buffer(wide, len(wide))
    op = SHFILEOPSTRUCTW()
    op.wFunc = 3  # FO_DELETE
    op.pFrom = ctypes.cast(buf, wintypes.LPCWSTR)
    op.fFlags = 0x0040 | 0x0010 | 0x0004 | 0x0400  # ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return code, bool(op.fAnyOperationsAborted), not os.path.exists(p)


def in_windows_recycle_bin(path: str) -> str | None:
    """读取当前用户回收站最新 $I 元数据（只读），证明目标确实进入回收站而非被物理销毁。"""
    target_norm = os.path.normpath(os.path.abspath(path)).lower()
    cands = []
    for base in glob.glob(r"C:\$Recycle.Bin\S-1-5-*"):
        try:
            cands.extend(glob.glob(os.path.join(base, "$I*")))
        except Exception:
            pass
    def _mt(p: str) -> float:
        try:
            return os.path.getmtime(p)
        except Exception:
            return 0.0
    cands.sort(key=_mt, reverse=True)
    for fp in cands[:120]:
        try:
            raw = open(fp, "rb").read()
            if len(raw) < 29:
                continue
            txt = raw[28:].decode("utf-16-le", errors="ignore").split("\x00")[0].strip()
            if txt and os.path.normpath(txt).lower() == target_norm:
                return fp
        except Exception:
            pass
    return None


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
            cdp.ws.settimeout(20)
        except Exception:
            pass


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
    time.sleep(2.0)
    ensure_topmost(proc.pid)
    return proc, cdp


def close_app(proc: subprocess.Popen | None, cdp: CdpSession | None) -> None:
    hwnd = 0
    if proc is not None:
        hwnd = find_hwnd_for_pid(proc.pid)
    if hwnd:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    if proc is not None:
        try:
            proc.wait(timeout=20)
        except Exception:
            proc.kill()
    if cdp is not None:
        cdp.close()
    time.sleep(1.5)


def lib_paths(appdata: str) -> tuple[str, str]:
    lib = os.path.join(appdata, "EnglishShadow", "Library")
    return lib, os.path.join(lib, "library.json")


def read_lib_index(appdata: str) -> dict:
    _, lj = lib_paths(appdata)
    return json.load(open(lj, encoding="utf-8"))


def read_pj(folder_dir: str) -> dict:
    return json.load(open(os.path.join(folder_dir, "project.json"), encoding="utf-8"))


def write_pj(folder_dir: str, data: dict) -> None:
    tmp = os.path.join(folder_dir, f".project_test_{time.time_ns()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, os.path.join(folder_dir, "project.json"))


def tree_dom_state(cdp: CdpSession) -> dict:
    return cdp.eval("""(() => {
        const items = [...document.querySelectorAll('.es-tree-item')].map(e => ({
            pid: e.getAttribute('data-project-id'),
            id: e.id,
            selected: e.getAttribute('data-selected') === 'true',
            open: e.getAttribute('data-open') === 'true',
        }));
        return {
            items,
            selectedCount: items.filter(i => i.selected).length,
            openCount: items.filter(i => i.open).length,
            openPid: (items.find(i => i.open) || {}).pid || null,
            menu: (() => {
                const m = document.getElementById('es-library-context-menu');
                return m ? m.getAttribute('data-project-id') : null;
            })(),
            hasMenuDelete: !!document.getElementById('es-menu-delete-project'),
            modal: (() => {
                const m = document.getElementById('es-project-delete-modal');
                return m ? m.getAttribute('data-project-id') : null;
            })(),
            videoSrc: (document.getElementById('es-video-main') || {}).currentSrc || (document.getElementById('es-video-main') || {}).src || '',
        };
    })()""")


def wave_dom_state(cdp: CdpSession) -> dict:
    return cdp.eval("""(() => {
        const read = (id) => {
            const c = document.getElementById(id);
            if (!c) return null;
            return {
                rangeStart: Number(c.getAttribute('data-range-start')),
                rangeEnd: Number(c.getAttribute('data-range-end')),
                peaksReady: c.getAttribute('data-peaks-ready') === 'true',
            };
        };
        return {
            bg: read('es-wave-bg'),
            voice: read('es-wave-voice'),
            mix: read('es-wave-mix'),
            bgRows: document.querySelectorAll('.es-tl-row[data-lane-kind="background"]').length,
            emptyBgHints: document.querySelectorAll('[data-empty-sep-lane="background"]').length,
            emptyVoiceHints: document.querySelectorAll('[data-empty-sep-lane="originalVoice"]').length,
        };
    })()""")


def wait_dom_tree_gone(cdp: CdpSession, pid: str, timeout: float = 6.0) -> bool:
    return cdp.wait_until(f"!document.querySelector('.es-tree-item[data-project-id={json.dumps(pid)}]')", timeout=timeout)


def right_click_tree_and_open_delete_modal(cdp: CdpSession, pid: int, target_pid: str) -> bool:
    ensure_topmost(pid)
    sel = f'.es-tree-item[data-project-id="{target_pid}"]'
    cdp.right_click(sel)
    ok_menu = cdp.wait_until("!!document.getElementById('es-menu-delete-project')", timeout=5)
    if not ok_menu:
        return False
    cdp.click("#es-menu-delete-project")
    return cdp.wait_until("!!document.getElementById('es-project-delete-confirm')", timeout=5)


def make_stems(folder_dir: str, sep_rel_dir: str, s: float, e: float) -> dict:
    """从真实测试视频提取真实双声道 48kHz stem WAV 文件，使峰值计算结果真实可验。"""
    abs_dir = os.path.join(folder_dir, sep_rel_dir.replace("/", os.sep))
    os.makedirs(abs_dir, exist_ok=True)
    bg_rel = f"{sep_rel_dir}/background.wav"
    v_rel = f"{sep_rel_dir}/original_voice.wav"
    dur = max(0.5, e - s)
    src = os.path.join(folder_dir, "source", "original_video.mp4")
    for out_abs in (os.path.join(folder_dir, bg_rel.replace("/", os.sep)), os.path.join(folder_dir, v_rel.replace("/", os.sep))):
        r = subprocess.run(
            [FFMPEG, "-y", "-ss", f"{s:.3f}", "-t", f"{dur:.3f}", "-i", src, "-vn", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", out_abs],
            capture_output=True, text=True, timeout=30,
        )
        assert r.returncode == 0 and os.path.isfile(out_abs), f"ffmpeg stem failed: {r.stderr[-300:]}"
    return {
        "bg": {"relPath": bg_rel, "sampleRate": 48000, "channels": 2, "durationSec": round(dur, 3)},
        "voice": {"relPath": v_rel, "sampleRate": 48000, "channels": 2, "durationSec": round(dur, 3)},
    }


def setup_mix_audio(folder_dir: str) -> None:
    src = os.path.join(folder_dir, "source", "original_video.mp4")
    mix = os.path.join(folder_dir, "audio", "original_mix.wav")
    os.makedirs(os.path.dirname(mix), exist_ok=True)
    r = subprocess.run(
        [FFMPEG, "-y", "-i", src, "-vn", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", mix],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0 and os.path.isfile(mix), f"ffmpeg mix failed: {r.stderr[-300:]}"


def hist_obj(sep_id: str, clip_id: str | None, s: float, e: float, completed_at: str, stems: dict) -> dict:
    return {
        "sepId": sep_id,
        "clipId": clip_id,
        "startSec": s,
        "endSec": e,
        "completedAt": completed_at,
        "background": stems["bg"],
        "voice": stems["voice"],
    }


def open_tree_item(cdp: CdpSession, pid: int, target_pid: str) -> None:
    ensure_topmost(pid)
    cdp.click(f'.es-tree-item[data-project-id="{target_pid}"]')
    cdp.wait_until(f'document.querySelector(\'.es-tree-item[data-project-id="{target_pid}"]\')?.getAttribute("data-open") === "true"', timeout=15)
    time.sleep(1.2)


def main() -> int:
    appdata = os.path.join(os.environ["TEMP"], f"es_v104_e2e_{int(time.time())}")
    os.makedirs(os.path.join(appdata, "EnglishShadow"), exist_ok=True)
    if os.path.isdir(REAL_MODELS):
        subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(appdata, "EnglishShadow", "models"), REAL_MODELS], capture_output=True)

    proc = None
    cdp = None
    appdata_lib, _ = lib_paths(appdata)

    try:
        proc, cdp = launch(appdata)

        # 外部原始视频副本：验证删除项目不触碰最初导入的外部源文件
        external_src = os.path.join(appdata, "external_original_source_keep.mp4")
        shutil.copy2(SRC_VIDEO, external_src)

        pids = []
        for i in range(5):
            pj = invoke(cdp, "import_video", {"srcPath": external_src if i == 0 else SRC_VIDEO}, timeout_sec=60)
            pids.append(pj["projectId"])
        p1, p2, p3, p4, p5 = pids

        # 1. 轮询自动对账（不手动调用 refreshProjects）：后台 import_video 写入的 5 项自动出现在左侧列表
        ok_initial = cdp.wait_until("document.querySelectorAll('.es-tree-item').length === 5", timeout=10)
        sums = invoke(cdp, "list_projects", {})
        folder_of = {s["projectId"]: s["folderName"] for s in sums}
        check("后台导入 5 个项目后左侧列表经自动对账加载 5 项且文件夹齐全", ok_initial and len(sums) == 5,
              f"treeCount={len(tree_dom_state(cdp)['items'])}")

        # 打开 P1
        open_tree_item(cdp, proc.pid, p1)
        st_open1 = tree_dom_state(cdp)
        f1 = folder_of[p1]

        # 2. 右键非当前打开项 P3 → 菜单显示、P3 成为选中项、删除确认弹窗取消不删
        ensure_topmost(proc.pid)
        cdp.right_click(f'.es-tree-item[data-project-id="{p3}"]')
        cdp.wait_until("!!document.getElementById('es-library-context-menu')", timeout=5)
        st_menu = tree_dom_state(cdp)
        cdp.shot(os.path.join(EV_DIR, "file-01-context-menu.png"))
        check("右键点击非打开文件项显示上下文菜单（含删除项），右键项成为选中项且不打断当前打开项",
              st_menu["menu"] == p3 and st_menu["hasMenuDelete"] and st_menu["openPid"] == p1
              and any(i["pid"] == p3 and i["selected"] for i in st_menu["items"]),
              f"menu={st_menu['menu']} selected={[(i['pid'], i['selected']) for i in st_menu['items'] if i['selected']]}")

        cdp.click("#es-menu-delete-project")
        ok_modal = cdp.wait_until(f'document.getElementById("es-project-delete-modal")?.getAttribute("data-project-id") === "{p3}"', timeout=5)
        st_modal = tree_dom_state(cdp)
        check("点击上下文菜单「删除」弹出针对所选项目的确认对话框",
              ok_modal and st_modal["modal"] == p3, f"modal={st_modal['modal']}")

        cdp.click("#es-project-delete-cancel")
        time.sleep(0.5)
        st_cancel = tree_dom_state(cdp)
        f3 = folder_of[p3]
        p3_dir = os.path.join(appdata_lib, f3)
        check("取消删除不改动列表、磁盘文件夹与索引",
              st_cancel["modal"] is None
              and any(i["pid"] == p3 for i in st_cancel["items"])
              and os.path.isdir(p3_dir)
              and any(e["projectId"] == p3 for e in read_lib_index(appdata)["projects"]),
              f"P3 dir exists={os.path.isdir(p3_dir)}")

        # 3. 确认删除非当前项 P3 → 立即移除、选中项清理、文件夹进 Windows 回收站、外部原视频保留
        ok_del_modal = right_click_tree_and_open_delete_modal(cdp, proc.pid, p3)
        cdp.click("#es-project-delete-confirm")
        ok_gone_p3 = wait_dom_tree_gone(cdp, p3, timeout=5)
        t_gone_start = time.time()
        while t_gone_start > 0 and time.time() - t_gone_start < 5:
            idx_p = read_lib_index(appdata)["projects"]
            if all(e["projectId"] != p3 for e in idx_p):
                break
            time.sleep(0.15)
        time.sleep(0.4)
        st_after_p3 = tree_dom_state(cdp)
        toasts_p3 = cdp.eval("[...document.querySelectorAll('.es-toast')].map(e => e.textContent)")
        rb_f3 = in_windows_recycle_bin(p3_dir)
        sel_ids = [i["pid"] for i in st_after_p3["items"] if i["selected"]]
        check("右键确认删除非当前项 P3：列表立即移除、library.json 同步、文件夹移入系统回收站、外部原视频不删",
              ok_del_modal and ok_gone_p3 and not os.path.exists(p3_dir) and bool(rb_f3)
              and all(e["projectId"] != p3 for e in read_lib_index(appdata)["projects"])
              and p3 not in sel_ids and all(i["pid"] in [x["pid"] for x in st_after_p3["items"]] for i in st_after_p3["items"])
              and st_after_p3["openPid"] == p1 and f1 in st_after_p3["videoSrc"]
              and os.path.isfile(external_src),
              f"dirGone={not os.path.exists(p3_dir)} recycleBinI={os.path.basename(rb_f3) if rb_f3 else None} openStill={st_after_p3['openPid']} externalSrcExists={os.path.isfile(external_src)} sel={sel_ids} toasts={toasts_p3}")
        cdp.shot(os.path.join(EV_DIR, "file-02-after-delete-P3.png"))

        # 4. 删除当前打开项目 P1 → 自动就近切换到相邻项目并同步选中状态
        ok_open_modal = right_click_tree_and_open_delete_modal(cdp, proc.pid, p1)
        cdp.click("#es-project-delete-confirm")
        ok_gone_p1 = wait_dom_tree_gone(cdp, p1, timeout=6)
        # 等待自动切换打开相邻项
        ok_switch = cdp.wait_until(
            "(() => { const it = document.querySelector('.es-tree-item[data-open=\"true\"]'); return it && it.getAttribute('data-project-id') !== " + json.dumps(p1) + "; })()",
            timeout=15,
        )
        time.sleep(1.5)
        st_after_p1 = tree_dom_state(cdp)
        p1_dir = os.path.join(appdata_lib, f1)
        f_open = folder_of.get(st_after_p1["openPid"] or "", "")
        rb_f1 = in_windows_recycle_bin(p1_dir)
        check("右键删除当前打开项 P1：立即移出列表与回收站、自动打开相邻有效项目且选中状态同步",
              ok_open_modal and ok_gone_p1 and ok_switch and not os.path.exists(p1_dir) and bool(rb_f1)
              and st_after_p1["openPid"] and st_after_p1["openPid"] != p1
              and f_open in st_after_p1["videoSrc"]
              and any(i["pid"] == st_after_p1["openPid"] and i["selected"] for i in st_after_p1["items"]),
              f"newOpen={st_after_p1['openPid']} expectedNeighbor={p2} videoSrcMatch={f_open in st_after_p1['videoSrc']} recycleBinI={os.path.basename(rb_f1) if rb_f1 else None}")
        cdp.shot(os.path.join(EV_DIR, "file-03-after-delete-open-P1-switched.png"))

        # 5. 外部资源管理器删除非当前项文件夹（当前打开项切换到了 p2 则选另一个非打开项）→ 自动同步
        open_now = tree_dom_state(cdp)["openPid"]
        non_open_candidates = [pid for pid in (p4, p5, p2) if pid != open_now and os.path.isdir(os.path.join(appdata_lib, folder_of[pid]))]
        ext_target = non_open_candidates[0]
        ext_dir = os.path.join(appdata_lib, folder_of[ext_target])
        rc, aborted, gone = recycle_to_bin(ext_dir)
        assert rc == 0 and not aborted and gone, f"外部模拟回收站删除失败 rc={rc} aborted={aborted} gone={gone}"
        still_before_poll = any(i["pid"] == ext_target for i in tree_dom_state(cdp)["items"])
        ok_ext_gone = wait_dom_tree_gone(cdp, ext_target, timeout=7)
        time.sleep(0.5)
        st_ext = tree_dom_state(cdp)
        check("资源管理器外部删除非当前项文件夹 → 无需手动刷新自动移出列表，且当前打开项不受影响",
              ok_ext_gone and st_ext["openPid"] == open_now
              and all(e["projectId"] != ext_target for e in read_lib_index(appdata)["projects"]),
              f"wasPresentBeforePoll={still_before_poll} autoRemoved={ok_ext_gone} openUnchanged={st_ext['openPid'] == open_now}")

        # 6. 外部资源管理器删除当前打开项目文件夹（含打开中的视频句柄）→ 自动卸载并切换/清空
        cur_open = tree_dom_state(cdp)["openPid"]
        cur_open_dir = os.path.join(appdata_lib, folder_of[cur_open])
        rc2, ab2, gone2 = recycle_to_bin(cur_open_dir)
        ok_ext_cur_gone = wait_dom_tree_gone(cdp, cur_open, timeout=8) if gone2 else False
        time.sleep(1.5)
        st_after_ext_open = tree_dom_state(cdp)
        check("资源管理器外部删除当前打开项目文件夹 → 自动从列表移除、卸载旧视频并切换/清空选中与打开状态",
              gone2 and ok_ext_cur_gone
              and (st_after_ext_open["openPid"] is None or st_after_ext_open["openPid"] != cur_open)
              and (st_after_ext_open["openPid"] is None or os.path.normpath(folder_of[st_after_ext_open["openPid"]]) in st_after_ext_open["videoSrc"] or folder_of[st_after_ext_open["openPid"]] in st_after_ext_open["videoSrc"])
              and all(i["pid"] in [x["pid"] for x in st_after_ext_open["items"]] for i in st_after_ext_open["items"]),
              f"recycleRc={rc2} dirGone={gone2} autoRemoved={ok_ext_cur_gone} newOpen={st_after_ext_open['openPid']} videoSrc={st_after_ext_open['videoSrc'][-60:]}")

        # 7. 残留目录缺 project.json 不显示；外部拷入/还原有效项目文件夹自动出现在列表
        leftover_dir = os.path.join(appdata_lib, "Video_LeftoverShell")
        os.makedirs(os.path.join(leftover_dir, "source"), exist_ok=True)
        shutil.copy2(SRC_VIDEO, os.path.join(leftover_dir, "source", "original_video.mp4"))
        # 拷入一个有效项目目录（新 projectId）模拟从备份/回收站还原
        remaining_valid_dir = None
        for e in read_lib_index(appdata)["projects"]:
            cand = os.path.join(appdata_lib, e["relPath"])
            if os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "project.json")):
                remaining_valid_dir = cand
                break
        adopt_folder = "Video_RestoredBySync"
        adopt_dir = os.path.join(appdata_lib, adopt_folder)
        if remaining_valid_dir:
            shutil.copytree(remaining_valid_dir, adopt_dir)
            dpj = read_pj(adopt_dir)
            dpj["projectId"] = "prj_adopted_v104_test"
            dpj["displayName"] = adopt_folder
            write_pj(adopt_dir, dpj)
        time.sleep(4.5)
        st_adopt = tree_dom_state(cdp)
        adopt_id = "prj_adopted_v104_test"
        check("外部拷入/还原含 project.json 的有效目录自动加入列表；无 project.json 的残留空壳目录不显示",
              leftover_dir and not any(e.get("folderName") == "Video_LeftoverShell" for e in invoke(cdp, "list_projects", {}))
              and any(i["pid"] == adopt_id for i in st_adopt["items"]),
              f"adoptedInDom={any(i['pid'] == adopt_id for i in st_adopt['items'])} leftoverShown={any('Leftover' in i['id'] for i in st_adopt['items'])}")

        # 外部删除 adopt 项的源视频文件 → broken 标记显示且可右键删除清理
        if os.path.isdir(adopt_dir):
            vpath = os.path.join(adopt_dir, "source", "original_video.mp4")
            if os.path.isfile(vpath):
                os.remove(vpath)
            ok_broken = cdp.wait_until(
                f'document.querySelector(\'.es-tree-item[data-project-id="{adopt_id}"]\')?.title.includes("源视频")',
                timeout=7,
            )
            sums_broken = invoke(cdp, "list_projects", {})
            b_entry = next((s for s in sums_broken if s["projectId"] == adopt_id), None)
            check("外部删除项目内源视频文件 → 列表同步标记不可打开而非显示可正常播放的假象，仍可右键清理",
                  bool(ok_broken) and bool(b_entry and b_entry.get("broken")), f"brokenMarked={bool(b_entry and b_entry.get('broken'))}")

        # ---------------- Feature 2：历史项目遗留波形清理 ----------------
        # 切换打开到一个干净普通项目，避免修改磁盘时目标正在打开（最后一个剩余项）
        base_folder_dir = os.path.join(appdata_lib, next(e["relPath"] for e in read_lib_index(appdata)["projects"] if e["projectId"] != adopt_id))
        # H_Residue：复刻真实 Video_005 形态
        h_res = invoke(cdp, "import_video", {"srcPath": SRC_VIDEO}, timeout_sec=60)
        h_res_dir = os.path.join(appdata_lib, h_res["displayName"])
        setup_mix_audio(h_res_dir)
        p_hr = read_pj(h_res_dir)
        st_act_hr = make_stems(h_res_dir, "audio/separations/sep_orphan_act", 4.0, 6.5)
        st_h1 = make_stems(h_res_dir, "audio/separations/h1", 7.0, 9.0)
        st_h2 = make_stems(h_res_dir, "audio/separations/h2", 10.0, 12.0)
        st_h3 = make_stems(h_res_dir, "audio/separations/h3", 13.0, 15.0)
        p_hr["clips"] = []
        p_hr["deletedClips"] = [
            {"clip": {"clipId": "clip_dead1", "startSec": 7.0, "endSec": 9.0}, "deletedAt": "2026-12-25T09:24:00Z"},
            {"clip": {"clipId": "clip_dead2", "startSec": 10.0, "endSec": 12.0}, "deletedAt": "2026-12-25T09:52:34Z"},
            {"clip": {"clipId": "clip_dead3", "startSec": 13.0, "endSec": 15.0}, "deletedAt": "2026-12-25T09:53:01Z"},
            {"clip": {"clipId": "clip_dead4", "startSec": 4.0, "endSec": 6.5}, "deletedAt": "2026-12-25T09:55:05Z"},
        ]
        p_hr["separation"] = {
            "status": "done",
            "clipId": None,
            "rangeStartSec": 4.0,
            "rangeEndSec": 6.5,
            "completedAt": "2026-12-25T09:53:24Z",
            "background": st_act_hr["bg"],
            "voice": st_act_hr["voice"],
            "history": [
                hist_obj("sep_ghost_h1", None, 7.0, 9.0, "2026-12-25T08:19:19Z", st_h1),
                hist_obj("sep_ghost_h2", None, 10.0, 12.0, "2026-12-25T09:52:18Z", st_h2),
                hist_obj("sep_ghost_h3", None, 13.0, 15.0, "2026-12-25T09:52:46Z", st_h3),
                hist_obj("sep_ghost_h4_orphancid", "clip_gone_explicit", 1.0, 2.5, "2026-12-25T08:00:00Z", st_h1),
            ],
        }
        p_hr["tracks"] = [
            {"trackId": "trk_bg", "kind": "background", "relPath": st_act_hr["bg"]["relPath"], "gainDb": 0.0, "locked": True},
            {"trackId": "trk_voice", "kind": "originalVoice", "relPath": st_act_hr["voice"]["relPath"], "gainDb": 0.0, "locked": False, "deletedAt": "2026-12-25T11:22:53Z"},
        ]
        p_hr["ui"]["selectedTrackId"] = "trk_bg"
        p_hr["source"]["audio"] = {"relPath": "audio/original_mix.wav", "sampleRate": 48000, "channels": 2}
        write_pj(h_res_dir, p_hr)

        # H_SwitchB：激活区间属于已删片段 A [2,6]（clipId=None），history 含存活片段 B [10,16] 的合法分离 + 孤儿 history
        h_sw = invoke(cdp, "import_video", {"srcPath": SRC_VIDEO}, timeout_sec=60)
        h_sw_dir = os.path.join(appdata_lib, h_sw["displayName"])
        setup_mix_audio(h_sw_dir)
        st_a_orphan = make_stems(h_sw_dir, "audio/separations/sep_orphan_a", 2.0, 6.0)
        st_b_valid = make_stems(h_sw_dir, "audio/separations/sep_valid_b", 10.0, 16.0)
        p_hs = read_pj(h_sw_dir)
        p_hs["clips"] = [{"clipId": "clip_survive_b", "startSec": 10.0, "endSec": 16.0}]
        p_hs["deletedClips"] = [
            {"clip": {"clipId": "clip_dead_a", "startSec": 2.0, "endSec": 6.0}, "deletedAt": "2026-12-25T12:00:00Z"}
        ]
        p_hs["separation"] = {
            "status": "done",
            "clipId": None,
            "rangeStartSec": 2.0,
            "rangeEndSec": 6.0,
            "completedAt": "2026-12-25T11:00:00Z",
            "background": st_a_orphan["bg"],
            "voice": st_a_orphan["voice"],
            "history": [
                hist_obj("sep_dead_a_hist", None, 2.0, 6.0, "2026-12-25T10:20:00Z", st_a_orphan),
                hist_obj("sep_valid_b", "clip_survive_b", 10.0, 16.0, "2026-12-25T10:30:00Z", st_b_valid),
            ],
        }
        p_hs["tracks"] = [
            {"trackId": "trk_bg", "kind": "background", "relPath": st_a_orphan["bg"]["relPath"], "gainDb": 0.0, "locked": True},
            {"trackId": "trk_voice", "kind": "originalVoice", "relPath": st_a_orphan["voice"]["relPath"], "gainDb": 0.0, "locked": False},
        ]
        p_hs["ui"]["selectedTrackId"] = "trk_bg"
        p_hs["source"]["audio"] = {"relPath": "audio/original_mix.wav", "sampleRate": 48000, "channels": 2}
        write_pj(h_sw_dir, p_hs)

        # H_ManualKeep：手动自定义区间 [15.0, 18.5]（不匹配任何墓碑）→ 保留不误删
        h_mk = invoke(cdp, "import_video", {"srcPath": SRC_VIDEO}, timeout_sec=60)
        h_mk_dir = os.path.join(appdata_lib, h_mk["displayName"])
        setup_mix_audio(h_mk_dir)
        st_mk = make_stems(h_mk_dir, "audio/separations/sep_manual_mk", 15.0, 18.5)
        p_hm = read_pj(h_mk_dir)
        p_hm["clips"] = []
        p_hm["deletedClips"] = [{"clip": {"clipId": "clip_dead_old", "startSec": 4.0, "endSec": 6.5}, "deletedAt": "2026-12-25T09:55:05Z"}]
        p_hm["separation"] = {
            "status": "done",
            "clipId": None,
            "rangeStartSec": 15.0,
            "rangeEndSec": 18.5,
            "completedAt": "2026-12-25T11:30:00Z",
            "background": st_mk["bg"],
            "voice": st_mk["voice"],
            "history": [],
        }
        p_hm["tracks"] = [
            {"trackId": "trk_bg", "kind": "background", "relPath": st_mk["bg"]["relPath"], "gainDb": 0.0, "locked": True},
            {"trackId": "trk_voice", "kind": "originalVoice", "relPath": st_mk["voice"]["relPath"], "gainDb": 0.0, "locked": False},
        ]
        p_hm["source"]["audio"] = {"relPath": "audio/original_mix.wav", "sampleRate": 48000, "channels": 2}
        write_pj(h_mk_dir, p_hm)

        # 触发列表刷新使新导入项可见（通过打开已有项再触发 refreshProjects 或直接等轮询）
        cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{h_res["projectId"]}"]\')', timeout=10)

        # 8. 打开 H_Residue → 打开即清理历史孤儿分离，无背景/人声波形残留，原混合波形正常显示
        open_tree_item(cdp, proc.pid, h_res["projectId"])
        ok_mix_ready = cdp.wait_until("document.getElementById('es-wave-mix')?.getAttribute('data-peaks-ready') === 'true'", timeout=20)
        time.sleep(1.0)
        w_hr = wave_dom_state(cdp)
        pj_hr_after = read_pj(h_res_dir)
        check("历史项目 H_Residue（复刻真实 Video_005 形态）打开后激活残留与 4 条孤儿 history 同步清理并落盘",
              pj_hr_after["separation"]["status"] == "none"
              and pj_hr_after["separation"].get("rangeStartSec") is None
              and pj_hr_after["separation"].get("background") is None
              and len(pj_hr_after["separation"].get("history", [])) == 0
              and all(t.get("relPath") is None for t in pj_hr_after["tracks"] if t["kind"] in ("background", "originalVoice"))
              and pj_hr_after["ui"].get("selectedTrackId") is None
              and pj_hr_after["source"]["audio"]["relPath"] == "audio/original_mix.wav",
              f"sep={pj_hr_after['separation']['status']} hist={len(pj_hr_after['separation'].get('history', []))} selTrk={pj_hr_after['ui'].get('selectedTrackId')}")
        check("H_Residue 时间轴不再渲染背景/人声残留波形画布（显示无有效分离波形提示），原始混合波形真实渲染",
              w_hr["bg"] is None and w_hr["voice"] is None and w_hr["bgRows"] >= 1
              and w_hr["emptyBgHints"] >= 1 and ok_mix_ready
              and w_hr["mix"] is not None and w_hr["mix"]["peaksReady"] and abs(w_hr["mix"]["rangeStart"]) < 0.01,
              f"wave={w_hr}")
        check("非破坏保证：清理元数据后磁盘 stem WAV 原文件仍保留",
              os.path.isfile(os.path.join(h_res_dir, st_act_hr["bg"]["relPath"].replace("/", os.sep)))
              and os.path.isfile(os.path.join(h_res_dir, st_h1["bg"]["relPath"].replace("/", os.sep))),
              "stems kept on disk")
        cdp.shot(os.path.join(EV_DIR, "wave-01-historical-orphan-cleaned.png"))

        # 9. 打开 H_SwitchB → 自动切换到存活片段 B [10,16] 的分离并渲染真实波形
        open_tree_item(cdp, proc.pid, h_sw["projectId"])
        ok_b_wave = cdp.wait_until(
            "(() => { const b = document.getElementById('es-wave-bg'); return b && b.getAttribute('data-peaks-ready') === 'true' && Math.abs(Number(b.getAttribute('data-range-start')) - 10) < 0.1 && Math.abs(Number(b.getAttribute('data-range-end')) - 16) < 0.1; })()",
            timeout=20,
        )
        w_hs = wave_dom_state(cdp)
        pj_hs_after = read_pj(h_sw_dir)
        check("历史项目 H_SwitchB 打开后自动切换到存活片段 B 的合法分离 [10,16]、剔除已删 A 的孤儿引用并渲染波形",
              pj_hs_after["separation"]["status"] == "done"
              and abs((pj_hs_after["separation"].get("rangeStartSec") or 0) - 10.0) < 0.05
              and pj_hs_after["separation"].get("clipId") == "clip_survive_b"
              and not any(h["sepId"] == "sep_dead_a_hist" for h in pj_hs_after["separation"].get("history", []))
              and len(pj_hs_after["deletedClips"]) == 1  # 墓碑不删，留作恢复凭据
              and ok_b_wave and w_hs["voice"] is not None and abs(w_hs["voice"]["rangeStart"] - 10.0) < 0.1,
              f"sepRange={pj_hs_after['separation'].get('rangeStartSec')}~{pj_hs_after['separation'].get('rangeEndSec')} waveBg={w_hs['bg']}")
        cdp.shot(os.path.join(EV_DIR, "wave-02-switched-to-surviving-B.png"))

        # 10. 打开 H_ManualKeep → 无匹配墓碑的手动分离保留并正常显示
        open_tree_item(cdp, proc.pid, h_mk["projectId"])
        ok_mk_wave = cdp.wait_until(
            "(() => { const b = document.getElementById('es-wave-bg'); return b && b.getAttribute('data-peaks-ready') === 'true' && Math.abs(Number(b.getAttribute('data-range-start')) - 15) < 0.1 && Math.abs(Number(b.getAttribute('data-range-end')) - 18.5) < 0.1; })()",
            timeout=20,
        )
        pj_hm_after = read_pj(h_mk_dir)
        check("历史手动自定义区间分离（不匹配任何已删墓碑）不被误删，[15,18.5] 波形正常渲染",
              pj_hm_after["separation"]["status"] == "done"
              and abs((pj_hm_after["separation"].get("rangeStartSec") or 0) - 15.0) < 0.05
              and ok_mk_wave,
              f"sepRange={pj_hm_after['separation'].get('rangeStartSec')}~{pj_hm_after['separation'].get('rangeEndSec')}")

        # 11. 外部删除清理过的项目 + lastProjectId 清理 + 退出重开软件持久化验证
        # 先让 settings.lastProjectId 指向 h_res，再从外部删除 h_res 项目文件夹
        open_tree_item(cdp, proc.pid, h_res["projectId"])
        h_res_dir_path = h_res_dir
        rc3, ab3, gone3 = recycle_to_bin(h_res_dir_path)
        ok_hr_ext_gone = wait_dom_tree_gone(cdp, h_res["projectId"], timeout=8) if gone3 else False
        time.sleep(1.5)
        settings_after_ext = json.load(open(os.path.join(appdata, "EnglishShadow", "settings.json"), encoding="utf-8"))
        check("外部删除已打开的历史清理项目后，列表自动移除且 settings.lastProjectId 不再残留指向已删项目",
              gone3 and ok_hr_ext_gone and settings_after_ext.get("lastProjectId") != h_res["projectId"]
              and all(e["projectId"] != h_res["projectId"] for e in read_lib_index(appdata)["projects"]),
              f"dirGone={gone3} lastProjectId={settings_after_ext.get('lastProjectId')}")

        close_app(proc, cdp)
        proc, cdp = launch(appdata)
        # 重启后分别打开 H_SwitchB 与 H_ManualKeep 验证持久化
        open_tree_item(cdp, proc.pid, h_sw["projectId"])
        ok_sw_reopen = cdp.wait_until(
            "(() => { const b = document.getElementById('es-wave-bg'); return b && b.getAttribute('data-peaks-ready') === 'true' && Math.abs(Number(b.getAttribute('data-range-start')) - 10) < 0.1; })()",
            timeout=20,
        )
        pj_sw_reopen = read_pj(h_sw_dir)
        open_tree_item(cdp, proc.pid, h_mk["projectId"])
        pj_mk_reopen = read_pj(h_mk_dir)
        idx_reopen = read_lib_index(appdata)
        tree_ids_reopen = [i["pid"] for i in tree_dom_state(cdp)["items"]]
        check("退出重开软件后：已清理/切换状态持久化不反复、已外部删除项目不在列表或 library.json 中复活",
              ok_sw_reopen and pj_sw_reopen["separation"].get("clipId") == "clip_survive_b"
              and pj_mk_reopen["separation"].get("rangeStartSec") == 15.0
              and h_res["projectId"] not in tree_ids_reopen
              and all(e["projectId"] != h_res["projectId"] for e in idx_reopen["projects"]),
              f"swReopenWave={ok_sw_reopen} treeCount={len(tree_ids_reopen)} libraryJsonCount={len(idx_reopen['projects'])}")
        cdp.shot(os.path.join(EV_DIR, "file-04-after-app-restart-synced.png"))
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("E2E 执行过程未发生未捕获异常", False, str(e))
    finally:
        close_app(proc, cdp)
        out = {
            "passed": sum(1 for r in RESULTS if r["ok"]),
            "total": len(RESULTS),
            "allPassed": bool(RESULTS) and all(r["ok"] for r in RESULTS),
            "results": RESULTS,
        }
        out_path = os.path.join(EV_DIR, "libsync-wave-v104-results.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print(f"LIB_SYNC_WAVE_SUMMARY {out['passed']}/{out['total']} allPassed={out['allPassed']} json={out_path}", flush=True)
        # 保留后端日志作为排查证据（复制到证据目录后再清理隔离临时目录）
        try:
            app_log = os.path.join(appdata, "EnglishShadow", "logs", "app.log")
            if os.path.isfile(app_log):
                shutil.copy2(app_log, os.path.join(EV_DIR, "app-e2e.log"))
        except Exception:
            pass
        # 清理隔离临时目录（先移除 models junction，避免误删真实模型目录）
        link = os.path.join(appdata, "EnglishShadow", "models")
        try:
            if os.path.isdir(link) or os.path.lexists(link):
                try:
                    os.rmdir(link)
                except Exception:
                    pass
            shutil.rmtree(appdata, ignore_errors=True)
        except Exception:
            pass
    return 0 if RESULTS and all(r["ok"] for r in RESULTS) else 2


if __name__ == "__main__":
    raise SystemExit(main())
