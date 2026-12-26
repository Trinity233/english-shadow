#!/usr/bin/env python3
"""
真实应用 V 键跟读流程在 USB 耳机环境下的端到端采集验证（非模拟麦克风）。

- 设置页选择 USB 耳机麦克风作为 V 录音设备，核对 OS 状态卡片针对该设备显示；
- 保持 Windows 默认输出为 USB 耳机；
- 物理 V 键启动 5 秒倒计时，倒计时结束进入录音后用 Realtek 内置扬声器向房间播放固定对白刺激；
- 等待片段终点自动停止录音并转 48kHz WAV 落盘，独立用 Python 解析 WAV 的峰值/RMS；
- 点击新生成的录音轨验证跟读回放推进与原声互斥；
- 结束后将本次新增测试 WAV 移出资料库到证据目录，并从测试前备份字节级恢复用户配置文件。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import time
import wave

sys.path.insert(0, os.path.dirname(__file__))
from es_e2e_lib import (  # noqa: E402
    CdpSession,
    find_app_hwnd,
    force_us_layout,
    focus_app,
    press_key,
    user32,
    VK_ESCAPE,
    VK_SPACE,
)

import numpy as np  # noqa: E402
import sounddevice as sd  # noqa: E402
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # noqa: E402
from comtypes import cast, POINTER, CLSCTX_ALL  # noqa: E402


def wav_stats(path: str) -> dict:
    with wave.open(path, 'rb') as w:
        sr = w.getframerate()
        n = w.getnframes()
        ch = w.getnchannels()
        raw = w.readframes(n)
    vals = np.frombuffer(raw, dtype='<i2').astype(np.float32).reshape(-1, ch).mean(axis=1) / 32768.0
    pk = float(np.max(np.abs(vals))) if len(vals) else 0.0
    rms = float(np.sqrt(np.mean(vals ** 2))) if len(vals) else 0.0
    seg_db = []
    for i in range(0, max(1, len(vals) - 24000), 24000):
        seg = vals[i:i + 24000]
        if len(seg) < 12000:
            break
        srms = float(np.sqrt(np.mean(seg ** 2)))
        seg_db.append(round(20 * math.log10(max(srms, 1e-7)), 1))
    return {
        'sr': sr,
        'channels': ch,
        'durationSec': round(n / sr, 3),
        'peakDb': round(20 * math.log10(max(pk, 1e-7)), 2),
        'rmsDb': round(20 * math.log10(max(rms, 1e-7)), 2),
        'perSecRmsDbFirst10': seg_db[:10],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--label', required=True)
    parser.add_argument('--port', type=int, default=9233)
    args = parser.parse_args()

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out_dir = os.path.join(root, 'docs', 'stage56-evidence', args.label)
    os.makedirs(out_dir, exist_ok=True)

    lib_dir = os.path.expandvars(r'%LOCALAPPDATA%\EnglishShadow')
    pj_path = os.path.join(lib_dir, 'Library', 'Video_004', 'project.json')
    st_path = os.path.join(lib_dir, 'settings.json')
    lay_path = os.path.join(lib_dir, 'layout.json')
    libj_path = os.path.join(lib_dir, 'Library', 'library.json')

    backup_tmp = os.path.join(os.environ['TEMP'], f'es_vcheck_backup_{args.label}')
    os.makedirs(backup_tmp, exist_ok=True)
    for p in (pj_path, st_path, lay_path, libj_path):
        if os.path.exists(p):
            shutil.copy2(p, os.path.join(backup_tmp, os.path.basename(p)))

    pj_before = json.load(open(pj_path, encoding='utf-8'))
    rec_dir = os.path.join(os.path.dirname(pj_path), 'recordings')
    existing_wavs = set()
    for r, _, files in os.walk(rec_dir):
        for fn in files:
            if fn.endswith('.wav'):
                existing_wavs.add(os.path.join(r, fn))

    # Realtek 内置扬声器定向播放刺激（不改默认输出，默认输出保持 USB 耳机）
    spk_ep = next(
        (d for d in AudioUtilities.GetAllDevices() if d.state == 1 and d.FriendlyName == '扬声器 (Realtek(R) Audio)'),
        None,
    )
    spk_vol = None
    orig_spk = None
    if spk_ep is not None:
        raw = spk_ep._dev if hasattr(spk_ep, '_dev') else spk_ep
        spk_vol = cast(raw.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
        orig_spk = (spk_vol.GetMasterVolumeLevelScalar(), bool(spk_vol.GetMute()))
        spk_vol.SetMute(False, None)
        spk_vol.SetMasterVolumeLevelScalar(0.55, None)

    sys.path.insert(0, os.path.join(root, 'ai'))
    import wav_io  # noqa: E402
    stem = os.path.join(
        os.path.dirname(pj_path), 'audio', 'separations', 'sep_18f42b3812d397bc', 'original_voice.wav'
    )
    stim = wav_io.read_wav_frames(stem, 48000, 6 * 48000).reshape(-1).astype(np.float32)
    stim = stim / max(float(np.max(np.abs(stim))), 1e-6) * 0.8
    spk_dev = next(
        i for i, d in enumerate(sd.query_devices())
        if d['max_output_channels'] > 0 and '扬声器 (Realtek' in d['name']
        and 'WASAPI' in sd.query_hostapis(d['hostapi'])['name']
    )

    exe = os.path.join(root, 'src-tauri', 'target', 'debug', 'english-shadow.exe')
    env = dict(os.environ)
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
        '--disable-gpu --no-sandbox --disable-background-networking --disable-component-update '
        '--disable-features=Translate,MediaRouter,OptimizationHints '
        f'--remote-debugging-port={args.port} --remote-allow-origins=*'
    )

    log_path = os.path.join(lib_dir, 'logs', 'app.log')
    log_start_size = os.path.getsize(log_path) if os.path.exists(log_path) else 0
    proc = subprocess.Popen([exe, '--webview-safe-mode'], env=env)
    summary: dict = {'label': args.label}
    try:
        cdp = CdpSession(port=args.port, timeout=35)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=25)
        time.sleep(2)
        focus_app()
        force_us_layout()

        # 打开设置 -> 麦克风 Tab -> 选择 USB 耳机麦
        if not cdp.eval("!!document.querySelector('#es-btn-settings')"):
            cdp.click('#es-toggle-left')
            time.sleep(0.6)
        cdp.click('#es-btn-settings')
        cdp.wait_until("!!document.querySelector('#es-tab-mic')", timeout=8)
        cdp.click('#es-tab-mic')
        time.sleep(1.2)

        usb_device_id = cdp.eval("""(() => {
            const sel = document.querySelector('#es-mic-device-select');
            if (!sel) return null;
            const opts = Array.from(sel.options);
            const hit = opts.find(o => o.textContent.includes('CDS.KT') && o.value !== 'default' && o.value !== 'communications');
            return hit ? hit.value : null;
        })()""")
        print('USB device option in dropdown:', usb_device_id)
        summary['usbDeviceId'] = usb_device_id

        if usb_device_id:
            cdp.eval(f"""(() => {{
                const el = document.querySelector('#es-mic-device-select');
                Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(el, {json.dumps(usb_device_id)});
                el.dispatchEvent(new Event('change', {{ bubbles: true }}));
            }})()""")
            time.sleep(1.0)

        summary['micPanelBefore'] = cdp.eval("""(() => {
            const el = document.querySelector('#es-mic-panel');
            return el ? { muted: el.dataset.osMuted, vol: el.dataset.osVolume, matchedBy: el.dataset.matchedBy, text: el.textContent.slice(0, 160) } : null;
        })()""")
        if summary['micPanelBefore'] and summary['micPanelBefore']['muted'] == 'true':
            cdp.click('#es-btn-unmute-system-mic')
            time.sleep(0.8)
        # 确保使用标准采集（processingMode 非 raw，本测试验证标准模式下的 AEC 开关行为）
        if cdp.eval("document.querySelector('#es-mic-raw-mode')?.checked"):
            cdp.click('#es-mic-raw-mode')
            time.sleep(0.3)

        # 关闭设置（点击关闭按钮）
        cdp.eval("document.querySelector('.es-modal [aria-label=\\\"关闭设置\\\"], .es-modal-head button')?.click()")
        time.sleep(0.8)
        # 若还在 modal，Escape
        if cdp.eval("!!document.querySelector('.es-modal-backdrop')"):
            press_key(VK_ESCAPE)
            time.sleep(0.5)

        focus_app()
        force_us_layout()
        # 点模式徽标聚焦非编辑区域
        cdp.click('#es-play-mode-badge')
        time.sleep(0.2)
        before_clip = cdp.eval("use_test = document.querySelector('#es-play-mode-badge')?.dataset.mode")
        summary['modeBeforeV'] = before_clip

        press_key(ord('V'))
        cdp.wait_until("!!document.querySelector('#es-countdown-overlay')", timeout=6)
        summary['countdownSeen'] = True
        # 等待倒计时结束开始录音
        rec_ok = cdp.wait_until("!!document.querySelector('#es-recording-indicator')", timeout=12)
        summary['recordingIndicatorSeen'] = rec_ok
        if rec_ok:
            # 录制期间持续播放真实语音刺激（内置扬声器发声，覆盖完整片段）
            loop_buf = np.tile(stim, 5).astype(np.float32)
            sd.play(loop_buf, samplerate=48000, device=spk_dev, blocking=False)
            # 等待自动停止（最长片段时长+15秒）
            cdp.wait_until(
                "!document.querySelector('#es-recording-indicator') && !document.querySelector('#es-rec-saving')",
                timeout=45,
            )
            sd.stop()

        time.sleep(2.0)
        cdp.shot(os.path.join(out_dir, f'{args.label}-after-v.png'))
        log_txt = open(log_path, 'rb').read()[log_start_size:].decode('utf-8', errors='ignore')
        lines = log_txt.splitlines()
        rec_logs = [l for l in lines if 'record 开始录音' in l or 'record 版本入库完成' in l or 'mic ' in l or 'record 停止' in l]
        summary['relevantLogs'] = rec_logs[-20:]
        print('Relevant logs:')
        for l in summary['relevantLogs']:
            if 'record 版本入库完成' in l or 'record 开始录音' in l:
                print('  ', l)

        # 新入库录音 id
        saved_line = next((l for l in reversed(lines) if 'record 版本入库完成' in l), None)
        rec_id = None
        if saved_line and 'recordingId=' in saved_line:
            rec_id = saved_line.split('recordingId=')[1].split()[0]
        summary['recordingId'] = rec_id

        new_wavs = []
        for r, _, files in os.walk(rec_dir):
            for fn in files:
                full = os.path.join(r, fn)
                if fn.endswith('.wav') and full not in existing_wavs:
                    new_wavs.append(full)
        summary['newWavCount'] = len(new_wavs)
        if new_wavs:
            target_wav = max(new_wavs, key=os.path.getmtime)
            stats = wav_stats(target_wav)
            summary['wavStats'] = stats
            print('Independent WAV stats:', json.dumps(stats, ensure_ascii=False))
            # 将本次测试 WAV 复制归档到证据目录（后面移出资料库）
            ev_wav = os.path.join(out_dir, f'test-recording-{rec_id}.wav')
            shutil.copy2(target_wav, ev_wav)
            summary['evidenceWav'] = ev_wav

        # 点击新录音轨验证回放推进与原声暂停
        if rec_id:
            lane_sel = f'#es-track-label-rec-{rec_id}'
            if cdp.eval(f"!!document.querySelector('{lane_sel}')"):
                cdp.click(lane_sel)
                time.sleep(3.5)
                tel = [l for l in open(log_path, encoding='utf-8', errors='ignore').read()[log_start_size:].splitlines() if '播放遥测' in l and 'mode=clip' in l]
                summary['playbackTelemetry'] = tel[-1][-180:] if tel else None
                summary['recordingTrackExists'] = True
            else:
                summary['recordingTrackExists'] = False

        with open(os.path.join(out_dir, 'v-headset-result.json'), 'w', encoding='utf-8') as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        cdp.close()
    finally:
        hwnd = find_app_hwnd()
        if hwnd:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)
        time.sleep(3)
        subprocess.run(['taskkill', '/F', '/IM', 'english-shadow.exe', '/T'], capture_output=True)
        sd.stop()
        if spk_vol is not None and orig_spk is not None:
            spk_vol.SetMasterVolumeLevelScalar(orig_spk[0], None)
            spk_vol.SetMute(orig_spk[1], None)
        # 将本次新增的测试 WAV 移出资料库（保留证据副本），并恢复备份 JSON
        for r, _, files in os.walk(rec_dir):
            for fn in files:
                full = os.path.join(r, fn)
                if fn.endswith('.wav') and full not in existing_wavs:
                    try:
                        moved_to = os.path.join(os.environ['TEMP'], f'es_moved_test_{args.label}_{fn}')
                        shutil.move(full, moved_to)
                    except Exception as e:
                        print('move test wav err:', e)
        for p in (pj_path, st_path, lay_path, libj_path):
            src = os.path.join(backup_tmp, os.path.basename(p))
            if os.path.exists(src):
                shutil.copy2(src, p)
        print('Restored user JSON files from pre-V-check backup; moved newly created test WAVs out of Library.')


if __name__ == '__main__':
    main()
