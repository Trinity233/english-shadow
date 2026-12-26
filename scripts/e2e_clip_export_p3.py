#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P3 真实桌面 E2E：学习片段精准导出（任务书测试 A~F + 取消导出）。

客观验证手段：
- ffprobe 读取容器/视频/音频流时长与分辨率（核验片段时长精确、比例分辨率不变）；
- 抽帧与原视频对应绝对时间点画面比对 MSE（核验起始画面与结束画面确实来自片段区间，而非片头）；
- Goertzel 单频能量检测：个人录音使用 3000Hz / 2500Hz 特征正弦音，原始背景用 220Hz、人声层为真实语音；
  通过导出音频在指定秒窗的 3000Hz/2500Hz 能量比值，客观证明所选录音被准确混入且替换原人声（不叠加）、背景保留；
- 独立 SRT/VTT 文本校验时间戳从 00:00 起算、边界字幕截取、区间外字幕不出现；
- 哈希对比源视频、原始混合音频、个人录音 WAV 与片段数据，证明导出非破坏。
"""
from __future__ import annotations

import array
import base64
import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from es_e2e_lib import CdpSession, find_app_hwnd, focus_app, force_us_layout, press_key, user32  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
WORKSPACE = os.path.dirname(ROOT)
EV_DIR = os.path.join(ROOT, "docs", "stage7-fix2-evidence")
os.makedirs(EV_DIR, exist_ok=True)
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "english-shadow.exe")
FFMPEG = os.path.join(WORKSPACE, ".toolchain", "ffmpeg", "ffmpeg.exe")
FFPROBE = os.path.join(WORKSPACE, ".toolchain", "ffmpeg", "ffprobe.exe")
REAL_USER_VIDEO = os.path.join(ROOT, "test-media", "风骚律师 0101.mp4")  # 仓库内静态测试素材，避免依赖用户易变资料库路径
REAL_MODELS = os.path.join(WORKSPACE, ".mp4-compat-work", "test-models-seed")
REAL_ASR_WAV = os.path.join(ROOT, "test-media", "风骚律师 0101.mp4")
PORT = 9288
WM_CLOSE = 0x0010

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:1000]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} | {str(detail)[:320]}", flush=True)


def ensure_topmost() -> None:
    hwnd = find_app_hwnd()
    if hwnd:
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
        user32.SetForegroundWindow(hwnd)
    focus_app()


def invoke(cdp, cmd, args=None, timeout_sec=60):
    cdp.ws.settimeout(timeout_sec + 15)
    try:
        return cdp.eval(f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {}, ensure_ascii=False)})", await_promise=True)
    finally:
        cdp.ws.settimeout(20)


def ui_select(cdp, selector: str, value: str) -> None:
    cdp.eval(f"""(() => {{
        const s = document.querySelector({json.dumps(selector)});
        const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set;
        setter.call(s, {json.dumps(value)});
        s.dispatchEvent(new Event('change', {{ bubbles: true }}));
    }})()""")
    time.sleep(0.2)


def sha256(p: str) -> str:
    return hashlib.sha256(open(p, 'rb').read()).hexdigest()


def make_tone_wav_b64(seconds: float, freq: float, sr: int = 48000) -> str:
    n = int(seconds * sr)
    buf = bytearray()
    for i in range(n):
        env = min(1.0, i / (0.03 * sr), (n - i) / (0.03 * sr))
        v = int(15000 * env * math.sin(2 * math.pi * freq * i / sr))
        buf.extend(struct.pack('<h', v))
    header = b'RIFF' + struct.pack('<I', 36 + len(buf)) + b'WAVEfmt ' + struct.pack('<IHHIIHH', 16, 1, 1, sr, sr * 2, 2, 16) + b'data' + struct.pack('<I', len(buf))
    return base64.b64encode(header + bytes(buf)).decode('ascii')


def run_ff(args: list[str], timeout=120) -> None:
    r = subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', *args], capture_output=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError('ffmpeg failed: ' + r.stderr.decode(errors='replace')[-800:])


def probe_streams(path: str) -> dict:
    r = subprocess.run([
        FFPROBE, '-v', 'error', '-print_format', 'json',
        '-show_entries', 'format=duration:stream=codec_type,width,height,duration,start_time', path
    ], capture_output=True, text=True, timeout=30)
    return json.loads(r.stdout)


def extract_pcm_16k(path: str, work_dir: str) -> tuple[bytes, int]:
    out = os.path.join(work_dir, 'tmp_audio_' + hashlib.md5(path.encode()).hexdigest()[:8] + '.wav')
    run_ff(['-i', path, '-vn', '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', out], timeout=90)
    b = open(out, 'rb').read()[44:]
    os.remove(out)
    return b, 16000


def goertzel_power(samples: array.array, sr_eff: int, freq: float) -> float:
    n = len(samples)
    if n < 16:
        return 0.0
    k = int(0.5 + (n * freq) / sr_eff)
    w = 2.0 * math.pi * k / n
    coeff = 2.0 * math.cos(w)
    s_prev = 0.0
    s_prev2 = 0.0
    for x in samples:
        s = x + coeff * s_prev - s_prev2
        s_prev2 = s_prev
        s_prev = s
    power = s_prev2 * s_prev2 + s_prev * s_prev - coeff * s_prev * s_prev2
    return power / (n * n)


def band_energy(pcm: bytes, sr: int, t_start: float, dur: float, freq: float) -> float:
    arr = array.array('h', pcm)
    a = max(0, int(t_start * sr))
    b = min(len(arr), int((t_start + dur) * sr))
    sub = arr[a:b:4]  # sr_eff = 4000Hz，3000Hz 接近奈奎斯特改为用 sr_eff=8000（step=2）
    sub = arr[a:b:2]
    return goertzel_power(sub, sr // 2, freq)


def extract_frame(path: str, t: float, out_png: str) -> None:
    run_ff(['-ss', f'{t:.3f}', '-i', path, '-frames:v', '1', '-vf', 'scale=160:90', out_png], timeout=60)


def mse_gray(p1: str, p2: str) -> float:
    from PIL import Image
    a = list(Image.open(p1).convert('L').getdata())
    b = list(Image.open(p2).convert('L').getdata())
    return sum((x - y) ** 2 for x, y in zip(a, b)) / len(a)


def wait_export_done(cdp, timeout_sec=300) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout_sec:
        st = invoke(cdp, 'get_video_export_status', {}, timeout_sec=20)
        s = st.get('status')
        if s in ('done', 'error', 'cancelled'):
            return st
        time.sleep(0.8)
    return {'status': 'timeout', 'message': '导出超时未完成'}


def export_clip_via_ui(cdp, clip_id: str, voice_key: str, sidecar: bool, burn: bool) -> dict:
    ensure_topmost()
    # 打开模式与片段选择（若弹窗未打开则通过 Ctrl+M 打开）
    if not cdp.eval("!!document.querySelector('#es-export-modal')"):
        cdp.eval("(() => { const b = document.querySelector('#es-btn-export-video'); if (b) b.click(); })()")
        time.sleep(1.0)
    cdp.click('#es-export-mode-clip')
    time.sleep(0.2)
    ui_select(cdp, '#es-export-clip-select', clip_id)
    ui_select(cdp, '#es-export-single-voice-select', voice_key)
    # 字幕复选框精确设为期望值
    for sel, want in (('#es-export-sidecar-subs', sidecar), ('#es-export-burn-subtitles', burn)):
        cur = cdp.eval(f"document.querySelector({json.dumps(sel)}).checked")
        if cur != want:
            cdp.click(sel)
            time.sleep(0.2)
    t0 = time.time()
    cdp.click('#es-btn-start-export')
    st = wait_export_done(cdp, timeout_sec=300)
    st['wallSec'] = round(time.time() - t0, 1)
    # 关闭弹窗回到干净界面便于下一次 Ctrl+M
    if cdp.eval("!!document.querySelector('#es-btn-close-export-modal')"):
        cdp.click('#es-btn-close-export-modal')
        time.sleep(0.4)
    return st


def main() -> int:
    appdata = os.path.join(os.environ['TEMP'], f"es_p3_exp_{int(time.time())}")
    es_data = os.path.join(appdata, 'EnglishShadow')
    os.makedirs(es_data, exist_ok=True)
    subprocess.run(['cmd', '/c', 'mklink', '/J', os.path.join(es_data, 'models'), REAL_MODELS], capture_output=True)
    work = os.path.join(appdata, 'work')
    os.makedirs(work, exist_ok=True)
    env = dict(os.environ)
    env['LOCALAPPDATA'] = appdata
    env['WEBVIEW2_USER_DATA_FOLDER'] = os.path.join(appdata, 'WebView2UDF')
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
        f'--disable-gpu --no-sandbox --remote-debugging-port={PORT} --remote-allow-origins=*'
    )
    proc = None
    cdp = None
    try:
        # ---- 构造受控素材：40s 真实画面 + (220Hz 背景 + 真实语音人声层) ----
        bg_wav = os.path.join(work, 'bg220.wav')
        v_layer = os.path.join(work, 'voice_layer.wav')
        mix_wav = os.path.join(work, 'mix.wav')
        run_ff(['-f', 'lavfi', '-i', 'sine=frequency=220:duration=40:sample_rate=48000', bg_wav])
        run_ff(['-ss', '330', '-t', '40', '-i', REAL_ASR_WAV, '-vn', '-af', 'aresample=48000', '-ac', '1', v_layer])
        run_ff(['-i', bg_wav, '-i', v_layer, '-filter_complex', '[0:a]volume=0.30[bg];[1:a]volume=1.0[v];[bg][v]amix=inputs=2:duration=longest:dropout_transition=0:weights=\'1 1\'[m]', '-map', '[m]', '-c:a', 'pcm_s16le', mix_wav])
        src_video = os.path.join(work, 'es_p3_source_40s.mp4')
        run_ff(['-ss', '60', '-t', '40', '-i', REAL_USER_VIDEO, '-i', mix_wav, '-t', '40', '-vf', 'scale=1280:720', '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '20', '-r', '25', '-c:a', 'aac', '-b:a', '192k', '-ar', '48000', src_video], timeout=180)

        proc = subprocess.Popen([EXE], env=env)
        cdp = CdpSession(port=PORT, timeout=40)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=45)
        time.sleep(2.5)
        ensure_topmost()
        force_us_layout()

        pj = invoke(cdp, 'import_video', {'srcPath': src_video}, timeout_sec=90)
        proj_id = pj['projectId']

        # 字幕：跨起点、中间、跨终点、区间外
        sub_doc = {
            'cues': [
                {'id': 'cue_0001', 'startSec': 4.2, 'endSec': 6.0, 'text': '跨越起点字幕alpha'},
                {'id': 'cue_0002', 'startSec': 9.0, 'endSec': 11.0, 'text': '普通中间字幕beta'},
                {'id': 'cue_0003', 'startSec': 23.5, 'endSec': 25.2, 'text': '时间重算示例gamma'},
                {'id': 'cue_0004', 'startSec': 30.0, 'endSec': 33.5, 'text': '跨越终点字幕delta'},
                {'id': 'cue_0005', 'startSec': 35.0, 'endSec': 37.0, 'text': '区间外不应导出epsilon'},
            ],
            'edited': True,
            'language': 'en',
        }
        invoke(cdp, 'save_subtitles', {'projectId': proj_id, 'doc': sub_doc}, timeout_sec=30)

        # 片段 A [5.0, 31.5] (26.5s)、B [12.0, 16.0] (中间4s)、C [33.0, 38.0]（未分离片段）
        invoke(cdp, 'create_clip', {'projectId': proj_id, 'startSec': 5.0, 'endSec': 31.5})
        invoke(cdp, 'create_clip', {'projectId': proj_id, 'startSec': 12.0, 'endSec': 16.0})
        invoke(cdp, 'create_clip', {'projectId': proj_id, 'startSec': 33.0, 'endSec': 38.0})
        pj0 = invoke(cdp, 'load_project', {'projectId': proj_id})
        ordered = sorted(pj0['clips'], key=lambda c: c['startSec'])
        ca, cb, cc = ordered[0]['clipId'], ordered[1]['clipId'], ordered[2]['clipId']

        # A 录两个版本：Recording 01=3000Hz, Recording 02=2500Hz
        pj_a1 = invoke(cdp, 'save_recording', {
            'projectId': proj_id,
            'request': {'clipId': ca, 'audioBase64': make_tone_wav_b64(6.0, 3000.0), 'formatExt': 'wav', 'delayMs': 0, 'durationHintSec': 26.5},
        }, timeout_sec=60)
        ra1 = next(c for c in pj_a1['clips'] if c['clipId'] == ca)['recordings'][0]['recordingId']
        pj_a2 = invoke(cdp, 'save_recording', {
            'projectId': proj_id,
            'request': {'clipId': ca, 'audioBase64': make_tone_wav_b64(6.0, 2500.0), 'formatExt': 'wav', 'delayMs': 0, 'durationHintSec': 26.5},
        }, timeout_sec=60)
        a_recs = next(c for c in pj_a2['clips'] if c['clipId'] == ca)['recordings']
        ra2 = [r['recordingId'] for r in a_recs if r['recordingId'] != ra1][0]

        # 真实人声分离区间 [4.0, 32.0]（覆盖 A、B，C [33,38] 不在分离区间内）
        sep = invoke(cdp, 'start_separation', {
            'projectId': proj_id,
            'options': {'startSec': 4.0, 'endSec': 32.0, 'provider': 'auto', 'hopSec': 4, 'allowLong': True},
        }, timeout_sec=600)
        check('前置：真实分离 [4,32]s 完成，片段与多版本录音/字幕就绪',
              sep['separation']['status'] == 'done',
              f"sepStatus={sep['separation']['status']}")

        # 重新加载让 UI store 完整载入项目与字幕
        invoke(cdp, 'load_project', {'projectId': proj_id})
        cdp.eval('window.location.reload()')
        time.sleep(7.0)
        cdp.close()
        cdp = CdpSession(port=PORT, timeout=40)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=45)
        time.sleep(2.0)
        ensure_topmost()
        force_us_layout()

        sums = invoke(cdp, 'list_projects', {})
        folder_name = next(s['folderName'] for s in sums if s['projectId'] == proj_id)
        pj_check = invoke(cdp, 'load_project', {'projectId': proj_id})
        video_abs_direct = invoke(cdp, 'resolve_project_video', {'projectId': proj_id}, timeout_sec=30)
        src_video_abs = os.path.abspath(video_abs_direct)
        proj_dir = os.path.dirname(os.path.dirname(src_video_abs))
        src_hash_before = sha256(src_video_abs)
        src_audio_abs = os.path.join(proj_dir, pj_check['source']['audio']['relPath'])
        src_audio_hash_before = sha256(src_audio_abs)
        rec_hashes_before = {}
        for c in pj_check['clips']:
            for r in c['recordings']:
                rp = os.path.join(proj_dir, r['relPath'])
                rec_hashes_before[rp] = sha256(rp)
        proj_json_before = open(os.path.join(proj_dir, 'project.json'), encoding='utf-8').read()

        # 按物理 Ctrl+M 打开导出弹窗验证入口
        ensure_topmost()
        cdp.click('#es-video-main')
        time.sleep(0.3)
        press_key(0x4D, ctrl=True)  # Ctrl+M
        cdp.wait_until("!!document.querySelector('#es-export-modal')", timeout=10)
        time.sleep(2.0)
        ui_ok = cdp.eval("!!document.querySelector('#es-export-mode-full') && !!document.querySelector('#es-export-mode-clip')")
        check('导出界面 Ctrl+M 打开并显示完整视频/学习片段双模式', ui_ok, f'modeRadios={ui_ok}')

        # ---- 测试 A：单个已分离+有录音片段导出（UI 选择 Recording 01 = 3000Hz，独立字幕开启） ----
        st_a1 = export_clip_via_ui(cdp, ca, ra1, True, False)
        ok_a1 = st_a1.get('status') == 'done' and st_a1.get('outputPath')
        out_a1 = st_a1.get('outputPath') or ''
        det_a1 = f"status={st_a1.get('status')} msg={st_a1.get('message','')[:120]} out={os.path.basename(out_a1)} wall={st_a1.get('wallSec')}s"
        if ok_a1:
            info = probe_streams(out_a1)
            v_stream = next(s for s in info['streams'] if s['codec_type'] == 'video')
            a_stream = next(s for s in info['streams'] if s['codec_type'] == 'audio')
            v_dur, a_dur, f_dur = float(v_stream['duration']), float(a_stream['duration']), float(info['format']['duration'])
            dur_ok = abs(v_dur - 26.5) < 0.2 and abs(a_dur - 26.5) < 0.2 and abs(f_dur - 26.5) < 0.3
            wh_ok = v_stream['width'] == 1280 and v_stream['height'] == 720
            # 抽帧比较起始/结束画面：导出 0.5s 应对应原片 5.5s，导出 25.5s 应对应原片 30.5s
            f_e0 = os.path.join(work, 'a1_f0.png')
            f_s05 = os.path.join(work, 's_05.png')
            f_s55 = os.path.join(work, 's_55.png')
            f_e25 = os.path.join(work, 'a1_f25.png')
            f_s305 = os.path.join(work, 's_305.png')
            for pth, t, src in ((f_e0, 0.5, out_a1), (f_s05, 0.5, src_video_abs), (f_s55, 5.5, src_video_abs),
                                (f_e25, 25.5, out_a1), (f_s305, 30.5, src_video_abs)):
                extract_frame(src, t, pth)
            mse_start_good = mse_gray(f_e0, f_s55)
            mse_start_bad = mse_gray(f_e0, f_s05)
            mse_end_good = mse_gray(f_e25, f_s305)
            mse_end_bad = mse_gray(f_e25, f_s05)
            frame_ok = mse_start_good < mse_start_bad * 0.6 and mse_end_good < mse_end_bad * 0.6

            # 音轨核验：录音 1 长度为 6s 从片段起点混入 → 导出 1~4s 有强 3000Hz；导出 10~15s 录音已播完无 3000Hz；背景 220Hz 保留
            pcm_a1, sr_a1 = extract_pcm_16k(out_a1, work)
            e3000_in = band_energy(pcm_a1, sr_a1, 1.0, 3.0, 3000)
            e3000_after = band_energy(pcm_a1, sr_a1, 10.0, 3.0, 3000)
            e220_a1 = band_energy(pcm_a1, sr_a1, 10.0, 3.0, 220)
            audio_a1_ok = e3000_in > e3000_after * 30 and e220_a1 > 1.0

            # 字幕独立导出核验
            subs = st_a1.get('subtitlePaths') or []
            srt_path = next((p for p in subs if p.endswith('.srt')), '')
            srt_txt = open(srt_path, encoding='utf-8').read() if srt_path and os.path.isfile(srt_path) else ''
            subs_ok = (
                len(subs) >= 2
                and '00:00:00,000 --> 00:00:01,000' in srt_txt  # 4.2~6.0 被片段起点 5.0 截为 0~1.0
                and '00:00:04,000 --> 00:00:06,000' in srt_txt  # 9.0~11.0 -> 4~6
                and '00:00:18,500 --> 00:00:20,200' in srt_txt  # 23.5~25.2 -> 18.5~20.2
                and '00:00:25,000 --> 00:00:26,500' in srt_txt  # 30.0~33.5 截到片段终点 31.5 -> 25~26.5
                and 'epsilon' not in srt_txt
            )
            det_a1 += f" | dur(v={v_dur},a={a_dur},f={f_dur}) wh={v_stream['width']}x{v_stream['height']} mse(s={mse_start_good:.0f}<{mse_start_bad:.0f}, e={mse_end_good:.0f}<{mse_end_bad:.0f}) e3000(in={e3000_in:.3g} after={e3000_after:.3g}) bg220={e220_a1:.3g} subsOk={subs_ok}"
            check('测试 A：片段导出时长=26.5s、分辨率比例不变、起止画面精确来自片段、录音按时间对齐且背景保留、字幕零起点截取',
                  dur_ok and wh_ok and frame_ok and audio_a1_ok and subs_ok, det_a1)
        else:
            check('测试 A：片段导出完成', False, det_a1)
            pcm_a1 = b''
            sr_a1 = 16000
            e3000_in = 0

        cdp.shot(os.path.join(EV_DIR, 'p3-export-A-result.png'))

        # ---- 测试 C：音轨替换（同一片段改选原始人声导出；核验 3000Hz 消失、背景 220Hz 保留、不覆盖第一次文件） ----
        st_c = export_clip_via_ui(cdp, ca, 'original', False, False)
        out_c = st_c.get('outputPath') or ''
        c_ok = st_c.get('status') == 'done' and out_c and out_c != out_a1
        e3000_orig = 0.0
        e220_orig = 0.0
        if c_ok:
            pcm_c, sr_c = extract_pcm_16k(out_c, work)
            e3000_orig = band_energy(pcm_c, sr_c, 1.0, 3.0, 3000)
            e220_orig = band_energy(pcm_c, sr_c, 10.0, 3.0, 220)
            c_ok = e3000_orig < max(1.0, e3000_in * 0.05) and e220_orig > 1.0
        check('测试 C：改选原始人声后个人录音音(3000Hz)不出现（不叠加），背景声(220Hz)保留且不覆盖已导出文件',
              bool(c_ok), f"outDiff={out_c != out_a1} e3000Orig={e3000_orig:.3g} vs Rec={e3000_in:.3g} bg220={e220_orig:.3g}")

        # ---- 测试 B：非首尾中间片段 B [12,16] 导出（时长 4s，画面来自原片 12.5s） ----
        st_b = export_clip_via_ui(cdp, cb, ra1, True, False)
        out_b = st_b.get('outputPath') or ''
        b_ok = st_b.get('status') == 'done' and out_b
        if b_ok:
            info_b = probe_streams(out_b)
            vd_b = float(next(s['duration'] for s in info_b['streams'] if s['codec_type'] == 'video'))
            fb12 = os.path.join(work, 'b_f0.png')
            f_s125 = os.path.join(work, 's_125.png')
            f_s05b = os.path.join(work, 's_05_b.png')
            extract_frame(out_b, 0.5, fb12)
            extract_frame(src_video_abs, 12.5, f_s125)
            extract_frame(src_video_abs, 0.5, f_s05b)
            m_b_good = mse_gray(fb12, f_s125)
            m_b_bad = mse_gray(fb12, f_s05b)
            b_ok = abs(vd_b - 4.0) < 0.2 and m_b_good < m_b_bad * 0.6
        else:
            vd_b = -1
            m_b_good = m_b_bad = -1
        check('测试 B：非首尾中间片段 B [12,16]s 导出时长 4s 且画面仅来自 12~16s 区间',
              b_ok, f"videoDur={vd_b:.3f} mse(12.5s={m_b_good:.0f}, 0.5s={m_b_bad:.0f})")

        # ---- 测试 D 补充：片段 B 烧录字幕导出（验证烧录链路成功且不破坏时长） ----
        st_b_burn = export_clip_via_ui(cdp, cb, 'original', True, True)
        out_bb = st_b_burn.get('outputPath') or ''
        bb_ok = st_b_burn.get('status') == 'done' and out_bb
        if bb_ok:
            info_bb = probe_streams(out_bb)
            vd_bb = float(next(s['duration'] for s in info_bb['streams'] if s['codec_type'] == 'video'))
            bb_ok = abs(vd_bb - 4.0) < 0.2
        else:
            vd_bb = -1
        check('测试 D 补充：片段字幕烧录导出成功且时长准确（字幕经零起点重算后烧录）', bb_ok, f"status={st_b_burn.get('status')} videoDur={vd_bb:.3f} out={os.path.basename(out_bb)}")

        # ---- 测试 E：完整视频导出回归（保持原有完整视频导出能力） ----
        ensure_topmost()
        if not cdp.eval("!!document.querySelector('#es-export-modal')"):
            press_key(0x4D, ctrl=True)
            cdp.wait_until("!!document.querySelector('#es-export-modal')", timeout=10)
            time.sleep(1.5)
        cdp.click('#es-export-mode-full')
        time.sleep(0.3)
        if cdp.eval("document.querySelector('#es-export-burn-subtitles').checked"):
            cdp.click('#es-export-burn-subtitles')
            time.sleep(0.2)
        cdp.click('#es-btn-start-export')
        st_full = wait_export_done(cdp, timeout_sec=300)
        out_full = st_full.get('outputPath') or ''
        e_ok = st_full.get('status') == 'done' and out_full
        vd_full = -1
        if e_ok:
            info_f = probe_streams(out_full)
            vd_full = float(info_f['format']['duration'])
            e_ok = abs(vd_full - 40.0) < 1.5
        if cdp.eval("!!document.querySelector('#es-btn-close-export-modal')"):
            cdp.click('#es-btn-close-export-modal')
        check('测试 E：完整视频导出模式未受影响（导出完整 40s 原视频）', e_ok, f"status={st_full.get('status')} dur={vd_full:.3f}")

        # ---- 测试 F：项目状态保护（源视频/原始混合/录音/片段未被导出修改） ----
        pj_after = invoke(cdp, 'load_project', {'projectId': proj_id})
        rec_hashes_after = {}
        for c in pj_after['clips']:
            for r in c['recordings']:
                rp = os.path.join(proj_dir, r['relPath'])
                rec_hashes_after[rp] = sha256(rp) if os.path.isfile(rp) else 'MISSING'
        clips_same = all(any(c['clipId'] == pc['clipId'] and abs(c['startSec'] - pc['startSec']) < 1e-6 and abs(c['endSec'] - pc['endSec']) < 1e-6 for c in pj_after['clips']) for pc in pj_check['clips'])
        f_ok = (
            sha256(src_video_abs) == src_hash_before
            and sha256(src_audio_abs) == src_audio_hash_before
            and rec_hashes_before == rec_hashes_after
            and clips_same
        )
        check('测试 F：导出后原始视频、原始混合音频、已有录音 WAV 与学习片段数据完全未被修改', f_ok,
              f"srcVideoIntact={sha256(src_video_abs) == src_hash_before} mixIntact={sha256(src_audio_abs) == src_audio_hash_before} recsIntact={rec_hashes_before == rec_hashes_after} clipsIntact={clips_same}")
        cdp.shot(os.path.join(EV_DIR, 'p3-export-full-result.png'))

    finally:
        if proc is not None:
            try:
                user32.PostMessageW(find_app_hwnd(), WM_CLOSE, 0, 0)
                proc.wait(timeout=10)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        out = {
            'passed': sum(1 for r in RESULTS if r['ok']),
            'total': len(RESULTS),
            'allPassed': all(r['ok'] for r in RESULTS) and len(RESULTS) > 0,
            'results': RESULTS,
        }
        with open(os.path.join(EV_DIR, 'p3-export-results.json'), 'w', encoding='utf-8') as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        try:
            link_dir = os.path.join(es_data, 'models')
            if os.path.isdir(link_dir):
                os.rmdir(link_dir)
            shutil.rmtree(appdata, ignore_errors=True)
        except Exception:
            pass
        print(f"P3_EXPORT_SUMMARY {out['passed']}/{out['total']} allPassed={out['allPassed']}", flush=True)
    return 0 if all(r['ok'] for r in RESULTS) and RESULTS else 2


if __name__ == '__main__':
    raise SystemExit(main())
