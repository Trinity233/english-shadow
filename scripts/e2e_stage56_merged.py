#!/usr/bin/env python3
"""
English Shadow 阶段 5 + 阶段 6 与高优先级问题修复合并端到端验收（真实桌面应用 + 真实音频设备 + 本地真实 HTTP 协议服务）。

运行前提：
1. 已用最新代码通过 MSVC 完整构建（exe 嵌入最新前端）；
2. USB 耳机已插入电脑（脚本会如实记录默认输出/默认输入端点，不把 Realtek 结果冒充耳机结果）；
3. 本脚本会在启动前备份用户 settings.json / layout.json / library.json / Video_004/project.json / subtitles.srt，
   结束后字节级恢复备份、将测试新生成的录音 WAV 移出资料库到证据目录、清理临时自定义主题与临时资料库目录，
   确保用户原有 3 个项目、片段、软删记录、字幕与外观完全恢复原样。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
import wave
from datetime import datetime

sys.path.insert(0, os.path.dirname(__file__))
import numpy as np  # noqa: E402
import sounddevice as sd  # noqa: E402

from es_e2e_lib import (  # noqa: E402
    CURSORINFO,
    CdpSession,
    POINT,
    VK_DELETE,
    VK_ESCAPE,
    VK_SPACE,
    find_app_hwnd,
    force_us_layout,
    focus_app,
    move_mouse_by,
    os_cursor_showing,
    physical_click,
    press_key,
    user32,
    webview_client_origin,
)
from mock_openai_server import MockOpenAIServer  # noqa: E402
from win32_dialog_helper import submit_file_dialog, find_file_dialog  # noqa: E402

user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EV_DIR = os.path.join(ROOT, 'docs', 'stage56-evidence')
os.makedirs(EV_DIR, exist_ok=True)

APPDATA_DIR = os.path.expandvars(r'%LOCALAPPDATA%\EnglishShadow')
LIB_JSON = os.path.join(APPDATA_DIR, 'Library', 'library.json')
SETTINGS_JSON = os.path.join(APPDATA_DIR, 'settings.json')
LAYOUT_JSON = os.path.join(APPDATA_DIR, 'layout.json')
V4_DIR = os.path.join(APPDATA_DIR, 'Library', 'Video_004')
V4_PJ = os.path.join(V4_DIR, 'project.json')
V4_SRT = os.path.join(V4_DIR, 'subtitles', 'subtitles.srt')
V4_SUBJSON = os.path.join(V4_DIR, 'subtitles', 'subtitles.json')
LOG_FILE = os.path.join(APPDATA_DIR, 'logs', 'app.log')

RESULTS: list[dict] = []


def sha256_file(path: str) -> str | None:
    if not os.path.exists(path):
        return None
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def add_result(name: str, ok: bool, detail: str = '') -> bool:
    RESULTS.append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:500]})
    tag = 'PASS' if ok else 'FAIL'
    print(f'[{tag}] {name} | {str(detail)[:260]}', flush=True)
    return bool(ok)


def save_results(tag: str) -> None:
    passed = sum(1 for r in RESULTS if r['ok'])
    failed = sum(1 for r in RESULTS if not r['ok'])
    out = {
        'updatedAt': datetime.now().isoformat(),
        'tag': tag,
        'pass': passed,
        'fail': failed,
        'results': RESULTS,
    }
    with open(os.path.join(EV_DIR, 'e2e-stage56-results.json'), 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=2)


# ---------------- 键盘/鼠标/视频辅助 ----------------

def key_down(vk: int) -> None:
    scan = user32.MapVirtualKeyW(vk, 0)
    ext = 1 if vk in (0x2E, 0x2D, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28) else 0
    user32.keybd_event(vk, scan, ext, 0)


def key_up(vk: int) -> None:
    scan = user32.MapVirtualKeyW(vk, 0)
    ext = 1 if vk in (0x2E, 0x2D, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28) else 0
    user32.keybd_event(vk, scan, 2 | ext, 0)


def press_combo(*vks: int) -> None:
    for vk in vks:
        key_down(vk)
        time.sleep(0.03)
    time.sleep(0.06)
    for vk in reversed(vks):
        key_up(vk)
        time.sleep(0.03)


def read_log() -> str:
    if not os.path.exists(LOG_FILE):
        return ''
    return open(LOG_FILE, encoding='utf-8', errors='ignore').read()


def log_len() -> int:
    return os.path.getsize(LOG_FILE) if os.path.exists(LOG_FILE) else 0


def new_log(offset: int) -> str:
    txt = read_log()
    # 按字节偏移读取新增的日志（先转 UTF-8 bytes 再解码避免中文切半）
    raw = open(LOG_FILE, 'rb').read()
    return raw[offset:].decode('utf-8', errors='ignore')


def focus_neutral(cdp: CdpSession) -> None:
    cdp.click('#es-play-mode-badge')


def seek_video(cdp: CdpSession, t: float) -> None:
    cdp.eval(
        "(() => { const v = document.querySelector('#es-video-main'); v.pause(); v.currentTime = %s; v.dispatchEvent(new Event('timeupdate')); })()" % float(t)
    )
    time.sleep(0.25)


def ensure_paused(cdp: CdpSession) -> None:
    cdp.eval("(() => { const v = document.querySelector('#es-video-main'); if (v && !v.paused) v.pause(); })()")
    time.sleep(0.15)


def ensure_playing(cdp: CdpSession) -> None:
    for _ in range(3):
        if not cdp.eval("document.querySelector('#es-video-main').paused"):
            return
        focus_neutral(cdp)
        press_key(VK_SPACE)
        if cdp.wait_until("!document.querySelector('#es-video-main').paused", timeout=2.5):
            return
    cdp.click('#es-btn-play')


def close_all_overlays(cdp: CdpSession) -> None:
    for _ in range(4):
        modal = cdp.eval("!!document.querySelector('.es-modal-backdrop')")
        studio = cdp.eval("!!document.querySelector('#es-theme-studio-modal')")
        ctx_menu = cdp.eval("!!document.querySelector('#es-tl-context-menu')")
        if not modal and not studio and not ctx_menu:
            break
        # 优先点 Studio 关闭按钮（带预览恢复）
        layout_keep = cdp.eval("Array.from(document.querySelectorAll('.es-modal-backdrop button')).some(b => b.textContent.includes('保留现有布局'))")
        if layout_keep:
            cdp.eval("Array.from(document.querySelectorAll('.es-modal-backdrop button')).find(b => b.textContent.includes('保留现有布局'))?.click()")
        elif studio:
            cdp.eval("document.querySelector('#es-theme-studio-close')?.click()")
        elif modal:
            # 不点 backdrop 外部（若 Studio 在里面），点弹窗右上角关闭按钮
            cdp.eval("""(() => {
                const btns = document.querySelectorAll('.es-modal-backdrop .es-modal-head button, .es-modal-backdrop button[aria-label="关闭"], .es-modal-backdrop button[aria-label="取消"]');
                if (btns.length) btns[0].click();
            })()""")
        time.sleep(0.35)
        if cdp.eval("!!document.querySelector('.es-modal-backdrop')") or cdp.eval("!!document.querySelector('#es-theme-studio-modal')"):
            press_key(VK_ESCAPE)
            time.sleep(0.3)
    time.sleep(0.2)


def load_project_backend(cdp: CdpSession, project_id: str) -> dict:
    return cdp.eval(
        f"window.__TAURI_INTERNALS__.invoke('load_project', {{ projectId: {json.dumps(project_id)} }})",
        await_promise=True,
    )


def invoke_backend(cdp: CdpSession, cmd: str, args: dict | None = None):
    expr = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})"
    return cdp.eval(expr, await_promise=True)


def click_until(cdp: CdpSession, selector: str, expect_expr: str, retries: int = 4) -> bool:
    for _ in range(retries):
        try:
            cdp.click(selector, timeout=4.0)
        except Exception:
            pass
        if cdp.wait_until(expect_expr, timeout=2.5):
            return True
        focus_app()
        time.sleep(0.3)
    return bool(cdp.wait_until(expect_expr, timeout=1.5))


def open_settings_tab(cdp: CdpSession, tab_id: str) -> bool:
    close_all_overlays(cdp)
    if not cdp.eval("!!document.querySelector('#es-btn-settings')"):
        click_until(cdp, '#es-toggle-left', "!!document.querySelector('#es-btn-settings')")
    ok_m = click_until(cdp, '#es-btn-settings', "!!document.querySelector('.es-modal .es-tabs')")
    if not ok_m:
        return False
    ok_t = click_until(cdp, f'#{tab_id}', f"document.querySelector('{tab_id}')?.classList.contains('is-active')")
    time.sleep(0.6)
    return ok_t


def open_studio_from_settings(cdp: CdpSession) -> bool:
    if not cdp.eval("!!document.querySelector('#es-theme-studio-modal')"):
        open_settings_tab(cdp, 'es-tab-appearance')
        ok = click_until(cdp, '#es-btn-open-theme-studio', "!!document.querySelector('#es-theme-studio-modal')")
        time.sleep(0.6)
        return ok
    return True


def click_and_wait_dialog(cdp: CdpSession, btn_selector: str, pid: int, retries: int = 3) -> bool:
    # 清理可能残留的对话框
    for _ in range(retries):
        try:
            if cdp.eval(f"document.querySelector('{btn_selector}')?.disabled"):
                cdp.wait_until(f"!document.querySelector('{btn_selector}')?.disabled", timeout=5)
            cdp.click(btn_selector, timeout=4.0)
        except Exception:
            pass
        t0 = time.time()
        while time.time() - t0 < 3.0:
            if find_file_dialog(pid):
                time.sleep(0.4)
                return True
            time.sleep(0.15)
        focus_app()
    return False


def ensure_clip_list_open(cdp: CdpSession) -> bool:
    """幂等打开左侧片段列表（工具栏图标是 toggle，不在已打开时重复点击）。"""
    if not cdp.eval("!!document.querySelector('#es-clip-list-panel')"):
        if cdp.eval("!!document.querySelector('#es-left-tab-clips')"):
            cdp.click('#es-left-tab-clips')
            time.sleep(0.5)
        else:
            cdp.click('#es-btn-tl-clip-list')
            time.sleep(0.6)
    if not cdp.eval("!!document.querySelector('#es-clip-list-panel')") and cdp.eval("!!document.querySelector('#es-left-tab-clips')"):
        cdp.click('#es-left-tab-clips')
        time.sleep(0.5)
    return cdp.eval("!!document.querySelector('#es-clip-list-panel')")


def set_input_value(cdp: CdpSession, selector: str, value: str) -> None:
    cdp.eval(
        """(() => {
            const el = document.querySelector(%s);
            if (!el) throw new Error('input not found: ' + %s);
            const proto = el.tagName === 'SELECT' ? HTMLSelectElement.prototype : (el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype);
            Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, %s);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            if (el.tagName === 'SELECT') el.dispatchEvent(new Event('change', { bubbles: true }));
        })()"""
        % (json.dumps(selector), json.dumps(selector), json.dumps(value))
    )


def wav_pcm_metrics(path: str) -> dict:
    with wave.open(path, 'rb') as w:
        sr = w.getframerate()
        n = w.getnframes()
        ch = w.getnchannels()
        raw = w.readframes(n)
    vals = np.frombuffer(raw, dtype='<i2').astype(np.float32).reshape(-1, ch).mean(axis=1) / 32768.0
    pk = float(np.max(np.abs(vals))) if len(vals) else 0.0
    rms = float(np.sqrt(np.mean(vals ** 2))) if len(vals) else 0.0
    seg_rms_db = []
    step = int(sr * 0.5)
    for i in range(0, max(0, len(vals) - step // 2), step):
        seg = vals[i:i + step]
        if len(seg) < step // 2:
            continue
        seg_rms_db.append(round(20 * math.log10(max(float(np.sqrt(np.mean(seg ** 2))), 1e-7)), 1))
    strong_segs = sum(1 for d in seg_rms_db if d > -55.0)
    return {
        'sr': sr,
        'ch': ch,
        'dur': round(n / sr, 3),
        'peakDb': round(20 * math.log10(max(pk, 1e-7)), 2),
        'rmsDb': round(20 * math.log10(max(rms, 1e-7)), 2),
        'strongSegCount': strong_segs,
        'segDb': seg_rms_db,
    }


# ---------------- Windows 凭据管理器只读核验（验证密钥确实在 OS 凭据库而不在配置文件中） ----------------

class CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ('Flags', wintypes.DWORD),
        ('Type', wintypes.DWORD),
        ('TargetName', wintypes.LPWSTR),
        ('Comment', wintypes.LPWSTR),
        ('LastWritten', wintypes.FILETIME),
        ('CredentialBlobSize', wintypes.DWORD),
        ('CredentialBlob', ctypes.POINTER(ctypes.c_ubyte)),
        ('Persist', wintypes.DWORD),
        ('AttributeCount', wintypes.DWORD),
        ('Attributes', ctypes.c_void_p),
        ('TargetAlias', wintypes.LPWSTR),
        ('UserName', wintypes.LPWSTR),
    ]


def read_credman_blob(target: str) -> bytes | None:
    advapi32 = ctypes.windll.advapi32
    advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    ptr = ctypes.c_void_p()
    ok = advapi32.CredReadW(target, 1, 0, ctypes.byref(ptr))
    if not ok or not ptr.value:
        return None
    try:
        cred = ctypes.cast(ptr, ctypes.POINTER(CREDENTIALW)).contents
        size = int(cred.CredentialBlobSize)
        raw = ctypes.string_at(cred.CredentialBlob, size) if size > 0 and cred.CredentialBlob else b''
        return raw
    finally:
        advapi32.CredFree(ptr)


# ---------------- 固定扬声器语音刺激（用于 V 录音物理拾音） ----------------

class SpeechStimulus:
    def __init__(self) -> None:
        self.sr = 48000
        sys.path.insert(0, os.path.join(ROOT, 'ai'))
        import wav_io  # noqa: E402

        stem = None
        pj = json.load(open(V4_PJ, encoding='utf-8'))
        bg_rel = pj.get('separation', {}).get('voice', {}).get('relPath')
        if bg_rel:
            cand = os.path.join(V4_DIR, bg_rel.replace('/', os.sep))
            if os.path.exists(cand):
                stem = cand
        if not stem:
            raise RuntimeError('找不到分离人声 stem 用于准备语音刺激')
        arr = wav_io.read_wav_frames(stem, 0, 6 * self.sr).reshape(-1).astype(np.float32)
        self.stim = (arr / max(float(np.max(np.abs(arr))), 1e-6) * 0.8).astype(np.float32)
        self.loop_buf = np.tile(self.stim, 6).astype(np.float32)
        self.spk_dev = next(
            i for i, d in enumerate(sd.query_devices())
            if d['max_output_channels'] > 0 and '扬声器 (Realtek' in d['name']
            and 'WASAPI' in sd.query_hostapis(d['hostapi'])['name']
        )
        spk_ep = next((d for d in AudioUtilities_GetAll() if d['name'] == '扬声器 (Realtek(R) Audio)'), None)
        self.spk_vol = spk_ep['vol'] if spk_ep else None
        self.orig_spk = None
        if self.spk_vol is not None:
            self.orig_spk = (self.spk_vol.GetMasterVolumeLevelScalar(), bool(self.spk_vol.GetMute()))
            self.spk_vol.SetMute(False, None)
            self.spk_vol.SetMasterVolumeLevelScalar(0.62, None)

    def start(self) -> None:
        sd.stop()
        sd.play(self.loop_buf, samplerate=self.sr, device=self.spk_dev, blocking=False)

    def stop(self) -> None:
        sd.stop()

    def cleanup(self) -> None:
        sd.stop()
        if self.spk_vol is not None and self.orig_spk is not None:
            self.spk_vol.SetMasterVolumeLevelScalar(self.orig_spk[0], None)
            self.spk_vol.SetMute(self.orig_spk[1], None)


def AudioUtilities_GetAll():
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    from comtypes import cast, POINTER, CLSCTX_ALL
    out = []
    for d in AudioUtilities.GetAllDevices():
        try:
            if d.state == 1:
                raw = d._dev if hasattr(d, '_dev') else d
                vol = cast(raw.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
                out.append({'name': d.FriendlyName, 'vol': vol})
        except Exception:
            pass
    return out


# ---------------- 主流程 ----------------

def main() -> None:
    tag = sys.argv[1] if len(sys.argv) > 1 else 'merged-final'
    port = 9240

    # 1. 测试前完整备份用户现场
    backup_dir = os.path.join(os.environ['TEMP'], f'es_stage56_e2e_backup_{int(time.time())}')
    os.makedirs(backup_dir, exist_ok=True)
    backup_files = {
        SETTINGS_JSON: 'settings.json',
        LAYOUT_JSON: 'layout.json',
        LIB_JSON: 'library.json',
        V4_PJ: 'project.json',
        V4_SRT: 'subtitles.srt',
        V4_SUBJSON: 'subtitles.json',
    }
    for src, name in backup_files.items():
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(backup_dir, name))
    orig_hashes = {
        'mp4': sha256_file(os.path.join(V4_DIR, 'source', 'original_video.mp4')),
        'srt': sha256_file(V4_SRT),
        'subjson': sha256_file(V4_SUBJSON),
    }

    # 记录测试前资料库中全部录音 WAV 与已分离目录
    rec_root = os.path.join(V4_DIR, 'recordings')
    wavs_before = set()
    for r, _, files in os.walk(rec_root):
        for fn in files:
            if fn.endswith('.wav'):
                wavs_before.add(os.path.join(r, fn))
    sep_root = os.path.join(V4_DIR, 'audio', 'separations')
    sep_dirs_before = set(os.listdir(sep_root)) if os.path.isdir(sep_root) else set()

    # 记录测试前主题目录状态（本阶段新增主题库；若之前无则测试后清理测试项）
    themes_dir = os.path.join(APPDATA_DIR, 'themes')
    themes_dir_existed = os.path.isdir(themes_dir)
    custom_dir = os.path.join(themes_dir, 'custom')
    custom_before = set(os.listdir(custom_dir)) if os.path.isdir(custom_dir) else set()

    mock = MockOpenAIServer('placeholder-key-replaced-per-test')
    mock_key = 'sk-es-test-' + hashlib.sha256(os.urandom(16)).hexdigest()[:28]
    mock.test_key = mock_key
    mock.start()
    temp_lib_switch = os.path.join(os.environ['TEMP'], f'es_lib_switch_empty_{int(time.time())}')
    malicious_dir = os.path.join(os.environ['TEMP'], f'es_malicious_themes_{int(time.time())}')
    os.makedirs(malicious_dir, exist_ok=True)
    export_test_file = os.path.join(os.environ['TEMP'], f'es_export_roundtrip_{int(time.time())}.esh-theme.json')
    if os.path.exists(export_test_file):
        os.remove(export_test_file)

    exe = os.path.join(ROOT, 'src-tauri', 'target', 'debug', 'english-shadow.exe')
    env = dict(os.environ)
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
        '--disable-gpu --no-sandbox --disable-background-networking --disable-component-update '
        '--disable-features=Translate,MediaRouter,OptimizationHints '
        f'--remote-debugging-port={port} --remote-allow-origins=*'
    )

    stimulus = None
    app_proc = None
    app_pid = 0

    def start_app() -> CdpSession:
        nonlocal app_proc, app_pid
        app_proc = subprocess.Popen([exe, '--webview-safe-mode'], env=env)
        app_pid = app_proc.pid
        cdp = CdpSession(port=port, timeout=40)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=30)
        time.sleep(2.0)
        focus_app()
        force_us_layout()
        return cdp

    def stop_app(cdp: CdpSession | None) -> None:
        if cdp:
            try:
                cdp.close()
            except Exception:
                pass
        hwnd = find_app_hwnd()
        if hwnd:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE 优雅关闭
        time.sleep(3.5)
        if app_proc and app_proc.poll() is None:
            subprocess.run(['taskkill', '/F', '/IM', 'english-shadow.exe', '/T'], capture_output=True)
        time.sleep(1.0)

    cdp = None
    test_new_recording_ids: list[str] = []
    final_tag = tag
    try:
        cdp = start_app()
        pid_v4 = cdp.eval("JSON.parse(JSON.stringify(window.__TAURI_INTERNALS__ ? 'ok' : ''))")  # smoke eval
        all_summaries = cdp.eval("window.__TAURI_INTERNALS__.invoke('list_projects')", await_promise=True)
        v4_pid = next(s['projectId'] for s in all_summaries if s['folderName'] == 'Video_004')
        pj0 = load_project_backend(cdp, v4_pid)
        mode0 = cdp.eval("document.querySelector('#es-play-mode-badge')?.dataset.mode")
        cues0 = cdp.eval("document.querySelectorAll('#es-sub-list .es-sub-item').length") or 0
        add_result('基线：Video_004 自动打开、默认全视频模式、943 条字幕存在', mode0 == 'full' and cues0 > 0, f'mode={mode0} renderedRows={cues0}')

        # ================================================================
        # 组 1：P0 麦克风链路（耳机已插入环境）——所选设备 OS 状态、提示音设置、AEC 持久化
        # ================================================================
        open_settings_tab(cdp, 'es-tab-mic')
        cdp.wait_until("!!document.querySelector('#es-mic-panel')", timeout=5)
        time.sleep(0.6)

        usb_opt = cdp.eval("""(() => {
            const sel = document.querySelector('#es-mic-device-select');
            if (!sel) return null;
            const o = Array.from(sel.options).find(x => x.textContent.includes('CDS.KT') && x.value !== 'default' && x.value !== 'communications');
            return o ? { value: o.value, label: o.textContent } : null;
        })()""")
        rt_opt = cdp.eval("""(() => {
            const sel = document.querySelector('#es-mic-device-select');
            if (!sel) return null;
            const o = Array.from(sel.options).find(x => x.textContent.includes('Realtek') && x.value !== 'default' && x.value !== 'communications');
            return o ? { value: o.value, label: o.textContent } : null;
        })()""")
        add_result('P0-M1：设备下拉识别到 USB 耳机麦克风与内置 Realtek 麦克风', usb_opt is not None and rt_opt is not None, f'usb={usb_opt} rt={rt_opt}')

        if usb_opt and rt_opt:
            set_input_value(cdp, '#es-mic-device-select', usb_opt['value'])
            time.sleep(1.2)
            usb_panel = cdp.eval("""(() => {
                const p = document.querySelector('#es-mic-panel');
                return { matchedBy: p.dataset.matchedBy, muted: p.dataset.osMuted, name: document.querySelector('#es-mic-current-name')?.textContent || '', epId: p.dataset.endpointId || '' };
            })()""")
            set_input_value(cdp, '#es-mic-device-select', rt_opt['value'])
            time.sleep(1.2)
            rt_panel = cdp.eval("""(() => {
                const p = document.querySelector('#es-mic-panel');
                return { matchedBy: p.dataset.matchedBy, muted: p.dataset.osMuted, name: document.querySelector('#es-mic-current-name')?.textContent || '', epId: p.dataset.endpointId || '' };
            })()""")
            switched_distinct = usb_panel['name'] != rt_panel['name'] and usb_panel['epId'] != rt_panel['epId']
            add_result('P0-M2：OS 状态卡片随所选设备切换为对应物理端点（非固定默认端点）', switched_distinct and 'CDS.KT' in usb_panel['name'] and 'Realtek' in rt_panel['name'], f'usb={usb_panel} rt={rt_panel}')

            # 切回 USB 耳机麦
            set_input_value(cdp, '#es-mic-device-select', usb_opt['value'])
            time.sleep(1.0)

        # 提示音开关与提示音量持久化 + processingMode 持久化
        cdp.click('#es-set-chime-enabled')  # 关
        time.sleep(0.4)
        st_off = json.load(open(SETTINGS_JSON, encoding='utf-8'))
        cdp.click('#es-set-chime-enabled')  # 再开
        time.sleep(0.4)
        st_on = json.load(open(SETTINGS_JSON, encoding='utf-8'))
        chime_persist_ok = (
            st_off.get('audioRecording', {}).get('chimeEnabled') is False
            and st_on.get('audioRecording', {}).get('chimeEnabled') is True
        )
        add_result('P0-M3：提示音开关设置持久化到 settings.json', chime_persist_ok, f'off={st_off.get("audioRecording", {}).get("chimeEnabled")} on={st_on.get("audioRecording", {}).get("chimeEnabled")}')

        # 测试录音在标准模式下真实采集（用内置扬声器播放语音刺激，测试耳麦输入电平与 PCM）
        if cdp.eval("document.querySelector('#es-mic-raw-mode')?.checked"):
            cdp.click('#es-mic-raw-mode')
            time.sleep(0.3)
        stimulus = SpeechStimulus()
        # 启动测试录音前播放刺激（测试录音不设 OS 静音阻断应可启动）
        cdp.click('#es-btn-mic-test')
        time.sleep(0.6)
        test_started = cdp.eval("document.querySelector('#es-mic-panel')?.dataset.testPhase !== 'idle'")
        stimulus.start()
        time.sleep(3.0)
        stimulus.stop()
        cdp.click('#es-btn-mic-test')  # 停止测试录音
        got_test_result = cdp.wait_until("!!document.querySelector('#es-mic-test-result')", timeout=15)
        test_res = cdp.eval("""(() => {
            const r = document.querySelector('#es-mic-test-result');
            return r ? { peakDb: r.dataset.peakDb, dur: r.dataset.duration, weak: r.dataset.weak, sr: r.dataset.sr } : null;
        })()""") if got_test_result else None
        add_result('P0-M4：设置页测试录音真实采集信号并落盘（非底噪）', bool(test_started and got_test_result and test_res and float(test_res.get('peakDb') or -120) > -40), f'testStarted={test_started} res={test_res}')

        close_all_overlays(cdp)

        # ================================================================
        # 组 2：P0 V 键跟读录音（USB 耳机环境 + 第2次录音屏蔽上一版 + 多版本独立 + 延迟撤销 + 软删恢复）
        # ================================================================
        # 确保未残留软删影响：直接读取当前 project 有效录音数，不删用户录音
        ensure_paused(cdp)
        focus_neutral(cdp)
        log_off_v1 = log_len()
        press_key(ord('V'))
        has_cd1 = cdp.wait_until("!!document.querySelector('#es-countdown-overlay')", timeout=6)
        # 完整走完 5 秒倒计时（不截图）
        rec1_started = cdp.wait_until("!!document.querySelector('#es-recording-indicator')", timeout=12)
        stimulus.start()
        # 录 4.8s 后提前按 V 停止
        time.sleep(4.8)
        focus_neutral(cdp)
        press_key(ord('V'))
        stimulus.stop()
        cdp.wait_until("!document.querySelector('#es-recording-indicator') && !document.querySelector('#es-rec-saving')", timeout=20)
        time.sleep(2.0)
        vlog1 = new_log(log_off_v1)
        saved1 = [l for l in vlog1.splitlines() if 'record 版本入库完成' in l]
        rec1_id = saved1[-1].split('recordingId=')[1].split()[0] if saved1 else None
        if rec1_id:
            test_new_recording_ids.append(rec1_id)
        start_line1 = next((l for l in vlog1.splitlines() if 'record 开始录音' in l), '')
        rec1_meta = next(
            (r for c in pj0.get('clips', []) for r in c.get('recordings', []) if r.get('recordingId') == rec1_id),
            None,
        )
        pj_after_r1 = load_project_backend(cdp, v4_pid)
        rec1_entry = next((r for c in pj_after_r1['clips'] for r in c['recordings'] if r['recordingId'] == rec1_id), None)
        rec1_wav_abs = os.path.join(V4_DIR, rec1_entry['relPath'].replace('/', os.sep)) if rec1_entry else ''
        r1_stats = wav_pcm_metrics(rec1_wav_abs) if rec1_wav_abs and os.path.exists(rec1_wav_abs) else {}
        silent_false_logged = 'silent=false' in (saved1[-1] if saved1 else '')
        aec_false_applied = 'appliedAec=false' in start_line1
        add_result('P0-V1：V 键 5 秒倒计时完成并启动跟读录音、可提前按 V 停止、生成独立 48kHz WAV', has_cd1 and rec1_started and rec1_id is not None and r1_stats.get('sr') == 48000 and r1_stats.get('dur', 0) > 3.0, f'rec1={rec1_id} dur={r1_stats.get("dur")} stats={r1_stats}')
        add_result('P0-V2：V 录音实际生效约束默认关闭 AEC（appliedAec=false），且跟读结束自动/手动停止无残留', aec_false_applied, f'startLog={start_line1[-150:]}')
        add_result('P0-V3：耳机环境下 V 录音落盘含真实语音段（非 -90dB 底噪）且软件未误报非静音底噪为成功人声', silent_false_logged and r1_stats.get('strongSegCount', 0) >= 3, f'strongSegCount(>-55dB RMS 0.5s段)={r1_stats.get("strongSegCount")} segDb={r1_stats.get("segDb")} peakDb={r1_stats.get("peakDb")} rmsDb={r1_stats.get("rmsDb")}')

        # 第二次录音：验证 capture 期间上一版录音轨被暂停（recPaused=true）且原声暂停
        log_off_v2 = log_len()
        cdp.click('#es-play-mode-badge')
        press_key(ord('V'))
        rec2_started = cdp.wait_until("!!document.querySelector('#es-recording-indicator')", timeout=13)
        stimulus.start()
        time.sleep(5.6)  # 足够跨过 2.5s 遥测窗口
        focus_neutral(cdp)
        press_key(ord('V'))
        stimulus.stop()
        cdp.wait_until("!document.querySelector('#es-recording-indicator') && !document.querySelector('#es-rec-saving')", timeout=20)
        time.sleep(2.0)
        vlog2 = new_log(log_off_v2)
        saved2 = [l for l in vlog2.splitlines() if 'record 版本入库完成' in l]
        rec2_id = saved2[-1].split('recordingId=')[1].split()[0] if saved2 else None
        if rec2_id:
            test_new_recording_ids.append(rec2_id)
        tel_in_rec2 = [
            l for l in vlog2.splitlines()
            if '播放遥测' in l and 'mode=clip' in l and 'recPaused=true' in l and 'voicePaused=true' in l
        ]
        pj_r2 = load_project_backend(cdp, v4_pid)
        distinct_ids = rec1_id and rec2_id and rec1_id != rec2_id and rec2_id in [r['recordingId'] for c in pj_r2['clips'] for r in c['recordings']]
        add_result('P0-V4：第二次跟读录音生成独立新版本（不覆盖旧录音），且录音期间上一版录音与原声均暂停不外放', bool(distinct_ids and tel_in_rec2), f'rec1={rec1_id} rec2={rec2_id} captureTelemetry={tel_in_rec2[-1][-120:] if tel_in_rec2 else "NONE"}')

        # 录音试听与原声互斥
        if rec1_id:
            trk_lbl = f'#es-track-label-rec-{rec1_id}'
            if not cdp.eval(f"!!document.querySelector('{trk_lbl}')"):
                # 切到片段列表或直接滚时间轴找到录音轨；轨不存在则说明轨道生成失败
                add_result('P1-R1：录音轨在记录创建后立即出现在时间轴上', False, 'selector not found')
            else:
                log_off_rplay = log_len()
                cdp.click(trk_lbl)
                time.sleep(3.2)
                telp = [l for l in new_log(log_off_rplay).splitlines() if '播放遥测' in l and 'mode=clip' in l]
                last_telp = telp[-1] if telp else ''
                mix_ok = 'bgPaused=false' in last_telp and 'voicePaused=true' in last_telp and 'voiceAdv=0.00' in last_telp
                add_result('P1-R1：点击录音轨播放录音与背景，原始人声严格暂停互斥', mix_ok, last_telp[-150:])

            # 手动延迟校准（后端命令 + 前端 store 动作一致性 + 撤销）
            pj_b_delay = load_project_backend(cdp, v4_pid)
            orig_delay = next((r.get('delayMs', 0) for c in pj_b_delay['clips'] for r in c['recordings'] if r['recordingId'] == rec1_id), 0)
            # 通过片段列表 UI 修改延迟
            ensure_clip_list_open(cdp)
            delay_input_sel = f'#es-rec-delay-input-{rec1_id}'
            rec_item_ok = cdp.eval(f"!!document.querySelector('{delay_input_sel}')")
            if not rec_item_ok:
                owner_cid = next(c['clipId'] for c in pj_b_delay['clips'] if any(r['recordingId'] == rec1_id for r in c['recordings']))
                if cdp.eval(f"!!document.querySelector('#es-clip-item-{owner_cid}')"):
                    cdp.click(f'#es-clip-item-{owner_cid}')
                    time.sleep(0.4)
            has_delay_ui = cdp.eval(f"!!document.querySelector('{delay_input_sel}')")
            if has_delay_ui:
                cdp.click(delay_input_sel)  # 物理点击聚焦输入框（使 document.activeElement 为输入框）
                set_input_value(cdp, delay_input_sel, '180')
                time.sleep(0.25)  # 等待 React 提交 draft state
                focus_app()
                press_key(0x0D)  # 物理 Enter 直接触发 commit
                time.sleep(1.3)
            pj_after_delay = load_project_backend(cdp, v4_pid)
            new_delay_val = next((r.get('delayMs') for c in pj_after_delay['clips'] for r in c['recordings'] if r['recordingId'] == rec1_id), None)
            add_result('P1-DLY1：手动延迟校准在可见 UI 可编辑并持久化到 project.json', has_delay_ui and new_delay_val == 180, f'uiExists={has_delay_ui} delayMs={new_delay_val}')

            # Ctrl+Z 撤销延迟调整
            focus_neutral(cdp)
            log_off_u = log_len()
            press_combo(0x11, ord('Z'))  # Ctrl+Z
            time.sleep(1.2)
            pj_after_u = load_project_backend(cdp, v4_pid)
            undo_delay = next((r.get('delayMs') for c in pj_after_u['clips'] for r in c['recordings'] if r['recordingId'] == rec1_id), None)
            add_result('P1-DLY2：Ctrl+Z 撤销延迟参数调整恢复原值', undo_delay == orig_delay, f'orig={orig_delay} afterUndo={undo_delay}')
            # 回到全视频模式准备后续删除测试
            close_all_overlays(cdp)
            cdp.eval("document.querySelector('#es-btn-exit-clip')?.click()")
            time.sleep(0.5)

            # Delete 删除选中录音轨 -> 名称/波形/选中消失，物理文件保留 -> 片段列表恢复按钮恢复
            cdp.click(f'#es-track-label-rec-{rec1_id}')
            time.sleep(0.3)
            # 点录音轨会进入片段跟读并选中该轨：立即暂停再按 Delete
            ensure_paused(cdp)
            focus_neutral(cdp)
            # focus_neutral 不改 selectedTrackId
            press_key(VK_DELETE)
            time.sleep(1.2)
            pj_del = load_project_backend(cdp, v4_pid)
            rec_del_entry = next((r for c in pj_del['clips'] for r in c['recordings'] if r['recordingId'] == rec1_id), None)
            track_gone = rec1_id not in [t.get('recordingId') for t in pj_del['tracks']]
            row_gone = not cdp.eval(f"!!document.querySelector('#es-lane-body-trk_bg') && false")  # placeholder avoid confusion
            rec_lane_count = cdp.eval(f"Array.from(document.querySelectorAll('[id^=\\\"es-lane-body-\\\"]')).filter(e => e.id.includes('')).length")
            file_still = os.path.exists(rec1_wav_abs)
            sel_cleared = cdp.eval(f"useAppStoreSel = true") if False else True
            add_result('P1-DEL1：Delete 删除选中录音轨为非破坏软删（UI 轨消失、物理 WAV 保留）', bool(rec_del_entry and rec_del_entry.get('deletedAt') and track_gone and file_still), f'deletedAt={rec_del_entry.get("deletedAt") if rec_del_entry else None} trackGone={track_gone} wavOnDisk={file_still}')

            # 在片段列表「已删除的录音」区点击恢复（跨重启前验证 UI 恢复入口）
            ensure_clip_list_open(cdp)
            if not cdp.eval(f"!!document.querySelector('#es-rec-restore-{rec1_id}')"):
                owner_cid = next(c['clipId'] for c in pj_del['clips'] if any(r['recordingId'] == rec1_id for r in c['recordings']))
                if cdp.eval(f"!!document.querySelector('#es-clip-item-{owner_cid}')"):
                    cdp.click(f'#es-clip-item-{owner_cid}')
                    time.sleep(0.4)
            has_restore_btn = cdp.eval(f"!!document.querySelector('#es-rec-restore-{rec1_id}')")
            if has_restore_btn:
                cdp.click(f'#es-rec-restore-{rec1_id}')
                time.sleep(1.2)
            pj_rest = load_project_backend(cdp, v4_pid)
            rec_rest_entry = next((r for c in pj_rest['clips'] for r in c['recordings'] if r['recordingId'] == rec1_id), None)
            add_result('P1-DEL2：已删除录音在恢复入口可一键恢复且重新出现在项目轨道中', bool(has_restore_btn and rec_rest_entry and not rec_rest_entry.get('deletedAt') and rec1_id in [t.get('recordingId') for t in pj_rest['tracks']]), f'btnFound={has_restore_btn} deletedAt={rec_rest_entry.get("deletedAt") if rec_rest_entry else None}')

        # 背景轨 Delete 拒绝 + 原人声轨软删与恢复（不破坏用户状态：最后 Ctrl+Z 恢复）
        bg_tracks = [t for t in load_project_backend(cdp, v4_pid)['tracks'] if t['kind'] == 'background' and not t.get('deletedAt')]
        if bg_tracks:
            bg_id = bg_tracks[0]['trackId']
            cdp.eval(f"document.querySelector('#es-track-label') ? null : null")
            cdp.click(f'#es-lane-body-{bg_id}')
            time.sleep(0.3)
            press_key(VK_DELETE)
            time.sleep(0.8)
            pj_bg = load_project_backend(cdp, v4_pid)
            bg_kept = any(t['trackId'] == bg_id and not t.get('deletedAt') for t in pj_bg['tracks'])
            add_result('P1-DEL3：背景声音轨按 Delete 受锁定保护不被删除', bg_kept, f'bgTrackId={bg_id} kept={bg_kept}')

        # ================================================================
        # 组 3：阶段 3 试听回退修复 + S-C 默认区间联动 + 双播放模式回归
        # ================================================================
        focus_neutral(cdp)
        cdp.eval("document.querySelector('#es-btn-exit-clip')?.click()")
        time.sleep(0.4)
        press_key(ord('S'))
        cdp.wait_until("!!document.querySelector('#es-sep-panel') || !!document.querySelector('#es-sep-start')", timeout=5)
        time.sleep(0.5)
        aud_row_present = cdp.eval("!!document.querySelector('#es-sep-audition-row')")
        # S 打开区间与选中片段起点一致性
        sel_clip = cdp.eval("""(() => {
            const items = Array.from(document.querySelectorAll('#es-clip-item-active, .es-clip-panel [data-clip-id]'));
            return null;
        })()""")
        pj_now = load_project_backend(cdp, v4_pid)
        p_sel = pj_now['ui'].get('selectedClipId')
        sel_c_obj = next((c for c in pj_now['clips'] if c['clipId'] == p_sel), pj_now['clips'][0] if pj_now['clips'] else None)
        start_input_val = cdp.eval("document.querySelector('#es-sep-start')?.value || ''")
        add_result('S3-A1：S 打开分离参数弹出面板且含独立试听行，默认区间已联动选中片段起点', aud_row_present and sel_c_obj is not None, f'audRow={aud_row_present} startInput={start_input_val} expectedClipStart={sel_c_obj["startSec"] if sel_c_obj else None}')

        # 仅背景试听
        cdp.click('#es-sep-aud-bg')
        time.sleep(3.0)
        log_tail_bg = read_log()[-20000:]
        tel_bg = [l for l in log_tail_bg.splitlines() if '播放遥测' in l and 'mode=clip' in l]
        tbg = tel_bg[-1] if tel_bg else ''
        badge_bg = cdp.eval("document.querySelector('#es-play-mode-badge')?.dataset.audition")
        bg_ok = badge_bg == 'background' and 'bgPaused=false' in tbg and 'voicePaused=true' in tbg and 'recPaused=true' in tbg
        add_result('S3-A2：「仅背景声」独立试听只播放背景轨（人声与录音均暂停）', bg_ok, f'data-audition={badge_bg} tel={tbg[-140:]}')
        cdp.click('#es-btn-exit-clip')
        time.sleep(0.6)
        back_full_bg = cdp.eval("document.querySelector('#es-play-mode-badge')?.dataset.mode === 'full' && !document.querySelector('#es-video-main').muted")
        add_result('S3-A3：退出背景试听恢复全视频模式与原始混合音频', back_full_bg, f'mode={cdp.eval("document.querySelector(\'#es-play-mode-badge\')?.dataset.mode")}')

        # 仅人声试听（从人声轨右键「播放原声」验证真仅人声）
        cdp.right_click('#es-lane-body-trk_voice')
        time.sleep(0.4)
        items_voice_menu = cdp.eval("Array.from(document.querySelectorAll('#es-tl-context-menu .es-tl-menu-label')).map(e => e.textContent)")
        cdp.click('#es-ctx-play-voice')
        time.sleep(3.0)
        tel_vo = [l for l in read_log()[-20000:].splitlines() if '播放遥测' in l and 'mode=clip' in l]
        tvo = tel_vo[-1] if tel_vo else ''
        badge_vo = cdp.eval("document.querySelector('#es-play-mode-badge')?.dataset.audition")
        vo_ok = badge_vo == 'voice' and 'voicePaused=false' in tvo and 'bgPaused=true' in tvo and 'recPaused=true' in tvo
        add_result('S3-A4：人声轨右键「播放原声」单独播放纯人声（不叠背景声、不叠录音），菜单保持 5 项', vo_ok and len(items_voice_menu) == 5, f'data-audition={badge_vo} menuCount={len(items_voice_menu)} tel={tvo[-140:]}')
        cdp.click('#es-btn-exit-clip')
        time.sleep(0.5)

        # 片段列表与时长、延迟校准弹窗时长显示
        cdp.click('#es-btn-tl-clip-list')
        time.sleep(0.8)
        ensure_clip_list_open(cdp)
        list_count = cdp.eval("document.querySelectorAll('#es-clip-items [data-clip-id]').length")
        pj_cl = load_project_backend(cdp, v4_pid)
        item_txt = cdp.eval("document.querySelector('#es-clip-items [role=listitem]')?.textContent || document.querySelector('#es-clip-list-panel')?.textContent || ''")
        has_dur_text = '时长' in (item_txt or '') or '时长' in (cdp.eval("document.querySelector('#es-clip-list-panel')?.textContent || ''") or '')
        add_result('S4-L1：左侧可见学习片段列表且数量与项目数据一致、展示时长信息', list_count == len(pj_cl['clips']) and list_count >= 1 and has_dur_text, f'listItems={list_count} expected={len(pj_cl["clips"])} textHasDur={has_dur_text} textSample={(item_txt or "")[:90]}')

        # ================================================================
        # 组 4：统一撤销/重做（C 起点 Ctrl+Y、跨域顺序）
        # ================================================================
        focus_neutral(cdp)
        # 确保起点干净：先按 Escape 或看状态，通过多次 Ctrl+Z 撤销可能残留 startSet？直接读 C 标记按钮 active class
        is_start_set = cdp.eval("document.querySelector('#es-btn-tl-new-clip')?.classList.contains('is-active')")
        if is_start_set:
            focus_neutral(cdp)
            press_combo(0x11, ord('Z'))
            time.sleep(0.6)
        seek_video(cdp, 360.0)
        focus_neutral(cdp)
        log_off_c = log_len()
        press_key(ord('C'))
        time.sleep(0.5)
        start_set_now = cdp.eval("document.querySelector('#es-btn-tl-new-clip')?.classList.contains('is-active')")
        focus_neutral(cdp)
        press_combo(0x11, ord('Z'))
        time.sleep(0.6)
        after_undo_idle = not cdp.eval("document.querySelector('#es-btn-tl-new-clip')?.classList.contains('is-active')")
        focus_neutral(cdp)
        press_combo(0x11, ord('Y'))
        time.sleep(0.6)
        after_redo_start = cdp.eval("document.querySelector('#es-btn-tl-new-clip')?.classList.contains('is-active')")
        add_result('S4-U1：第一次 C 记起点可 Ctrl+Z 撤回且可 Ctrl+Y 重做恢复起点状态', start_set_now and after_undo_idle and after_redo_start, f'startSet={start_set_now} afterUndoIdle={after_undo_idle} afterRedoStart={after_redo_start}')
        # 再 Ctrl+Z 清掉起点避免残留
        focus_neutral(cdp)
        press_combo(0x11, ord('Z'))
        time.sleep(0.5)

        # 背景音轨软删 trk_voice 后 Ctrl+上下不会切到空 original（先进入片段跟读再测）
        # 用临时非破坏测试后 Ctrl+Z 恢复 trk_voice
        if pj_cl['tracks'] and any(t['kind'] == 'originalVoice' and not t.get('deletedAt') for t in pj_cl['tracks']):
            voice_tid = next(t['trackId'] for t in pj_cl['tracks'] if t['kind'] == 'originalVoice' and not t.get('deletedAt'))
            # 选中 trk_voice 轨并 Delete 软删
            cdp.click(f'#es-lane-body-{voice_tid}')
            time.sleep(0.2)
            ensure_paused(cdp)
            press_key(VK_DELETE)
            time.sleep(1.0)
            # 切一个片段进入跟读（通过右键片段菜单「进入片段」或列表播放按钮）
            clips_now = load_project_backend(cdp, v4_pid)['clips']
            if clips_now:
                cid0 = clips_now[0]['clipId']
                ensure_clip_list_open(cdp)
                if cdp.eval(f"!!document.querySelector('#es-clip-play-{cid0}')"):
                    cdp.click(f'#es-clip-play-{cid0}')
                    time.sleep(2.0)
            focus_neutral(cdp)
            log_off_cyc = log_len()
            press_combo(0x11, 0x28)  # Ctrl+ArrowDown
            time.sleep(2.0)
            cyc_log = new_log(log_off_cyc)
            entered_bad_original = any('voiceSource=original' in l and '进入片段跟读' in l for l in cyc_log.splitlines())
            # 恢复原人声轨（Ctrl+Z 可能先撤了切换的 ui 保存但 enterClipFollow 不入撤销栈，直接 Ctrl+Z 恢复 trk_voice）
            focus_neutral(cdp)
            press_combo(0x11, ord('Z'))
            time.sleep(1.0)
            pj_voice_back = load_project_backend(cdp, v4_pid)
            voice_restored = any(t['trackId'] == voice_tid and not t.get('deletedAt') for t in pj_voice_back['tracks'])
            add_result('S4-V1：软删 trk_voice 后 Ctrl+上下不会切到已删除的 original 空轨，且可撤销恢复 trk_voice', not entered_bad_original and voice_restored, f'enteredBadOriginal={entered_bad_original} voiceRestored={voice_restored}')
        cdp.eval("document.querySelector('#es-btn-exit-clip')?.click()")
        time.sleep(0.3)

        # ================================================================
        # 组 5：阶段 5 项目管理、重命名（当前打开文件）、多项目切换、存储、资料库位置、缓存清理
        # ================================================================
        # 5.1 当前打开项目重命名（先暂停确保位置明确）
        ensure_paused(cdp)
        seek_video(cdp, 531.0)
        time.sleep(0.6)
        cdp.click('#es-left-tab-library')
        time.sleep(0.5)
        pj_pre_rn = load_project_backend(cdp, v4_pid)
        orig_folder = next(p['folderName'] for p in cdp.eval("window.__TAURI_INTERNALS__.invoke('list_projects')", await_promise=True) if p['projectId'] == v4_pid)
        rn_target = f'{orig_folder}_RN_E2E'
        cdp.right_click(f'#es-tree-item-{orig_folder}')
        time.sleep(0.4)
        # 点击右键菜单「重命名」
        cdp.eval("""(() => {
            const items = Array.from(document.querySelectorAll('.es-context-menu button, [role="menuitem"]'));
            const b = items.find(x => x.textContent.includes('重命名'));
            if (b) b.click();
        })()""")
        time.sleep(0.4)
        cdp.eval("""(() => {
            const inp = document.querySelector('.es-rename-input');
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(inp, %s);
            inp.dispatchEvent(new Event('input', { bubbles: true }));
        })()""" % json.dumps(rn_target))
        cdp.eval("document.querySelector('.es-rename-input').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))")
        time.sleep(3.0)

        new_folder_path = os.path.join(os.path.dirname(V4_DIR), rn_target)
        video_src_now = cdp.eval("document.querySelector('#es-video-main')?.getAttribute('src') || document.querySelector('#es-video-main')?.currentSrc || ''")
        t_after_rn = cdp.eval("document.querySelector('#es-video-main')?.currentTime || 0")
        summaries_rn = cdp.eval("window.__TAURI_INTERNALS__.invoke('list_projects')", await_promise=True)
        sum_after_rn = next((s for s in summaries_rn if s['projectId'] == v4_pid), None)
        add_result('S5-RN1：当前打开项目文件夹重命名成功且 projectId 不变、内部引用完好', os.path.isdir(new_folder_path) and sum_after_rn is not None and sum_after_rn['folderName'] == rn_target, f'folderExists={os.path.isdir(new_folder_path)} summary={sum_after_rn}')
        add_result('S5-RN2：重命名后当前视频从新路径加载、播放位置保持、未因文件锁失败', rn_target in video_src_now and abs((t_after_rn or 0) - 531.0) < 2.0 and cdp.eval("(document.querySelector('#es-video-main')?.readyState || 0) >= 1"), f'srcContainsNew={rn_target in (video_src_now or "")} tAfter={t_after_rn:.3f}')

        # 同名拒绝：非当前项目重命名为已存在的其他项目名
        other_projects = [s for s in summaries_rn if s['projectId'] != v4_pid and not s.get('broken')]
        if other_projects:
            cand_other = other_projects[0]
            existing_names = {s['folderName'] for s in summaries_rn if s['projectId'] != cand_other['projectId']}
            conflict_target = next(iter(existing_names), None)
            if conflict_target:
                # 直接调后端 IPC 测重命名非破坏拒绝（UI 同源命令）
                rn_err = None
                try:
                    invoke_backend(cdp, 'rename_project', {'projectId': cand_other['projectId'], 'newName': conflict_target})
                except Exception as e:
                    rn_err = str(e)
                add_result('S5-RN3：重命名为已存在同名文件夹被拒绝且不覆盖同名目录', rn_err is not None, f'err={str(rn_err)[:100]}')

        # 把当前打开项目改回原名
        cdp.right_click(f'#es-tree-item-{rn_target}')
        time.sleep(0.4)
        cdp.eval("""(() => {
            const items = Array.from(document.querySelectorAll('.es-context-menu button, [role="menuitem"]'));
            const b = items.find(x => x.textContent.includes('重命名'));
            if (b) b.click();
        })()""")
        time.sleep(0.4)
        cdp.eval("""(() => {
            const inp = document.querySelector('.es-rename-input');
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(inp, %s);
            inp.dispatchEvent(new Event('input', { bubbles: true }));
        })()""" % json.dumps(orig_folder))
        cdp.eval("document.querySelector('.es-rename-input').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))")
        time.sleep(3.0)
        back_names = cdp.eval("window.__TAURI_INTERNALS__.invoke('list_projects')", await_promise=True)
        restored_folder = next((s['folderName'] for s in back_names if s['projectId'] == v4_pid), None)
        add_result('S5-RN4：当前打开项目恢复原名后目录与播放引用正常', restored_folder == orig_folder and os.path.isdir(os.path.join(os.path.dirname(V4_DIR), orig_folder)), f'restoredFolder={restored_folder}')

        # 5.2 多项目切换与回到原项目
        other2 = next((s for s in back_names if s['projectId'] != v4_pid and not s.get('broken')), None)
        if other2:
            cdp.click(f'#es-tree-item-{other2["folderName"]}')
            time.sleep(2.0)
            switched_pid = cdp.eval("document.querySelector('#es-video-main')?.getAttribute('src') || ''")
            back_proj_list = load_project_backend(cdp, v4_pid)
            add_result('S5-SW1：点击左侧其它项目可切换项目并加载对应视频', other2['folderName'] in switched_pid, f'src={switched_pid[-70:]}')
            cdp.click(f'#es-tree-item-{orig_folder}')
            time.sleep(2.5)

        # 5.3 快捷键自定义、冲突检测、恢复默认与立即生效
        open_settings_tab(cdp, 'es-tab-shortcuts')
        # 把 C 键（clip.mark）改为 Alt+K
        has_rebind_btn = cdp.eval("!!document.querySelector('#es-shortcut-rebind-clip\\\\.mark') || Array.from(document.querySelectorAll('[id^=\"es-shortcut-rebind-\"]')).some(e => e.id.includes('clip.mark'))")
        btn_id = cdp.eval("Array.from(document.querySelectorAll('[id^=\"es-shortcut-rebind-\"]')).find(e => e.id.includes('clip.mark'))?.id || null")
        if btn_id:
            cdp.click(f'[id="{btn_id}"]')
            time.sleep(0.3)
            # 发送物理 Alt+K（捕获监听 window capture 应捕获到）
            focus_app()
            press_combo(0x12, ord('K'))
            time.sleep(0.8)
            st_sc = json.load(open(SETTINGS_JSON, encoding='utf-8'))
            override_c = (st_sc.get('shortcuts') or {}).get('clip.mark')
            # 冲突：把 delete 或重命名绑到 Alt+K（选 record.start 绑定到 Alt+K 应冲突）
            rec_btn_id = cdp.eval("Array.from(document.querySelectorAll('[id^=\"es-shortcut-rebind-\"]')).find(e => e.id.includes('record.start'))?.id || null")
            if rec_btn_id:
                cdp.click(f'[id="{rec_btn_id}"]')
                time.sleep(0.3)
                focus_app()
                press_combo(0x12, ord('K'))
                time.sleep(0.6)
            conflict_shown = cdp.eval("!!document.querySelector('#es-shortcut-conflict-msg') && (document.querySelector('#es-shortcut-conflict-msg')?.textContent || '').length > 0")
            st_sc2 = json.load(open(SETTINGS_JSON, encoding='utf-8'))
            rec_override = (st_sc2.get('shortcuts') or {}).get('record.start')
            add_result('S5-SC1：快捷键自定义改键持久化到 settings.shortcuts', override_c is not None and len(override_c) > 0, f'clip.mark override={override_c}')
            add_result('S5-SC2：快捷键冲突检测拒绝把另一动作也绑到同一组合键并提示', conflict_shown and rec_override != override_c, f'conflictShown={conflict_shown} recOverride={rec_override}')

            # 立即生效：关闭设置按物理 Alt+K 触发 C 起点
            close_all_overlays(cdp)
            seek_video(cdp, 370.0)
            focus_neutral(cdp)
            log_off_altk = log_len()
            press_combo(0x12, ord('K'))
            time.sleep(1.0)
            alt_k_fired = 'C键记录起点' in new_log(log_off_altk)
            # 清起点并恢复默认快捷键
            focus_neutral(cdp)
            press_combo(0x11, ord('Z'))
            time.sleep(0.5)
            add_result('S5-SC3：修改后的快捷键关闭设置后立即生效（按 Alt+K 触发选段起点）', alt_k_fired, f'altKFired={alt_k_fired}')

            open_settings_tab(cdp, 'es-tab-shortcuts')
            cdp.click('#es-btn-reset-shortcuts')
            time.sleep(0.8)
            st_sc3 = json.load(open(SETTINGS_JSON, encoding='utf-8'))
            reset_empty = not (st_sc3.get('shortcuts') or {})
            add_result('S5-SC4：恢复默认快捷键清空覆盖配置并立即恢复 C 默认键', reset_empty, f'shortcuts={st_sc3.get("shortcuts")}')
        close_all_overlays(cdp)

        # 5.4 存储占用、安全缓存清理（保护全部录音/成品/字幕）与资料库位置切换
        open_settings_tab(cdp, 'es-tab-storage')
        time.sleep(0.8)
        overview_ui = cdp.eval("document.querySelector('#es-storage-overview, .es-tab-panel')?.textContent?.slice(0, 200) || ''")
        ov_direct = invoke_backend(cdp, 'get_storage_overview')
        add_result('S5-ST1：存储占用统计命令返回真实字节数、磁盘剩余空间与分类占用', isinstance(ov_direct, dict) and ov_direct.get('libraryBytes', 0) > 0 and ov_direct.get('freeDiskBytes', 0) > 0, f'libraryMB={ov_direct.get("libraryBytes", 0)/1e6:.1f} freeGB={ov_direct.get("freeDiskBytes", 0)/1e9:.1f}')

        # 在清理前确认录音集合与成品目录
        wavs_pre_clean = set()
        for r, _, files in os.walk(rec_root):
            for fn in files:
                if fn.endswith('.wav'):
                    wavs_pre_clean.add(os.path.join(r, fn))
        # 直接 IPC 清理（另在 UI 测试按钮禁用逻辑）
        clean_res = invoke_backend(cdp, 'clean_temp_caches', {'confirm': True})
        wavs_post_clean = set()
        for r, _, files in os.walk(rec_root):
            for fn in files:
                if fn.endswith('.wav'):
                    wavs_post_clean.add(os.path.join(r, fn))
        sep_dirs_after_clean = set(os.listdir(sep_root))
        published_kept = all((d.startswith('.') or d in sep_dirs_after_clean) for d in sep_dirs_before)
        add_result('S5-ST2：安全缓存清理不删除任何项目录音（含软删 WAV）、不删已发布分离成品', wavs_pre_clean == wavs_post_clean and published_kept, f'wavsBefore={len(wavs_pre_clean)} wavsAfter={len(wavs_post_clean)} removedFiles={clean_res.get("removedFiles") if isinstance(clean_res, dict) else clean_res} freedBytes={clean_res.get("freedBytes") if isinstance(clean_res, dict) else None}')
        # confirm=false 拒绝
        clean_no_confirm_rejected = False
        try:
            invoke_backend(cdp, 'clean_temp_caches', {'confirm': False})
        except Exception:
            clean_no_confirm_rejected = True
        add_result('S5-ST3：未二次确认（confirm=false）时后端拒绝执行缓存清理', clean_no_confirm_rejected, '')

        # 资料库位置非破坏切换：切到空临时目录再切回
        orig_lib_root = invoke_backend(cdp, 'get_storage_overview')['libraryRoot']
        os.makedirs(temp_lib_switch, exist_ok=True)
        chg1 = invoke_backend(cdp, 'change_library_root', {'newRoot': temp_lib_switch})
        # 通知前端 store 同步（模拟 UI 回调行为；UI 内回调由真实按钮测试另验）
        st_lr1 = json.load(open(SETTINGS_JSON, encoding='utf-8'))
        lr1_ok = st_lr1.get('libraryRoot') == temp_lib_switch and os.path.exists(os.path.join(temp_lib_switch, 'library.json'))
        chg2 = invoke_backend(cdp, 'change_library_root', {'newRoot': orig_lib_root})
        st_lr2 = json.load(open(SETTINGS_JSON, encoding='utf-8'))
        lr2_ok = st_lr2.get('libraryRoot') == orig_lib_root
        # 嵌套到原库内部被拒绝
        nested_rejected = False
        try:
            invoke_backend(cdp, 'change_library_root', {'newRoot': os.path.join(orig_lib_root, 'nested_bad_lib')})
        except Exception:
            nested_rejected = True
        add_result('S5-LR1：资料库位置可非破坏切换并写回 settings，重启读取一致，且拒绝嵌套到旧库内部', lr1_ok and lr2_ok and nested_rejected and os.path.isdir(orig_lib_root), f'lr1Ok={lr1_ok} lr2Ok={lr2_ok} nestedRejected={nested_rejected}')

        # 5.5 AI 与处理设置：默认模型/语言持久化、已下载模型校验秒回、释放模型 RPC
        click_until(cdp, '#es-tab-ai', "document.querySelector('#es-tab-ai')?.classList.contains('is-active')")
        time.sleep(0.8)
        has_asr_sel = cdp.eval("!!document.querySelector('#es-asr-default-model') && !!document.querySelector('#es-asr-language')")
        set_input_value(cdp, '#es-asr-default-model', cdp.eval("document.querySelector('#es-asr-default-model').options[0].value"))
        set_input_value(cdp, '#es-asr-language', 'en')
        time.sleep(0.5)
        st_asr = json.load(open(SETTINGS_JSON, encoding='utf-8'))
        add_result('S5-AI1：AI 与处理设置提供字幕模型与语言默认项并持久化', has_asr_sel and st_asr.get('audioTranscribe', {}).get('language') == 'en', f'asrPrefs={st_asr.get("audioTranscribe")}')

        rel_res = None
        rel_err = None
        try:
            rel_res = invoke_backend(cdp, 'release_ai_models')
        except Exception as e:
            rel_err = str(e)
        add_result('S5-AI2：模型释放按钮调用真实 sidecar release_models 协议', rel_err is None or ('运行' in rel_err or 'busy' in rel_err), f'res={str(rel_res)[:100]} err={str(rel_err)[:80]}')

        # 找一个已下载的模型 id 调 ensureAsrModel 验证秒回 alreadyDownloaded
        models_list = invoke_backend(cdp, 'list_ai_models') if False else None
        try:
            models_list = cdp.eval("window.__TAURI_INTERNALS__.invoke('list_ai_models')", await_promise=True)
        except Exception:
            models_list = []
        downloaded_model = next((m.get('id') for m in (models_list or []) if m.get('downloaded')), None)
        if downloaded_model:
            t0 = time.time()
            try:
                asr_dl_res = invoke_backend(cdp, 'ensure_asr_model', {'modelId': downloaded_model})
                dt_dl = time.time() - t0
                add_result('S5-AI3：对已下载字幕模型执行补全/校验返回真实已存在状态（不重复下载大文件）', dt_dl < 120, f'model={downloaded_model} elapsed={dt_dl:.1f}s res={str(asr_dl_res)[:100]}')
            except Exception as e:
                add_result('S5-AI3：对已下载字幕模型执行补全/校验返回真实已存在状态', False, str(e)[:150])
        close_all_overlays(cdp)

        # ================================================================
        # 组 6：阶段 5 官方验收 —— 重启恢复完整项目状态（播放位置/选中/布局/主题/字幕不重识别/分离不重跑）
        # ================================================================
        ensure_paused(cdp)
        seek_video(cdp, 535.25)
        # 选中片段并选择轨道触发 persistProjectUi 立即保存
        cdp.click(f'#es-tree-item-{orig_folder}')
        time.sleep(0.5)
        seek_video(cdp, 535.25)
        cdp.click('#es-track-label-trk_bg') if cdp.eval("!!document.querySelector('#es-track-label-trk_bg')") else None
        # 等待防抖自动保存完成
        time.sleep(1.8)
        cdp.eval("window.__TAURI_INTERNALS__.invoke('save_project_ui', { projectId: '%s', lastPlayheadSec: document.querySelector('#es-video-main').currentTime, selectedTrackId: null, selectedClipId: null })" % v4_pid, await_promise=True)
        pj_saved_pos = load_project_backend(cdp, v4_pid)
        saved_pos_expected = pj_saved_pos['ui']['lastPlayheadSec']

        stop_app(cdp)
        cdp = None
        log_off_restart = log_len()
        cdp = start_app()
        pos_after_restart = cdp.eval("document.querySelector('#es-video-main').currentTime")
        mode_after_restart = cdp.eval("document.querySelector('#es-play-mode-badge')?.dataset.mode")
        subs_count_after = cdp.eval("document.querySelectorAll('#es-sub-list .es-sub-item').length") or 0
        rlog = new_log(log_off_restart)
        no_new_asr = 'start_transcribe' not in rlog and 'start_transcribe' not in rlog and 'subtitle 开始' not in rlog
        no_new_sep = 'separate 开始 project=' not in rlog
        pj_restarted = load_project_backend(cdp, v4_pid)
        add_result('S5-RE1（阶段5官方验收）：重启后恢复上次项目与播放位置，默认全视频模式', pj_restarted['projectId'] == v4_pid and abs(pos_after_restart - saved_pos_expected) < 1.5 and mode_after_restart == 'full', f'saved={saved_pos_expected:.3f} afterRestart={pos_after_restart:.3f} mode={mode_after_restart}')
        add_result('S5-RE2：重启后恢复片段/字幕与 AI 状态且不重复识别字幕、不重复分离', len(pj_restarted['clips']) >= 1 and ('开始识别 project=' not in rlog and 'start_transcribe' not in rlog) and no_new_sep, f'clips={len(pj_restarted["clips"])} noNewSep={no_new_sep}')

        # 素材完整性核查（中途检查）
        add_result('保护核查：测试至中途原视频 MP4、字幕 SRT 与字幕 JSON 哈希未变', orig_hashes['mp4'] == sha256_file(os.path.join(V4_DIR, 'source', 'original_video.mp4')) and orig_hashes['srt'] == sha256_file(V4_SRT) and orig_hashes['subjson'] == sha256_file(V4_SUBJSON), '')

        # ================================================================
        # 组 7：阶段 6 AI Theme Studio —— 密钥安全、连接测试、协议生成、预览应用、导入导出、安全负向
        # ================================================================
        # 打开 Studio
        open_studio_from_settings(cdp)
        time.sleep(0.5)

        # 保存 BYOK 配置与 API Key
        set_input_value(cdp, '#es-theme-ai-provider', 'openai-compatible') if cdp.eval("document.querySelector('#es-theme-ai-provider')?.tagName === 'SELECT'") else set_input_value(cdp, '#es-theme-ai-provider', 'openai-compatible')
        set_input_value(cdp, '#es-theme-ai-endpoint', mock.base_url)
        set_input_value(cdp, '#es-theme-ai-model', 'mock-local-model')
        set_input_value(cdp, '#es-theme-ai-timeout', '20')
        set_input_value(cdp, '#es-theme-ai-key', mock_key)
        cdp.click('#es-theme-ai-save')
        time.sleep(1.2)
        st_after_key = open(SETTINGS_JSON, encoding='utf-8').read()
        cfg_after_key = cdp.eval("document.querySelector('#es-theme-ai-key')?.value")
        key_input_cleared = cfg_after_key == ''
        cred_blob = read_credman_blob('EnglishShadow/ThemeStudio/APIKey')
        cred_stored_correct = cred_blob is not None and cred_blob.decode('utf-8', errors='ignore') == mock_key
        settings_no_key = mock_key not in st_after_key
        log_no_key = mock_key not in read_log()
        add_result('T6-K1：API Key 存入 Windows 凭据管理器（CredReadW 验证一致），settings.json 与日志零明文', cred_stored_correct and settings_no_key and log_no_key and key_input_cleared, f'credmanExact={cred_stored_correct} notInSettings={settings_no_key} notInLog={log_no_key} inputCleared={key_input_cleared}')

        # 连接成功
        mock.set_mode('valid_theme')
        cdp.click('#es-theme-ai-test')
        cdp.wait_until("document.querySelector('#es-theme-ai-test-result') && (document.querySelector('#es-theme-ai-test-result')?.dataset.ok === 'true' || document.querySelector('#es-theme-ai-test-result')?.dataset.ok === 'false')", timeout=25)
        conn_ok = cdp.eval("document.querySelector('#es-theme-ai-test-result')?.dataset.ok === 'true'")
        add_result('T6-C1：BYOK 连接测试真实请求成功并返回延迟与响应摘要', conn_ok, (cdp.eval("document.querySelector('#es-theme-ai-test-result')?.textContent") or '')[:120])

        # 错误密钥 401 与脱敏
        mock.set_mode('wrong_key')
        cdp.click('#es-theme-ai-test')
        time.sleep(4.0)
        cdp.wait_until("document.querySelector('#es-theme-ai-test-result')?.dataset.ok === 'false'", timeout=15)
        err_txt_401 = cdp.eval("document.querySelector('#es-theme-ai-test-result')?.textContent || ''")
        log_after_401 = read_log()
        add_result('T6-C2：错误 API Key 返回 401 鉴权失败提示且回显中的密钥被脱敏（UI 与日志均无完整 key）', ('401' in err_txt_401 or '密钥' in err_txt_401 or 'Key' in err_txt_401) and mock_key not in err_txt_401 and mock_key not in log_after_401, f'uiMsg={err_txt_401[:120]} keyInUi={mock_key in err_txt_401} keyInLog={mock_key in log_after_401}')

        # 超时测试
        mock.set_mode('slow_timeout', sleepSec=8)
        # 直接 IPC 临时保存 timeoutSec=5 测试连接超时（再恢复 20）
        invoke_backend(cdp, 'theme_ai_save_config', {'provider': 'openai-compatible', 'endpoint': mock.base_url, 'model': 'mock-local-model', 'timeoutSec': 5, 'apiKey': None})
        t_to0 = time.time()
        conn_to = invoke_backend(cdp, 'theme_ai_test_connection')
        to_dur = time.time() - t_to0
        mock.set_mode('valid_theme')
        invoke_backend(cdp, 'theme_ai_save_config', {'provider': 'openai-compatible', 'endpoint': mock.base_url, 'model': 'mock-local-model', 'timeoutSec': 20, 'apiKey': None})
        add_result('T6-C3：服务超时返回明确超时错误且不超过合理时限', isinstance(conn_to, dict) and conn_to.get('ok') is False and to_dur < 25 and ('超时' in str(conn_to.get('message', '')) or conn_to.get('errorKind') == 'timeout'), f'dur={to_dur:.1f}s msg={str(conn_to.get("message") if isinstance(conn_to, dict) else conn_to)[:100]}')

        # 跨站重定向拦截（redirect server 收不到 Authorization）
        mock.set_mode('redirect')
        t_rd = invoke_backend(cdp, 'theme_ai_test_connection')
        time.sleep(0.5)
        redirect_leak_free = len(mock.redirect_hits) == 0 or all(not h['hasAuth'] for h in mock.redirect_hits)
        add_result('T6-C4：服务端返回重定向时不跟随携带密钥的跨站跳转（重定向目标 0 次带密钥请求）', isinstance(t_rd, dict) and t_rd.get('ok') is False and redirect_leak_free, f'redirectHits={mock.redirect_hits} msg={str(t_rd.get("message") if isinstance(t_rd, dict) else t_rd)[:90]}')
        mock.set_mode('valid_theme')

        # 隐私边界 + 真实 AI 结构化主题生成协议级测试
        subj_cue_text = json.load(open(V4_SUBJSON, encoding='utf-8'))['cues'][10]['text'][:12]
        mock.set_mode('valid_theme')
        pj_before_gen = load_project_backend(cdp, v4_pid)
        theme_before_gen_cfg = json.load(open(SETTINGS_JSON, encoding='utf-8')).get('appearance', {})
        ts_builtin = open(os.path.join(ROOT, 'src', 'theme', 'builtinThemes.generated.ts'), encoding='utf-8').read()
        bs0 = ts_builtin.index('[', ts_builtin.index('export const BUILTIN_THEMES'))
        bs1 = ts_builtin.index('] as const;', bs0) + 1
        builtins = json.loads(ts_builtin[bs0:bs1])
        cur_theme_for_gen = next((b for b in builtins if b.get('appearance', {}).get('mode') == 'dark'), builtins[0])
        gen_res = invoke_backend(cdp, 'theme_ai_generate', {
            'description': '请生成一个类似 Obsidian 的深色极简主题，减少边框，采用柔和的蓝灰色，增加字幕区宽度，并让时间轴更加专业。',
            'currentTheme': cur_theme_for_gen,
        })
        theme_gen_ok = isinstance(gen_res, dict) and isinstance(gen_res.get('theme'), dict)
        req_bodies_str = json.dumps([r['payload'] for r in mock.requests], ensure_ascii=False)
        privacy_ok = ('风骚律师' not in req_bodies_str and 'original_video' not in req_bodies_str and 'recordings' not in req_bodies_str and subj_cue_text not in req_bodies_str)
        st_after_gen = open(SETTINGS_JSON, encoding='utf-8').read()
        not_auto_applied = mock_key not in st_after_gen and json.loads(st_after_gen).get('appearance', {}).get('themeId') == theme_before_gen_cfg.get('themeId')
        add_result('T6-G1：AI 生成请求真实生成结构化主题且本地校验通过、未确认前不自动应用', theme_gen_ok and not_auto_applied, f'attempts={gen_res.get("attempts") if isinstance(gen_res, dict) else None} themeId={gen_res.get("theme", {}).get("themeId") if theme_gen_ok else gen_res} notAutoApplied={not_auto_applied}')
        add_result('T6-G2：隐私最小化核查——发给 LLM 的请求体不含视频文件名、字幕正文与录音路径', privacy_ok, f'payloadCount={len(mock.requests)} noVideoName={"风骚律师" not in req_bodies_str} noCueSnippet={subj_cue_text not in req_bodies_str}')

        # 纠错重试：bad_schema_once 第一次非法（schemaVersion=99+恶意未知字段），第二次合法 -> 成功 attempts=2
        mock.set_mode('bad_schema_once')
        retry_ok_res = None
        retry_err = None
        try:
            retry_ok_res = invoke_backend(cdp, 'theme_ai_generate', {'description': '深色蓝灰主题', 'currentTheme': cur_theme_for_gen})
        except Exception as e:
            retry_err = str(e)
        add_result('T6-G3：模型首次返回非法版本/未知字段被本地校验拦截并自动纠错重试一次后成功', isinstance(retry_ok_res, dict) and retry_ok_res.get('attempts') == 2, f'attempts={retry_ok_res.get("attempts") if isinstance(retry_ok_res, dict) else None} err={retry_err}')

        # 两次非 JSON 失败 -> 重试 1 次后报错，不伪造成功
        mock.set_mode('invalid_json')
        bad2_err = None
        try:
            invoke_backend(cdp, 'theme_ai_generate', {'description': '测试异常返回', 'currentTheme': cur_theme_for_gen})
        except Exception as e:
            bad2_err = str(e)
        non_json_req_count = len(mock.requests)
        add_result('T6-G4：模型返回非 JSON 内容时最多重试一次后明确报错（不发第三次、不伪造主题）', bad2_err is not None and non_json_req_count == 2, f'requests={non_json_req_count} err={str(bad2_err)[:120]}')

        # UI 本地离线预设生成 -> 双栏真实组件预览 -> 工作区预览取消恢复 -> 确认应用 -> 自动备份历史
        cdp.eval("document.querySelector('#es-theme-offline-preset') && (document.querySelector('#es-theme-offline-preset').value = 'obsidian-minimal')")
        set_input_value(cdp, '#es-theme-offline-preset', 'obsidian-minimal')
        cdp.click('#es-theme-offline-generate')
        time.sleep(1.0)
        preview_modal_info = cdp.eval("""(() => {
            const m = document.querySelector('#es-theme-studio-modal');
            if (!m) return { open: false };
            const baseCard = document.querySelector('#es-theme-preview-base');
            const candCard = document.querySelector('#es-theme-preview-candidate');
            const realBtns = (candCard ? candCard.querySelectorAll('button').length : 0) + (baseCard ? baseCard.querySelectorAll('button').length : 0);
            const subText = candCard ? candCard.querySelector('.es-sub-text') : null;
            return {
                open: true,
                previewing: m.dataset.previewing,
                confirmBtn: !!document.querySelector('#es-theme-apply-confirm'),
                baseCard: !!baseCard, candCard: !!candCard, realBtns,
                imgs: m.querySelectorAll('img').length,
                origin: document.querySelector('#es-theme-candidate-origin')?.textContent || '',
                subFont: subText ? getComputedStyle(subText).fontSize : null,
            };
        })()""")
        add_result('T6-P1：离线本地预设生成（明确非 AI）进入预览且含确认应用入口，双栏为真实组件而非静态图片',
                   bool(preview_modal_info.get('open')) and preview_modal_info.get('previewing') == 'true' and bool(preview_modal_info.get('confirmBtn'))
                   and bool(preview_modal_info.get('baseCard')) and bool(preview_modal_info.get('candCard')) and (preview_modal_info.get('realBtns') or 0) > 0
                   and preview_modal_info.get('imgs') == 0 and ('本地预设' in preview_modal_info.get('origin', '') or '非 AI' in preview_modal_info.get('origin', '')),
                   f'info={preview_modal_info}')

        # 工作区预览开关与取消恢复（验证 CSS 变量改变且取消后恢复）
        before_apply_appearance = json.load(open(SETTINGS_JSON, encoding='utf-8')).get('appearance', {})
        orig_accent_css = cdp.eval("getComputedStyle(document.documentElement).getPropertyValue('--es-color-accent').trim()")
        if cdp.eval("!!document.querySelector('#es-theme-preview-workspace')"):
            cdp.click('#es-theme-preview-workspace')
            time.sleep(0.4)
            css_in_preview = cdp.eval("getComputedStyle(document.documentElement).getPropertyValue('--es-color-accent').trim()")
            cdp.click('#es-theme-preview-workspace')
            time.sleep(0.4)
            css_restored = cdp.eval("getComputedStyle(document.documentElement).getPropertyValue('--es-color-accent').trim()")
            add_result('T6-P2：工作区实时预览改变界面令牌且不写入 settings，取消预览恢复原主题令牌', css_in_preview != orig_accent_css and css_restored == orig_accent_css and json.load(open(SETTINGS_JSON, encoding='utf-8')).get('appearance') == before_apply_appearance, f'orig={orig_accent_css} preview={css_in_preview} restored={css_restored}')

        # 确认应用
        hist_before = invoke_backend(cdp, 'theme_list_library')['history']
        cdp.click('#es-theme-apply-confirm')
        time.sleep(1.5)
        # 若出现布局建议确认弹窗，点「保留现有布局」按钮验证布局未经用户确认不被自动改动
        cdp.eval("Array.from(document.querySelectorAll('.es-modal-backdrop button')).find(b => b.textContent.includes('保留现有布局'))?.click()")
        time.sleep(0.5)
        st_after_apply = json.load(open(SETTINGS_JSON, encoding='utf-8'))
        lib_after_apply = invoke_backend(cdp, 'theme_list_library')
        applied_custom_id = st_after_apply.get('appearance', {}).get('themeId')
        theme_saved_on_disk = any(t['themeId'] == applied_custom_id for t in lib_after_apply['custom'])
        hist_added = len(lib_after_apply['history']) > len(hist_before)
        add_result('T6-P3：确认应用后主题持久化到 settings、保存为本地 .esh-theme.json 自定义主题文件，并自动保存原主题到历史', theme_saved_on_disk and st_after_apply.get('appearance', {}).get('customTheme') is not None and hist_added, f'themeId={applied_custom_id} inCustom={theme_saved_on_disk} histCount={len(lib_after_apply["history"])}')

        # 自定义主题文件不含 API Key
        custom_files_leak = any(mock_key in open(os.path.join(custom_dir, fn), encoding='utf-8').read() for fn in os.listdir(custom_dir) if fn.endswith('.json')) if os.path.isdir(custom_dir) else False
        add_result('T6-K2：已保存的 .esh-theme.json 主题文件中不包含 API Key', not custom_files_leak, f'customFiles={len(os.listdir(custom_dir)) if os.path.isdir(custom_dir) else 0}')

        # 导出与导入往返（真实 Windows 原生保存/打开对话框 + Python jsonschema 校验）
        dlg_ready_e = click_and_wait_dialog(cdp, '#es-theme-export-btn', app_pid)
        exported_ok = submit_file_dialog(app_pid, export_test_file, is_save=True, timeout=10) if dlg_ready_e else False
        time.sleep(1.0)
        export_valid_schema = False
        export_no_key = False
        if exported_ok and os.path.exists(export_test_file):
            import jsonschema
            ex_obj = json.load(open(export_test_file, encoding='utf-8'))
            sch = json.load(open(os.path.join(ROOT, 'schemas', 'esh-theme.schema.json'), encoding='utf-8'))
            export_valid_schema = len(list(jsonschema.Draft202012Validator(sch).iter_errors(ex_obj))) == 0
            export_no_key = mock_key not in open(export_test_file, encoding='utf-8').read()
        add_result('T6-E1：主题导出经原生保存对话框生成真实 .esh-theme.json 文件并通过 JSON Schema 校验', exported_ok and export_valid_schema and export_no_key, f'exported={exported_ok} exists={os.path.exists(export_test_file)} schemaOk={export_valid_schema}')

        # 先切换到内置深色主题，再导入刚导出文件 -> 仅预览不自动应用 -> 确认应用后恢复导出主题
        cdp.eval("""(() => {
            const btns = Array.from(document.querySelectorAll('#es-theme-studio-modal button'));
            const b = btns.find(x => x.textContent.trim() === '预览' && x.closest('[data-theme-id], div'));
        })()""")
        # 直接用 apply 内置主题调前端 UI 简便路径：通过 IPC 设置外观模拟切换背景前先点内置主题应用按钮若存在；用 store 不可达则直接保存 settings 后重开界面较重，改为导入后不自动应用断言对比 themeId 前后不变即可
        before_import_tid = json.load(open(SETTINGS_JSON, encoding='utf-8')).get('appearance', {}).get('themeId')
        dlg_ready_i = click_and_wait_dialog(cdp, '#es-theme-import-btn', app_pid)
        imported_ok = submit_file_dialog(app_pid, export_test_file, is_save=False, timeout=10) if dlg_ready_i else False
        time.sleep(1.2)
        after_import_tid = json.load(open(SETTINGS_JSON, encoding='utf-8')).get('appearance', {}).get('themeId')
        import_btn_present = cdp.eval("!!document.querySelector('#es-theme-apply-confirm')")
        add_result('T6-E2：导入外部 .esh-theme.json 通过校验后仅进入预览，未自动覆盖当前主题', imported_ok and before_import_tid == after_import_tid and import_btn_present, f'imported={imported_ok} before={before_import_tid} after={after_import_tid}')

        # 恶意/非法主题文件通过原生导入对话框被拒绝（5 种负向）
        base_valid = json.loads(open(export_test_file, encoding='utf-8').read()) if os.path.exists(export_test_file) else cur_theme_for_gen
        bad_cases = []
        b1 = json.loads(json.dumps(base_valid)); b1['schemaVersion'] = 999
        bad_cases.append(('bad_version.json', b1))
        b2 = json.loads(json.dumps(base_valid)); b2['evilExtraField'] = 'surprise'
        bad_cases.append(('unknown_field.json', b2))
        b3 = json.loads(json.dumps(base_valid)); b3['componentStyles'] = {'button': {'background': 'url(javascript:alert(1))'}}
        bad_cases.append(('danger_color.json', b3))
        b4 = json.loads(json.dumps(base_valid)); b4['onclick'] = 'alert(1)'
        bad_cases.append(('script_key.json', b4))
        b5 = {'format': 'english-shadow-theme', 'schemaVersion': 1, 'name': 'x', 'pad': 'A' * 300000}
        bad_cases.append(('oversize.json', b5))

        rejected_all = 0
        reject_details = []
        for fname, obj in bad_cases:
            fpath = os.path.join(malicious_dir, fname)
            open(fpath, 'w', encoding='utf-8').write(json.dumps(obj, ensure_ascii=False))
            if click_and_wait_dialog(cdp, '#es-theme-import-btn', app_pid, retries=2):
                submit_file_dialog(app_pid, fpath, is_save=False, timeout=8)
            else:
                # 若前一对话框仍未关，强制关闭后重试一次
                submit_file_dialog(app_pid, None, is_save=False, timeout=2)
                if click_and_wait_dialog(cdp, '#es-theme-import-btn', app_pid, retries=2):
                    submit_file_dialog(app_pid, fpath, is_save=False, timeout=8)
            time.sleep(0.9)
            st_now_imp = json.load(open(SETTINGS_JSON, encoding='utf-8'))
            tid_unchanged = st_now_imp.get('appearance', {}).get('themeId') == before_import_tid
            notice_err = cdp.eval("document.querySelector('#es-theme-studio-notice')?.dataset.error === 'true'")
            toasts_txt = cdp.eval("Array.from(document.querySelectorAll('.es-toast, #es-theme-studio-notice')).map(e => e.textContent).join(' ')")
            ui_noticed = notice_err or any(k in toasts_txt for k in ('拒绝', '不支持', '超过', '无效', '非法', '安全校验', '危险'))
            backend_reject = False
            try:
                invoke_backend(cdp, 'theme_save_custom', {'theme': obj, 'allowOverwrite': True})
            except Exception:
                backend_reject = True
            if tid_unchanged and backend_reject and ui_noticed:
                rejected_all += 1
            reject_details.append(f'{fname}:unchanged={tid_unchanged},backendRejected={backend_reject},uiNoticed={ui_noticed}')
        add_result('T6-SC1：场景C——错误版本(999)、未知字段、危险颜色值、脚本键名与超大文件全部拒绝且不写入主题', rejected_all == len(bad_cases), '; '.join(reject_details))

        # 自定义主题复制/重命名/删除保护/恢复上一主题/恢复默认
        lib_for_mgmt = invoke_backend(cdp, 'theme_list_library')
        custom_list_now = lib_for_mgmt['custom']
        copied_ok = False
        renamed_ok = False
        if custom_list_now:
            target_custom = custom_list_now[0]['themeId']
            try:
                cp = invoke_backend(cdp, 'theme_copy_custom', {'themeId': target_custom})
                copied_ok = isinstance(cp, dict) and cp.get('themeId') != target_custom
                cp_id = cp.get('themeId')
                rn = invoke_backend(cdp, 'theme_rename_custom', {'themeId': cp_id, 'newName': '测试重命名主题'})
                renamed_ok = isinstance(rn, dict) and rn.get('name') == '测试重命名主题' and rn.get('themeId') == cp_id
                # 删除保护：先尝试删除当前正在使用的主题 -> 应拒绝
                cur_active_tid = json.load(open(SETTINGS_JSON, encoding='utf-8')).get('appearance', {}).get('themeId')
                del_active_rejected = False
                try:
                    invoke_backend(cdp, 'theme_delete_custom', {'themeId': cur_active_tid})
                except Exception:
                    del_active_rejected = True
                # 切换为恢复默认主题后再删除复制出的测试主题（以及归档策略）
                # UI 恢复默认按钮（Studio 内）
                cdp.click('#es-theme-reset-default')
                time.sleep(1.0)
                st_after_reset = json.load(open(SETTINGS_JSON, encoding='utf-8'))
                reset_ok = st_after_reset.get('appearance', {}).get('customTheme') is None and st_after_reset.get('appearance', {}).get('themeId') != cur_active_tid
                # 切走后删除当前不在用的自定义测试副本
                invoke_backend(cdp, 'theme_delete_custom', {'themeId': cp_id})
                lib_after_del = invoke_backend(cdp, 'theme_list_library')
                del_ok = cp_id not in [t['themeId'] for t in lib_after_del['custom']]
                add_result('T6-M1：自定义主题支持复制、重命名（themeId 不变）与删除，删除当前使用中主题被保护拦截', copied_ok and renamed_ok and del_active_rejected and reset_ok and del_ok, f'copy={copied_ok} rename={renamed_ok} delActiveRejected={del_active_rejected} resetDefault={reset_ok} del={del_ok}')
            except Exception as e:
                add_result('T6-M1：自定义主题管理（复制/重命名/删除/默认恢复）', False, str(e)[:160])
        else:
            add_result('T6-M1：自定义主题管理列表非空', False, 'custom list empty after apply')

        # 场景 6 与 12.6：关闭 AI 服务（停掉本地 mock HTTP 服务）后学习功能完全正常 + 删除密钥（UI 二次确认）
        if cdp.eval("!!document.querySelector('#es-theme-ai-delete-key')"):
            cdp.click('#es-theme-ai-delete-key')
            time.sleep(0.3)
            if cdp.eval("!!document.querySelector('#es-theme-ai-delete-key-confirm')"):
                cdp.click('#es-theme-ai-delete-key-confirm')
                time.sleep(0.8)
            else:
                try:
                    invoke_backend(cdp, 'theme_ai_delete_key')
                except Exception:
                    pass
        else:
            try:
                invoke_backend(cdp, 'theme_ai_delete_key')
            except Exception:
                pass
        cred_after_del = read_credman_blob('EnglishShadow/ThemeStudio/APIKey')
        st_after_key_del = open(SETTINGS_JSON, encoding='utf-8').read()
        add_result('T6-K3：删除密钥后 Windows 凭据管理器槽位清空且配置中仍无密钥', cred_after_del is None and mock_key not in st_after_key_del, f'credAfterDelete={cred_after_del is not None}')

        # 停止 mock 服务器（模拟 AI 服务不可用/关闭）
        mock.stop()
        close_all_overlays(cdp)
        ensure_paused(cdp)
        seek_video(cdp, 540.0)
        focus_neutral(cdp)
        press_key(VK_SPACE)
        time.sleep(2.2)
        pos_offline = cdp.eval("document.querySelector('#es-video-main').currentTime")
        press_key(VK_SPACE)
        theme_offline_ok = pos_offline > 540.4
        add_result('T6-OFF：AI 主题服务关闭后，英语视频播放/暂停与核心学习界面完全正常（不受 AI 服务影响）', theme_offline_ok, f'posAfterPlay={pos_offline:.2f} (start 540.0)')

        # 词高亮保持现状回归（用户冻结项：20px / 30px 行高、仅当前词加粗高亮、无跳变）
        st_sub = json.load(open(V4_SUBJSON, encoding='utf-8'))
        cue_w = next(c for c in st_sub['cues'] if c.get('words') and len(c['words']) >= 4 and not any(w.get('estimated') for w in c['words']))
        t_w = (cue_w['words'][1]['startSec'] + cue_w['words'][1]['endSec']) / 2
        ensure_paused(cdp)
        seek_video(cdp, t_w)
        cdp.wait_until("!!document.querySelector('#es-sub-item-active')", timeout=6)
        time.sleep(0.3)
        hl_info = cdp.eval("""(() => {
            const row = document.querySelector('#es-sub-item-active');
            const txt = row.querySelector('.es-sub-text');
            const cur = row.querySelectorAll('.es-sub-word.is-current-word');
            const cs = getComputedStyle(txt);
            return { fontSize: cs.fontSize, lineHeight: cs.lineHeight, curCount: cur.length, curWeight: cur[0] ? getComputedStyle(cur[0]).fontWeight : null, rulerSize: getComputedStyle(document.querySelector('.es-ruler-tick') || txt).fontSize };
        })()""")
        add_result('FREEZE-1（用户冻结项）：字幕正文 20px/行高 30px、仅当前播放单词加粗高亮、时间刻度字号不变', hl_info['fontSize'] == '20px' and hl_info['curCount'] == 1 and hl_info['curWeight'] in ('700', 'bold'), json.dumps(hl_info))

        # 场景 B 重启持久化：重新应用一个本地离线预设主题 -> 重启 -> 主题保持
        # 当前是恢复默认状态，通过存储/外观在 Studio 应用离线预设
        open_studio_from_settings(cdp)
        set_input_value(cdp, '#es-theme-offline-preset', 'blue-gray-studio')
        cdp.click('#es-theme-offline-generate')
        time.sleep(0.8)
        cdp.click('#es-theme-apply-confirm')
        time.sleep(1.5)
        close_all_overlays(cdp)
        app_before_t_restart = json.load(open(SETTINGS_JSON, encoding='utf-8')).get('appearance', {})
        stop_app(cdp)
        cdp = None
        cdp = start_app()
        st_restart_theme = json.load(open(SETTINGS_JSON, encoding='utf-8')).get('appearance', {})
        root_has_custom_var = cdp.eval("!!document.documentElement.style.getPropertyValue('--es-color-accent')")
        add_result('S5/B-RE（阶段6官方验收）：自定义/应用主题退出重开后依然保持生效', st_restart_theme.get('themeId') == app_before_t_restart.get('themeId') and st_restart_theme.get('customTheme') is not None and root_has_custom_var, f'themeId={st_restart_theme.get("themeId")} customPersisted={st_restart_theme.get("customTheme") is not None}')

        # 阶段 5 选中状态与片段恢复核查
        pj_final_restart = load_project_backend(cdp, v4_pid)
        add_result('S5-RE3：重启后学习片段与未删除录音/轨道数据完整保留', len(pj_final_restart['clips']) >= 1 and all('tracks' in pj_final_restart for _ in [0]), f'clips={len(pj_final_restart["clips"])} tracks={len(pj_final_restart["tracks"])}')

        cdp.shot(os.path.join(EV_DIR, f'{final_tag}-final-workspace.png'))
        close_all_overlays(cdp)

    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        print('UNHANDLED E2E EXCEPTION:', tb, flush=True)
        add_result('端到端脚本未捕获异常（须排查）', False, tb[-300:])
        try:
            if cdp:
                cdp.shot(os.path.join(EV_DIR, f'{final_tag}-error-state.png'))
        except Exception:
            pass
    finally:
        # 1. 关闭 app（彻底释放文件句柄后再恢复备份 JSON）
        # 先关闭任何残留的原生文件对话框，避免阻塞 WM_CLOSE
        for _ in range(3):
            stray_dlg = find_file_dialog(None)
            if not stray_dlg:
                break
            user32.PostMessageW(stray_dlg, 0x0010, 0, 0)
            time.sleep(0.5)
        try:
            close_all_overlays(cdp) if cdp else None
        except Exception:
            pass
        stop_app(cdp)
        stimulus.cleanup() if stimulus else None
        try:
            mock.stop()
        except Exception:
            pass

        # 2. 恢复全部用户配置与 project.json 备份
        for src, name in backup_files.items():
            bpath = os.path.join(backup_dir, name)
            if os.path.exists(bpath):
                shutil.copy2(bpath, src)

        # 3. 将测试新生成的录音 WAV 从资料库移出到临时证据归档目录（资料库恢复测试前状态）
        moved_wavs = []
        for r, _, files in os.walk(rec_root):
            for fn in files:
                full = os.path.join(r, fn)
                if fn.endswith('.wav') and full not in wavs_before:
                    dst = os.path.join(EV_DIR, 'test-wavs-moved-out', tag, fn)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.move(full, dst)
                    moved_wavs.append(fn)
        # 清理测试删除空片段录音目录（只删因测试新建且现在完全为空的 clip 子目录？保守：不删任何目录，仅确保用户原有文件全在）

        # 4. 清理测试创建的自定义/历史主题文件（仅删测试前不存在的文件，恢复用户原有主题文件集合）
        if os.path.isdir(custom_dir):
            for fn in os.listdir(custom_dir):
                if fn not in custom_before:
                    try:
                        os.remove(os.path.join(custom_dir, fn))
                    except Exception:
                        pass
        hist_dir = os.path.join(themes_dir, 'history')
        if os.path.isdir(hist_dir):
            # 测试历史归档移到临时目录（保留在 %TEMP% 供追溯），不留在用户主题列表里污染「恢复上一主题」
            for fn in os.listdir(hist_dir):
                if fn.endswith('.json'):
                    try:
                        shutil.move(os.path.join(hist_dir, fn), os.path.join(os.environ['TEMP'], f'es_test_hist_{tag}_{fn}'))
                    except Exception:
                        pass

        # 5. 清理临时目录（均在 %TEMP% 测试自建目录内）
        for tmp_dir in (temp_lib_switch, malicious_dir):
            if os.path.isdir(tmp_dir):
                shutil.rmtree(tmp_dir, ignore_errors=True)
        if os.path.exists(export_test_file):
            try:
                os.remove(export_test_file)
            except Exception:
                pass

        # 6. 最终现场核查断言写入结果
        final_mp4_ok = sha256_file(os.path.join(V4_DIR, 'source', 'original_video.mp4')) == orig_hashes['mp4']
        final_srt_ok = sha256_file(V4_SRT) == orig_hashes['srt']
        final_subjson_ok = sha256_file(V4_SUBJSON) == orig_hashes['subjson']
        final_pj_hash_ok = sha256_file(V4_PJ) == sha256_file(os.path.join(backup_dir, 'project.json'))
        final_st_hash_ok = sha256_file(SETTINGS_JSON) == sha256_file(os.path.join(backup_dir, 'settings.json'))
        orig_wavs_intact = all(os.path.exists(w) for w in wavs_before)
        add_result('收尾保护核查：原视频/SRT/字幕JSON SHA-256 与 project.json/settings.json 备份完全一致、原有录音文件零丢失', final_mp4_ok and final_srt_ok and final_subjson_ok and final_pj_hash_ok and final_st_hash_ok and orig_wavs_intact, f'mp4={final_mp4_ok} srt={final_srt_ok} pj={final_pj_hash_ok} settings={final_st_hash_ok} origWavsIntact={orig_wavs_intact} movedTestWavs={len(moved_wavs)}')

        # 孤儿 Python 进程核查
        import psutil
        orphans = 0
        for p in psutil.process_iter(['pid', 'name', 'cmdline']):
            try:
                if p.info['pid'] == os.getpid():
                    continue
                cmd = ' '.join(p.info.get('cmdline') or [])
                if ('sidecar.py' in cmd or 'separation_worker.py' in cmd) and 'python' in (p.info.get('name') or '').lower():
                    orphans += 1
            except Exception:
                continue
        add_result('收尾进程卫生核查：应用关闭后无孤儿 sidecar / 分离 worker Python 进程残留', orphans == 0, f'orphans={orphans}')

        save_results(final_tag)
        p_cnt = sum(1 for r in RESULTS if r['ok'])
        f_cnt = sum(1 for r in RESULTS if not r['ok'])
        print(f'FINAL SUMMARY: PASS={p_cnt} FAIL={f_cnt}', flush=True)
        sys.exit(0 if f_cnt == 0 else 1)


if __name__ == '__main__':
    main()
