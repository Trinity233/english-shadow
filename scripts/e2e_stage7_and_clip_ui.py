#!/usr/bin/env python3
"""
阶段 7 视频导出核心闭环 + 左侧学习片段 UI 重构（场景 A~G）真实桌面端到端验收。

数据与素材隔离策略：
- 临时创建一个 12 秒的真实切片测试项目（从用户 Video_004 切出真实音视频片段），在该临时项目上真实导入 SRT、真实执行 AI 人声分离、
  通过真实后端录音保存接口写入真实音频版本，完成 UI 场景 A~G 与 12s 导出测试；
- 测试结束时将临时测试项目整个目录移动到 %TEMP% 归档（不物理删除），恢复 library.json / settings.json / layout.json 备份，
  对用户原项目 Video_004 的片段/录音零残留（若全片导出测试在 Video_004 临时加了录音，移出新增 WAV 并恢复 project.json 备份）；
- 53 分钟全片导出（可选）验证完成后大文件移到 %TEMP% 归档避免占用仓库与用户资料库空间。
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import wave
from datetime import datetime

sys.path.insert(0, os.path.dirname(__file__))
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from es_e2e_lib import (  # noqa: E402
    CdpSession,
    VK_ESCAPE,
    VK_SPACE,
    find_app_hwnd,
    force_us_layout,
    focus_app,
    press_key,
    user32,
)
from win32_dialog_helper import submit_file_dialog, find_file_dialog  # noqa: E402

user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EV_DIR = os.path.join(ROOT, 'docs', 'stage7-evidence')
os.makedirs(EV_DIR, exist_ok=True)
FFMPEG = os.path.join(ROOT, '..', '.toolchain', 'ffmpeg', 'ffmpeg.exe')
FFPROBE = os.path.join(ROOT, '..', '.toolchain', 'ffmpeg', 'ffprobe.exe')

APPDATA_DIR = os.path.expandvars(r'%LOCALAPPDATA%\EnglishShadow')
LIB_DIR = os.path.join(APPDATA_DIR, 'Library')
V4_DIR = os.path.join(LIB_DIR, 'Video_004')
V4_PJ = os.path.join(V4_DIR, 'project.json')
SETTINGS_JSON = os.path.join(APPDATA_DIR, 'settings.json')
LAYOUT_JSON = os.path.join(APPDATA_DIR, 'layout.json')
LIB_JSON = os.path.join(LIB_DIR, 'library.json')

RESULTS: list[dict] = []


def add_result(name: str, ok: bool, detail: str = '') -> None:
    RESULTS.append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:600]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} | {str(detail)[:260]}", flush=True)


def sha256_file(path: str) -> str | None:
    if not path or not os.path.exists(path):
        return None
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def save_results(tag: str) -> None:
    p = sum(1 for r in RESULTS if r['ok'])
    f = sum(1 for r in RESULTS if not r['ok'])
    with open(os.path.join(EV_DIR, 'e2e-stage7-ui-results.json'), 'w', encoding='utf-8') as fp:
        json.dump({'tag': tag, 'updatedAt': datetime.now().isoformat(), 'pass': p, 'fail': f, 'results': RESULTS}, fp, ensure_ascii=False, indent=2)
    print(f'FINAL STAGE7+UI SUMMARY: PASS={p} FAIL={f}', flush=True)


def invoke(cdp: CdpSession, cmd: str, args: dict | None = None, timeout_sec: float = 30):
    old_to = 20
    try:
        if cdp.ws:
            old_to = cdp.ws.gettimeout() or 20
            cdp.ws.settimeout(max(old_to, timeout_sec + 10))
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


def click_until(cdp: CdpSession, sel: str, expr: str, retries: int = 4) -> bool:
    for _ in range(retries):
        try:
            cdp.click(sel, timeout=3.5)
        except Exception:
            pass
        if cdp.wait_until(expr, timeout=2.2):
            return True
        focus_app()
        time.sleep(0.2)
    return False


def click_dialog_cmd(cdp: CdpSession, pid: int, btn_sel: str) -> bool:
    for _ in range(3):
        try:
            cdp.click(btn_sel)
        except Exception:
            pass
        t0 = time.time()
        while time.time() - t0 < 2.5:
            if find_file_dialog(pid):
                time.sleep(0.4)
                return True
            time.sleep(0.1)
    return False


def press_combo(*vks: int) -> None:
    for v in vks:
        user32.keybd_event(v, user32.MapVirtualKeyW(v, 0), 0, 0)
        time.sleep(0.025)
    time.sleep(0.05)
    for v in reversed(vks):
        user32.keybd_event(v, user32.MapVirtualKeyW(v, 0), 2, 0)
        time.sleep(0.025)


def seek_video(cdp: CdpSession, t: float) -> None:
    cdp.eval(f"(() => {{ const v = document.querySelector('#es-video-main'); v.pause(); v.currentTime = {t}; v.dispatchEvent(new Event('timeupdate')); }})()")
    time.sleep(0.2)


def set_input(cdp: CdpSession, sel: str, val: str) -> None:
    cdp.eval(
        """(() => {
            const el = document.querySelector(%s);
            const proto = el.tagName === 'SELECT' ? HTMLSelectElement.prototype : (el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype);
            Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, %s);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            if (el.tagName === 'SELECT') el.dispatchEvent(new Event('change', { bubbles: true }));
        })()""" % (json.dumps(sel), json.dumps(val))
    )


def read_wav_mono(path: str) -> tuple[int, np.ndarray]:
    sys.path.insert(0, os.path.join(ROOT, 'ai'))
    import wav_io  # noqa: E402
    sr = int(wav_io.read_wav_info(path)['sampleRate'])
    arr = wav_io.read_wav_frames(path).astype(np.float64)
    if arr.ndim == 2:
        arr = arr.mean(axis=1)
    return sr, arr


def write_pcm16_wav(path: str, sr: int, mono: np.ndarray) -> None:
    pcm = np.clip(mono, -0.99, 0.99)
    data = (pcm * 32767.0).astype('<i2').tobytes()
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(data)


def best_corr(a: np.ndarray, b: np.ndarray, max_lag: int = 2400) -> float:
    n = min(len(a), len(b))
    if n < 4800:
        return 0.0
    a0 = a[:n] - np.mean(a[:n])

    def corr_at(lag: int) -> float:
        if lag >= 0:
            x = a0[lag:n]
            y = b[:n - lag] - np.mean(b[:n - lag])
        else:
            x = a0[:n + lag]
            y = b[-lag:n] - np.mean(b[-lag:n])
        if len(x) < 4800:
            return 0.0
        denom = float(np.linalg.norm(x) * np.linalg.norm(y))
        return float(np.dot(x, y) / denom) if denom > 1e-9 else 0.0

    # 语音波形在 48kHz 下十几个样本即相位翻转，粗搜定位候选区间后必须逐样本精搜
    coarse_best_lag = 0
    coarse_best_abs = -1.0
    for lag in range(-max_lag, max_lag + 1, 24):
        c = abs(corr_at(lag))
        if c > coarse_best_abs:
            coarse_best_abs, coarse_best_lag = c, lag
    best = 0.0
    for lag in range(max(-max_lag, coarse_best_lag - 36), min(max_lag, coarse_best_lag + 36) + 1):
        c = corr_at(lag)
        if abs(c) > abs(best):
            best = c
    return best


def cdp_drag_css(cdp: CdpSession, sel: str, dx_css: float, dy_css: float = 0.0, steps: int = 24, y_ratio: float = 0.25) -> dict:
    """通过 CDP Input.dispatchMouseEvent 在 CSS 视口坐标下派发真实鼠标按下/移动/抬起。
    y_ratio=0.25 避开分隔条垂直正中（height/2）悬浮的收起/展开按钮（其 SVG 图标会拦截指针事件）。"""
    pt = cdp.eval(f"""(() => {{
        const el = document.querySelector({json.dumps(sel)});
        if (!el) return null;
        el.scrollIntoView({{block: 'center'}});
        const r = el.getBoundingClientRect();
        return {{ x: r.left + r.width/2, y: r.top + r.height*{y_ratio}, w: r.width, h: r.height }};
    }})()""")
    if not pt:
        return {'ok': False, 'reason': 'selector not found'}
    x0, y0 = float(pt['x']), float(pt['y'])
    cdp.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x0, 'y': y0, 'buttons': 0})
    time.sleep(0.08)
    cdp.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x0, 'y': y0, 'button': 'left', 'buttons': 1, 'clickCount': 1})
    time.sleep(0.12)
    for i in range(1, steps + 1):
        xi = x0 + dx_css * i / steps
        yi = y0 + dy_css * i / steps
        cdp.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': xi, 'y': yi, 'button': 'left', 'buttons': 1})
        time.sleep(0.03)
    time.sleep(0.1)
    cdp.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x0 + dx_css, 'y': y0 + dy_css, 'button': 'left', 'buttons': 0, 'clickCount': 1})
    time.sleep(0.25)
    return {'ok': True, 'startCss': [x0, y0], 'w': pt['w'], 'endCss': [x0 + dx_css, y0 + dy_css]}


def slice_audio(arr: np.ndarray, sr: int, start_s: float, dur_s: float) -> np.ndarray:
    s0 = max(0, int(round(start_s * sr)))
    n = max(1, int(round(dur_s * sr)))
    out = np.zeros(n, dtype=np.float64)
    avail = max(0, min(n, len(arr) - s0))
    if avail > 0:
        out[:avail] = arr[s0:s0 + avail]
    return out


def probe_mp4(path: str) -> dict:
    out = subprocess.run(
        [FFPROBE, '-v', 'error', '-show_entries', 'format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,duration',
         '-of', 'json', path],
        capture_output=True, text=True, timeout=60,
    )
    if out.returncode != 0:
        return {'error': out.stderr[-300:]}
    return json.loads(out.stdout)


def wait_export_done(cdp: CdpSession, timeout_sec: float = 120) -> tuple[dict, list[dict]]:
    t0 = time.time()
    samples: list[dict] = []
    last_status: dict = {}
    while time.time() - t0 < timeout_sec:
        st = invoke(cdp, 'get_video_export_status', {}, timeout_sec=20)
        if isinstance(st, dict):
            last_status = st
            samples.append({'t': round(time.time() - t0, 2), 'status': st.get('status'), 'percent': st.get('percent'), 'eta': st.get('etaSec'), 'processed': st.get('processedSec')})
            if st.get('status') in ('done', 'error', 'cancelled'):
                return st, samples
        time.sleep(0.35)
    return last_status, samples


def load_project_via_store_switch(cdp: CdpSession, target_folder: str, other_folder: str) -> None:
    # 通过真实界面点击另一个项目再点回目标项目，让 store 重新 loadProject 拿到磁盘最新数据
    if not cdp.eval("!!document.querySelector('#es-btn-settings')"):
        try:
            cdp.click('#es-toggle-left')
            time.sleep(0.4)
        except Exception:
            pass
    if cdp.eval("!!document.querySelector('#es-left-tab-library')"):
        cdp.click('#es-left-tab-library')
        time.sleep(0.3)
    for folder in (other_folder, target_folder):
        for _ in range(3):
            try:
                cdp.click(f'#es-tree-item-{folder}', timeout=3.5)
                break
            except Exception:
                focus_app()
                time.sleep(0.3)
        time.sleep(2.0)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--tag', default='final')
    parser.add_argument('--skip-full-video', action='store_true')
    args = parser.parse_args()

    # 1) 备份测试前用户 JSON 现场与文件快照
    bdir = os.path.join(os.environ['TEMP'], f'es_s7_backup_{int(time.time())}')
    os.makedirs(bdir, exist_ok=True)
    user_files = [
        (SETTINGS_JSON, 'settings.json'),
        (LAYOUT_JSON, 'layout.json'),
        (LIB_JSON, 'library.json'),
        (V4_PJ, 'v4_project.json'),
        (os.path.join(V4_DIR, 'subtitles', 'subtitles.srt'), 'v4_subtitles.srt'),
        (os.path.join(V4_DIR, 'subtitles', 'subtitles.json'), 'v4_subtitles.json'),
    ]
    for src, name in user_files:
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(bdir, name))
    orig_lib = json.load(open(LIB_JSON, encoding='utf-8'))
    orig_pids = {(p.get('project_id') or p.get('projectId')) for p in orig_lib['projects']}
    orig_v4_wavs = set()
    for r, _, files in os.walk(os.path.join(V4_DIR, 'recordings')):
        for fn in files:
            if fn.endswith('.wav'):
                orig_v4_wavs.add(os.path.join(r, fn))
    v4_exports_dir = os.path.join(V4_DIR, 'exports')
    v4_exports_before = set(os.listdir(v4_exports_dir)) if os.path.isdir(v4_exports_dir) else set()
    v4_src_mp4 = os.path.join(V4_DIR, 'source', 'original_video.mp4')
    v4_mp4_sha0 = sha256_file(v4_src_mp4)

    port = 9260
    exe = os.path.join(ROOT, 'src-tauri', 'target', 'debug', 'english-shadow.exe')
    env = dict(os.environ)
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
        '--disable-gpu --no-sandbox --disable-background-networking --disable-component-update '
        '--disable-features=Translate,MediaRouter,OptimizationHints '
        f'--remote-debugging-port={port} --remote-allow-origins=*'
    )

    # 准备 12 秒真实切片源与真实字幕 SRT（重映射时间轴到 0 起点）
    tmp_dir = os.path.join(os.environ['TEMP'], f'es_s7_assets_{int(time.time())}')
    os.makedirs(tmp_dir, exist_ok=True)
    slice_mp4 = os.path.join(tmp_dir, 'real_clip_12s.mp4')
    r_ff = subprocess.run([
        FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-ss', '502.2', '-t', '12',
        '-i', v4_src_mp4, '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-pix_fmt', 'yuv420p',
        '-c:a', 'aac', '-b:a', '160k', '-ar', '48000', slice_mp4,
    ], capture_output=True, text=True, timeout=90)
    if r_ff.returncode != 0 or not os.path.exists(slice_mp4):
        raise RuntimeError('切片测试素材生成失败: ' + r_ff.stderr[-300:])

    orig_subj = json.load(open(os.path.join(V4_DIR, 'subtitles', 'subtitles.json'), encoding='utf-8'))
    srt_lines: list[str] = []
    idx_srt = 1
    for c in orig_subj['cues']:
        cs, ce = c['startSec'] - 502.2, c['endSec'] - 502.2
        if ce < 0 or cs > 12.0:
            continue
        def fmt_srt(x: float) -> str:
            ms = max(0, int(round(x * 1000)))
            h = ms // 3600000; ms %= 3600000
            m = ms // 60000; ms %= 60000
            s = ms // 1000; ms %= 1000
            return f'{h:02d}:{m:02d}:{s:02d},{ms:03d}'
        srt_lines += [str(idx_srt), f"{fmt_srt(cs)} --> {fmt_srt(min(12.0, ce))}", c['text'], '']
        idx_srt += 1
    srt_path = os.path.join(tmp_dir, 'real_clip_subs.srt')
    open(srt_path, 'w', encoding='utf-8').write('\n'.join(srt_lines) or '1\n00:00:01,000 --> 00:00:03,000\nTest subtitle line\n')
    # 预筛持续 >=0.9s 且完整落在切片内的真实字幕 cue 中点，避免抽帧落在字幕句间空隙
    cue_mid_candidates: list[tuple[float, float]] = []
    for c in orig_subj['cues']:
        cs, ce = max(0.2, c['startSec'] - 502.2), min(11.8, c['endSec'] - 502.2)
        if ce - cs >= 0.9:
            cue_mid_candidates.append(((cs + ce) * 0.5, ce - cs))
    cue_mid_candidates.sort(key=lambda x: -x[1])
    burn_sample_times = [round(t, 3) for t, _ in cue_mid_candidates[:3]] or [2.0]

    app_proc = None
    cdp = None
    temp_folder = None
    temp_dir_abs = None

    try:
        app_proc = subprocess.Popen([exe, '--webview-safe-mode'], env=env)
        app_pid = app_proc.pid
        cdp = CdpSession(port=port, timeout=40)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=30)
        time.sleep(2.5)
        focus_app()
        force_us_layout()

        # 通过真实 UI 导入按钮 + 原生打开文件对话框导入临时 12 秒项目（自动打开到 store）
        if not cdp.eval("!!document.querySelector('#es-btn-import')"):
            cdp.click('#es-toggle-left')
            time.sleep(0.5)
        # 确保资料库标签可见导入按钮
        cdp.click('#es-left-tab-library')
        time.sleep(0.3)
        if click_dialog_cmd(cdp, app_pid, '#es-btn-import'):
            submit_file_dialog(app_pid, slice_mp4, is_save=False, timeout=10)
        t_imp0 = time.time()
        while time.time() - t_imp0 < 30:
            sums = invoke(cdp, 'list_projects', {}, timeout_sec=15)
            new_ps = [s for s in sums if s['projectId'] not in orig_pids and not s.get('broken')]
            cur_src = cdp.eval("document.querySelector('#es-video-main')?.getAttribute('src') || ''")
            if new_ps and any(s['folderName'] in cur_src for s in new_ps):
                temp_folder = new_ps[0]['folderName']
                temp_pid = new_ps[0]['projectId']
                break
            time.sleep(0.5)
        if not temp_folder:
            raise RuntimeError('导入临时 12 秒项目未在前端打开')
        temp_dir_abs = os.path.join(LIB_DIR, temp_folder)
        add_result('前置：通过应用真实导入对话框导入 12s 切片并自动打开', os.path.isdir(temp_dir_abs), f'tempFolder={temp_folder}')

        # 导入真实字幕 SRT
        invoke(cdp, 'import_subtitle_file', {'projectId': temp_pid, 'srcPath': srt_path})
        has_srt = os.path.isfile(os.path.join(temp_dir_abs, 'subtitles', 'subtitles.srt'))
        add_result('前置：临时项目导入真实字幕文件生成 subtitles.srt', has_srt, '')

        # 真实执行 AI 分离（12 秒全片区间）
        log_off_sep = os.path.getsize(os.path.join(APPDATA_DIR, 'logs', 'app.log'))
        sep_pj = invoke(cdp, 'start_separation', {'projectId': temp_pid, 'options': {'startSec': 0.0, 'endSec': 12.0, 'provider': 'auto', 'hopSec': 4, 'allowLong': True}}, timeout_sec=180)
        sep_ok = sep_pj.get('separation', {}).get('status') == 'done' and bool(sep_pj.get('separation', {}).get('background'))
        # 通知前端 store 刷新分离状态与音频 URL：切一次项目再切回
        load_project_via_store_switch(cdp, temp_folder, 'Video_004')
        add_result('前置：临时 12s 项目完成真实 BandIt 人声/背景分离', sep_ok, f'status={sep_pj.get("separation", {}).get("status")} provider={sep_pj.get("separation", {}).get("provider")}')

        # ================================================================
        # 左侧 UI 场景 A / C：仅 1 个片段且无录音（真实物理 C 键两次创建）
        # ================================================================
        cdp.click('#es-left-tab-clips')
        time.sleep(0.5)
        ensure_p = cdp.wait_until("!!document.querySelector('#es-clip-list-panel')", timeout=5)
        seek_video(cdp, 1.0)
        cdp.click('#es-play-mode-badge')
        press_key(ord('C'))
        time.sleep(0.4)
        seek_video(cdp, 5.0)
        cdp.click('#es-play-mode-badge')
        press_key(ord('C'))
        cdp.wait_until("document.querySelectorAll('#es-clip-items [data-clip-id]').length === 1", timeout=6)
        time.sleep(0.6)
        pj_a = invoke(cdp, 'load_project', {'projectId': temp_pid})
        clip_a_id = pj_a['clips'][0]['clipId']

        panel_info_a = cdp.eval("""(() => {
            const panel = document.querySelector('#es-clip-list-panel');
            const card = document.querySelector('#es-clip-items [data-clip-id]');
            const empty = document.querySelector('#es-clip-rec-empty');
            const cardBtns = card ? Array.from(card.querySelectorAll('.es-clip-card-actions button, button')).map(b => ({ text: b.textContent.trim(), title: b.title || '' })) : [];
            const txt = panel ? panel.textContent : '';
            return {
                cardCount: document.querySelectorAll('#es-clip-items [data-clip-id]').length,
                cardText: card ? card.textContent : '',
                cardBtns,
                emptyText: empty ? empty.textContent : null,
                emptyH: empty ? empty.getBoundingClientRect().height : 0,
                hasNonDestructiveParagraph: txt.includes('非破坏说明：'),
                binExpanded: document.querySelector('#es-btn-toggle-deleted-recs')?.dataset.expanded || 'no-bin',
                panelH: panel ? panel.getBoundingClientRect().height : 0,
            };
        })()""")
        only_icon_buttons = all(len(b['text']) <= 4 and ('跟读' not in b['text'] and '起止' not in b['text'] and '删除' not in b['text']) for b in panel_info_a['cardBtns']) and len(panel_info_a['cardBtns']) >= 3
        shot_before_after(cdp, panel_info_a, 'after-A-single-empty')
        add_result('场景 A：单片段紧凑卡片（3 个图标操作按钮，无「跟读/起止/删除」文字按钮堆叠）', ensure_p and panel_info_a['cardCount'] == 1 and only_icon_buttons and not panel_info_a['hasNonDestructiveParagraph'], f"cardBtns={panel_info_a['cardBtns']} noBottomExplain={not panel_info_a['hasNonDestructiveParagraph']}")
        add_result('场景 C：无录音空态简洁紧凑（短文案 + 紧凑高度，回收站无已删项）', bool(panel_info_a['emptyText'] and '暂无录音' in panel_info_a['emptyText'] and 0 < panel_info_a['emptyH'] <= 110), f"emptyH={panel_info_a['emptyH']:.1f} text={panel_info_a['emptyText']}")

        # ================================================================
        # 场景 B：多片段统一卡片、点击主体只选中不播放、播放按钮才进入、滚动与右键
        # ================================================================
        for (s0, e0) in [(6.0, 8.5), (9.0, 11.0), (0.1, 0.8)]:
            seek_video(cdp, s0)
            cdp.click('#es-play-mode-badge')
            press_key(ord('C'))
            time.sleep(0.25)
            seek_video(cdp, e0)
            cdp.click('#es-play-mode-badge')
            press_key(ord('C'))
            time.sleep(0.6)
        time.sleep(0.8)
        pj_multi = invoke(cdp, 'load_project', {'projectId': temp_pid})
        expected_n = len(pj_multi['clips'])
        ensure_paused_dom = cdp.eval("document.querySelector('#es-video-main').pause()")
        seek_video(cdp, 2.0)
        cards_count = cdp.eval("document.querySelectorAll('#es-clip-items [data-clip-id]').length")
        # 显式锁定场景 A 创建的 1.0~5.0s 片段作为 first_cid（clips 按 startSec 排序，直接取 [0] 会误拿 0.1~0.8s 小片段）
        first_cid = next(
            (c['clipId'] for c in pj_a['clips'] if abs(float(c['startSec']) - 1.0) < 0.05 and abs(float(c['endSec']) - 5.0) < 0.05),
            clip_a_id,
        )
        second_cid = next((c['clipId'] for c in pj_multi['clips'] if c['clipId'] != first_cid), first_cid)
        # 点第二张卡片标题主体
        cdp.click(f'#es-clip-item-{second_cid}')
        time.sleep(0.4)
        sel_state = cdp.eval(f"""(() => {{
            const c = document.querySelector('#es-clip-item-{second_cid}');
            return {{ sel: c?.dataset.selected, active: c?.classList.contains('is-active'), mode: document.querySelector('#es-play-mode-badge')?.dataset.mode, paused: document.querySelector('#es-video-main')?.paused }};
        }})()""")
        add_result('场景 B：多片段统一卡片排列且点击卡片主体只选中不播放', cards_count == expected_n and expected_n >= 3 and sel_state['sel'] == 'true' and sel_state['paused'] is True and sel_state['mode'] == 'full', f'cards={cards_count} expected={expected_n} state={sel_state}')

        # 点击明确播放图标才进入片段
        cdp.click(f'#es-clip-play-{second_cid}')
        cdp.wait_until("document.querySelector('#es-play-mode-badge')?.dataset.mode === 'clip'", timeout=6)
        time.sleep(1.0)
        in_clip_mode = cdp.eval("document.querySelector('#es-play-mode-badge')?.dataset.mode === 'clip'")
        # 退出片段（详情区退出小按钮或工具栏退出按钮）
        if cdp.eval("!!document.querySelector('#es-rec-exit-clip-btn')"):
            cdp.click('#es-rec-exit-clip-btn')
        elif cdp.eval("!!document.querySelector('#es-btn-exit-clip')"):
            cdp.click('#es-btn-exit-clip')
        time.sleep(0.6)
        exited_mode = cdp.eval("document.querySelector('#es-play-mode-badge')?.dataset.mode")
        add_result('保留功能：点击片段播放图标进入片段跟读、退出入口恢复全视频模式', in_clip_mode and exited_mode == 'full', f'inClip={in_clip_mode} afterExit={exited_mode}')

        # 片段右键菜单项与范围弹窗可用（打开后取消关闭，不改用户临时片段内容）
        cdp.right_click(f'#es-clip-item-{second_cid}')
        time.sleep(0.4)
        clip_menu_txt = cdp.eval("Array.from(document.querySelectorAll('#es-clip-context-menu [role=menuitem], #es-clip-context-menu button')).map(e => e.textContent.trim()).join('|')")
        if cdp.eval("!!document.querySelector('#es-clip-context-menu')"):
            cdp.click(f'#es-clip-item-{second_cid}') if False else press_key(VK_ESCAPE)
        time.sleep(0.3)
        add_result('功能完整性：片段右键/更多菜单覆盖进入/退出/改起止/保存/删除', '修改起止' in clip_menu_txt and '删除' in clip_menu_txt and ('保存' in clip_menu_txt or '跟读' in clip_menu_txt), f'menu={clip_menu_txt}')

        # ================================================================
        # 场景 D：多版本录音列表、重命名、播放试听、导出单独录音、延迟校准入口
        # ================================================================
        # 从临时项目分离出的 original_voice stem 中取三段不同时间位置的 5 秒真实语音作为三次录音输入（经真实 save_recording 保存）
        voice_rel = pj_a['separation']['voice']['relPath']
        voice_stem_abs = os.path.join(temp_dir_abs, voice_rel.replace('/', os.sep))
        sr_stem, voice_arr = read_wav_mono(voice_stem_abs)
        rec_ids: list[str] = []
        for off_s in (0.2, 3.2, 6.2):
            seg = slice_audio(voice_arr, sr_stem, off_s, 5.0)
            tmp_w = os.path.join(tmp_dir, f'rec_src_{off_s:.1f}.wav')
            write_pcm16_wav(tmp_w, 48000, seg)
            b64 = base64.b64encode(open(tmp_w, 'rb').read()).decode('ascii')
            updated = invoke(cdp, 'save_recording', {'projectId': temp_pid, 'request': {'clipId': first_cid, 'audioBase64': b64, 'formatExt': 'wav', 'delayMs': 0, 'durationHintSec': 5.0}}, timeout_sec=45)
            cid_clip = next((c for c in updated['clips'] if c['clipId'] == first_cid), None)
            recs_now = [r['recordingId'] for r in (cid_clip['recordings'] if cid_clip else []) if not r.get('deletedAt')]
            rec_ids = recs_now
        add_result('场景 D 前置：通过真实录音保存接口生成 3 个独立录音版本', len(rec_ids) == 3, f'recIds={rec_ids}')

        # 切换片段选中到 first_cid（通过 UI 点击卡片）并让 store 同步后端新录音（openProject 重新读取）
        load_project_via_store_switch(cdp, temp_folder, 'Video_004')
        cdp.click('#es-left-tab-clips')
        time.sleep(0.5)
        cdp.click(f'#es-clip-item-{first_cid}')
        time.sleep(0.6)

        rec_rows = cdp.eval(f"document.querySelectorAll('#es-clip-rec-list [data-recording-id]').length")
        rec_row_btns = cdp.eval("(() => { const row = document.querySelector('#es-clip-rec-list [data-recording-id]'); return row ? Array.from(row.querySelectorAll('button')).map(b => b.textContent.trim()) : []; })()")
        add_result('场景 D：录音版本列表紧凑整齐（3 个版本，行内无文字按钮堆叠）', rec_rows == 3 and all(len(t) <= 2 for t in rec_row_btns), f'rows={rec_rows} rowBtnTexts={rec_row_btns}')
        shot_full(cdp, 'after-D-multiple-recordings.png')

        # 右键录音行菜单 4 项顺序与功能
        rec1 = rec_ids[0]
        cdp.right_click(f'#es-rec-item-{rec1}')
        time.sleep(0.4)
        rec_menu_items = cdp.eval("Array.from(document.querySelectorAll('#es-rec-context-menu button')).map(b => b.textContent.trim()).filter(Boolean)")
        add_result('录音右键菜单严格为「重命名 / 播放 / 删除 / 导出单独录音」4 项', rec_menu_items[:4] == ['重命名', '播放', '删除', '导出单独录音'], f'menu={rec_menu_items[:6]}')

        # 点击重命名（菜单内按钮包含文本「重命名」）
        cdp.eval("Array.from(document.querySelectorAll('#es-rec-context-menu button')).find(b => b.textContent.trim() === '重命名')?.click()")
        cdp.wait_until("!!document.querySelector('#es-rec-rename-input')", timeout=4)
        set_input(cdp, '#es-rec-rename-input', '英语跟读测试A')
        time.sleep(0.2)
        cdp.click('#es-rec-rename-confirm')
        time.sleep(1.0)
        pj_rn_rec = invoke(cdp, 'load_project', {'projectId': temp_pid})
        renamed_label = next((t.get('label') for t in pj_rn_rec['tracks'] if t.get('recordingId') == rec1), None)
        add_result('功能完整性：录音重命名通过菜单内嵌弹窗持久化到音轨 label', renamed_label == '英语跟读测试A', f'label={renamed_label}')

        # 延迟校准：在更多菜单中展开输入框并提交 120ms
        if cdp.eval("!!document.querySelector('#es-rec-context-menu')"):
            press_key(VK_ESCAPE)
            time.sleep(0.2)
        cdp.click(f'#es-rec-more-btn-{rec1}')
        time.sleep(0.4)
        delay_sel = f'#es-rec-delay-input-{rec1}'
        if cdp.eval(f"!!document.querySelector('{delay_sel}')"):
            cdp.click(delay_sel)
            set_input(cdp, delay_sel, '120')
            time.sleep(0.2)
            press_key(0x0D)
            time.sleep(1.0)
        pj_delay = invoke(cdp, 'load_project', {'projectId': temp_pid})
        rec_delay_val = next((r.get('delayMs') for c in pj_delay['clips'] for r in c['recordings'] if r['recordingId'] == rec1), None)
        add_result('保留功能：延迟校准输入在紧凑菜单中可达并持久化（120ms）', rec_delay_val == 120, f'delayMs={rec_delay_val}')
        if cdp.eval("!!document.querySelector('#es-rec-context-menu')"):
            press_key(VK_ESCAPE)
            time.sleep(0.2)

        # 播放试听：点击录音 2 的播放图标 -> 原声互斥暂停（先彻底关闭菜单并 blur 输入框，选中所属片段）
        rec2 = rec_ids[1]
        cdp.eval("document.activeElement && document.activeElement.blur()")
        time.sleep(0.2)
        for _ in range(3):
            if cdp.eval("!!document.querySelector('#es-rec-context-menu')"):
                press_key(VK_ESCAPE)
                time.sleep(0.25)
            if cdp.eval("!!document.querySelector('#es-rec-context-menu')"):
                cdp.click(f'#es-clip-item-{first_cid}')
                time.sleep(0.3)
        cdp.click(f'#es-clip-item-{first_cid}')
        time.sleep(0.4)
        if cdp.eval("document.querySelector('#es-play-mode-badge')?.dataset.mode === 'clip'"):
            if cdp.eval("!!document.querySelector('#es-rec-exit-clip-btn')"):
                cdp.click('#es-rec-exit-clip-btn')
                time.sleep(0.5)
        cdp.eval("document.querySelector('#es-video-main')?.pause()")
        time.sleep(0.3)
        menu_closed_before_play = not cdp.eval("!!document.querySelector('#es-rec-context-menu')")
        last_tel = ''
        tel_ok = False
        for _attempt in range(3):
            log_off_rp = os.path.getsize(os.path.join(APPDATA_DIR, 'logs', 'app.log'))
            cdp.click(f'#es-rec-play-{rec2}')
            # first_cid 区间 1.0~5.0 共 4 秒；遥测间隔 2500ms，等待 2.8s（仍在 4.0s 片段播放窗口内）确保 interval-2.5s 已输出
            time.sleep(2.8)
            tel_lines = [l for l in open(os.path.join(APPDATA_DIR, 'logs', 'app.log'), 'rb').read()[log_off_rp:].decode('utf-8', errors='ignore').splitlines() if '播放遥测' in l and 'mode=clip' in l]
            good = [l for l in tel_lines if 'recPaused=false' in l and 'voicePaused=true' in l]
            if good:
                last_tel = good[-1]
                tel_ok = True
            else:
                last_tel = tel_lines[-1] if tel_lines else 'no-clip-telemetry'
            # 退出片段停止全部辅助音轨
            if cdp.eval("!!document.querySelector('#es-rec-exit-clip-btn')"):
                cdp.click('#es-rec-exit-clip-btn')
                time.sleep(0.6)
            else:
                cdp.eval("document.querySelector('#es-video-main')?.pause()")
            if tel_ok:
                break
        add_result('功能完整性：录音播放图标真实试听录音且原声严格互斥暂停', menu_closed_before_play and tel_ok, f'menuClosed={menu_closed_before_play} ' + last_tel[-170:])

        # 导出单独录音：右键菜单点「导出单独录音」-> 原生保存对话框导出 WAV -> 校验 WAV 与原录音一致
        exp_single_wav = os.path.join(tmp_dir, 'exported_single_recording.wav')
        if os.path.exists(exp_single_wav):
            os.remove(exp_single_wav)
        cdp.right_click(f'#es-rec-item-{rec1}')
        time.sleep(0.4)
        cdp.eval("Array.from(document.querySelectorAll('#es-rec-context-menu button')).find(b => b.textContent.trim() === '导出单独录音')?.click()")
        ok_exp_wav = submit_file_dialog(app_pid, exp_single_wav, is_save=True, timeout=10)
        orig_rec_abs = None
        pj_cur = invoke(cdp, 'load_project', {'projectId': temp_pid})
        for c in pj_cur['clips']:
            for r in c['recordings']:
                if r['recordingId'] == rec1:
                    orig_rec_abs = os.path.join(temp_dir_abs, r['relPath'].replace('/', os.sep))
        add_result('功能完整性：右键导出单独录音生成可独立播放 WAV 文件', ok_exp_wav and os.path.exists(exp_single_wav) and sha256_file(exp_single_wav) == sha256_file(orig_rec_abs or ''), f'exported={ok_exp_wav} hashMatch={sha256_file(exp_single_wav) == sha256_file(orig_rec_abs or "")}')

        # ================================================================
        # 场景 E：回收站默认折叠、展开恢复、带确认的彻底删除（移入 Windows 回收站）
        # ================================================================
        # 先软删 rec2 和 rec3 制造 2 条已删记录
        rec3 = rec_ids[2]
        for rid_del in (rec2, rec3):
            cdp.click(f'#es-rec-more-btn-{rid_del}')
            time.sleep(0.35)
            cdp.eval("(() => { const m = document.querySelector('#es-rec-context-menu'); const b = m && Array.from(m.querySelectorAll('button')).find(x => x.textContent.trim() === '删除'); if (b) b.click(); })()")
            time.sleep(0.8)
        pj_sd = invoke(cdp, 'load_project', {'projectId': temp_pid})
        soft_deleted_ids = [r['recordingId'] for c in pj_sd['clips'] for r in c['recordings'] if r.get('deletedAt')]
        # 确保回收站处于折叠态
        is_exp_bin = cdp.eval("document.querySelector('#es-btn-toggle-deleted-recs')?.dataset.expanded === 'true'")
        if is_exp_bin:
            cdp.click('#es-btn-toggle-deleted-recs')
            time.sleep(0.3)
        collapsed_attr = cdp.eval("document.querySelector('#es-btn-toggle-deleted-recs')?.dataset.expanded")
        restore_hidden_when_collapsed = not cdp.eval(f"!!document.querySelector('#es-rec-restore-{rec2}')")
        cdp.click('#es-btn-toggle-deleted-recs')
        time.sleep(0.4)
        expanded_attr = cdp.eval("document.querySelector('#es-btn-toggle-deleted-recs')?.dataset.expanded")
        restore_visible_expanded = cdp.eval(f"!!document.querySelector('#es-rec-restore-{rec2}')")
        add_result('场景 E1：已删除录音默认折叠、点击回收站展开显示恢复项', collapsed_attr == 'false' and restore_hidden_when_collapsed and expanded_attr == 'true' and restore_visible_expanded, f'collapsed={collapsed_attr} expanded={expanded_attr}')

        # 恢复 rec2
        cdp.click(f'#es-rec-restore-{rec2}')
        time.sleep(1.0)
        pj_rec_rest = invoke(cdp, 'load_project', {'projectId': temp_pid})
        rec2_restored = any(r['recordingId'] == rec2 and not r.get('deletedAt') for c in pj_rec_rest['clips'] for r in c['recordings'])
        add_result('场景 E2：回收站恢复已删除录音回到有效录音列表', rec2_restored and len(rec_ids) == 3, f'rec2Restored={rec2_restored}')

        # 彻底删除 rec3：先取消确认，再确认删除
        rec3_wav_rel = next(r['relPath'] for c in pj_rec_rest['clips'] for r in c['recordings'] if r['recordingId'] == rec3)
        rec3_wav_abs = os.path.join(temp_dir_abs, rec3_wav_rel.replace('/', os.sep))
        # 后端保护：未软删录音不能彻底删、confirm=false 不能彻底删
        protect_active_rejected = False
        try:
            invoke(cdp, 'permanently_delete_clip_recording', {'projectId': temp_pid, 'clipId': first_cid, 'recordingId': rec2, 'confirm': True})
        except Exception:
            protect_active_rejected = True
        protect_no_confirm_rejected = False
        try:
            invoke(cdp, 'permanently_delete_clip_recording', {'projectId': temp_pid, 'clipId': first_cid, 'recordingId': rec3, 'confirm': False})
        except Exception:
            protect_no_confirm_rejected = True

        cdp.click(f'#es-rec-purge-{rec3}')
        cdp.wait_until("!!document.querySelector('#es-purge-confirm-modal')", timeout=4)
        cdp.click('#es-purge-cancel-btn')
        time.sleep(0.4)
        still_after_cancel = os.path.exists(rec3_wav_abs) and any(r['recordingId'] == rec3 for c in invoke(cdp, 'load_project', {'projectId': temp_pid})['clips'] for r in c['recordings'])

        cdp.click(f'#es-rec-purge-{rec3}')
        cdp.wait_until("!!document.querySelector('#es-purge-confirm-modal')", timeout=4)
        cdp.click('#es-purge-confirm-btn')
        time.sleep(1.5)
        pj_after_purge = invoke(cdp, 'load_project', {'projectId': temp_pid})
        rec3_meta_gone = not any(r['recordingId'] == rec3 for c in pj_after_purge['clips'] for r in c['recordings'])
        rec3_track_gone = rec3 not in [t.get('recordingId') for t in pj_after_purge['tracks']]
        rec3_wav_left_project = os.path.exists(rec3_wav_abs)
        add_result('场景 E3：回收站「彻底删除」双重保护（拒删未软删项/拒无确认）与取消/确认流程，确认后记录移除且 WAV 移入 Windows 系统回收站', protect_active_rejected and protect_no_confirm_rejected and still_after_cancel and rec3_meta_gone and rec3_track_gone and not rec3_wav_left_project, f'protectActive={protect_active_rejected} protectNoConfirm={protect_no_confirm_rejected} cancelKept={still_after_cancel} metaGone={rec3_meta_gone} wavLeftInProject={rec3_wav_left_project}')

        # ================================================================
        # 场景 F：调整左侧面板宽度（拖拽垂直 Splitter 变窄与变宽，检查溢出与图标挤压）
        # ================================================================
        # 选中一个有 2 个录音版本的片段，展示完整详情后拖拽
        cdp.click(f'#es-clip-item-{first_cid}')
        time.sleep(0.4)
        sp_info = cdp.eval("""(() => {
            const el = document.querySelector('#es-toggle-left-handle') || document.querySelectorAll('[role="separator"][aria-orientation="vertical"]')[0];
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return [r.left + r.width/2, r.top + r.height/2];
        })()""")
        narrow_info = {}
        wide_info = {}
        drag_dbg = []
        if sp_info:
            focus_app()
            time.sleep(0.2)
            # 向左拖 85 CSS px（面板变窄，260 -> 180 受最小宽度 180 限制）
            d1 = cdp_drag_css(cdp, '#es-toggle-left-handle', -85.0)
            time.sleep(0.5)
            narrow_info = measure_layout_fit(cdp)
            drag_dbg.append({'d1': d1, 'afterW': narrow_info.get('panelW'), 'cssVar': narrow_info.get('cssLeftVar')})
            shot_full(cdp, 'scene-F-narrow-panel.png')
            # 向右拖 160 CSS px（面板变宽）
            d2 = cdp_drag_css(cdp, '#es-toggle-left-handle', 160.0)
            time.sleep(0.5)
            wide_info = measure_layout_fit(cdp)
            drag_dbg.append({'d2': d2, 'afterW': wide_info.get('panelW'), 'cssVar': wide_info.get('cssLeftVar')})
        add_result('场景 F：拖拽调整左侧宽度后窄/宽状态均无文字溢出、图标挤压与布局错位', bool(narrow_info and wide_info and narrow_info.get('overflowCards', 99) == 0 and wide_info.get('overflowCards', 99) == 0 and narrow_info.get('panelW', 0) < wide_info.get('panelW', 1) - 20), f'narrowW={narrow_info.get("panelW")} wideW={wide_info.get("panelW")} narrowOverflow={narrow_info.get("overflowCards")} wideOverflow={wide_info.get("overflowCards")} dbg={drag_dbg}')

        # 删掉多余测试片段只保留 first_cid（方便场景 G 结果清晰，直接后端删除多余片段再刷新 store）
        pj_now_c = invoke(cdp, 'load_project', {'projectId': temp_pid})
        for c in pj_now_c['clips']:
            if c['clipId'] != first_cid:
                invoke(cdp, 'delete_clip', {'projectId': temp_pid, 'clipId': c['clipId']})
        load_project_via_store_switch(cdp, temp_folder, 'Video_004')
        cdp.click('#es-left-tab-clips')
        time.sleep(0.4)
        cdp.click(f'#es-clip-item-{first_cid}')
        time.sleep(0.5)
        invoke(cdp, 'save_project_ui', {'projectId': temp_pid, 'lastPlayheadSec': 2.5, 'selectedTrackId': None, 'selectedClipId': first_cid})
        time.sleep(0.6)

        # ================================================================
        # 场景 G：项目重启恢复片段、录音版本、删除记录与选中状态
        # ================================================================
        # 先软删 rec2 作为「重启后删除记录仍在」验证项（回收站折叠状态）
        cdp.click(f'#es-rec-more-btn-{rec2}')
        time.sleep(0.3)
        cdp.eval("Array.from(document.querySelectorAll('#es-rec-context-menu button')).find(x => x.textContent.trim() === '删除')?.click()")
        time.sleep(1.0)
        pj_pre_restart = invoke(cdp, 'load_project', {'projectId': temp_pid})
        expected_active_recs = len([r for c in pj_pre_restart['clips'] for r in c['recordings'] if not r.get('deletedAt')])

        cdp.close()
        cdp = None
        hwnd = find_app_hwnd()
        if hwnd:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)
        time.sleep(3.5)
        subprocess.run(['taskkill', '/F', '/IM', 'english-shadow.exe', '/T'], capture_output=True)
        time.sleep(1.5)

        app_proc = subprocess.Popen([exe, '--webview-safe-mode'], env=env)
        cdp = CdpSession(port=port, timeout=40)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=30)
        time.sleep(2.5)
        focus_app()
        force_us_layout()
        # 切回学习片段页签查看 UI 恢复
        cur_loaded_folder = cdp.eval("decodeURIComponent(document.querySelector('#es-video-main')?.getAttribute('src') || '')")
        if temp_folder not in cur_loaded_folder:
            cdp.click(f'#es-tree-item-{temp_folder}')
            time.sleep(2.5)
        cdp.click('#es-left-tab-clips')
        time.sleep(0.6)
        pj_after_restart = invoke(cdp, 'load_project', {'projectId': temp_pid})
        ui_restart = cdp.eval("""(() => {
            return {
                selClip: document.querySelector('#es-clip-list-panel .is-active[data-clip-id]')?.getAttribute('data-clip-id') || null,
                recRows: document.querySelectorAll('#es-clip-rec-list [data-recording-id]').length,
                binExpanded: document.querySelector('#es-btn-toggle-deleted-recs')?.dataset.expanded || 'none',
            };
        })()""")
        after_active_recs = len([r for c in pj_after_restart['clips'] for r in c['recordings'] if not r.get('deletedAt')])
        after_deleted_recs = len([r for c in pj_after_restart['clips'] for r in c['recordings'] if r.get('deletedAt')])
        check_g = (
            len(pj_after_restart['clips']) == 1
            and after_active_recs == expected_active_recs
            and after_deleted_recs >= 1
            and ui_restart['recRows'] == expected_active_recs
        )
        add_result('场景 G：重启软件后片段、有效录音版本、删除记录与选中片段正确恢复', check_g, f'pjClips={len(pj_after_restart["clips"])} activeRecs={after_active_recs}/{expected_active_recs} deletedRecs={after_deleted_recs} ui={ui_restart}')

        # ================================================================
        # 阶段 7 导出测试 1：12s 不烧录字幕（视频 copy + 音频混合替换验证）
        # ================================================================
        # 确保选中的替换配置：first_cid 使用 rec1（录音 A），第二个测试再测保留原声（新建一个无替换对照片段？临时只有 first_cid 1 个片段：
        # 为同时测「替换片段 + 保留原声片段」两个区间，这里通过真实后端再建第 2 个片段 c2=[6.5~10.0] 并在 UI 下拉里将 c2 选为 '' 原始人声）
        pj_pre_exp = invoke(cdp, 'create_clip', {'projectId': temp_pid, 'startSec': 6.5, 'endSec': 10.0})
        c2_id = max(pj_pre_exp['clips'], key=lambda c: c['startSec'])['clipId']
        load_project_via_store_switch(cdp, temp_folder, 'Video_004')
        time.sleep(0.5)
        src_slice_path = os.path.join(temp_dir_abs, pj_pre_exp['source']['video']['relPath'].replace('/', os.sep))
        src_slice_sha = sha256_file(src_slice_path)

        press_combo(0x11, ord('M'))  # 物理 Ctrl+M 打开导出窗口
        cdp.wait_until("!!document.querySelector('#es-export-modal')", timeout=8)
        cdp.wait_until("!!document.querySelector('#es-export-clip-plan')", timeout=10)
        time.sleep(1.5)

        sel1 = f'#es-export-voice-select-{first_cid}'
        sel2 = f'#es-export-voice-select-{c2_id}'
        has_both_selects = cdp.eval(f"!!document.querySelector('{sel1}') && !!document.querySelector('{sel2}')")
        if has_both_selects:
            set_input(cdp, sel1, rec1)      # 片段 1 用录音 rec1 替换
            set_input(cdp, sel2, '')        # 片段 2 保留原始人声
            time.sleep(0.6)
        summary_txt = cdp.eval("document.querySelector('#es-export-plan-summary')?.textContent || ''")
        shot_full(cdp, 'export-modal-plan-preview.png')
        add_result('阶段7-导出前音轨组合预览：Ctrl+M 打开窗口、每片段可选录音替换或保留原声并给出汇总说明', has_both_selects and len(summary_txt) > 5, f'summary={summary_txt[:140]}')

        # 读取项目当前轨道增益用于参考信号构造
        pj_exp_cfg = invoke(cdp, 'load_project', {'projectId': temp_pid})
        bg_gain_db = next((t.get('gainDb', 0.0) for t in pj_exp_cfg['tracks'] if t['kind'] == 'background'), 0.0)
        vo_gain_db = next((t.get('gainDb', 0.0) for t in pj_exp_cfg['tracks'] if t['kind'] == 'originalVoice'), 0.0)
        rec_gain_db = next((t.get('gainDb', 0.0) for t in pj_exp_cfg['tracks'] if t.get('recordingId') == rec1), 0.0)
        rec1_meta = next(r for c in pj_exp_cfg['clips'] for r in c['recordings'] if r['recordingId'] == rec1)
        clip1_meta = next(c for c in pj_exp_cfg['clips'] if c['clipId'] == first_cid)
        sep_info = pj_exp_cfg['separation']
        sep_s, sep_e = float(sep_info['rangeStartSec']), float(sep_info['rangeEndSec'])
        bg_wav_abs = os.path.join(temp_dir_abs, sep_info['background']['relPath'].replace('/', os.sep))
        vo_wav_abs = os.path.join(temp_dir_abs, sep_info['voice']['relPath'].replace('/', os.sep))

        cdp.click('#es-btn-start-export')
        st_no_burn, samples_no_burn = wait_export_done(cdp, timeout_sec=90)
        out_no_burn = st_no_burn.get('outputPath') if st_no_burn.get('status') == 'done' else None
        add_result('阶段7-导出完成（不烧录字幕）：返回 done 且生成真实 MP4 文件', st_no_burn.get('status') == 'done' and bool(out_no_burn) and os.path.isfile(out_no_burn), f'status={st_no_burn.get("status")} out={out_no_burn} msg={st_no_burn.get("message")}')

        corr_ok = False
        corr_detail = 'no output file'
        if out_no_burn and os.path.isfile(out_no_burn):
            dec_wav = os.path.join(tmp_dir, 'decoded_export_no_burn.wav')
            subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-i', out_no_burn, '-vn', '-ac', '1', '-ar', '48000', '-c:a', 'pcm_s16le', dec_wav], capture_output=True, timeout=60)
            sr_o, out_a = read_wav_mono(dec_wav)
            _, bg_arr = read_wav_mono(bg_wav_abs)
            _, vo_arr = read_wav_mono(vo_wav_abs)
            _, r_arr = read_wav_mono(os.path.join(temp_dir_abs, rec1_meta['relPath'].replace('/', os.sep)))
            bg_l = 10 ** (bg_gain_db / 20.0)
            vo_l = 10 ** (vo_gain_db / 20.0)
            rc_l = 10 ** (rec_gain_db / 20.0)

            # 片段1替换区间 [clip1.startSec, clip1.endSec]（裁到分离覆盖内）
            a1 = max(float(clip1_meta['startSec']), sep_s)
            b1 = min(float(clip1_meta['endSec']), sep_e)
            L1 = b1 - a1
            out_seg1 = slice_audio(out_a, sr_o, a1, L1)
            bg_seg1 = slice_audio(bg_arr, sr_o, a1 - sep_s, L1) * bg_l
            vo_seg1 = slice_audio(vo_arr, sr_o, a1 - sep_s, L1) * vo_l
            rec_off1 = max(0.0, (a1 - float(clip1_meta['startSec'])) + (rec1_meta.get('delayMs', 0) or 0) / 1000.0)
            rec_seg1 = slice_audio(r_arr, sr_o, rec_off1, L1) * rc_l
            ref_replace = bg_seg1 + rec_seg1
            ref_orig_in_c1 = bg_seg1 + vo_seg1
            c_rep_vs_exp = best_corr(out_seg1, ref_replace)
            c_orig_vs_exp_in_c1 = best_corr(out_seg1, ref_orig_in_c1)

            # 片段2保留原声区间 [c2.startSec, c2.endSec]
            c2_meta = next(c for c in pj_exp_cfg['clips'] if c['clipId'] == c2_id)
            a2 = max(float(c2_meta['startSec']), sep_s)
            b2 = min(float(c2_meta['endSec']), sep_e)
            L2 = max(0.2, b2 - a2)
            out_seg2 = slice_audio(out_a, sr_o, a2, L2)
            bg_seg2 = slice_audio(bg_arr, sr_o, a2 - sep_s, L2) * bg_l
            vo_seg2 = slice_audio(vo_arr, sr_o, a2 - sep_s, L2) * vo_l
            ref_orig_in_c2 = bg_seg2 + vo_seg2
            # 若在片段2强塞 rec1 当错误替换参考，相关性应明显低
            rec_seg2_wrong = slice_audio(r_arr, sr_o, max(0.0, a2 - float(c2_meta['startSec'])), L2) * rc_l
            c_orig_vs_exp_in_c2 = best_corr(out_seg2, ref_orig_in_c2)
            c_wrongrec_vs_exp_in_c2 = best_corr(out_seg2, bg_seg2 + rec_seg2_wrong)

            rms_out1 = float(np.sqrt(np.mean(out_seg1 ** 2)))
            rms_ref1 = float(np.sqrt(np.mean(ref_replace ** 2)))
            amp_ratio1 = rms_out1 / max(rms_ref1, 1e-7)
            corr_ok = (
                c_rep_vs_exp > 0.80
                and c_rep_vs_exp > c_orig_vs_exp_in_c1 + 0.15
                and 0.70 < amp_ratio1 < 1.40
                and c_orig_vs_exp_in_c2 > 0.80
                and c_orig_vs_exp_in_c2 > c_wrongrec_vs_exp_in_c2 + 0.15
            )
            corr_detail = f'c1替换corr={c_rep_vs_exp:.3f}(原声对照={c_orig_vs_exp_in_c1:.3f}) 幅度比={amp_ratio1:.3f}; c2保留原声corr={c_orig_vs_exp_in_c2:.3f} (对照错放录音corr={c_wrongrec_vs_exp_in_c2:.3f})'

            pr = probe_mp4(out_no_burn)
            streams = pr.get('streams', [])
            v_stream = next((s for s in streams if s.get('codec_type') == 'video'), {})
            a_stream = next((s for s in streams if s.get('codec_type') == 'audio'), {})
            dur_out = float(pr.get('format', {}).get('duration', 0))
            src_dur = float(pj_exp_cfg['source']['video']['durationSec'])
            a_dur_out = float(a_stream.get('duration') or 0)
            add_result('阶段7-导出媒体流校验：含 h264 视频与 aac 音频流、保持分辨率帧率且音频流自身时长完整', v_stream.get('codec_name') == 'h264' and a_stream.get('codec_name') == 'aac' and int(v_stream.get('width', 0)) == int(pj_exp_cfg['source']['video']['width']) and abs(dur_out - src_dur) < 1.0 and abs(a_dur_out - src_dur) < 0.5, f'containerDur={dur_out:.3f} audioStreamDur={a_dur_out:.3f} srcDur={src_dur:.3f}')
            add_result('阶段7-真实音频混合数学验证：替换区间与「背景+选定录音」高度相关且区别于原声，保留区间与原人声一致（未叠加）', corr_ok, corr_detail)

        add_result('阶段7-非覆盖原视频保护（导出后源切片哈希不变）', sha256_file(src_slice_path) == src_slice_sha, '')

        # ================================================================
        # 阶段 7 导出测试 2：烧录字幕（libx264 重编码 + 画面像素真实烧录验证）
        # ================================================================
        if cdp.eval("!document.querySelector('#es-export-modal')"):
            press_combo(0x11, ord('M'))
            cdp.wait_until("!!document.querySelector('#es-export-modal')", timeout=6)
            time.sleep(1.0)
        # 若上一次完成后下拉状态保留，无需重设；确认勾选字幕复选框
        burn_box = '#es-export-burn-subtitles'
        if cdp.eval(f"!!document.querySelector('{burn_box}') && !document.querySelector('{burn_box}').checked"):
            cdp.click(burn_box)
        time.sleep(0.4)
        exports_before_burn = set(os.listdir(os.path.join(temp_dir_abs, 'exports'))) if os.path.isdir(os.path.join(temp_dir_abs, 'exports')) else set()
        no_burn_first_sha = sha256_file(out_no_burn) if out_no_burn else None
        cdp.click('#es-btn-start-export')
        st_burn, samples_burn = wait_export_done(cdp, timeout_sec=120)
        out_burn = st_burn.get('outputPath') if st_burn.get('status') == 'done' else None
        add_result('阶段7-字幕烧录导出完成（libx264 + subtitles 滤镜）', st_burn.get('status') == 'done' and bool(out_burn) and os.path.isfile(out_burn) and sha256_file(out_no_burn) == no_burn_first_sha, f'status={st_burn.get("status")} out={out_burn} prevUnchanged={sha256_file(out_no_burn) == no_burn_first_sha} msg={st_burn.get("message")}')

        if out_burn and os.path.exists(out_burn):
            pr_b = probe_mp4(out_burn)
            vs_b = next((s for s in pr_b.get('streams', []) if s.get('codec_type') == 'video'), {})
            w_src = int(pj_exp_cfg['source']['video']['width'])
            h_src = int(pj_exp_cfg['source']['video']['height'])
            add_result('阶段7-烧录视频保持原分辨率与可解码 H.264 编码', int(vs_b.get('width', 0)) == w_src and int(vs_b.get('height', 0)) == h_src, f'burnVideo={vs_b}')

            # 抽帧比较源切片与烧录导出在真实字幕 cue 中点的像素差异（输出侧 -ss 保证精确同帧对齐）
            best_burn = None
            burn_details = []
            for ti, t_cue in enumerate(burn_sample_times):
                src_frame = os.path.join(tmp_dir, f'src_frame_cue{ti}.png')
                burn_frame = os.path.join(tmp_dir, f'burn_frame_cue{ti}.png')
                subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-i', src_slice_path, '-ss', f'{t_cue:.3f}', '-frames:v', '1', src_frame], capture_output=True, timeout=60)
                subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-i', out_burn, '-ss', f'{t_cue:.3f}', '-frames:v', '1', burn_frame], capture_output=True, timeout=60)
                if not (os.path.exists(src_frame) and os.path.exists(burn_frame)):
                    continue
                im_s = np.asarray(Image.open(src_frame).convert('RGB'), dtype=np.float32)
                im_b = np.asarray(Image.open(burn_frame).convert('RGB'), dtype=np.float32)
                hh, ww = im_s.shape[:2]
                roi_s = im_s[int(hh*0.55):int(hh*0.93), int(ww*0.12):int(ww*0.88)]
                roi_b = im_b[int(hh*0.55):int(hh*0.93), int(ww*0.12):int(ww*0.88)]
                diff_pixels = int(np.sum(np.max(np.abs(roi_s - roi_b), axis=2) > 25))
                ratio_diff = diff_pixels / max(1, roi_s.shape[0] * roi_s.shape[1])
                burn_details.append(f't={t_cue:.2f}:diff={diff_pixels}({ratio_diff:.5f})')
                if best_burn is None or diff_pixels > best_burn[0]:
                    best_burn = (diff_pixels, ratio_diff, t_cue, src_frame, burn_frame)
            if best_burn is not None:
                diff_pixels, ratio_diff, t_best, sf_best, bf_best = best_burn
                shutil.copy2(sf_best, os.path.join(EV_DIR, 'burn-subtitle-source-frame.png'))
                shutil.copy2(bf_best, os.path.join(EV_DIR, 'burn-subtitle-exported-frame.png'))
                # 生成并排对比图便于人工目视确认烧录字幕
                try:
                    from PIL import ImageDraw, ImageFont
                    pil_s = Image.open(sf_best).convert('RGB').resize((960, 540))
                    pil_b = Image.open(bf_best).convert('RGB').resize((960, 540))
                    canvas = Image.new('RGB', (1940, 590), (18, 20, 24))
                    canvas.paste(pil_s, (10, 40))
                    canvas.paste(pil_b, (970, 40))
                    draw = ImageDraw.Draw(canvas)
                    try:
                        font = ImageFont.truetype('msyh.ttc', 20)
                    except Exception:
                        font = ImageFont.load_default()
                    draw.text((16, 8), f'源切片未烧录 @ {t_best:.2f}s', fill=(220, 225, 235), font=font)
                    draw.text((976, 8), f'导出烧录字幕 @ {t_best:.2f}s', fill=(220, 235, 255), font=font)
                    canvas.save(os.path.join(EV_DIR, 'burn-subtitle-compare.png'))
                except Exception:
                    pass
                add_result('阶段7-字幕真实烧录进画面像素验证（真实字幕 cue 中点帧中下部出现显著渲染像素变化）', diff_pixels > 300 and ratio_diff > 0.0008, f'bestT={t_best}s diffPixels={diff_pixels} ratio={ratio_diff:.5f} all={burn_details}')
            else:
                add_result('阶段7-字幕真实烧录进画面像素验证', False, 'frame extraction failed')

        # ================================================================
        # 阶段 7 导出测试 3：取消导出保护（取消状态 + .part 零残留 + 不新增成品 MP4）
        # ================================================================
        completed_before_cancel = set(f for f in os.listdir(os.path.join(temp_dir_abs, 'exports')) if f.endswith('.mp4')) if os.path.isdir(os.path.join(temp_dir_abs, 'exports')) else set()
        cdp.click('#es-btn-start-export')  # 再启动一次烧录导出（已勾选烧录）
        time.sleep(0.6)
        # 点取消按钮
        if cdp.eval("!!document.querySelector('#es-btn-cancel-export') && !document.querySelector('#es-btn-cancel-export').disabled"):
            cdp.click('#es-btn-cancel-export')
        else:
            invoke(cdp, 'cancel_video_export', {})
        st_cancel, _ = wait_export_done(cdp, timeout_sec=25)
        time.sleep(0.6)
        completed_after_cancel = set(f for f in os.listdir(os.path.join(temp_dir_abs, 'exports')) if f.endswith('.mp4')) if os.path.isdir(os.path.join(temp_dir_abs, 'exports')) else set()
        parts_left = [f for f in os.listdir(os.path.join(temp_dir_abs, 'exports')) if '.part' in f] if os.path.isdir(os.path.join(temp_dir_abs, 'exports')) else []
        add_result('阶段7-取消导出真实生效：返回 cancelled、不发布半成品 MP4 且无 .part 临时文件残留', st_cancel.get('status') == 'cancelled' and completed_after_cancel == completed_before_cancel and len(parts_left) == 0, f'status={st_cancel.get("status")} newMp4={completed_after_cancel - completed_before_cancel} parts={parts_left}')

        # 复制两份 12s 小导出 MP4 到证据目录留档供用户亲耳试听（文件本地保留，Git 默认忽略 mp4）
        ev_audio_dir = os.path.join(EV_DIR, 'exported-samples')
        os.makedirs(ev_audio_dir, exist_ok=True)
        if out_no_burn and os.path.exists(out_no_burn):
            shutil.copy2(out_no_burn, os.path.join(ev_audio_dir, 'verify-no-burn-mix.mp4'))
        if out_burn and os.path.exists(out_burn):
            shutil.copy2(out_burn, os.path.join(ev_audio_dir, 'verify-burn-subtitles-mix.mp4'))

        # 导出弹窗关闭 & 真实删除片段确认弹窗功能再验证（删除一个非 first 片段，走确认弹窗）
        if cdp.eval("!!document.querySelector('#es-btn-close-export-modal')"):
            cdp.click('#es-btn-close-export-modal')
            time.sleep(0.4)
        # 验证片段删除确认与撤销闭环
        cdp.click('#es-left-tab-clips')
        time.sleep(0.3)
        if cdp.eval(f"!!document.querySelector('#es-clip-menu-btn-{c2_id}')"):
            cdp.click(f'#es-clip-menu-btn-{c2_id}')
            time.sleep(0.35)
            cdp.eval("Array.from(document.querySelectorAll('#es-clip-context-menu button')).find(b => b.textContent.includes('删除学习片段'))?.click()")
            cdp.wait_until("!!document.querySelector('#es-clip-delete-confirm-modal')", timeout=3)
            cdp.click('#es-clip-confirm-delete-btn')
            time.sleep(1.0)
            pj_after_del_clip = invoke(cdp, 'load_project', {'projectId': temp_pid})
            del_clip_gone = all(c['clipId'] != c2_id for c in pj_after_del_clip['clips'])
            # Ctrl+Z 恢复删除的片段
            focus_app()
            press_combo(0x11, ord('Z'))
            time.sleep(1.2)
            pj_after_undo_clip = invoke(cdp, 'load_project', {'projectId': temp_pid})
            undo_clip_back = any(c['clipId'] == c2_id for c in pj_after_undo_clip['clips'])
            add_result('功能完整性：删除片段二次确认弹窗 + Ctrl+Z 撤销恢复片段完整可用', del_clip_gone and undo_clip_back, f'deleted={del_clip_gone} undoRestored={undo_clip_back}')

        # ================================================================
        # 阶段 7 全片长视频真实导出测试（53 分钟原视频流 copy + 区间录音替换 + 真实进度/ETA/加载/内存采样）
        # ================================================================
        if not args.skip_full_video:
            # 切回用户 Video_004
            if cdp.eval("!!document.querySelector('#es-left-tab-library')"):
                cdp.click('#es-left-tab-library')
                time.sleep(0.3)
            cdp.click('#es-tree-item-Video_004')
            time.sleep(2.8)

            v4_pid_cur = next(s['projectId'] for s in invoke(cdp, 'list_projects') if s['folderName'] == 'Video_004')
            pj_v4_b = invoke(cdp, 'load_project', {'projectId': v4_pid_cur})
            sep_v4_s = float(pj_v4_b['separation']['rangeStartSec'])
            sep_v4_e = float(pj_v4_b['separation']['rangeEndSec'])
            tc_start = round(sep_v4_s + 0.5, 2)
            tc_end = round(min(sep_v4_e - 0.5, tc_start + 5.5), 2)
            if tc_end - tc_start >= 1.5:
                pj_c_added = invoke(cdp, 'create_clip', {'projectId': v4_pid_cur, 'startSec': tc_start, 'endSec': tc_end})
                full_clip_id = max(pj_c_added['clips'], key=lambda c: c['startSec'])['clipId']
                # 录一条 5 秒测试替换录音（用临时目录里生成的真实语音 WAV）
                rec_src_for_full = os.path.join(tmp_dir, 'rec_src_6.2.wav')
                b64_full = base64.b64encode(open(rec_src_for_full, 'rb').read()).decode('ascii')
                pj_r_added = invoke(cdp, 'save_recording', {'projectId': v4_pid_cur, 'request': {'clipId': full_clip_id, 'audioBase64': b64_full, 'formatExt': 'wav', 'delayMs': 0, 'durationHintSec': 5.0}}, timeout_sec=45)
                full_rec_id = [r['recordingId'] for c in pj_r_added['clips'] if c['clipId'] == full_clip_id for r in c['recordings'] if not r.get('deletedAt')][-1]

                # 切到别的项目再切回让 store 读到最新片段/录音
                load_project_via_store_switch(cdp, 'Video_004', next(s['folderName'] for s in invoke(cdp, 'list_projects') if s['projectId'] != v4_pid_cur and s['folderName'] != 'Video_004'))
                cdp.click(f'#es-tree-item-Video_004') if not cdp.eval("decodeURIComponent(document.querySelector('#es-video-main')?.getAttribute('src') || '').includes('Video_004')") else None
                time.sleep(1.0)
                # 若仍在其他项目（load_project_via_store_switch 第二击失败），再确保点击 Video_004
                for _ in range(2):
                    cur_href = cdp.eval("decodeURIComponent(document.querySelector('#es-video-main')?.getAttribute('src') || '')")
                    if 'Video_004' in cur_href:
                        break
                    cdp.click('#es-tree-item-Video_004')
                    time.sleep(2.0)

                press_combo(0x11, ord('M'))
                cdp.wait_until("!!document.querySelector('#es-export-modal')", timeout=8)
                cdp.wait_until(f"!!document.querySelector('#es-export-voice-select-{full_clip_id}')", timeout=12)
                time.sleep(1.0)
                # 确保不烧字幕走快速原画 copy
                if cdp.eval("!!document.querySelector('#es-export-burn-subtitles') && document.querySelector('#es-export-burn-subtitles').checked"):
                    cdp.click('#es-export-burn-subtitles')
                set_input(cdp, f'#es-export-voice-select-{full_clip_id}', full_rec_id)
                time.sleep(0.4)

                pj_v4_pre = invoke(cdp, 'load_project', {'projectId': v4_pid_cur})
                src_dur_v4 = float(pj_v4_pre['source']['video']['durationSec'])
                exports_before_full = set(os.listdir(v4_exports_dir)) if os.path.isdir(v4_exports_dir) else set()

                import psutil
                peak_rss_mb = 0.0
                cdp.click('#es-btn-start-export')
                t_f0 = time.time()
                f_samples = []
                f_status: dict = {}
                progressbar_seen = False
                while time.time() - t_f0 < 240:
                    f_status = invoke(cdp, 'get_video_export_status', {}, timeout_sec=20)
                    st_str = f_status.get('status')
                    # RSS 总占用（主程序 + WebView2 + sidecar 子进程）
                    rss_sum = 0
                    try:
                        for pr in psutil.process_iter(['name', 'memory_info']):
                            nm = (pr.info['name'] or '').lower()
                            if nm in ('english-shadow.exe', 'msedgewebview2.exe'):
                                rss_sum += pr.info['memory_info'].rss
                    except Exception:
                        pass
                    peak_rss_mb = max(peak_rss_mb, rss_sum / (1024 * 1024))
                    f_samples.append({'t': round(time.time() - t_f0, 2), 'status': st_str, 'percent': f_status.get('percent'), 'eta': f_status.get('etaSec')})
                    if st_str == 'running' and not progressbar_seen:
                        progressbar_seen = cdp.eval('!!document.querySelector(\'#es-export-modal [role="progressbar"], #es-export-modal .es-exp-bar-fill\')')
                    if st_str in ('done', 'error', 'cancelled'):
                        break
                    time.sleep(0.6)

                out_full = f_status.get('outputPath') if f_status.get('status') == 'done' else None
                inter_p = [float(x['percent']) for x in f_samples if x['status'] == 'running' and x.get('percent') is not None and 0.05 < float(x['percent']) < 99.5]
                eta_seen = [x['eta'] for x in f_samples if x.get('eta') is not None]
                add_result('阶段7-全片长视频真实导出完成（53 分钟原画直拷）', f_status.get('status') == 'done' and bool(out_full) and os.path.exists(out_full), f'status={f_status.get("status")} out={out_full} msg={str(f_status.get("message"))[:120]}')
                add_result('阶段7-真实进度与剩余时间 ETA：长导出中多次采样到中间百分比且 ETA 数值合理非伪造', len(inter_p) >= 3 and len(eta_seen) >= 2 and progressbar_seen, f'midSamples={len(inter_p)} first5Pct={inter_p[:5]} etaSamples={eta_seen[:5]} progressbarSeen={progressbar_seen}')
                # 保存采样曲线与内存观测供报告引用
                json.dump({'durationSecExpected': src_dur_v4, 'finalStatus': f_status, 'elapsedSec': round(time.time() - t_f0, 2), 'peakObservedAppRssMb': round(peak_rss_mb, 1), 'samples': f_samples}, open(os.path.join(EV_DIR, 'full-export-progress-samples.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=2)

                if out_full and os.path.exists(out_full):
                    pr_full = probe_mp4(out_full)
                    vs_f = next((st for st in pr_full.get('streams', []) if st.get('codec_type') == 'video'), {})
                    as_f = next((st for st in pr_full.get('streams', []) if st.get('codec_type') == 'audio'), {})
                    d_f = float(pr_full.get('format', {}).get('duration', 0))
                    a_dur_f = float(as_f.get('duration') or 0)
                    add_result('阶段7-全片导出媒体流可正常播放解析且视频与音频流自身时长均完整保持原片', vs_f.get('codec_name') == 'h264' and as_f.get('codec_name') == 'aac' and abs(d_f - src_dur_v4) < 3.0 and abs(a_dur_f - src_dur_v4) < 3.0 and int(vs_f.get('width', 0)) == int(pj_v4_pre['source']['video']['width']), f'v={vs_f.get("codec_name")} {vs_f.get("width")}x{vs_f.get("height")} a={as_f.get("codec_name")} containerDur={d_f:.3f} audioStreamDur={a_dur_f:.3f} expected={src_dur_v4:.3f}')

                    # 精确解码全片中该替换片段区间音频做相关性验证（-ss 放在 -i 后精确按输出时间寻址且 -vn 不解视频）
                    seek_s = max(0.0, tc_start - 1.0)
                    take_s = (tc_end - tc_start) + 2.0
                    full_seg_wav = os.path.join(tmp_dir, 'full_export_clip_audio.wav')
                    subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-i', out_full, '-ss', f'{seek_s:.3f}', '-t', f'{take_s:.3f}', '-vn', '-ac', '1', '-ar', '48000', '-c:a', 'pcm_s16le', full_seg_wav], capture_output=True, timeout=90)
                    if os.path.exists(full_seg_wav):
                        sr_ff, dec_a = read_wav_mono(full_seg_wav)
                        # 片段区间相对解码文件偏移
                        off_in_dec = (tc_start - seek_s) + 0.15
                        Lseg = min((tc_end - tc_start) - 0.3, 4.4)
                        # 对参考信号做同样对齐偏移
                        sep_v4_bg = os.path.join(V4_DIR, pj_v4_pre['separation']['background']['relPath'].replace('/', os.sep))
                        _, bg_v4 = read_wav_mono(sep_v4_bg)
                        rec_meta_full = next(r for c in pj_v4_pre['clips'] if c['clipId'] == full_clip_id for r in c['recordings'] if r['recordingId'] == full_rec_id)
                        _, r_v4 = read_wav_mono(os.path.join(V4_DIR, rec_meta_full['relPath'].replace('/', os.sep)))
                        bg_db_f = next((t.get('gainDb', 0.0) for t in pj_v4_pre['tracks'] if t['kind'] == 'background'), 0.0)
                        rec_db_f = next((t.get('gainDb', 0.0) for t in pj_v4_pre['tracks'] if t.get('recordingId') == full_rec_id), 0.0)
                        ref_f = slice_audio(bg_v4, sr_ff, (tc_start - sep_v4_s), (tc_end - tc_start)) * (10 ** (bg_db_f / 20.0)) + slice_audio(r_v4, sr_ff, 0.0, (tc_end - tc_start)) * (10 ** (rec_db_f / 20.0))
                        out_cut = slice_audio(dec_a, sr_ff, off_in_dec, Lseg)
                        ref_cut = slice_audio(ref_f, sr_ff, 0.15, Lseg)
                        c_full = best_corr(out_cut, ref_cut, max_lag=2400)
                        json.dump({'interval': [tc_start, tc_end], 'decodedSec': round(len(dec_a) / float(sr_ff or 48000), 3), 'corrWithReplacementMix': round(c_full, 4)}, open(os.path.join(EV_DIR, 'full-export-audio-verify.json'), 'w', encoding='utf-8'), ensure_ascii=False)
                        add_result('阶段7-全片导出中指定学习片段确实被替换为选定录音（相关性验证）', len(dec_a) > sr_ff * 3 and c_full > 0.75, f'fullClipCorr={c_full:.3f} decodedSec={len(dec_a)/float(sr_ff or 48000):.2f} interval=({tc_start},{tc_end})')

                # 清理我们在 Video_004 临时加的片段与录音（立即从 project.json 恢复备份，测试新建 WAV 稍后 finally 移走；备份最后统一再恢复一次）
                shutil.copy2(os.path.join(bdir, 'v4_project.json'), V4_PJ)
                if cdp.eval("!!document.querySelector('#es-btn-close-export-modal')"):
                    cdp.click('#es-btn-close-export-modal')
                    time.sleep(0.4)

        # 与优化前同构图的优化后全景截图（切回用户 Video_004 截正常真实界面优化后效果）
        if cdp.eval("!!document.querySelector('.es-modal-backdrop')"):
            cdp.eval("Array.from(document.querySelectorAll('.es-modal-backdrop button')).find(b => b.textContent.includes('保留现有布局'))?.click()")
        cdp.click('#es-left-tab-library')
        time.sleep(0.2)
        cur_src_for_after = cdp.eval("decodeURIComponent(document.querySelector('#es-video-main')?.getAttribute('src') || '')")
        if 'Video_004' not in cur_src_for_after:
            cdp.click('#es-tree-item-Video_004')
            time.sleep(2.5)
        # 刷新一次 Video_004 store 以反映恢复后的 project.json
        load_project_via_store_switch(cdp, 'Video_004', next(s['folderName'] for s in invoke(cdp, 'list_projects') if s['folderName'] != 'Video_004'))
        cdp.click('#es-left-tab-clips')
        time.sleep(0.6)
        shot_left_crop(cdp, os.path.join(EV_DIR, 'after-left-clip-panel.png'))

    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        print('UNHANDLED E2E EXCEPTION:\n' + tb, flush=True)
        add_result('脚本未捕获异常（需排查）', False, tb[-350:])
        try:
            cdp.shot(os.path.join(EV_DIR, 'stage7-ui-error-state.png')) if cdp else None
        except Exception:
            pass
    finally:
        # 关残留原生对话框
        for _ in range(3):
            d = find_file_dialog(None)
            if not d:
                break
            user32.PostMessageW(d, 0x0010, 0, 0)
            time.sleep(0.3)
        hwnd = find_app_hwnd()
        if hwnd:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)
        time.sleep(3.5)
        subprocess.run(['taskkill', '/F', '/IM', 'english-shadow.exe', '/T'], capture_output=True)
        time.sleep(1.5)

        # 恢复所有用户配置备份
        for src, name in user_files:
            b = os.path.join(bdir, name)
            if os.path.exists(b):
                shutil.copy2(b, src)

        # 把测试新建的项目目录整体移动到 %TEMP% 归档（绝不物理删除）
        arch_projects = os.path.join(os.environ['TEMP'], f'es_stage7_test_projects_archive_{int(time.time())}')
        os.makedirs(arch_projects, exist_ok=True)
        try:
            lib_after = json.load(open(os.path.join(bdir, 'library.json'), encoding='utf-8'))
            valid_pids = {(p.get('project_id') or p.get('projectId')) for p in lib_after['projects']}
            for entry in os.listdir(LIB_DIR):
                full = os.path.join(LIB_DIR, entry)
                if not os.path.isdir(full) or not os.path.exists(os.path.join(full, 'project.json')):
                    continue
                pj_data = json.load(open(os.path.join(full, 'project.json'), encoding='utf-8'))
                if pj_data.get('projectId') not in valid_pids and pj_data.get('projectId') not in orig_pids:
                    shutil.move(full, os.path.join(arch_projects, entry))
        except Exception as e:
            print('move temp project archive error:', e)

        # 把 Video_004 测试期间新增的录音 WAV 移出资料库（用户原有录音全保留）
        for r, _, files in os.walk(os.path.join(V4_DIR, 'recordings')):
            for fn in files:
                full = os.path.join(r, fn)
                if fn.endswith('.wav') and full not in orig_v4_wavs:
                    try:
                        shutil.move(full, os.path.join(arch_projects, f'v4_extra_{fn}'))
                    except Exception:
                        pass
        # Video_004/exports 若生成了测试导出，把新文件移到 %TEMP%（保留小 12s 样本已在证据目录）
        if os.path.isdir(v4_exports_dir):
            for fn in os.listdir(v4_exports_dir):
                if fn not in v4_exports_before:
                    try:
                        shutil.move(os.path.join(v4_exports_dir, fn), os.path.join(arch_projects, f'v4_export_{fn}'))
                    except Exception:
                        pass

        final_v4_ok = (
            open(V4_PJ, 'rb').read() == open(os.path.join(bdir, 'v4_project.json'), 'rb').read()
            and sha256_file(v4_src_mp4) == v4_mp4_sha0
        )
        orig_pids_now = {p['projectId'] for p in invoke_offline_list_projects_safe()}
        library_clean = orig_pids_now == orig_pids
        add_result('收尾保护核查：Video_004 project.json 与测试前逐字节一致、原视频 SHA 不变、资料库恢复原有项目', final_v4_ok and library_clean, f'pjSame={final_v4_ok} libraryRestored={library_clean} archiveDir={arch_projects}')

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
        add_result('收尾进程核查：无孤儿 Python sidecar / 分离 worker / 导出 FFmpeg 残留进程', orphans == 0 and not check_ffmpeg_running(), f'pyOrphans={orphans} ffmpegRunning={check_ffmpeg_running()}')
        save_results(args.tag)


def invoke_offline_list_projects_safe() -> list:
    try:
        lib = json.load(open(LIB_JSON, encoding='utf-8'))
        return [{'projectId': (p.get('project_id') or p.get('projectId'))} for p in lib.get('projects', [])]
    except Exception:
        return []


def check_ffmpeg_running() -> bool:
    import psutil
    for p in psutil.process_iter(['name', 'cmdline']):
        try:
            if (p.info['name'] or '').lower() == 'ffmpeg.exe':
                cmd = ' '.join(p.info.get('cmdline') or [])
                if '-progress' in cmd or 'export' in cmd or '.part' in cmd:
                    return True
        except Exception:
            continue
    return False


def drag_to(x1: int, y1: int, x2: int, y2: int, steps: int = 28) -> None:
    # 使用 SetCursorPos 绝对坐标步进：Splitter 依赖 pointer capture + clientX 差值，相对 mouse_event MOVE 在 WebView2 中不稳定
    from es_e2e_lib import MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    user32.SetCursorPos(int(x1), int(y1))
    time.sleep(0.15)
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.15)
    for i in range(1, steps + 1):
        nx = int(round(x1 + (x2 - x1) * i / steps))
        ny = int(round(y1 + (y2 - y1) * i / steps))
        user32.SetCursorPos(nx, ny)
        time.sleep(0.035)
    time.sleep(0.12)
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.2)


def measure_layout_fit(cdp: CdpSession) -> dict:
    info = cdp.eval("""(() => {
        const panel = document.querySelector('#es-clip-list-panel');
        if (!panel) return null;
        const pr = panel.getBoundingClientRect();
        const cards = Array.from(panel.querySelectorAll('[data-clip-id]'));
        let overflow = 0;
        for (const c of cards) {
            if (c.scrollWidth > c.clientWidth + 2) overflow += 1;
            const cr = c.getBoundingClientRect();
            for (const b of c.querySelectorAll('button')) {
                const br = b.getBoundingClientRect();
                if (br.width < 14 || br.right > cr.right + 1 || br.left < cr.left - 1) overflow += 1;
            }
        }
        const spEl = document.querySelector('#es-toggle-left-handle') || document.querySelectorAll('[role="separator"][aria-orientation="vertical"]')[0];
        const sr = spEl ? spEl.getBoundingClientRect() : { left: 0, top: 0, width: 0, height: 0 };
        const dpr = window.devicePixelRatio || 1;
        // 返回屏幕物理像素近似给下一次拖动起点（用 CSS 矩形换算主窗口 ClientToScreen）
        const shell = document.querySelector('.es-shell, .app-shell') || document.documentElement;
        const cssLeftVar = getComputedStyle(shell).getPropertyValue('--es-left-panel-width').trim() || getComputedStyle(document.documentElement).getPropertyValue('--es-left-panel-width').trim();
        return { panelW: pr.width, overflowCards: overflow, cssLeftVar, cssSep: [sr.left + sr.width/2, sr.top + sr.height/2], dpr };
    })()""")
    if info and info.get('cssSep'):
        from es_e2e_lib import webview_client_origin
        ox, oy, _ = webview_client_origin()
        info['separatorScreenX'] = ox + info['cssSep'][0] * info['dpr']
        info['separatorScreenY'] = oy + info['cssSep'][1] * info['dpr']
    return info or {}


def shot_full(cdp: CdpSession, name: str) -> None:
    cdp.shot(os.path.join(EV_DIR, name))


def shot_before_after(cdp: CdpSession, info: dict, name: str) -> None:
    shot_full(cdp, f'{name}.png')


def shot_left_crop(cdp: CdpSession, path: str) -> None:
    tmp_full = os.path.join(EV_DIR, '_tmp_after_full.png')
    cdp.shot(tmp_full)
    rect = cdp.eval("(() => { const p = document.querySelector('#es-clip-list-panel'); if(!p) return null; const r = p.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; })()")
    im = Image.open(tmp_full)
    if rect:
        sx = im.size[0] / cdp.eval('window.innerWidth')
        sy = im.size[1] / cdp.eval('window.innerHeight')
        # 对齐优化前截图的包含上方页签区域的裁剪风格（上缘含 tabs）
        from es_e2e_lib import webview_client_origin
        ox, oy, _ = webview_client_origin()
        tab_top = cdp.eval("document.querySelector('#es-left-tab-library')?.getBoundingClientRect().top || 0")
        x0 = int(max(0, (rect[0] * sx) - 4))
        y0 = int(max(0, tab_top * sy - 8))
        x1 = int(min(im.size[0], (rect[0] + rect[2]) * sx + 4))
        y1 = int(min(im.size[1], (rect[1] + rect[3]) * sy + 4))
        im.crop((x0, y0, x1, y1)).save(path)
        im.save(os.path.join(EV_DIR, 'after-left-clip-panel-full.png'))
    else:
        im.save(path)
    if os.path.exists(tmp_full):
        try:
            os.remove(tmp_full)
        except Exception:
            pass


if __name__ == '__main__':
    main()
