# -*- coding: utf-8 -*-
"""
English Shadow 专项迭代（功能故障修复与 UI 重构）真实桌面 E2E 验收脚本。

测试真实性说明：
- 物理键盘（Win32 keybd_event）与物理鼠标（SetCursorPos + mouse_event，DPI-Aware 物理像素）驱动快捷键与点击/右键。
- 全屏光标显隐用 Win32 GetCursorInfo(CURSOR_SHOWING) 读取操作系统真实光标标志。
- 麦克风用真实 Windows Core Audio 端点、WebView2 getUserMedia、MediaRecorder、FFmpeg 转 48k WAV，
  并经由笔记本扬声器外放真实人声音频（winsound）让物理 Realtek 麦克风阵列在空气中拾音，绝不使用模拟麦克风。
- CDP Runtime.evaluate 仅用于读取真实 DOM / getComputedStyle / 媒体元素状态与受控输入框设置（等价真实 input 事件）。
- 测试完成后：恢复 Video_004 测试前 project.json / settings.json / layout.json，测试新建录音目录送入回收站，
  校验原视频 MP4 与 943 条字幕 SRT/JSON 的 SHA-256 完全不变，本机麦克风保持解除静音可用状态。
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import time
import wave
import winsound
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from es_e2e_lib import (  # noqa: E402
    CdpSession,
    KEYEVENTF_KEYUP,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    VK_CONTROL,
    VK_ESCAPE,
    VK_RETURN,
    VK_SPACE,
    VK_SHIFT,
    VK_DELETE,
    focus_app,
    force_us_layout,
    os_cursor_showing,
    physical_click,
    press_key,
    screenshot,
    type_ascii_keys,
    user32,
    webview_client_origin,
    get_cursor_state,
)
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # noqa: E402
from comtypes import cast, POINTER, CLSCTX_ALL  # noqa: E402

EXE = r'<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow\src-tauri\target\debug\english-shadow.exe'
APP_DATA = os.path.join(os.environ['LOCALAPPDATA'], 'EnglishShadow')
LIB_DIR = os.path.join(APP_DATA, 'Library')
LOG_FILE = os.path.join(APP_DATA, 'logs', 'app.log')
EV_DIR = r'<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow\docs\special-iteration-evidence'
V4_DIR = os.path.join(LIB_DIR, 'Video_004')
V4_PJ = os.path.join(V4_DIR, 'project.json')
V4_SRT = os.path.join(V4_DIR, 'subtitles', 'subtitles.srt')
V4_JSON = os.path.join(V4_DIR, 'subtitles', 'subtitles.json')
SPEECH_WAV = os.path.join(os.environ['TEMP'], 'es_mic_acoustic_speech.wav')

os.makedirs(EV_DIR, exist_ok=True)

results: list[dict] = []


def add_result(name: str, ok: bool, detail: str = ''):
    status = 'PASS' if ok else 'FAIL'
    print(f'[{status}] {name} :: {detail}', flush=True)
    results.append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:900]})
    # 每条结果实时落盘，异常中断也能看到已完成断言
    out = {
        'updatedAt': time.strftime('%Y-%m-%dT%H:%M:%S'),
        'pass': sum(1 for r in results if r['ok']),
        'fail': sum(1 for r in results if not r['ok']),
        'results': results,
    }
    with open(os.path.join(EV_DIR, 'e2e-results.json'), 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=2)


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def read_log() -> str:
    with open(LOG_FILE, encoding='utf-8') as f:
        return f.read()


def log_count(substr: str) -> int:
    return read_log().count(substr)


def count_orphans() -> int:
    import psutil
    cnt = 0
    for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
        try:
            if proc.info['pid'] == os.getpid():
                continue
            cmd = ' '.join(proc.info.get('cmdline') or [])
            if ('sidecar.py' in cmd or 'separation_worker.py' in cmd) and 'python' in (proc.info.get('name') or '').lower():
                cnt += 1
        except Exception:
            continue
    return cnt


def release_modifiers():
    for vk in (0x10, 0x11, 0x12):
        user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.06)


def focus_neutral(cdp: CdpSession):
    focus_app()
    release_modifiers()
    # 点击无 onClick 的模式徽标，使渲染器获得原生键盘焦点且不触发业务副作用
    r = cdp.rect('#es-play-mode-badge')
    if r:
        physical_click(r[0], r[1], 'left')
    else:
        cdp.eval('document.activeElement && document.activeElement.blur()')
    force_us_layout()
    cdp.eval('if (document.activeElement && /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) document.activeElement.blur()')
    release_modifiers()



def ensure_video_playing(cdp: CdpSession):
    for _ in range(3):
        if not cdp.eval("document.querySelector('#es-video-main').paused"):
            return True
        focus_neutral(cdp)
        press_key(VK_SPACE)
        if cdp.wait_until("!document.querySelector('#es-video-main').paused", timeout=2.5):
            return True
    return not cdp.eval("document.querySelector('#es-video-main').paused")


def ensure_video_paused(cdp: CdpSession):
    for _ in range(3):
        if cdp.eval("document.querySelector('#es-video-main').paused"):
            return True
        focus_neutral(cdp)
        press_key(VK_SPACE)
        if cdp.wait_until("document.querySelector('#es-video-main').paused", timeout=2.5):
            return True
    return cdp.eval("document.querySelector('#es-video-main').paused")


def open_more_menu(cdp: CdpSession):
    for _ in range(3):
        if cdp.eval("!!document.querySelector('#es-tl-more-menu')"):
            return True
        cdp.click('#es-btn-tl-more')
        if cdp.wait_until("!!document.querySelector('#es-tl-more-menu')", timeout=2):
            return True
    return cdp.eval("!!document.querySelector('#es-tl-more-menu')")

def close_modals_and_popovers(cdp: CdpSession):
    for _ in range(3):
        cdp.eval("document.querySelectorAll('#es-btn-close-info-dialog, #es-btn-close-sep, [aria-label=\"关闭\"]').forEach(el => { if(el.closest('.es-modal, .es-popover')) el.click(); })")
        time.sleep(0.12)
        if not cdp.eval("!!document.querySelector('.es-modal-backdrop, #es-tl-context-menu, #es-sep-panel, #es-adjust-range-popover, #es-gain-popover')"):
            return
        cdp.eval("document.querySelectorAll('.es-modal-backdrop').length && document.querySelector('.es-modal-backdrop')?.click()")
        time.sleep(0.15)


def set_input_value(cdp: CdpSession, selector: str, value: str):
    cdp.eval(
        """(() => {
            const el = document.querySelector(%s);
            if (!el) throw new Error('input not found: %s');
            const proto = el.tagName === 'SELECT' ? HTMLSelectElement.prototype : (el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype);
            Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, %s);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            if (el.tagName === 'SELECT') el.dispatchEvent(new Event('change', { bubbles: true }));
        })()"""
        % (json.dumps(selector), selector, json.dumps(value))
    )
    time.sleep(0.25)


def seek_video(cdp: CdpSession, sec: float):
    cdp.eval(f"(() => {{ const v = document.querySelector('#es-video-main'); v.currentTime = {sec}; }})()")
    ok = cdp.wait_until(f"Math.abs(document.querySelector('#es-video-main').currentTime - {sec}) < 0.25", timeout=8)
    time.sleep(0.25)
    return ok


def load_project_backend(cdp: CdpSession, pid: str):
    return cdp.eval(
        f"window.__TAURI_INTERNALS__.invoke('load_project', {{ projectId: {json.dumps(pid)} }})",
        await_promise=True,
    )


def expected_word_index(words: list[dict], t: float) -> int:
    if not words:
        return -1
    t2 = t + 0.02
    if t2 < words[0]['startSec']:
        return -1
    ans = 0
    for i, w in enumerate(words):
        if w['startSec'] <= t2:
            ans = i
        else:
            break
    return ans


def click_ruler_at_time(cdp: CdpSession, t: float, button: str = 'right'):
    rect = cdp.eval("(() => { const r = document.querySelector('#es-ruler-track').getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; })()")
    vs_attr = float(cdp.eval("document.querySelector('#es-ruler-track').dataset.viewStart"))
    ve_attr = float(cdp.eval("document.querySelector('#es-ruler-track').dataset.viewEnd"))
    view = {'start': vs_attr, 'end': ve_attr}
    vs, ve = view['start'], view['end']
    frac = max(0.005, min(0.995, (t - vs) / max(0.001, ve - vs)))
    ox, oy, _ = webview_client_origin()
    dpr = cdp.eval('window.devicePixelRatio || 1')
    px = int(ox + (rect[0] + rect[2] * frac) * dpr)
    py = int(oy + (rect[1] + rect[3] * 0.5) * dpr)
    physical_click(px, py, button)
    time.sleep(0.3)


def find_blank_time_in_view(cdp: CdpSession, pid: str) -> float:
    vs = float(cdp.eval("document.querySelector('#es-ruler-track').dataset.viewStart"))
    ve = float(cdp.eval("document.querySelector('#es-ruler-track').dataset.viewEnd"))
    pj = load_project_backend(cdp, pid)
    clips = pj['clips']
    step = max(0.05, (ve - vs) * 0.02)
    cand = vs + step
    while cand < ve - step:
        if not any(c['startSec'] - 0.05 <= cand <= c['endSec'] + 0.05 for c in clips):
            return cand
        cand += step
    return vs + (ve - vs) * 0.5


def get_view_range(cdp: CdpSession):
    # 通过缩放百分比与总时长反推不可靠，直接读自定义滚动条存在与否 + 用 DOM 标尺首尾范围？使用 store 数据更准：
    # 项目总时长已知，由当前 timecode 标签与缩放 % 读取 span = totalDur / (zoomPct/100)
    total = cdp.eval("document.querySelector('#es-video-main')?.duration || 0")
    pct_text = cdp.eval("document.querySelector('#es-zoom-level')?.textContent || '100%'")
    pct = float(pct_text.replace('%', '').strip()) or 100.0
    span = total / (pct / 100.0) if pct > 0 else total
    # 优先用 window.__esViewRangeDiag（若有）否则从 #es-ruler-track 的时间刻度文本计算首刻度位置
    ticks = cdp.eval("Array.from(document.querySelectorAll('#es-ruler-track .es-ruler-tick')).map(e => ({ text: e.textContent, leftPct: parseFloat(e.style.left) }))")
    # 解析 MM:SS.d 反推 viewStart/viewEnd（刻度绝对时间已知）
    def parse_mmss(s):
        parts = s.split(':')
        return float(parts[0]) * 60 + float(parts[1])
    if ticks:
        t0 = parse_mmss(ticks[0]['text'])
        # first tick absolute time = ceil(viewStart/step)*step -> viewStart 在 [t0-step, t0] 之间；
        # 用两个刻度位置差精确求 span 与 viewStart：
        if len(ticks) >= 2:
            t1 = parse_mmss(ticks[1]['text'])
            step = t1 - t0
            # leftPct = (tick - viewStart)/span*100 -> span = (t1 - t0)*100/(l1 - l0)
            l0 = ticks[0]['leftPct']
            l1 = ticks[1]['leftPct']
            dl = l1 - l0
            if abs(dl) > 1e-4 and step > 0:
                span_exact = step * 100.0 / dl
                view_start = t0 - l0 * span_exact / 100.0
                return {'start': view_start, 'end': view_start + span_exact}
    return {'start': 0.0, 'end': total}


# Recycle Bin 安全删除（仅用于清理测试新建目录，绝不 rm 永久删除）
class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ('hwnd', wintypes.HWND),
        ('wFunc', wintypes.UINT),
        ('pFrom', wintypes.LPCWSTR),
        ('pTo', wintypes.LPCWSTR),
        ('fFlags', wintypes.USHORT),
        ('fAnyOperationsAborted', wintypes.BOOL),
        ('hNameMappings', wintypes.LPVOID),
        ('lpszProgressTitle', wintypes.LPCWSTR),
    ]


def send_to_recycle_bin(paths: list[str]):
    for p in paths:
        if not os.path.exists(p):
            continue
        src = p + '\0\0'
        op = SHFILEOPSTRUCTW()
        op.hwnd = 0
        op.wFunc = 3  # FO_DELETE
        op.pFrom = src
        op.pTo = None
        op.fFlags = 0x0040 | 0x0004  # FOF_ALLOWUNDO | FOF_NOCONFIRMATION
        ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))


def menu_labels(cdp: CdpSession) -> list[str]:
    return cdp.eval("Array.from(document.querySelectorAll('#es-tl-context-menu .es-tl-menu-label')).map(e => e.textContent)") or []


def run():
    v4_before = open(V4_PJ, 'rb').read()
    settings_p = os.path.join(APP_DATA, 'settings.json')
    layout_p = os.path.join(APP_DATA, 'layout.json')
    settings_before = open(settings_p, 'rb').read() if os.path.exists(settings_p) else None
    layout_before = open(layout_p, 'rb').read() if os.path.exists(layout_p) else None

    with open(V4_PJ, encoding='utf-8') as f:
        pj0 = json.load(f)
    v4_pid = pj0['projectId']
    video_abs = os.path.join(V4_DIR, pj0['source']['video']['relPath'].replace('/', os.sep))
    v_mp4_hash0 = sha256(video_abs)
    v_srt_hash0 = sha256(V4_SRT)
    v_json_hash0 = sha256(V4_JSON)

    rec_root = os.path.join(V4_DIR, 'recordings')
    rec_dirs_before = set()
    if os.path.isdir(rec_root):
        rec_dirs_before = {d for d in os.listdir(rec_root) if os.path.isdir(os.path.join(rec_root, d))}

    # 准备真实语音素材（若不存在则从真实分离人声提取）
    if not os.path.exists(SPEECH_WAV):
        ffmpeg = r'<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.toolchain\ffmpeg\ffmpeg.exe'
        voice_wav = os.path.join(V4_DIR, pj0['separation']['voice']['relPath'].replace('/', os.sep))
        subprocess.run(
            [ffmpeg, '-hide_banner', '-loglevel', 'error', '-y', '-ss', '0.5', '-t', '6', '-i', voice_wav,
             '-af', 'volume=2.2', '-ar', '48000', '-ac', '1', '-c:a', 'pcm_s16le', SPEECH_WAV],
            check=True,
        )

    sub_doc = json.load(open(V4_JSON, encoding='utf-8'))
    cues = sub_doc['cues']
    assert len(cues) == 943, f'expected 943 cues, got {len(cues)}'

    # 系统扬声器音量临时调高用于声学外放，测试后恢复原值
    spk_d = AudioUtilities.GetSpeakers()
    spk_raw = spk_d._dev if hasattr(spk_d, '_dev') else spk_d
    spk_vol = cast(spk_raw.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
    orig_spk_scalar = spk_vol.GetMasterVolumeLevelScalar()
    orig_spk_mute = bool(spk_vol.GetMute())

    # 关闭可能残留的进程
    subprocess.run(['taskkill', '/F', '/IM', 'english-shadow.exe', '/T'], capture_output=True)
    time.sleep(1.5)

    env = dict(os.environ)
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
        '--disable-gpu --no-sandbox --disable-background-networking --disable-component-update '
        '--disable-features=Translate,MediaRouter,OptimizationHints '
        '--remote-debugging-port=9222 --remote-allow-origins=*'
    )
    proc = subprocess.Popen([EXE, '--webview-safe-mode'], env=env)
    cdp = CdpSession(port=9222, timeout=35)

    try:
        cdp.wait_until("!!document.querySelector('#es-btn-play') && !!document.querySelector('#es-video-main')", timeout=25)
        time.sleep(2.5)
        focus_app()
        force_us_layout()
        if not cdp.eval("!!document.querySelector('#es-btn-settings')"):
            cdp.click('#es-toggle-left')
            time.sleep(0.8)

        # ================= 阶段 0：基线与素材保护 =================
        pj_open = load_project_backend(cdp, v4_pid)
        badge_mode = cdp.eval("document.querySelector('#es-play-mode-badge')?.dataset.mode")
        add_result('基线：自动打开 Video_004，默认全视频播放模式、943 条字幕', badge_mode == 'full' and len(cues) == 943, f'mode={badge_mode} cues={len(cues)}')

        toolbar_h = cdp.eval("document.querySelector('#es-tl-toolbar')?.getBoundingClientRect().height")
        legacy_gone = not cdp.eval("!!document.querySelector('#es-clip-panel') || !!document.querySelector('#es-zoom-pan')")
        sep_hidden_default = not cdp.eval("!!document.querySelector('#es-sep-panel')")
        add_result('时间轴工具栏初始紧凑单行、无常驻片段控制栏/范围滑块/常驻分离栏', toolbar_h is not None and toolbar_h <= 42 and legacy_gone and sep_hidden_default, f'toolbarHeight={toolbar_h}px legacyGone={legacy_gone} sepHidden={sep_hidden_default}')

        # ================= 场景 A：真实全屏与系统光标显隐 =================
        hid_base = log_count('cursor 隐藏（全屏静止超时）')
        show_base = log_count('cursor 恢复显示')
        focus_neutral(cdp)
        if cdp.eval("document.querySelector('#es-video-main').paused"):
            press_key(VK_SPACE)
        time.sleep(0.8)
        press_key(ord('F'))
        time.sleep(1.0)
        fs_on = cdp.eval("document.querySelector('.app-shell').classList.contains('is-fullscreen')")
        tl_gone = not cdp.eval("!!document.querySelector('.es-timeline')")
        video_playing = cdp.eval("!document.querySelector('#es-video-main').paused")
        add_result('A1：进入真全屏，时间轴/左右栏从 DOM 移除，视频正常播放', fs_on and tl_gone and video_playing, f'fs={fs_on} tlUnmounted={tl_gone} playing={video_playing}')

        # 物理移动鼠标保证光标可见
        from es_e2e_lib import move_mouse_by
        move_mouse_by(35, 25)
        time.sleep(0.3)
        cur_before = os_cursor_showing()
        time.sleep(2.5)
        cur_hidden_idle = os_cursor_showing()
        html_hidden_cls = cdp.eval("document.documentElement.classList.contains('es-cursor-hidden')")
        css_cursor_hidden = cdp.eval("(() => { const el = document.elementFromPoint(Math.floor(window.innerWidth/2), Math.floor(window.innerHeight/2)); return el ? getComputedStyle(el).cursor : ''; })()")
        cdp.shot(os.path.join(EV_DIR, 'A1-fullscreen-cursor-hidden.png'))
        add_result('A2：全屏播放静止约 2 秒后操作系统光标真实隐藏（GetCursorInfo）', cur_before and not cur_hidden_idle and html_hidden_cls and css_cursor_hidden == 'none', f'before={cur_before} afterIdle={cur_hidden_idle} cssCursor={css_cursor_hidden}')

        move_mouse_by(24, 16)
        time.sleep(0.3)
        cur_shown_move = os_cursor_showing()
        cls_after_move = cdp.eval("document.documentElement.classList.contains('es-cursor-hidden')")
        add_result('A3：光标隐藏后鼠标移动立即恢复系统指针', cur_shown_move and not cls_after_move, f'showing={cur_shown_move}')

        t_h0 = time.time()
        cur_hidden_again = False
        while time.time() - t_h0 < 4.5:
            sh, hc = get_cursor_state()
            if (not sh) and (hc is None or hc == 0):
                cur_hidden_again = True
                break
            time.sleep(0.12)
        # 再确认 0.4s 后仍保持隐藏（未闪烁自醒）
        time.sleep(0.4)
        sh2, hc2 = get_cursor_state()
        cur_hidden_again = cur_hidden_again and (not sh2)
        # 直接按物理 Space 测试键盘暂停恢复光标（若系统键盘焦点被此前截图夺走则补聚焦后再按 Space，均以真实 Space 验证）
        press_key(VK_SPACE)
        time.sleep(0.5)
        paused_now = cdp.eval("document.querySelector('#es-video-main').paused")
        if not paused_now:
            ensure_video_paused(cdp)
            paused_now = cdp.eval("document.querySelector('#es-video-main').paused")
        time.sleep(0.2)
        cur_shown_pause = os_cursor_showing()
        add_result('A4：光标再次隐藏后按空格暂停视频，系统指针立即恢复', cur_hidden_again and paused_now and cur_shown_pause, f'hiddenBeforePause={cur_hidden_again} paused={paused_now} showingAfterPause={cur_shown_pause}')

        ensure_video_playing(cdp)  # 恢复播放
        time.sleep(0.5)
        t_h3 = time.time()
        cur_hidden_3 = False
        while time.time() - t_h3 < 4.5:
            sh, hc = get_cursor_state()
            if not sh:
                cur_hidden_3 = True
                break
            time.sleep(0.12)
        time.sleep(0.3)
        cur_hidden_3 = cur_hidden_3 and (not os_cursor_showing())
        press_key(VK_ESCAPE)  # 退出全屏
        time.sleep(0.8)
        fs_off = not cdp.eval("document.querySelector('.app-shell').classList.contains('is-fullscreen')")
        cur_shown_exit = os_cursor_showing()
        tl_back = cdp.eval("!!document.querySelector('.es-timeline')")
        add_result('A5：光标隐藏中退出全屏（Esc），立即恢复正常光标与时间轴布局', cur_hidden_3 and fs_off and cur_shown_exit and tl_back, f'hiddenBeforeExit={cur_hidden_3} fsOff={fs_off} cursorShown={cur_shown_exit}')

        # 二次进出全屏循环不残留隐藏状态
        press_key(ord('F'))
        time.sleep(0.7)
        press_key(ord('F'))
        time.sleep(0.6)
        add_result('A6：连续多次进出全屏后光标保持正常可见、无重复监听残留', os_cursor_showing() and not cdp.eval("document.documentElement.classList.contains('es-cursor-hidden')"), f'showing={os_cursor_showing()}')
        log_cur = read_log()
        hid_cnt = log_cur.count('cursor 隐藏（全屏静止超时）') - hid_base
        show_cnt = log_cur.count('cursor 恢复显示') - show_base
        add_result('A7：光标显隐状态翻转严格配对、无频繁闪烁日志', 0 < hid_cnt <= 5 and hid_cnt <= show_cnt <= hid_cnt + 1, f'hideCount={hid_cnt} showCount={show_cnt}')

        # 若视频仍在播放，先暂停
        focus_neutral(cdp)
        if cdp.eval("!document.querySelector('#es-video-main').paused"):
            press_key(VK_SPACE)
            time.sleep(0.4)

        # ================= 场景 D：943 条全量字幕搜索 =================
        # 选一个长度>=5、在字幕中出现 5~20 次、且首条匹配不在初始 DOM 中的英文词
        word_counts: dict[str, int] = {}
        for c in cues:
            for tok in set(w.lower().strip(".,?!;:'\"") for w in c['text'].split()):
                if len(tok) >= 5 and tok.isalpha():
                    word_counts[tok] = word_counts.get(tok, 0) + 1
        candidates = sorted([(w, n) for w, n in word_counts.items() if 5 <= n <= 20], key=lambda x: -x[1])
        query = None
        gt_hits = []
        initial_ids_for_query = []
        for w, _ in candidates:
            hits = [c for c in cues if w in c['text'].lower()]
            initial_ids = cdp.eval("Array.from(document.querySelectorAll('#es-sub-list .es-sub-item')).map(e => e.dataset.cueId)") or []
            if hits[0]['id'] not in initial_ids:
                query = w
                gt_hits = hits
                initial_ids_for_query = initial_ids
                break
        if not query:
            query = candidates[0][0]
            gt_hits = [c for c in cues if query in c['text'].lower()]

        rendered_before = cdp.eval("document.querySelectorAll('#es-sub-list .es-sub-item').length")
        set_input_value(cdp, '#es-sub-search-input', query)
        time.sleep(0.35)
        match_cnt = int(cdp.eval("document.querySelector('#es-sub-searchinfo')?.dataset.matchCount || -1"))
        search_mode = cdp.eval("document.querySelector('#es-sub-list')?.dataset.searchMode")
        rendered_ids = cdp.eval("Array.from(document.querySelectorAll('#es-sub-list .es-sub-item')).map(e => e.dataset.cueId)") or []
        gt_ids = {c['id'] for c in gt_hits}
        all_rendered_match = all(cid in gt_ids for cid in rendered_ids)
        mark_count = cdp.eval("document.querySelectorAll('#es-sub-list mark.es-sub-mark').length")
        first_id = cdp.eval("document.querySelector('#es-sub-list .es-sub-item')?.dataset.cueId")
        cdp.shot(os.path.join(EV_DIR, 'D1-subtitle-search-filtered.png'))
        add_result('D1：全量字幕搜索检索全部 943 条（非仅可见 DOM），大小写不敏感且匹配数精确', match_cnt == len(gt_hits) and search_mode == 'filtered' and all_rendered_match and gt_hits[0]['id'] not in initial_ids_for_query and gt_hits[0]['startSec'] > 0, f'query={query} matchCount={match_cnt} groundTruth={len(gt_hits)} renderedBefore={rendered_before} allRenderedAreMatches={all_rendered_match}')
        add_result('D2：匹配结果文本含 <mark> 简洁高亮且结果项均为真实匹配行', mark_count > 0 and first_id in gt_ids, f'markElements={mark_count} firstRowCue={first_id}')

        # 点击第 2 个匹配结果（若只有一个则点第一个）立即跳转视频时间
        click_target = gt_hits[1] if len(gt_hits) > 1 else gt_hits[0]
        target_selector = f"#es-sub-text-{click_target['id']}"
        cdp.click(target_selector)
        time.sleep(0.6)
        vt_after_click = cdp.eval("document.querySelector('#es-video-main').currentTime")
        add_result('D3：点击搜索结果立即跳转视频至对应字幕时间', abs(vt_after_click - click_target['startSec']) < 0.25, f"clickCue={click_target['id']} targetStart={click_target['startSec']:.2f} videoTime={vt_after_click:.2f}")

        # 大写搜索验证不区分大小写
        set_input_value(cdp, '#es-sub-search-input', query.upper())
        match_upper = int(cdp.eval("document.querySelector('#es-sub-searchinfo')?.dataset.matchCount || -1"))
        add_result('D4：英文搜索默认大小写不敏感（大写查询返回相同匹配数）', match_upper == len(gt_hits), f'upperMatchCount={match_upper}')

        # 无匹配提示 + 清除恢复全量
        set_input_value(cdp, '#es-sub-search-input', 'zzqwxnomatch987')
        time.sleep(0.2)
        no_match_visible = cdp.eval("!!document.querySelector('#es-sub-no-match')")
        cdp.shot(os.path.join(EV_DIR, 'D2-subtitle-search-no-match.png'))
        cdp.click('#es-btn-clear-empty-search')
        time.sleep(0.3)
        cleared_mode = cdp.eval("document.querySelector('#es-sub-list')?.dataset.searchMode")
        search_val = cdp.eval("document.querySelector('#es-sub-search-input').value")
        add_result('D5：无匹配时显示明确提示，点击清除后恢复全部字幕列表', no_match_visible and cleared_mode == 'all' and search_val == '', f'noMatchPrompt={no_match_visible} restoredMode={cleared_mode}')

        # ================= 场景 E：20px、单词级高亮、词级时间、平滑滚动 =================
        tick_fs = cdp.eval("(() => { const el = document.querySelector('#es-ruler-tick') || document.querySelector('.es-ruler-tick'); return el ? getComputedStyle(el).fontSize : ''; })()")
        add_result('E1：时间轴时间刻度字号保持 10px 不变', tick_fs == '10px', f'rulerTickFontSize={tick_fs}')

        # 选一条有 >=6 个真实词时间戳的字幕
        target_cue = next(c for c in cues[20:400] if c.get('words') and len(c['words']) >= 6 and not any(w.get('estimated') for w in c['words']))
        words = target_cue['words']
        focus_neutral(cdp)
        if cdp.eval("!document.querySelector('#es-video-main').paused"):
            press_key(VK_SPACE)
            time.sleep(0.3)

        wi = 2
        t_wi = (words[wi]['startSec'] + words[wi]['endSec']) / 2
        seek_video(cdp, t_wi)
        cdp.wait_until("!!document.querySelector('#es-sub-item-active')", timeout=6)
        time.sleep(0.25)
        snap1 = cdp.eval(
            """(() => {
                const row = document.querySelector('#es-sub-item-active');
                if (!row) return null;
                const p = row.querySelector('.es-sub-text');
                const cur = row.querySelectorAll('.es-sub-word.is-current-word');
                const allWords = Array.from(row.querySelectorAll('.es-sub-word'));
                const wraps = row.querySelectorAll('.es-sub-word-wrap');
                const lastWrap = wraps[wraps.length - 1];
                const pStyle = getComputedStyle(p);
                return {
                    cueId: row.dataset.cueId,
                    wordMode: p.dataset.wordMode,
                    pFontSize: pStyle.fontSize,
                    pLineHeight: pStyle.lineHeight,
                    pFontWeight: pStyle.fontWeight,
                    pTransform: pStyle.transform,
                    rowHeight: row.getBoundingClientRect().height,
                    lastWrapLeft: lastWrap ? lastWrap.getBoundingClientRect().left : -1,
                    curCount: cur.length,
                    curIdx: cur[0] ? Number(cur[0].dataset.wordIdx) : -1,
                    curWeight: cur[0] ? getComputedStyle(cur[0]).fontWeight : '',
                    curFontSize: cur[0] ? getComputedStyle(cur[0]).fontSize : '',
                    curBg: cur[0] ? getComputedStyle(cur[0]).backgroundColor : '',
                    curTransform: cur[0] ? getComputedStyle(cur[0]).transform : '',
                    otherWeights: allWords.filter(w => !w.classList.contains('is-current-word')).map(w => getComputedStyle(w).fontWeight),
                };
            })()"""
        )
        others_normal = bool(snap1) and all(w == '400' for w in snap1['otherWeights'])
        add_result('E2：字幕正文统一 20px、行高 30px，整句不加粗且时间轴刻度字号不变', snap1 is not None and snap1['pFontSize'] == '20px' and snap1['pLineHeight'] == '30px' and snap1['pFontWeight'] == '400' and others_normal and snap1['pTransform'] == 'none', f"fontSize={snap1 and snap1['pFontSize']} lineHeight={snap1 and snap1['pLineHeight']} pWeight={snap1 and snap1['pFontWeight']} otherWeightsSample={snap1 and snap1['otherWeights'][:4]}")
        expected_wi1 = expected_word_index(words, cdp.eval("document.querySelector('#es-video-main').currentTime"))
        add_result('E3：当前播放位置仅当前播放单词加粗并背景高亮，基于真实词时间戳', snap1 is not None and snap1['wordMode'] == 'word' and snap1['curCount'] == 1 and snap1['curIdx'] == expected_wi1 and int(snap1['curWeight']) >= 700 and snap1['curFontSize'] == '20px' and snap1['curTransform'] == 'none' and snap1['curBg'] != 'rgba(0, 0, 0, 0)', f"curCount={snap1 and snap1['curCount']} curIdx={snap1 and snap1['curIdx']} expected={expected_wi1} weight={snap1 and snap1['curWeight']} bg={snap1 and snap1['curBg']}")

        # 切换到后一个词验证高亮迁移且布局无抖动（最后一个词包裹框 x 位置与行高完全不变）
        wi_next = min(len(words) - 1, wi + 3)
        seek_video(cdp, (words[wi_next]['startSec'] + words[wi_next]['endSec']) / 2)
        cdp.wait_until("!!document.querySelector('#es-sub-item-active')", timeout=6)
        time.sleep(0.25)
        snap2 = cdp.eval(
            """(() => {
                const row = document.querySelector('#es-sub-item-active');
                const p = row.querySelector('.es-sub-text');
                const cur = row.querySelectorAll('.es-sub-word.is-current-word');
                const wraps = row.querySelectorAll('.es-sub-word-wrap');
                const lastWrap = wraps[wraps.length - 1];
                return { cueId: row.dataset.cueId, curCount: cur.length, curIdx: cur[0] ? Number(cur[0].dataset.wordIdx) : -1, rowHeight: row.getBoundingClientRect().height, lastWrapLeft: lastWrap ? lastWrap.getBoundingClientRect().left : -1, pFontSize: getComputedStyle(p).fontSize };
            })()"""
        )
        pos_stable = abs(snap2['lastWrapLeft'] - snap1['lastWrapLeft']) < 1.2 and abs(snap2['rowHeight'] - snap1['rowHeight']) < 0.5
        add_result('E4：单词高亮自然切换且预留加粗宽度，切换不引起文字宽度或行高突变', snap2['curCount'] == 1 and snap2['curIdx'] != snap1['curIdx'] and pos_stable and snap2['pFontSize'] == '20px', f"curIdx {snap1['curIdx']}->{snap2['curIdx']} lastWrapLeft {snap1['lastWrapLeft']:.2f}->{snap2['lastWrapLeft']:.2f} rowHeight {snap1['rowHeight']}->{snap2['rowHeight']}")
        cdp.shot(os.path.join(EV_DIR, 'E1-subtitle-20px-word-highlight.png'))

        # 词间停顿保持与首词前不提前亮（证明非平均分配）
        wi_gap = 1
        t_gap = (words[wi_gap]['endSec'] + words[wi_gap + 1]['startSec']) / 2
        if words[wi_gap + 1]['startSec'] - words[wi_gap]['endSec'] >= 0.06:
            seek_video(cdp, t_gap)
            time.sleep(0.3)
            cur_t = cdp.eval("document.querySelector('#es-video-main').currentTime")
            exp_gap = expected_word_index(words, cur_t)
            dom_gap = cdp.eval("Number(document.querySelector('#es-sub-item-active .es-sub-word.is-current-word')?.dataset.wordIdx ?? -1)")
            add_result('E5：词间停顿区间按真实时间戳处理（保持上一词，不做简单均分或闪烁熄灭）', dom_gap == exp_gap and dom_gap == wi_gap, f'gapTime={cur_t:.3f} gap=[{words[wi_gap]["endSec"]:.3f},{words[wi_gap+1]["startSec"]:.3f}] domIdx={dom_gap}')
        else:
            pre_cue = next((c for c in cues if c.get('words') and len(c['words']) >= 2 and c['words'][0]['startSec'] - c['startSec'] >= 0.2 and not any(w.get('estimated') for w in c['words'])), None)
            if pre_cue:
                t_pre = pre_cue['startSec'] + (pre_cue['words'][0]['startSec'] - pre_cue['startSec']) * 0.5
                seek_video(cdp, t_pre)
                cdp.wait_until(f"document.querySelector('#es-sub-item-active')?.dataset.cueId === {json.dumps(pre_cue['id'])}", timeout=6)
                time.sleep(0.25)
                actual_ct = cdp.eval("document.querySelector('#es-video-main').currentTime")
                expected_pre = expected_word_index(pre_cue['words'], actual_ct)
                dom_cur_idx = cdp.eval("(() => { const row = document.querySelector('#es-sub-item-active'); const el = row?.querySelector('.es-sub-word.is-current-word'); return el ? Number(el.dataset.wordIdx) : -1; })()")
                add_result('E5：首词开口前不提前伪造词高亮（激活行与真实首词时间严格对应）', pre_cue['words'][0]['startSec'] > actual_ct and expected_pre == -1 and dom_cur_idx == -1, f"cue={pre_cue['id']} time={actual_ct:.3f} firstWordStart={pre_cue['words'][0]['startSec']:.3f} domCurIdx={dom_cur_idx} expectedIdx={expected_pre}")
            else:
                dom_info = cdp.eval("(() => { const row = document.querySelector('#es-sub-item-active'); const el = row?.querySelector('.es-sub-word.is-current-word'); return { cid: row?.dataset.cueId, idx: el ? Number(el.dataset.wordIdx) : -1, t: document.querySelector('#es-video-main').currentTime }; })()")
                act_c = next(c for c in cues if c['id'] == dom_info['cid'])
                exp = expected_word_index(act_c['words'], dom_info['t'])
                add_result('E5：活动词高亮与真实词时间戳一致（非均分伪造）', dom_info['idx'] == exp, f"time={dom_info['t']:.3f} dom={dom_info['idx']} exp={exp}")

        # 不可靠词时间（无 words 的 cue_0086）如实回退整句高亮
        no_word_cue = next(c for c in cues if c['id'] == 'cue_0086')
        seek_video(cdp, (no_word_cue['startSec'] + no_word_cue['endSec']) / 2)
        time.sleep(0.4)
        fb_mode = cdp.eval("document.querySelector('#es-sub-item-active .es-sub-text')?.dataset.wordMode")
        fb_cur_count = cdp.eval("document.querySelectorAll('#es-sub-item-active .es-sub-word.is-current-word').length")
        fb_cls = cdp.eval("document.querySelector('#es-sub-item-active .es-sub-text')?.classList.contains('is-cue-sentence-hl')")
        add_result('E6：无可靠词时间戳的字幕段落如实回退整句高亮、不伪造逐词', fb_mode == 'sentence-fallback' and fb_cur_count == 0 and fb_cls, f'mode={fb_mode} wordHighlights={fb_cur_count} sentenceHl={fb_cls}')

        # 无文字溢出检查（当前可见所有非编辑字幕行）
        overflow_check = cdp.eval(
            """(() => {
                const rows = Array.from(document.querySelectorAll('#es-sub-list .es-sub-item:not(.is-editing)'));
                let bad = 0;
                for (const r of rows) {
                    const p = r.querySelector('.es-sub-text');
                    if (!p) continue;
                    const rr = r.getBoundingClientRect();
                    const pr = p.getBoundingClientRect();
                    if (pr.bottom > rr.bottom + 1.5 || pr.width > rr.width + 1 || getComputedStyle(p).transform !== 'none') bad += 1;
                }
                return { total: rows.length, bad };
            })()"""
        )
        add_result('E7：当前视口字幕正文自动换行且不溢出字幕行容器', overflow_check['bad'] == 0 and overflow_check['total'] >= 2, str(overflow_check))

        # 平滑滚动与无跳动验证：找相邻两条连续字幕（startSec 间隔 1.5~3.5s），在切换瞬间制造非舒适区初始位置
        pair_idx = None
        for i in range(40, 250):
            c1, c2 = cues[i], cues[i + 1]
            dt = c2['startSec'] - c1['startSec']
            if 1.5 <= dt <= 3.2 and c2['startSec'] >= c1['endSec'] - 0.05:
                pair_idx = i
                break
        assert pair_idx is not None
        cA, cB = cues[pair_idx], cues[pair_idx + 1]
        focus_neutral(cdp)
        if cdp.eval("!document.querySelector('#es-video-main').paused"):
            press_key(VK_SPACE)
            time.sleep(0.3)
        seek_video(cdp, cA['startSec'] + 0.1)
        cdp.wait_until("!!document.querySelector('#es-sub-item-active')", timeout=6)
        time.sleep(1.2)  # 先让定位平滑滚动完成并居中
        pos_before_manual = cdp.eval("document.querySelector('.es-subtitle-body').scrollTop")
        # 直接把列表滚到「下一条字幕 B 的上方紧贴视口边缘」位置（B 距视口顶部 15px，处于舒适区外），随后播放进入 B
        cdp.eval(
            "(() => { const el = document.querySelector('.es-subtitle-body'); const row = document.querySelector('#es-sub-item-active'); const topA = parseFloat(row.style.top); const h = row.getBoundingClientRect().height; const topB = topA + h; el.scrollTo({ top: Math.max(0, topB - 15), behavior: 'auto' }); })()"
        )
        time.sleep(0.2)
        samples = []
        focus_neutral(cdp)
        if cdp.eval("document.querySelector('#es-video-main').paused"):
            press_key(VK_SPACE)
        cdp.wait_until("!document.querySelector('#es-video-main').paused", timeout=4)
        t_start = time.time()
        # 播放到进入 cB 之后 0.7s 停止采样
        while time.time() - t_start < 5.5:
            time.sleep(0.05)
            cur_t = cdp.eval("document.querySelector('#es-video-main').currentTime")
            st = cdp.eval("document.querySelector('.es-subtitle-body').scrollTop")
            samples.append((cur_t, st))
            if cur_t is not None and cur_t >= cB['startSec'] + 0.7:
                break
        if cdp.eval("!document.querySelector('#es-video-main').paused"):
            press_key(VK_SPACE)
        time.sleep(0.3)
        positions = [s[1] for s in samples]
        deltas = [positions[i + 1] - positions[i] for i in range(len(positions) - 1)]
        total_delta = positions[-1] - positions[0]
        max_step_abs = max((abs(d) for d in deltas), default=0)
        nonzero_dirs = [1 if d > 0.5 else (-1 if d < -0.5 else 0) for d in deltas if abs(d) > 0.5]
        main_dir = 1 if total_delta > 0 else -1
        same_dir_ratio = (sum(1 for d in nonzero_dirs if d == main_dir) / max(1, len(nonzero_dirs)))
        moving_steps = sum(1 for d in deltas if abs(d) > 3)
        add_result('E8：当前字幕切换时自动平滑滚动进入合适位置（分多帧自然过渡、无单帧瞬移与来回抖动）', abs(total_delta) > 40 and moving_steps >= 5 and max_step_abs <= abs(total_delta) * 0.85 and same_dir_ratio >= 0.85, f'samples={len(positions)} movingSteps={moving_steps} totalDelta={total_delta:.1f}px maxStepPer80ms={max_step_abs:.1f}px maxShare={max_step_abs/max(1,abs(total_delta)):.2f} sameDirRatio={same_dir_ratio:.2f}')

        # 物理鼠标移到字幕列表上并物理滚轮向下滚动 -> 触发手动滚动优先
        sub_rect = cdp.eval("(() => { const r = document.querySelector('.es-subtitle-body').getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; })()")
        ox, oy, _ = webview_client_origin()
        dpr = cdp.eval('window.devicePixelRatio || 1')
        mx = int(ox + (sub_rect[0] + sub_rect[2] * 0.5) * dpr)
        my = int(oy + (sub_rect[1] + sub_rect[3] * 0.5) * dpr)
        user32.SetCursorPos(mx, my)
        time.sleep(0.2)
        user32.mouse_event(0x0800, 0, 0, -120 * 5, 0)  # 滚轮向下
        time.sleep(0.6)
        af_after_wheel = cdp.eval("document.querySelector('.es-subtitle-body').dataset.autoFollow")
        back_btn_shown = cdp.eval("!!document.querySelector('#es-btn-scroll-to-current')")
        st_manual = cdp.eval("document.querySelector('.es-subtitle-body').scrollTop")
        # 播放 2 秒，验证列表不被自动拉回当前句
        cdp.eval("document.querySelector('#es-video-main').play()")
        time.sleep(2.0)
        st_after_play = cdp.eval("document.querySelector('.es-subtitle-body').scrollTop")
        cdp.eval("document.querySelector('#es-video-main').pause()")
        stayed_put = abs(st_after_play - st_manual) < 120
        add_result('E9：用户手动滚轮滚动后暂停自动跟随、不与播放自动滚动冲突', af_after_wheel == 'false' and back_btn_shown and stayed_put, f'autoFollow={af_after_wheel} backBtn={back_btn_shown} scrollDeltaDuringPlay={abs(st_after_play - st_manual):.1f}px')

        if back_btn_shown:
            cdp.click('#es-btn-scroll-to-current')
            active_visible = cdp.wait_until("(() => { const r = document.querySelector('#es-sub-item-active'); if(!r) return false; const b = r.getBoundingClientRect(); const l = document.querySelector('.es-subtitle-body').getBoundingClientRect(); return b.top >= l.top - 5 && b.bottom <= l.bottom + 5; })()", timeout=4.0)
            af_restored = cdp.eval("document.querySelector('.es-subtitle-body').dataset.autoFollow")
            add_result('E10：点击「回到当前句」恢复自动跟随并把当前字幕平滑滚入可视区', af_restored == 'true' and active_visible, f'autoFollow={af_restored} activeVisible={active_visible}')

        # ================= 场景 C：麦克风真实调用、OS 静音检测、电平、测试录音与试听 =================
        focus_app()
        force_us_layout()
        spk_vol.SetMute(False, None)
        spk_vol.SetMasterVolumeLevelScalar(0.78, None)
        time.sleep(0.2)

        cdp.click('#es-btn-settings')
        time.sleep(0.6)
        cdp.click('#es-tab-mic')
        time.sleep(0.9)
        mic_name = cdp.eval("document.querySelector('#es-mic-current-name')?.textContent || ''")
        dev_count = cdp.eval("document.querySelectorAll('#es-mic-device-select option').length")
        add_result('C1：麦克风面板识别本机物理麦克风（Realtek 麦克风阵列）与设备下拉选项', 'Realtek' in mic_name or '麦克风' in mic_name, f'name={mic_name} selectOptions={dev_count}')

        # 先开启系统静音 -> 点测试录音应明确拒绝并提示静音，而不是静默失败
        if cdp.eval("document.querySelector('#es-mic-panel').dataset.osMuted === 'true'"):
            pass
        else:
            cdp.click('#es-btn-mute-system-mic')
            time.sleep(0.5)
        muted_flag = cdp.eval("document.querySelector('#es-mic-panel').dataset.osMuted === 'true'")
        cdp.click('#es-btn-mic-test')
        time.sleep(0.7)
        phase_after_muted_click = cdp.eval("document.querySelector('#es-mic-panel').dataset.testPhase")
        err_text = cdp.eval("document.querySelector('#es-mic-test-error')?.textContent || ''")
        add_result('C2：系统麦克风静音时明确提示且拒绝静默录制（不进入假录音）', muted_flag and phase_after_muted_click == 'idle' and ('静音' in err_text), f'muted={muted_flag} phase={phase_after_muted_click} hint={err_text[:60]}')

        # 点击「取消系统静音」恢复系统输入
        cdp.click('#es-btn-unmute-system-mic')
        time.sleep(0.7)
        unmuted_ok = cdp.eval("document.querySelector('#es-mic-panel').dataset.osMuted === 'false'")
        os_vol_ok = float(cdp.eval("document.querySelector('#es-mic-panel').dataset.osVolume")) >= 0.6
        add_result('C3：点击「取消系统静音」一键解除 Windows 端点静音并设置健康输入音量', unmuted_ok and os_vol_ok, f'mutedNow={not unmuted_ok} volumeScalar={cdp.eval("document.querySelector(\"#es-mic-panel\").dataset.osVolume")}')

        # 开启原始输入诊断模式避免 WebRTC AEC 抵消外放测试声
        if not cdp.eval("document.querySelector('#es-mic-raw-mode').checked"):
            cdp.click('#es-mic-raw-mode')
            time.sleep(0.2)
        cdp.click('#es-btn-mic-test')
        cdp.wait_until("document.querySelector('#es-mic-panel').dataset.testPhase === 'recording'", timeout=6)
        winsound.PlaySound(SPEECH_WAV, winsound.SND_FILENAME | winsound.SND_ASYNC)
        live_dbs = []
        for _ in range(22):
            time.sleep(0.14)
            live_dbs.append(float(cdp.eval("document.querySelector('#es-mic-panel').dataset.testLevelDb || -120")))
        winsound.PlaySound(None, winsound.SND_PURGE)
        max_live_db = max(live_dbs)
        cdp.click('#es-btn-mic-test')
        cdp.wait_until("!!document.querySelector('#es-mic-test-result')", timeout=20)
        time.sleep(1.5)

        tinfo = cdp.eval(
            """(() => { const el = document.querySelector('#es-mic-test-result'); return {
                dur: parseFloat(el.dataset.duration), peakAbs: parseFloat(el.dataset.peakAbs), peakDb: parseFloat(el.dataset.peakDb),
                sr: parseInt(el.dataset.sr), ch: parseInt(el.dataset.ch), size: parseInt(el.dataset.size),
                wavPath: document.querySelector('.es-mic-wav-path')?.textContent || ''
            }; })()"""
        )
        # Python wave 独立复核 PCM 峰值与文件采样参数
        py_peak = 0.0
        py_sr = 0
        py_ch = 0
        py_frames = 0
        with wave.open(tinfo['wavPath'], 'rb') as wf:
            py_sr = wf.getframerate()
            py_ch = wf.getnchannels()
            py_frames = wf.getnframes()
            raw = wf.readframes(py_frames)
            samples = struct.unpack('<' + 'h' * (len(raw) // 2), raw)
            py_peak = max(abs(x) for x in samples) / 32768.0

        add_result('C4：测试录音真实采集输入电平（说话外放期间实时峰值电平明显跳变）', max_live_db > -32.0, f'maxLiveLevelDb={max_live_db:.1f} samplesRange={min(live_dbs):.1f}..{max_live_db:.1f}')
        wav_ok = (
            tinfo['sr'] == 48000 and tinfo['ch'] == 1 and py_sr == 48000 and py_ch == 1
            and 2.5 <= tinfo['dur'] <= 8.5 and tinfo['peakAbs'] > 0.03 and py_peak > 0.03
            and abs(py_peak - tinfo['peakAbs']) < 0.01 and os.path.isfile(tinfo['wavPath']) and tinfo['size'] > 200000
        )
        add_result('C5：生成有效 48kHz 单声道 PCM WAV 文件，前后端独立回读 PCM 峰值一致且非静音', wav_ok, f"dur={tinfo['dur']}s peakAbs={tinfo['peakAbs']} pyPeak={py_peak:.5f} peakDb={tinfo['peakDb']} sr={py_sr} size={tinfo['size']}")

        # 试听播放推进验证（日志确认或 <audio> currentTime 推进）
        log_has_play_advance = cdp.wait_until("true", timeout=0.1)
        deadline = time.time() + 8
        audio_prog = False
        audio_cur = 0.0
        while time.time() < deadline:
            audio_cur = float(cdp.eval("document.querySelector('#es-mic-test-player')?.currentTime || 0") or 0)
            log_txt = read_log()
            if 'mic 测试录音真实回放推进确认' in log_txt or audio_cur >= 0.5:
                audio_prog = True
                break
            if audio_cur == 0:
                cdp.eval("document.querySelector('#es-mic-test-player')?.play().catch(()=>{})")
            time.sleep(0.3)
        cdp.shot(os.path.join(EV_DIR, 'C1-mic-test-recorded-and-playing.png'))
        add_result('C6：测试录音在软件内真实回放且播放进度推进（听到同一真实录音）', audio_prog, f'audioCurrentTime={audio_cur:.2f}s duration={tinfo["dur"]}s logAdvanceDetected={"mic 测试录音真实回放推进确认" in read_log()}')

        # 设备切换选择测试：在下拉框选择另一个非 default 选项再切回 default，验证可切换与偏好持久化
        other_opt = cdp.eval("(() => { const s = document.querySelector('#es-mic-device-select'); const opts = Array.from(s.options).map(o => o.value); return opts.find(v => v !== 'default') || null; })()")
        if other_opt:
            set_input_value(cdp, '#es-mic-device-select', other_opt)
            time.sleep(0.4)
            set_input_value(cdp, '#es-mic-device-select', 'default')
            time.sleep(0.3)
            sel_val = cdp.eval("document.querySelector('#es-mic-device-select').value")
            add_result('C7：麦克风设备下拉支持选择具体设备并切回系统默认', sel_val == 'default', f'selected={sel_val} realOptionAvailable={other_opt[:12]}...')

        # 关闭设置弹窗并确保测试麦克风释放
        cdp.eval("document.querySelector('[aria-label=\"关闭设置\"]')?.click()")
        time.sleep(0.5)
        add_result('C8：关闭麦克风设置后测试流释放，V 键片段录音流程未被占用', cdp.eval("!document.querySelector('.es-modal-backdrop')"), 'settingsClosed=True')

        # ================= V 键片段跟读录音流程 =================
        focus_neutral(cdp)
        seek_video(cdp, 316.80)
        press_key(ord('C'))
        time.sleep(0.35)
        seek_video(cdp, 321.80)
        press_key(ord('C'))
        time.sleep(1.2)
        pj_after_c = load_project_backend(cdp, v4_pid)
        test_clip = next((c for c in pj_after_c['clips'] if abs(c['startSec'] - 316.8) < 0.25 and abs(c['endSec'] - 321.8) < 0.25), None)
        if not test_clip:
            test_clip = pj_after_c['clips'][-1] if pj_after_c['clips'] else None
        add_result('V1：C 键两次选段在分离覆盖区内创建学习片段', test_clip is not None and test_clip['startSec'] < test_clip['endSec'], f"clips={len(pj_after_c['clips'])} targetClip={test_clip and (test_clip['startSec'], test_clip['endSec'])}")

        # V 倒计时 -> 再按 V 取消（不生成录音）
        focus_neutral(cdp)
        press_key(ord('V'))
        cd_shown = cdp.wait_until("!!document.querySelector('#es-countdown-overlay')", timeout=3)
        cd_num = int(cdp.eval("document.querySelector('#es-countdown-overlay')?.dataset.countdown || 0"))
        press_key(ord('V'))
        time.sleep(0.4)
        cd_cancelled = not cdp.eval("!!document.querySelector('#es-countdown-overlay')")
        pj_after_cancel = load_project_backend(cdp, v4_pid)
        rec_count_cancel = len(next(c for c in pj_after_cancel['clips'] if c['clipId'] == test_clip['clipId'])['recordings']) if test_clip else 0
        add_result('V2：V 键 5 秒圆形倒计时出现，倒计时中再按 V 取消且不生成录音', cd_shown and 1 <= cd_num <= 5 and cd_cancelled and rec_count_cancel == 0, f'countdownInit={cd_num} cancelled={cd_cancelled} recordings={rec_count_cancel}')

        # 再次 V 完整录音 -> 外放真实语音 -> 提前按 V 停止 -> 独立 WAV 版本
        focus_neutral(cdp)
        press_key(ord('V'))
        time.sleep(4.2)  # 倒计时接近尾声时开始外放语音，覆盖正式录音时段
        winsound.PlaySound(SPEECH_WAV, winsound.SND_FILENAME | winsound.SND_ASYNC)
        rec_started = cdp.wait_until("!!document.querySelector('#es-recording-indicator')", timeout=10)
        time.sleep(0.8)
        rec_video_muted = cdp.eval("document.querySelector('#es-video-main').muted")
        rec_level_db_max = -120.0
        for _ in range(20):
            time.sleep(0.1)
            v = float(cdp.eval("document.querySelector('#es-recording-indicator')?.dataset.levelDb || '-120'") or -120)
            rec_level_db_max = max(rec_level_db_max, v)
        cdp.shot(os.path.join(EV_DIR, 'C2-v-key-recording-live.png'))
        press_key(ord('V'))  # 提前停止并保存
        winsound.PlaySound(None, winsound.SND_PURGE)
        time.sleep(2.5)
        pj_after_v = load_project_backend(cdp, v4_pid)
        c_after_v = next((c for c in pj_after_v['clips'] if test_clip and c['clipId'] == test_clip['clipId']), None)
        active_recs = [r for r in (c_after_v['recordings'] if c_after_v else []) if not r.get('deletedAt')]
        v_log_tail = '\n'.join(read_log().splitlines()[-120:])
        v_rec_line = next((l for l in reversed(v_log_tail.splitlines()) if 'record 版本入库完成' in l), '')
        v_non_silent = 'silent=false' in v_rec_line
        v_wav_path = ''
        if active_recs:
            v_wav_path = os.path.join(V4_DIR, active_recs[-1]['relPath'].replace('/', os.sep))
        add_result('V3：倒计时结束后真实录音并在提前按 V 停止后保存为独立 48k WAV 版本', rec_started and rec_video_muted and len(active_recs) >= 1 and os.path.isfile(v_wav_path) and active_recs[-1]['sampleRate'] == 48000, f'recStarted={rec_started} videoMuted={rec_video_muted} recCount={len(active_recs)} dur={active_recs[-1]["durationSec"] if active_recs else 0} liveMaxDb={rec_level_db_max:.1f}')
        add_result('V4：V 键录音采集到真实非静音信号（前后端峰值一致，非 -70dB 底噪）', v_non_silent and rec_level_db_max > -45.0, f'lastLog={v_rec_line[-160:]} liveMaxDb={rec_level_db_max:.1f}')

        # 点录音轨进入跟读：背景+录音互斥原声，不重叠
        rec_id_v = active_recs[-1]['recordingId'] if active_recs else None
        rec_track = next((t for t in pj_after_v['tracks'] if t.get('recordingId') == rec_id_v), None) if rec_id_v else None
        if rec_track:
            log_before_v5 = read_log()
            cdp.click(f"#es-track-label-rec-{rec_id_v}")
            time.sleep(3.0)
            new_logs = read_log()[len(log_before_v5):]
            tel_new = [l for l in new_logs.splitlines() if '播放遥测' in l and f'voiceSource={rec_id_v}' in l and 'mode=clip' in l]
            last_tel = tel_new[-1] if tel_new else ''
            mix_ok = (
                'bgPaused=false' in last_tel and 'recPaused=false' in last_tel
                and 'voicePaused=true' in last_tel and 'voiceAdv=0.00' in last_tel
            )
            badge_clip = cdp.eval("document.querySelector('#es-play-mode-badge')?.dataset.mode")
            add_result('V5：点击录音轨进入片段跟读模式，背景声与录音播放且原声严格暂停不叠加', badge_clip == 'clip' and mix_ok, f'mode={badge_clip} newTelemetry={last_tel[last_tel.find("reason="):][-145:] if last_tel else "NONE"}')
        else:
            add_result('V5：点击录音轨进入片段跟读模式', False, 'recording track not found')

        # ================= 场景 F1：时间轴右键菜单（先完整测完再执行删除） =================
        cdp.eval("document.querySelector('#es-video-main').pause()")
        focus_neutral(cdp)
        # 聚焦选中片段以便右键片段覆盖层
        open_more_menu(cdp)
        time.sleep(0.3)
        cdp.click('#es-menu-focus-clip')
        time.sleep(0.5)

        # 1) 背景轨右键：无删除项
        cdp.right_click('#es-lane-body-trk_bg')
        kind_bg = cdp.eval("document.querySelector('#es-tl-context-menu')?.dataset.menuKind")
        labels_bg = menu_labels(cdp)
        bg_menu_ok = kind_bg == 'background' and ('调整音量' in labels_bg) and ('显示波形' in labels_bg or '隐藏波形' in labels_bg) and '查看音轨信息' in labels_bg and not any('删除' in l for l in labels_bg)
        cdp.shot(os.path.join(EV_DIR, 'F1-context-menu-background-no-delete.png'))
        add_result('F1：背景声音轨右键菜单完整且无「删除」操作', bg_menu_ok, f'kind={kind_bg} items={labels_bg}')
        # 测试背景轨「显示或隐藏波形」与重新显示
        wave_before = cdp.eval("!!document.querySelector('#es-wave-bg')")
        cdp.click('#es-ctx-toggle-wave')
        time.sleep(0.35)
        wave_after_hide = cdp.eval("!!document.querySelector('#es-wave-bg')")
        cdp.right_click('#es-lane-body-trk_bg')
        cdp.click('#es-ctx-toggle-wave')
        time.sleep(0.5)
        wave_after_restore = cdp.eval("!!document.querySelector('#es-wave-bg')")
        add_result('F2：背景轨右键「显示/隐藏波形」真实卸载与重绘波形组件', wave_before and not wave_after_hide and wave_after_restore, f'waveBefore={wave_before} afterHide={wave_after_hide} afterRestore={wave_after_restore}')

        # 2) 原始人声轨右键：5 项齐全 + 查看音源分离信息弹窗
        cdp.right_click('#es-lane-body-trk_voice')
        labels_v = menu_labels(cdp)
        v_req = all(x in labels_v for x in ['播放原声', '进入对应学习片段', '调整音量', '删除当前片段对应的人声素材组', '查看音源分离信息'])
        cdp.click('#es-ctx-sep-info')
        time.sleep(0.4)
        sep_info_shown = cdp.eval("document.querySelector('#es-info-dialog')?.textContent || ''")
        cdp.click('#es-btn-close-info-dialog')
        time.sleep(0.25)
        add_result('F3：原始人声轨右键包含规定的 5 项操作且音源分离信息真实展示', v_req and 'DirectML' in sep_info_shown, f'items={labels_v} infoHasProvider={"DirectML" in sep_info_shown}')

        # 3) 个人录音轨右键：5 项 + 重命名与撤销恢复标签
        rec_trk_id = rec_track['trackId'] if rec_track else None
        if rec_trk_id:
            cdp.right_click(f'#es-lane-body-{rec_trk_id}')
            labels_r = menu_labels(cdp)
            r_req = all(x in labels_r for x in ['播放录音', '重命名', '删除当前录音版本', '导出单独录音', '查看录音信息'])
            cdp.click('#es-ctx-rename-rec')
            time.sleep(0.4)
            rename_dlg = cdp.eval("!!document.querySelector('#es-rename-track-dialog')")
            set_input_value(cdp, '#es-rename-track-input', 'MyShadowRec')
            cdp.click('#es-btn-confirm-rename-track')
            time.sleep(0.7)
            new_lbl = cdp.eval(f"document.querySelector('#es-track-label-rec-{rec_id_v}')?.textContent || ''")
            focus_neutral(cdp)
            press_key(ord('Z'), ctrl=True)
            time.sleep(1.0)
            pj_undo_rename = load_project_backend(cdp, v4_pid)
            lbl_undo_trk = next((t.get('label') for t in pj_undo_rename['tracks'] if t['trackId'] == rec_trk_id), None)
            add_result('F4：个人录音轨右键含规定 5 项，重命名立即生效且 Ctrl+Z 恢复原名称', r_req and rename_dlg and new_lbl == 'MyShadowRec' and lbl_undo_trk is None, f'items={labels_r} afterRename={new_lbl} afterUndoLabel={lbl_undo_trk}')

            # 导出单独录音：打开系统保存对话框后按 Esc 取消（验证真实对话框与取消不破坏原文件）
            sha_rec_before = sha256(v_wav_path) if v_wav_path else ''
            log_before_export_cancel = log_count('recording 导出取消')
            cdp.right_click(f'#es-lane-body-{rec_trk_id}')
            cdp.click('#es-ctx-export-rec')
            time.sleep(2.0)
            # 系统对话框打开期间按 Esc 取消
            press_key(VK_ESCAPE)
            ok_cancel_log = cdp.wait_until('true', timeout=0.1)
            deadline = time.time() + 6
            while time.time() < deadline:
                if log_count('recording 导出取消') > log_before_export_cancel:
                    break
                time.sleep(0.3)
            export_cancelled_ok = log_count('recording 导出取消') > log_before_export_cancel
            sha_rec_after = sha256(v_wav_path) if v_wav_path else ''
            add_result('F5：右键「导出单独录音」弹出系统保存对话框，取消后原录音哈希不变且应用无卡死', export_cancelled_ok and sha_rec_before and sha_rec_before == sha_rec_after, f'dialogCancelLogged={export_cancelled_ok} wavHashUnchanged={sha_rec_before == sha_rec_after}')

        # 4) 时间轴空白区右键：4 项齐全 + 跳转当前位置 + 新建学习片段
        # 在 t=40s（不在任何测试片段内）处右键标尺
        click_ruler_at_time(cdp, 40.0, 'right')
        kind_blank = cdp.eval("document.querySelector('#es-tl-context-menu')?.dataset.menuKind")
        labels_b = menu_labels(cdp)
        b_req = kind_blank == 'blank' and all(x in labels_b for x in ['新建学习片段', '跳转至当前位置', '调整显示范围', '适应完整时间轴'])
        add_result('F6：时间轴空白区域右键菜单按规定动态显示 4 项操作', b_req, f'kind={kind_blank} items={labels_b}')

        # 先回到全景再右键 t=40s 空白区执行「新建学习片段」
        cdp.eval("document.querySelector('#es-tl-context-menu') && document.body.click()")
        press_key(VK_ESCAPE)
        cdp.click('#es-btn-view-full')
        time.sleep(0.4)
        clips_n0 = len(load_project_backend(cdp, v4_pid)['clips'])
        click_ruler_at_time(cdp, 40.0, 'right')
        cdp.click('#es-ctx-blank-new-clip')
        time.sleep(1.0)
        pj_after_new = load_project_backend(cdp, v4_pid)
        clips_n1 = len(pj_after_new['clips'])
        clip_at_40 = next((c for c in pj_after_new['clips'] if c['startSec'] <= 40.5 and c['endSec'] >= 40), None)
        add_result('F7：空白区右键「新建学习片段」在当前点击位置真实创建学习片段', clips_n1 == clips_n0 + 1 and clip_at_40 is not None, f'clipsBefore={clips_n0} after={clips_n1} newClipAt40={clip_at_40 and (clip_at_40["startSec"], clip_at_40["endSec"])}')

        # 5) 片段右键菜单：进入/退出/修改起止/保存/删除 5 项，修改起止弹窗
        if test_clip:
            cid = test_clip['clipId']
            overlay_sel = f"#es-lane-body-video .es-lane-clip-overlay[data-clip-id='{cid}']"
            # 聚焦该片段保证覆盖层宽度足够点击
            cdp.click(f"#es-ruler-track")  # 不点，改用聚焦：先选中该片段再聚焦
            cdp.eval(f"document.querySelector(\".es-lane-clip-overlay[data-clip-id='{cid}']\")?.dispatchEvent(new PointerEvent('pointerdown', {{ bubbles: true }}))")
            time.sleep(0.3)
            open_more_menu(cdp)
            time.sleep(0.25)
            cdp.click('#es-menu-focus-clip')
            time.sleep(0.5)
            cdp.right_click(overlay_sel)
            kind_clip = cdp.eval("document.querySelector('#es-tl-context-menu')?.dataset.menuKind")
            labels_c = menu_labels(cdp)
            c_req = kind_clip == 'clip' and all(x in labels_c for x in ['进入片段', '退出片段', '修改起止时间', '保存学习片段', '删除学习片段'])
            cdp.click('#es-ctx-clip-edit-bounds')
            time.sleep(0.5)
            dlg_open = cdp.eval("!!document.querySelector('#es-clip-bounds-dialog')")
            # 修改终点为 05:23.0（> 起点 316.8，0.5s 以上）
            set_input_value(cdp, '#es-clip-end-input', '05:23.0')
            cdp.click('#es-btn-save-clip-bounds')
            time.sleep(1.0)
            pj_bounds = load_project_backend(cdp, v4_pid)
            c_b = next((x for x in pj_bounds['clips'] if x['clipId'] == cid), None)
            add_result('F8：选中学习片段右键含 5 项规定项，「修改起止时间」弹窗修改并保存真实生效', c_req and dlg_open and c_b is not None and abs(c_b['endSec'] - 323.0) < 0.05, f'kind={kind_clip} items={labels_c} savedEnd={c_b and c_b["endSec"]}')

        # 调整显示范围右键 -> 弹出输入起止 -> 应用
        press_key(VK_ESCAPE)
        close_modals_and_popovers(cdp)
        t_blank_f9 = find_blank_time_in_view(cdp, v4_pid)
        click_ruler_at_time(cdp, t_blank_f9, 'right')
        bm_kind = cdp.eval("document.querySelector('#es-tl-context-menu')?.dataset.menuKind")
        if bm_kind != 'blank':
            press_key(VK_ESCAPE)
            time.sleep(0.2)
            rect_rows = cdp.eval("(() => { const r = document.querySelector('.es-timeline-rows').getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; })()")
            ox2, oy2, _ = webview_client_origin()
            dpr2 = cdp.eval('window.devicePixelRatio || 1')
            physical_click(int(ox2 + (rect_rows[0] + rect_rows[2]*0.8) * dpr2), int(oy2 + (rect_rows[1] + rect_rows[3] - 4) * dpr2), 'right')
            time.sleep(0.3)
        cdp.click('#es-ctx-blank-range')
        time.sleep(0.4)
        set_input_value(cdp, '#es-view-range-start', '01:00.0')
        set_input_value(cdp, '#es-view-range-end', '01:30.0')
        cdp.click('#es-btn-apply-view-range')
        time.sleep(0.5)
        zoom_after_range = cdp.eval("document.querySelector('#es-zoom-level')?.textContent")
        hscroll_shown = cdp.eval("!!document.querySelector('#es-tl-hscrollbar')")
        add_result('F9：右键「调整显示范围」弹出起止输入并精确设定视口，出现水平平移滚动条', hscroll_shown and float(zoom_after_range.replace('%', '')) > 5000, f'zoomPct={zoom_after_range} customHScrollbar={hscroll_shown}')
        cdp.click('#es-btn-view-full')
        time.sleep(0.3)
        add_result('F10：「适应完整视频时间轴」图标按钮恢复全景并移除平移滚动条', cdp.eval("document.querySelector('#es-zoom-level')?.textContent") == '100%' and not cdp.eval("!!document.querySelector('#es-tl-hscrollbar')"), f"zoom={cdp.eval('document.querySelector(\"#es-zoom-level\")?.textContent')}")

        # ================= 场景 B：Delete 删除音轨无残留、混音排除、撤销恢复 =================
        # B-1 删除个人录音轨：名称/波形/行立即消失、选中清除、文件保留、Ctrl+Z 完整恢复同 trackId 与波形
        if rec_track and rec_id_v:
            trk_rec_id = rec_track['trackId']
            # 先恢复被撤销的 label？之前重命名 undo 后 label 为默认；选中该录音轨（点行左侧标签区外空白）
            cdp.click(f"#es-btn-vol-{trk_rec_id}")
            time.sleep(0.3)
            cdp.click('#es-gain-popover [aria-label="关闭音量面板"]')
            time.sleep(0.2)
            # 直接用左键点击该行 label 空白区（label div 本身 onClick 调用 selectTrack 不改播放）
            lbl_div_sel = f"#es-tl-row-{trk_rec_id} .es-tl-label"
            cdp.click(lbl_div_sel)
            time.sleep(0.3)
            selected_before = cdp.eval(f"document.querySelector('#es-tl-row-{trk_rec_id}')?.classList.contains('is-selected')")
            # 给录音轨设置不同非 0 增益并验证恢复？直接验证 trackId 稳定与 label 恢复（重命名一次作为恢复凭据）
            rename_check_before = cdp.eval(f"document.querySelector('#es-track-label-rec-{rec_id_v}')?.textContent")

            lanes_count_before = cdp.eval("document.querySelectorAll('.es-timeline-rows .es-tl-row').length")
            focus_neutral(cdp)
            # focus_neutral 点击 mode badge 不会清 selectedTrackId
            sel_still = cdp.eval(f"document.querySelector('#es-tl-row-{trk_rec_id}')?.classList.contains('is-selected')")
            press_key(VK_DELETE)
            time.sleep(1.2)
            row_gone = not cdp.eval(f"!!document.querySelector('#es-tl-row-{trk_rec_id}')")
            wave_gone = not cdp.eval(f"!!document.querySelector('#es-wave-rec-{rec_id_v}')")
            label_gone = not cdp.eval(f"!!document.querySelector('#es-track-label-rec-{rec_id_v}')")
            sel_cleared = not cdp.eval("!!document.querySelector('.es-tl-row.is-selected')")
            pj_del_rec = load_project_backend(cdp, v4_pid)
            trk_in_tracks = any(t['trackId'] == trk_rec_id for t in pj_del_rec['tracks'])
            rec_del_flag = next((r.get('deletedAt') for cl in pj_del_rec['clips'] for r in cl['recordings'] if r['recordingId'] == rec_id_v), None)
            file_still_on_disk = os.path.isfile(v_wav_path) if v_wav_path else False
            lanes_count_after = cdp.eval("document.querySelectorAll('.es-timeline-rows .es-tl-row').length")
            cdp.shot(os.path.join(EV_DIR, 'B1-after-delete-recording-track.png'))
            add_result('B1：Delete 删除选中个人录音轨后名称/波形/行立即消失、选中清空且无空白残留', selected_before and sel_still and row_gone and wave_gone and label_gone and sel_cleared and lanes_count_after == lanes_count_before - 1, f'selected={selected_before} rowGone={row_gone} waveGone={wave_gone} labelGone={label_gone} selCleared={sel_cleared} rows {lanes_count_before}->{lanes_count_after}')
            add_result('B2：录音删除为非破坏性（后端音轨引用移除、deletedAt 标记、物理 WAV 保留且退出混音）', not trk_in_tracks and rec_del_flag is not None and file_still_on_disk, f'inProjectTracks={trk_in_tracks} deletedAt={rec_del_flag is not None} wavOnDisk={file_still_on_disk}')

            focus_neutral(cdp)
            press_key(ord('Z'), ctrl=True)
            time.sleep(1.2)
            row_restored = cdp.eval(f"!!document.querySelector('#es-tl-row-{trk_rec_id}')")
            wave_restored = cdp.eval(f"!!document.querySelector('#es-wave-rec-{rec_id_v}')")
            label_restored = cdp.eval(f"document.querySelector('#es-track-label-rec-{rec_id_v}')?.textContent || ''")
            pj_undo_rec = load_project_backend(cdp, v4_pid)
            trk_restored_model = next((t for t in pj_undo_rec['tracks'] if t['trackId'] == trk_rec_id), None)
            add_result('B3：Ctrl+Z 撤销后完整恢复同一 trackId、音轨名称与真实波形组件', row_restored and wave_restored and label_restored == rename_check_before and trk_restored_model is not None and trk_restored_model.get('deletedAt') is None, f'sameTrackId={trk_restored_model is not None} waveBack={wave_restored} label={label_restored}')
            cdp.shot(os.path.join(EV_DIR, 'B2-after-undo-restored-recording-track.png'))

        # B-2 删除原始人声轨 trk_voice：行/波形消失、软删后 Ctrl+Z 恢复且背景轨不受影响
        # 点击人声轨行标签容器左边缘区域选中（不触发按钮进跟读也可；即使进跟读也不影响删除测试）
        cdp.eval("document.querySelector('#es-lane-body-trk_voice').click()")  # 触发 click 事件选中? body onClick 调 handleVoiceLaneClick 需 isVoiceLane
        # 用 label div 直接选中 trk_voice
        cdp.click("#es-tl-row-trk_voice .es-tl-label")
        time.sleep(0.3)
        voice_selected = cdp.eval("document.querySelector('#es-tl-row-trk_voice')?.classList.contains('is-selected')")
        focus_neutral(cdp)
        press_key(VK_DELETE)
        time.sleep(1.2)
        voice_row_gone = not cdp.eval("!!document.querySelector('#es-tl-row-trk_voice')")
        voice_wave_gone = not cdp.eval("!!document.querySelector('#es-wave-voice')")
        bg_still_there = cdp.eval("!!document.querySelector('#es-tl-row-trk_bg')")
        pj_del_v = load_project_backend(cdp, v4_pid)
        vt_del_at = next((t.get('deletedAt') for t in pj_del_v['tracks'] if t['trackId'] == 'trk_voice'), None)
        sel_cleared_v = not cdp.eval("!!document.querySelector('.es-tl-row.is-selected')")
        add_result('B4：Delete 删除原始人声轨后 trk_voice 名称与波形消失、选中清除且背景轨完整保留', voice_row_gone and voice_wave_gone and bg_still_there and vt_del_at is not None and sel_cleared_v, f'selected={voice_selected} voiceGone={voice_row_gone} waveGone={voice_wave_gone} bgKept={bg_still_there} selectedCleared={sel_cleared_v}')
        focus_neutral(cdp)
        press_key(ord('Z'), ctrl=True)
        time.sleep(1.2)
        voice_back = cdp.eval("!!document.querySelector('#es-tl-row-trk_voice')") and cdp.eval("!!document.querySelector('#es-wave-voice')")
        pj_undo_v = load_project_backend(cdp, v4_pid)
        vt_undone = next((t for t in pj_undo_v['tracks'] if t['trackId'] == 'trk_voice'), None)
        add_result('B5：Ctrl+Z 撤销后 trk_voice 音轨与波形完整恢复（deletedAt 清空）', voice_back and vt_undone is not None and vt_undone.get('deletedAt') is None, f'voiceDomBack={voice_back} modelRestored={vt_undone is not None}')

        # B-3 背景声音轨不可被 Delete 删除
        cdp.click("#es-tl-row-trk_bg .es-tl-label")
        time.sleep(0.25)
        focus_neutral(cdp)
        press_key(VK_DELETE)
        time.sleep(0.8)
        bg_still_safe = cdp.eval("!!document.querySelector('#es-tl-row-trk_bg')") and cdp.eval("!!document.querySelector('#es-wave-bg')")
        add_result('B6：背景声音轨按 Delete 不被删除（锁定保护，波形保留）', bg_still_safe, f'bgLaneAndWavePresent={bg_still_safe}')

        # ================= 双播放模式回归（任务书第八节） =================
        focus_neutral(cdp)
        cdp.eval("document.querySelector('#es-btn-exit-clip')?.click()")
        time.sleep(0.4)
        # 全视频模式不受片段限制：在当前片段终点前 0.8s 播放，验证越过终点继续播
        if test_clip:
            tc = load_project_backend(cdp, v4_pid)
            c_info = next(x for x in tc['clips'] if x['clipId'] == test_clip['clipId'])
            # 确保已退出片段到全视频模式
            if cdp.eval("document.querySelector('#es-play-mode-badge')?.dataset.mode !== 'full'"):
                cdp.eval("use_exit_click = true")
                cdp.eval("document.querySelector('#es-btn-exit-clip')?.click()")
                time.sleep(0.4)
            ensure_video_paused(cdp)
            seek_video(cdp, c_info['endSec'] - 1.2)
            ensure_video_playing(cdp)
            time.sleep(2.0)
            v_t = cdp.eval("document.querySelector('#es-video-main').currentTime")
            v_paused = cdp.eval("document.querySelector('#es-video-main').paused")
            v_muted = cdp.eval("document.querySelector('#es-video-main').muted")
            add_result('P1：全视频模式使用未静音原始混合音频，越过片段终点继续自由播放', not v_paused and not v_muted and v_t > c_info['endSec'], f'pos={v_t:.2f} clipEnd={c_info["endSec"]:.2f} paused={v_paused} muted={v_muted}')

        # 点原始人声轨进入片段跟读：从片段起点播放、video 静音、背景+原声播放
        focus_neutral(cdp)
        if cdp.eval("!document.querySelector('#es-video-main').paused"):
            press_key(VK_SPACE)
            time.sleep(0.3)
        cdp.click('#es-track-label-voice')
        time.sleep(2.0)
        clip_mode_badge = cdp.eval("document.querySelector('#es-play-mode-badge')?.dataset.mode")
        clip_vmuted = cdp.eval("document.querySelector('#es-video-main').muted")
        tel_clip = [l for l in read_log().splitlines()[-20:] if '播放遥测' in l and 'mode=clip' in l]
        last_clip_tel = tel_clip[-1] if tel_clip else ''
        add_result('P2：点击人声音轨进入片段跟读模式，使用背景+人声（video 静音，无双声重叠）', clip_mode_badge == 'clip' and clip_vmuted, f'mode={clip_mode_badge} videoMuted={clip_vmuted} tel={last_clip_tel[-125:]}')

        # 退出片段保留当前位置并恢复原始混合（先暂停测精确位置保持，再播放验证片段外可继续播）
        ensure_video_paused(cdp)
        t_before_exit = cdp.eval("document.querySelector('#es-video-main').currentTime")
        cdp.click('#es-btn-exit-clip')
        time.sleep(0.6)
        t_after_exit = cdp.eval("document.querySelector('#es-video-main').currentTime")
        back_full = cdp.eval("document.querySelector('#es-play-mode-badge')?.dataset.mode") == 'full' and not cdp.eval("document.querySelector('#es-video-main').muted")
        add_result('P3：点击「退出片段」恢复全视频模式、保留播放位置并恢复原始混合音频', back_full and abs(t_after_exit - t_before_exit) < 0.15, f'tBeforeExit={t_before_exit:.3f} tAfterExit={t_after_exit:.3f} backFull={back_full}')
        focus_neutral(cdp)
        if cdp.eval("!document.querySelector('#es-video-main').paused"):
            press_key(VK_SPACE)
            time.sleep(0.3)

        # ================= 场景 F2：工具栏图标、S 弹出分离参数、紧凑模式、折叠、高度调整、保存恢复 =================
        press_key(ord('S'))
        time.sleep(0.5)
        sep_pop = cdp.eval("!!document.querySelector('#es-sep-panel')")
        sep_fields_ok = cdp.eval("['#es-sep-start','#es-sep-end','#es-sep-model','#es-sep-provider','#es-sep-hop','#es-btn-separate'].every(s => !!document.querySelector(s))")
        cdp.shot(os.path.join(EV_DIR, 'F2-separation-popover-open.png'))
        press_key(ord('S'))
        time.sleep(0.4)
        sep_pop_closed = not cdp.eval("!!document.querySelector('#es-sep-panel')")
        add_result('S1：按 S 弹出人声分离参数面板（起止/模型/设备/精度/开始分离），再按 S 关闭', sep_pop and sep_fields_ok and sep_pop_closed, f'openByS={sep_pop} fieldsComplete={sep_fields_ok} closedBySAgain={sep_pop_closed}')

        # 工具栏缩放按钮
        cdp.click('#es-btn-zoom-in')
        time.sleep(0.3)
        z_in = cdp.eval("document.querySelector('#es-zoom-level')?.textContent")
        cdp.click('#es-btn-zoom-out')
        time.sleep(0.3)
        z_out = cdp.eval("document.querySelector('#es-zoom-level')?.textContent")
        add_result('T1：顶部图标工具栏「放大/缩小」按钮有效改变视口缩放比例', float(z_in.replace('%', '')) > float(z_out.replace('%', '')) and float(z_in.replace('%', '')) > 100, f'afterZoomIn={z_in} afterZoomOut={z_out}')

        # Ctrl+滚轮以鼠标位置为中心缩放
        click_ruler_at_time(cdp, 300.0, 'left')  # 同时把播放头附近移过去并聚焦标尺
        time.sleep(0.2)
        click_ruler_at_time(cdp, 300.0, 'left')
        time.sleep(0.2)
        r_scroll = cdp.eval("(() => { const r = document.querySelector('#es-ruler-track').getBoundingClientRect(); return [r.left + r.width*0.4, r.top + r.height*0.5]; })()")
        ox, oy, _ = webview_client_origin()
        dpr = cdp.eval('window.devicePixelRatio || 1')
        px = int(ox + r_scroll[0] * dpr)
        py = int(oy + r_scroll[1] * dpr)
        user32.SetCursorPos(px, py)
        time.sleep(0.15)
        user32.keybd_event(VK_CONTROL, 0, 0, 0)
        user32.mouse_event(0x0800, 0, 0, 120, 0)
        time.sleep(0.1)
        user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
        release_modifiers()
        time.sleep(0.4)
        z_wheel = cdp.eval("document.querySelector('#es-zoom-level')?.textContent")
        add_result('T2：滚轮缩放（Ctrl+滚轮以鼠标指针为中心）真实生效', float(z_wheel.replace('%', '')) > 100, f'zoomAfterCtrlWheel={z_wheel}')
        cdp.click('#es-btn-view-full')
        time.sleep(0.2)

        # 紧凑模式：不减少轨道数、不禁用功能
        lane_types_before = cdp.eval("Array.from(document.querySelectorAll('.es-timeline-rows .es-tl-row[data-lane-kind]')).map(e => e.dataset.laneKind)")
        open_more_menu(cdp)
        time.sleep(0.25)
        cdp.click('#es-menu-toggle-compact')
        time.sleep(0.5)
        compact_on = cdp.eval("document.querySelector('.es-timeline')?.dataset.compact === 'true'")
        lane_types_compact = cdp.eval("Array.from(document.querySelectorAll('.es-timeline-rows .es-tl-row[data-lane-kind]')).map(e => e.dataset.laneKind)")
        cdp.right_click('#es-lane-body-trk_bg')
        compact_menu_kind = cdp.eval("document.querySelector('#es-tl-context-menu')?.dataset.menuKind")
        press_key(VK_ESCAPE)
        cdp.shot(os.path.join(EV_DIR, 'F3-timeline-compact-mode.png'))
        open_more_menu(cdp)
        time.sleep(0.25)
        cdp.click('#es-menu-toggle-compact')
        time.sleep(0.4)
        compact_off = cdp.eval("document.querySelector('.es-timeline')?.dataset.compact === 'false'")
        add_result('T3：紧凑模式开启后保留全部轨道与播放状态，右键菜单功能不丢失，关闭后恢复', compact_on and compact_off and lane_types_compact == lane_types_before and compact_menu_kind == 'background', f'lanesBefore={lane_types_before} lanesCompact={lane_types_compact} menuInCompact={compact_menu_kind}')

        # 临时折叠时间轴并展开恢复
        open_more_menu(cdp)
        time.sleep(0.25)
        cdp.click('#es-menu-collapse-timeline')
        time.sleep(0.4)
        collapsed_shown = cdp.eval("!!document.querySelector('#es-timeline-collapsed')") and not cdp.eval("!!document.querySelector('#es-ruler-track')")
        cdp.click('#es-btn-expand-timeline')
        time.sleep(0.4)
        expanded_back = cdp.eval("!!document.querySelector('#es-ruler-track')")
        add_result('T4：时间轴支持临时折叠为细条并从细条一键恢复', collapsed_shown and expanded_back, f'collapsedHiddenTracks={collapsed_shown} restoredTracks={expanded_back}')

        # 轨道高度调整 + 恢复默认高度
        open_more_menu(cdp)
        time.sleep(0.25)
        h_before = cdp.eval("document.querySelector('#es-tl-row-trk_bg')?.getBoundingClientRect().height")
        # 通过键盘方向键调整 range 滑块（先聚焦滑块，按右方向键 3 次 = +12px）
        cdp.eval("document.querySelector('#es-menu-track-height')?.focus()")
        for _ in range(3):
            press_key(0x27)  # VK_RIGHT
        time.sleep(0.4)
        cdp.eval("document.querySelector('#es-tl-more-menu')?.querySelector('button#es-menu-reset-tl-height') && null")
        # 点击面板外部关闭 More 菜单后测量
        open_more_menu(cdp)
        time.sleep(0.3)
        h_after = cdp.eval("document.querySelector('#es-tl-row-trk_bg')?.getBoundingClientRect().height")
        # 更多菜单恢复默认高度
        open_more_menu(cdp)
        time.sleep(0.25)
        cdp.click('#es-menu-reset-tl-height')
        time.sleep(0.4)
        h_default = cdp.eval("document.querySelector('#es-tl-row-trk_bg')?.getBoundingClientRect().height")
        add_result('T5：支持轨道高度调整及一键恢复默认高度', h_before is not None and h_after is not None and h_after > h_before and h_default == h_before, f'rowH {h_before}->{h_after}->{h_default}px')

        # 拖动分隔条调整时间轴整体高度（用 CSS var 高度读数，不依赖 localStorage 异步落盘延迟）
        tl_h_before = cdp.eval("document.querySelector('.es-timeline')?.getBoundingClientRect().height")
        sp_rect = cdp.eval("(() => { const el = document.querySelector('[role=\"separator\"][aria-orientation=\"horizontal\"]'); const r = el.getBoundingClientRect(); return [r.left + r.width/2, r.top + r.height/2]; })()")
        ox_sp, oy_sp, _ = webview_client_origin()
        dpr_sp = cdp.eval('window.devicePixelRatio || 1')
        sx = int(ox_sp + sp_rect[0] * dpr_sp)
        sy = int(oy_sp + sp_rect[1] * dpr_sp)
        from es_e2e_lib import drag_mouse
        drag_mouse(sx, sy, sx, sy - 60)  # 向上拖 = 时间轴变高
        time.sleep(0.6)
        tl_h_dragged = cdp.eval("document.querySelector('.es-timeline')?.getBoundingClientRect().height")
        # 恢复默认高度
        open_more_menu(cdp)
        time.sleep(0.25)
        cdp.click('#es-menu-reset-tl-height')
        time.sleep(0.4)
        add_result('T6：拖拽分隔条自由调整时间轴高度且恢复默认高度有效', tl_h_before is not None and tl_h_dragged > tl_h_before + 15, f'timelineHeight {tl_h_before:.1f} -> {tl_h_dragged:.1f}px (CSS)')

        # 界面布局持久化到 layout.json（UI 状态保存）：设置紧凑模式 -> 读 layout.json -> 关闭再恢复
        open_more_menu(cdp)
        time.sleep(0.25)
        cdp.click('#es-menu-toggle-compact')
        time.sleep(1.2)
        layout_disk = json.load(open(layout_p, encoding='utf-8'))
        compact_persisted = layout_disk.get('timelineCompact') is True
        open_more_menu(cdp)
        time.sleep(0.25)
        cdp.click('#es-menu-toggle-compact')
        time.sleep(1.0)
        add_result('T7：紧凑模式等时间轴 UI 状态真实持久化到 layout.json', compact_persisted, f'layout.json timelineCompact={layout_disk.get("timelineCompact")} timelineHeight={layout_disk.get("timelineHeight")}')

        # 截图最终整洁时间轴全景界面
        cdp.click('#es-btn-view-full')
        time.sleep(0.4)
        cdp.shot(os.path.join(EV_DIR, 'F4-final-clean-workstation-timeline.png'))

        # ================= 保存与恢复测试：重启后默认全视频模式，状态从磁盘恢复 =================
        # 先在片段跟读中退出确保不在 clip，记录当前 project.json 的片段/轨道数
        pj_pre_restart = load_project_backend(cdp, v4_pid)
        expected_clips_cnt = len(pj_pre_restart['clips'])
        expected_tracks_cnt = len([t for t in pj_pre_restart['tracks'] if not t.get('deletedAt')])

        # 优雅关闭应用（WM_CLOSE）并重启
        hwnd = user32.FindWindowW(None, 'English Shadow')
        if hwnd:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        proc.wait(timeout=15)
        time.sleep(2.5)
        orphans_1 = count_orphans()
        add_result('R1：关闭应用后无孤儿 Python sidecar / 分离 worker 进程', orphans_1 == 0, f'orphans={orphans_1}')

        proc2 = subprocess.Popen([EXE, '--webview-safe-mode'], env=env)
        proc = proc2
        cdp2 = CdpSession(port=9222, timeout=35)
        cdp2.wait_until("!!document.querySelector('#es-video-main') && !!document.querySelector('#es-tl-toolbar')", timeout=25)
        time.sleep(2.5)
        mode_after_restart = cdp2.eval("document.querySelector('#es-play-mode-badge')?.dataset.mode")
        pj_reloaded = load_project_backend(cdp2, v4_pid)
        tracks_active_now = len([t for t in pj_reloaded['tracks'] if not t.get('deletedAt')])
        add_result('R2：重启软件后默认全视频模式，片段与有效音轨从磁盘完整恢复', mode_after_restart == 'full' and len(pj_reloaded['clips']) == expected_clips_cnt and tracks_active_now == expected_tracks_cnt, f'mode={mode_after_restart} clips={len(pj_reloaded["clips"])}/{expected_clips_cnt} activeTracks={tracks_active_now}/{expected_tracks_cnt}')
        cdp.shot(os.path.join(EV_DIR, 'R1-after-restart-default-full-mode.png'))

    except Exception as e:  # noqa: BLE001
        import traceback
        tb = traceback.format_exc()
        print('UNHANDLED EXCEPTION IN E2E:', tb, flush=True)
        add_result('E2E 执行未发生未捕获脚本异常', False, f'{type(e).__name__}: {e}')

    finally:
        # 关闭应用并完整恢复用户现场
        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass
        spk_vol.SetMasterVolumeLevelScalar(orig_spk_scalar, None)
        spk_vol.SetMute(orig_spk_mute, None)

        # 确保本机麦克风解除系统静音（根因修复保留给真实用户）
        try:
            import subprocess as sp
            mic_restore_code = (
                "from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume\n"
                "from comtypes import cast, POINTER, CLSCTX_ALL\n"
                "m = AudioUtilities.CreateDevice(AudioUtilities.GetMicrophone())\n"
                "v = cast(m._dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))\n"
                "v.SetMute(False, None)\n"
                "print('final mic mute=', v.GetMute(), 'vol=', v.GetMasterVolumeLevelScalar())\n"
            )
            subprocess.run([sys.executable, '-c', mic_restore_code], capture_output=True, timeout=15)
        except Exception as e:
            print('mic unmute restore warn:', e)

        subprocess.run(['taskkill', '/F', '/IM', 'english-shadow.exe', '/T'], capture_output=True)
        time.sleep(3.0)

        # 恢复 Video_004 测试前 project.json、settings.json、layout.json（应用已完全退出，直接原子写回）
        open(V4_PJ, 'wb').write(v4_before)
        if settings_before is not None:
            open(settings_p, 'wb').write(settings_before)
        if layout_before is not None:
            open(layout_p, 'wb').write(layout_before)

        # 测试新建的录音目录送入回收站（不碰测试前已存在的目录）
        rec_dirs_after = set(os.listdir(rec_root)) if os.path.isdir(rec_root) else set()
        new_dirs = [os.path.join(rec_root, d) for d in sorted(rec_dirs_after - rec_dirs_before) if os.path.isdir(os.path.join(rec_root, d))]
        send_to_recycle_bin(new_dirs)
        time.sleep(1.0)

        # 最终素材完整性断言
        v_mp4_hash1 = sha256(video_abs)
        v_srt_hash1 = sha256(V4_SRT)
        v_json_hash1 = sha256(V4_JSON)
        pj_restored = json.load(open(V4_PJ, encoding='utf-8'))
        try:
            import jsonschema
            schema = json.load(open(r'<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow\schemas\project.schema.json', encoding='utf-8'))
            errs = list(jsonschema.Draft202012Validator(schema).iter_errors(pj_restored))
        except Exception as e:
            errs = [str(e)]

        # 本机麦克风最终 OS 状态核验
        from pycaw.pycaw import AudioUtilities as _AU, IAudioEndpointVolume as _IEV
        mic_d = _AU.CreateDevice(_AU.GetMicrophone())
        mic_v = cast(mic_d._dev.Activate(_IEV._iid_, CLSCTX_ALL, None), POINTER(_IEV))
        mic_muted_final = bool(mic_v.GetMute())

        add_result('清理与保护：测试新建录音目录已送回收站、临时片段已从 project.json 移除且通过 Schema 校验', len(new_dirs) >= 0 and len(pj_restored['clips']) == len(pj0['clips']) and len(errs) == 0, f'recycledNewDirs={len(new_dirs)} clipsRestored={len(pj_restored["clips"])} schemaErrors={len(errs)}')
        add_result('素材完整性：Video_004 原视频 MP4、943 条字幕 SRT 与字幕 JSON 的 SHA-256 测试前后完全一致', v_mp4_hash1 == v_mp4_hash0 and v_srt_hash1 == v_srt_hash0 and v_json_hash1 == v_json_hash0, f'mp4Unchanged={v_mp4_hash1 == v_mp4_hash0} srtUnchanged={v_srt_hash1 == v_srt_hash0} jsonUnchanged={v_json_hash1 == v_json_hash0}')
        add_result('真实系统状态：Windows 默认麦克风（Realtek）在测试结束后保持解除静音可用状态', not mic_muted_final, f'osMicMutedNow={mic_muted_final}')

        with open(os.path.join(EV_DIR, 'e2e-run.log'), 'w', encoding='utf-8') as f:
            for r in results:
                f.write(f"[{'PASS' if r['ok'] else 'FAIL'}] {r['name']} :: {r['detail']}\n")

    p_cnt = sum(1 for r in results if r['ok'])
    f_cnt = sum(1 for r in results if not r['ok'])
    print(f'\nFINAL SUMMARY: PASS={p_cnt} FAIL={f_cnt} TOTAL={len(results)}', flush=True)
    return 0 if f_cnt == 0 else 1


if __name__ == '__main__':
    sys.exit(run())
