#!/usr/bin/env python3
"""
USB 耳机麦克风受控声学对照实验（真实物理声学与真实 WebView2 getUserMedia PCM，不使用模拟麦）。

原理：
- 保持 Windows 默认输出为耳机（WebView2 背景 <audio> 外放目标即为耳机默认端点）；
- 通过 sounddevice 指定 Realtek 内置扬声器向房间定向播放固定的真实对白 WAV，作为每次试验完全一致的物理声源；
- 在 WebView2 页面内对指定麦克风用不同 AEC/NS/AGC 约束直接采集 PCM 计算能量与有效发声帧占比。
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__)))
from es_e2e_lib import CdpSession, find_app_hwnd, user32  # noqa: E402

import numpy as np  # noqa: E402
import sounddevice as sd  # noqa: E402
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # noqa: E402
from comtypes import cast, POINTER, CLSCTX_ALL  # noqa: E402


JS_HARNESS = r"""
window.__esCaptureTrial = async ({ deviceId, aec, ns, agc, bgUrl, durationSec }) => {
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: {
      deviceId: { exact: deviceId },
      echoCancellation: aec,
      noiseSuppression: ns,
      autoGainControl: agc,
    },
  });
  const track = stream.getAudioTracks()[0];
  const ctx = new AudioContext({ sampleRate: 48000 });
  await ctx.resume();
  const src = ctx.createMediaStreamSource(stream);
  const proc = ctx.createScriptProcessor(2048, 1, 1);
  const muteGain = ctx.createGain();
  muteGain.gain.value = 0;
  let allSumSq = 0, allCount = 0, peak = 0;
  let spSumSq = 0, spCount = 0, spPeak = 0, voicedBlocks = 0, spBlocks = 0;
  let sampleOffset = 0;
  proc.onaudioprocess = (e) => {
    const d = e.inputBuffer.getChannelData(0);
    let bSum = 0, bPeak = 0;
    for (let i = 0; i < d.length; i += 1) {
      const v = d[i];
      const a = Math.abs(v);
      if (a > bPeak) bPeak = a;
      if (a > peak) peak = a;
      bSum += v * v;
    }
    const midT = (sampleOffset + d.length / 2) / 48000;
    sampleOffset += d.length;
    allSumSq += bSum;
    allCount += d.length;
    if (midT >= 0.75 && midT <= (durationSec - 0.45)) {
      spSumSq += bSum;
      spCount += d.length;
      if (bPeak > spPeak) spPeak = bPeak;
      spBlocks += 1;
      if (20 * Math.log10(Math.max(bPeak, 1e-7)) >= -50) voicedBlocks += 1;
    }
  };
  src.connect(proc);
  proc.connect(muteGain);
  muteGain.connect(ctx.destination);

  let bgEl = null;
  let bgError = null;
  if (bgUrl) {
    bgEl = document.createElement('audio');
    bgEl.src = bgUrl;
    bgEl.loop = true;
    bgEl.volume = 0.9;
    bgEl.preload = 'auto';
    document.body.appendChild(bgEl);
  }

  let bgPlayingAtEnd = false;
  let bgTimeAtEnd = 0;
  try {
    if (bgEl) {
      try {
        await bgEl.play();
      } catch (err) {
        bgError = String(err);
      }
    }
    await new Promise((r) => setTimeout(r, durationSec * 1000));
    if (bgEl) {
      bgPlayingAtEnd = !bgEl.paused && !bgEl.ended;
      bgTimeAtEnd = bgEl.currentTime;
    }
  } finally {
    proc.onaudioprocess = null;
    try { proc.disconnect(); } catch (_) {}
    try { src.disconnect(); } catch (_) {}
    try { muteGain.disconnect(); } catch (_) {}
    stream.getTracks().forEach((t) => t.stop());
    if (bgEl) {
      bgEl.pause();
      bgEl.removeAttribute('src');
      bgEl.remove();
    }
    await ctx.close().catch(() => {});
  }
  const db = (x) => Math.round(20 * Math.log10(Math.max(x, 1e-7)) * 100) / 100;
  return {
    trackLabel: track.label,
    settings: track.getSettings(),
    bgRequested: Boolean(bgUrl),
    bgPlayingAtEnd,
    bgTimeAtEnd: Math.round(bgTimeAtEnd * 100) / 100,
    bgError,
    peakDb: db(peak),
    overallRmsDb: db(Math.sqrt(allSumSq / Math.max(1, allCount))),
    speechWindowRmsDb: db(Math.sqrt(spSumSq / Math.max(1, spCount))),
    speechWindowPeakDb: db(spPeak),
    voicedBlockRatio: spBlocks ? Math.round((voicedBlocks / spBlocks) * 1000) / 1000 : 0,
    sampleRate: ctx.sampleRate,
  };
};
true;
"""


def main() -> None:
    out_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'docs', 'stage56-evidence')
    os.makedirs(out_dir, exist_ok=True)

    # 准备固定真实对白刺激（48k 单声道，取分离人声段）
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), 'ai'))
    import wav_io  # noqa: E402

    lib = os.path.expandvars(r'%LOCALAPPDATA%\EnglishShadow\Library\Video_004')
    stem = os.path.join(lib, 'audio', 'separations', 'sep_18f42b3812d397bc', 'original_voice.wav')
    sr = 48000
    arr = wav_io.read_wav_frames(stem, 48000, 6 * sr).reshape(-1).astype(np.float32)
    arr = arr / max(float(np.max(np.abs(arr))), 1e-6) * 0.8
    # 循环拼接并加平滑边界避免爆音
    play_buf = np.tile(arr, 2).astype(np.float32)
    fade = 2400
    play_buf[:fade] *= np.linspace(0, 1, fade)
    play_buf[-fade:] *= np.linspace(1, 0, fade)

    # 找到 USB 耳机麦克风与 Realtek 内置扬声器端点
    spk_ep = None
    for d in AudioUtilities.GetAllDevices():
        try:
            if d.state == 1 and d.FriendlyName == '扬声器 (Realtek(R) Audio)':
                spk_ep = d
                break
        except Exception:
            continue
    spk_vol = None
    orig_spk = None
    if spk_ep is not None:
        raw = spk_ep._dev if hasattr(spk_ep, '_dev') else spk_ep
        spk_vol = cast(raw.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
        orig_spk = (spk_vol.GetMasterVolumeLevelScalar(), bool(spk_vol.GetMute()))
        spk_vol.SetMute(False, None)
        spk_vol.SetMasterVolumeLevelScalar(0.55, None)
        print('Realtek speaker volume temporarily set to 0.55 (orig=', orig_spk, ')')

    # Realtek 扬声器 WASAPI 输出设备索引
    spk_dev_idx = None
    for i, d in enumerate(sd.query_devices()):
        if d['max_output_channels'] > 0 and '扬声器 (Realtek' in d['name'] and 'WASAPI' in sd.query_hostapis(d['hostapi'])['name']:
            spk_dev_idx = i
            break
    if spk_dev_idx is None:
        raise RuntimeError('未找到 Realtek 内置扬声器输出设备')
    print('Playing stimulus via sd device index=', spk_dev_idx)

    # 读取用户当前所选设备 id（备份中的 settings.json）
    settings_path = os.path.expandvars(r'%LOCALAPPDATA%\EnglishShadow\settings.json')
    settings = json.load(open(settings_path, encoding='utf-8'))
    saved_dev = (settings.get('audioRecording') or {}).get('deviceId') or 'default'

    exe = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'src-tauri', 'target', 'debug', 'english-shadow.exe')
    env = dict(os.environ)
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
        '--disable-gpu --no-sandbox --disable-background-networking --disable-component-update '
        '--disable-features=Translate,MediaRouter,OptimizationHints '
        '--remote-debugging-port=9231 --remote-allow-origins=*'
    )
    proc = subprocess.Popen([exe, '--webview-safe-mode'], env=env)
    results = []
    try:
        cdp = CdpSession(port=9231, timeout=35)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=25)
        time.sleep(2)
        cdp.eval(JS_HARNESS)
        print('convertFileSrc helper type:', cdp.eval('typeof window.__TAURI_INTERNALS__.convertFileSrc'))

        # 枚举输入设备标签与 id
        devs = cdp.eval(
            "navigator.mediaDevices.enumerateDevices().then(ds => ds.filter(d => d.kind === 'audioinput').map(d => ({deviceId: d.deviceId, label: d.label})))",
            await_promise=True,
        )
        print('audioinput devices:', json.dumps(devs, ensure_ascii=False))
        usb_mic = next((d for d in devs if 'CDS.KT' in d['label'] and d['deviceId'] not in ('default', 'communications')), None)
        if not usb_mic:
            raise RuntimeError('未在 WebView2 中找到 USB 耳机麦克风设备，请确认耳机已插入并已被系统识别')
        print('Using USB headset mic:', usb_mic)

        # 背景 stem 绝对路径（当前项目激活分离版本）
        pj = json.load(open(os.path.join(lib, 'project.json'), encoding='utf-8'))
        bg_rel = pj['separation']['background']['relPath']
        bg_abs = os.path.join(lib, bg_rel.replace('/', os.sep))
        bg_url = cdp.eval('window.__TAURI_INTERNALS__.convertFileSrc(' + json.dumps(bg_abs) + ')')
        print('bg asset url:', bg_url[:80], 'len=', len(bg_abs))

        matrix = [
            {'name': 'T1_无背景外放_AEC标准', 'aec': True, 'ns': True, 'agc': True, 'playBg': False},
            {'name': 'T2_背景在耳机外放_AEC标准_原V链路', 'aec': True, 'ns': True, 'agc': True, 'playBg': True},
            {'name': 'T3_背景在耳机外放_关闭处理(RAW修复路径)', 'aec': False, 'ns': False, 'agc': False, 'playBg': True},
            {'name': 'T4_背景在耳机外放_仅开AEC', 'aec': True, 'ns': False, 'agc': False, 'playBg': True},
            {'name': 'T5_背景在耳机外放_仅开NS与AGC', 'aec': False, 'ns': True, 'agc': True, 'playBg': True},
        ]

        for t in matrix:
            sd.stop()
            time.sleep(0.3)
            # 从试验前 0.05s 开始连续播放覆盖整段录音窗口
            sd.play(play_buf, samplerate=sr, device=spk_dev_idx, blocking=False)
            time.sleep(0.05)
            expr = (
                'window.__esCaptureTrial({ deviceId: %s, aec: %s, ns: %s, agc: %s, bgUrl: %s, durationSec: 4.0 })'
                % (
                    json.dumps(usb_mic['deviceId']),
                    'true' if t['aec'] else 'false',
                    'true' if t['ns'] else 'false',
                    'true' if t['agc'] else 'false',
                    json.dumps(bg_url if t['playBg'] else None),
                )
            )
            try:
                r = cdp.eval(expr, await_promise=True)
            except Exception as e:
                r = {'error': str(e)}
            sd.stop()
            r.update(t)
            results.append(r)
            print(
                f"{t['name']}: track={r.get('trackLabel')} bgPlaying={r.get('bgPlayingAtEnd')} bgAdv={r.get('bgTimeAtEnd')} "
                f"speechRms={r.get('speechWindowRmsDb')}dB speechPeak={r.get('speechWindowPeakDb')}dB "
                f"voicedRatio={r.get('voicedBlockRatio')} settingsAEC={((r.get('settings') or {}).get('echoCancellation'))} err={r.get('error') or r.get('bgError')}",
                flush=True,
            )
            time.sleep(0.4)

        out_file = os.path.join(out_dir, 'headphone-ab-webview-pcm.json')
        with open(out_file, 'w', encoding='utf-8') as f:
            json.dump({'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'), 'usbMic': usb_mic, 'bgUrl': bg_url, 'results': results}, f, ensure_ascii=False, indent=2)
        print('Saved:', out_file)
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
            print('Restored Realtek speaker volume/mute:', orig_spk)

        # 从测试前备份恢复 project.json / settings.json / layout.json / library.json（消除应用开关项目自动写的 updatedAt 等元数据变动）
        backup_dir = r'<USERPROFILE>\AppData\Local\Temp\es_user_state_backup_20261224_195221'
        if os.path.isdir(backup_dir):
            base = os.path.expandvars(r'%LOCALAPPDATA%\EnglishShadow')
            mapping = {
                'settings.json': os.path.join(base, 'settings.json'),
                'layout.json': os.path.join(base, 'layout.json'),
                'library.json': os.path.join(base, 'Library', 'library.json'),
                'project.json': os.path.join(base, 'Library', 'Video_004', 'project.json'),
            }
            for name, dst in mapping.items():
                src = os.path.join(backup_dir, name)
                if os.path.exists(src) and os.path.exists(dst):
                    shutil.copy2(src, dst)
            print('Restored user settings/project JSONs from pre-test backup.')


if __name__ == '__main__':
    main()
