#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MP4 兼容专项补充测试：真实原生文件对话框导入、多音轨切换、原生音频可听性研究对照、硬件编码优先与性能对比。"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from e2e_mp4_compat_v106 import (
    EXTRA_DIR,
    EV,
    FIX_DIR,
    FP,
    SPEECH_DIR,
    AppHarness,
    classify_d,
    diag,
    ensure_topmost,
    invoke,
    js_click,
    js_select,
    log,
    measure_audio_peak,
    open_project_ui,
    player_state,
    resolve_project_paths,
    sha256_file,
    submit_dialog_clean,
    wait_terminal_playback,
)
from e2e_mp4_core_regression import measure_audio_peak as _unused  # noqa: F401


def measure_native_raw_audio_peak(cdp, audio_path: str, proc_pid: int) -> dict:
    """独立原生 <video>（非静音）直接播放原文件 2s，测量进程系统音频会话峰值，研究 AC-3/E-AC-3/FLAC/Opus 在本机原生是否真有声。
    测试前暂停主播放器避免混音干扰，测完清理临时 video 元素。"""
    url = cdp.eval("window.__TAURI_INTERNALS__.convertFileSrc ? window.__TAURI_INTERNALS__.convertFileSrc(%s, 'asset') : null" % json.dumps(audio_path))
    if not url:
        # Tauri v2 内部 convertFileSrc 不挂在 __TAURI_INTERNALS__ 时按 Windows asset 协议规则编码构造
        from urllib.parse import quote
        url = 'http://asset.localhost/' + quote(audio_path.replace(chr(92), '/'), safe='/')
    cdp.eval("(() => { const v = document.getElementById('es-video-main'); if (v && !v.paused) v.pause(); return true; })()")
    time.sleep(0.4)
    cdp.eval(f"""
        window.__rawAudioProbe = {{ done: false, errorCode: null, errorMsg: null, videoWidth: 0, dur: null, currentTimeStart: 0 }};
        (() => {{
            const v = document.createElement('video');
            v.muted = false;
            v.volume = 0.8;
            v.preload = 'auto';
            window.__rawAudioEl = v;
            v.onerror = () => {{ window.__rawAudioProbe.errorCode = v.error ? v.error.code : -1; window.__rawAudioProbe.errorMsg = v.error ? v.error.message : ''; }};
            v.src = {json.dumps(url)};
            v.play().then(() => {{ window.__rawAudioProbe.currentTimeStart = v.currentTime; }}).catch(e => {{ window.__rawAudioProbe.errorMsg = 'play reject: ' + String(e); }});
            setTimeout(() => {{
                window.__rawAudioProbe.videoWidth = v.videoWidth;
                window.__rawAudioProbe.dur = v.duration;
                window.__rawAudioProbe.endTime = v.currentTime;
                window.__rawAudioProbe.errorCode = window.__rawAudioProbe.errorCode ?? (v.error ? v.error.code : null);
                v.pause();
                window.__rawAudioProbe.done = true;
            }}, 1800);
        }})();
        true;
    """)
    peak = measure_audio_peak(proc_pid, duration_sec=1.9)
    time.sleep(0.2)
    info = cdp.eval("window.__rawAudioProbe")
    cdp.eval("(() => { const v = window.__rawAudioEl; if (v) { v.removeAttribute('src'); v.load(); v.remove(); window.__rawAudioEl = null; } return true; })()")
    return {'audioSessionPeak': peak, 'probe': info, 'urlUsed': url[:80]}


def run_extra() -> None:
    results = []

    def record(name: str, passed: bool, detail: dict):
        results.append({'name': name, 'pass': bool(passed), 'detail': detail})
        json.dump({'summary': {'passed': sum(1 for r in results if r['pass']), 'total': len(results)}, 'results': results},
                  open(EV / 'extra-checks-results.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
        log(f"[EXTRA] {name} -> {'PASS' if passed else 'FAIL'}")

    h = AppHarness('mp4_extra', port=9362)
    cdp = h.start()
    try:
        # X1. 真实 UI #es-btn-import 原生文件对话框导入「中文 + 空格」文件名 HEVC MP4（全程零 invoke 导入）
        cjk_fixture = next(FIX_DIR.glob('*中文*.mp4'), None) or next(FIX_DIR.glob('*space*.mp4'), None)
        # C 的中文文件名样本 id 为 p_filename_cjk_space，文件名本身可能是中文
        cjk_fixture = cjk_fixture or next((p for p in FIX_DIR.glob('*.mp4') if 'cjk' in p.name.lower() or '中文' in p.name), None)
        if cjk_fixture is None:
            import shutil
            src_tmp = FIX_DIR / 'v_hevc_main_720p_hvc1.mp4'
            cjk_fixture = Path(r'<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.mp4-compat-work') / 'MP4 中文 空格 HEVC 测试.mp4'
            shutil.copy2(src_tmp, cjk_fixture)
        log(f'X1 使用真实对话框导入路径：{cjk_fixture}')
        ensure_topmost(h.proc.pid)
        js_click(cdp, '#es-btn-import')
        dlg_ok = submit_dialog_clean(h.proc.pid, str(cjk_fixture), timeout=15)
        cdp.wait_until("(() => { const items = [...document.querySelectorAll('.es-tree-item')]; return items.some(e => e.getAttribute('data-open') === 'true'); })()", timeout=30)
        time.sleep(0.8)
        open_pid = diag(cdp).get('projectId')
        d_x1, _ = wait_terminal_playback(cdp, open_pid, timeout=120)
        cls_x1 = classify_d(d_x1)
        record('X1-真实原生文件对话框导入中文+空格HEVC文件并自动兼容播放', bool(
            dlg_ok and cls_x1.startswith('proxy') and not (d_x1.get('mainVideo') or {}).get('errorCode')
        ), {
            'fileName': Path(cjk_fixture).name, 'dialogOk': dlg_ok, 'class': cls_x1,
            'proxyMode': (d_x1.get('proxyInfo') or {}).get('proxyMode'), 'videoWidth': (d_x1.get('mainVideo') or {}).get('videoWidth'),
        })

        # X2. 原生音频可听性研究对照（本机装有 Dolby/FLAC 扩展时，纯 <video> 直接播原文件实测是否有声）
        audio_research = []
        for fn, label in [
            ('a_aac_lc_48k_stereo.mp4', 'AAC-LC'),
            ('a_mp3_48k_stereo.mp4', 'MP3'),
            ('a_ac3_48k_stereo.mp4', 'AC-3'),
            ('a_eac3_48k_stereo.mp4', 'E-AC-3'),
            ('a_opus_48k_stereo_strict2.mp4', 'Opus-in-MP4'),
            ('a_flac_48k_stereo_strict2.mp4', 'FLAC-in-MP4'),
            (str(EXTRA_DIR / 'x_pcm_s16le_sowt_qtbrand.mp4'), 'PCM sowt in .mp4'),
        ]:
            p = str(FIX_DIR / fn) if not fn.startswith('C:') and '/' not in fn else fn
            if fn.startswith('x_pcm'):
                p = str(EXTRA_DIR / fn)
            if not Path(p).is_file():
                continue
            m = measure_native_raw_audio_peak(cdp, p, h.proc.pid)
            audio_research.append({'label': label, **m})
            log(f"  原生音频研究 {label}: peak={m['audioSessionPeak'].get('peakMax')} err={m['probe'].get('errorCode')} msg={m['probe'].get('errorMsg')}")
        record('X2-原生音频可听性独立对照采样（研究用如实记录）', len(audio_research) >= 5 and all(
            a['audioSessionPeak'].get('available') for a in audio_research
        ), {'samples': audio_research})

        # X3. 多音轨默认音轨选择与非默认音轨 UI 切换（生成仅对应所选音轨的代理）
        multi_src = str(FIX_DIR / 'p_multi_audio_3tracks.mp4')
        rm = invoke(cdp, 'import_video', {'srcPath': multi_src}, timeout=60)
        assert rm['ok'], rm
        pid_m = rm['value']['projectId']
        open_project_ui(cdp, pid_m)
        dm1, _ = wait_terminal_playback(cdp, pid_m, timeout=120)
        sel_audio_init = (dm1.get('inspection') or {}).get('selectedAudio') or {}
        a_list = ((dm1.get('inspection') or {}).get('probe') or {}).get('audioStreams') or []
        non_default = next((a for a in a_list if a['index'] != sel_audio_init.get('defaultStreamIndex')), None)
        js_click(cdp, '#es-playback-source-badge')
        cdp.wait_until('!!document.getElementById("es-media-audio-stream-select")', timeout=8)
        sel_value_before = cdp.eval("document.getElementById('es-media-audio-stream-select')?.value")
        js_select(cdp, '#es-media-audio-stream-select', str(non_default['index']))
        # 切换非默认音轨后进入代理生成并最终代理播放，且 manifest 对应所选流 index
        t0 = time.time()
        d_multi_after = None
        while time.time() - t0 < 120:
            dm = diag(cdp)
            if (
                dm.get('phase') == 'proxy_ready' and dm.get('sourceKind') == 'proxy' and dm.get('proxyInfo')
                and (dm['proxyInfo']['manifest'].get('audioStreamIndex') == non_default['index'])
                and (dm.get('inspection') or {}).get('selectedAudio', {}).get('streamIndex') == non_default['index']
            ):
                d_multi_after = dm
                break
            time.sleep(0.3)
        # 播放 1.5s 验证所选音轨有声输出
        pk_m = None
        if d_multi_after:
            if player_state(cdp)['paused']:
                js_click(cdp, '#es-btn-play')
            pk_m = measure_audio_peak(h.proc.pid, duration_sec=1.6)
            js_click(cdp, '#es-btn-play') if not player_state(cdp)['paused'] else None
        record('X3-多音轨默认选择与非默认音轨UI切换生成对应音轨代理并播放', bool(
            len(a_list) >= 3 and non_default is not None and d_multi_after is not None and pk_m and (pk_m.get('peakMax') or 0) > 0.001
        ), {
            'audioStreamCount': len(a_list), 'streamIndices': [a['index'] for a in a_list],
            'containerDefaultSelected': sel_audio_init.get('streamIndex'), 'initialPlaybackClass': classify_d(dm1),
            'selectValueBeforeSwitch': sel_value_before, 'chosenNonDefaultIndex': non_default['index'] if non_default else None,
            'proxyManifestAudioStreamIndex': ((d_multi_after or {}).get('proxyInfo') or {}).get('manifest', {}).get('audioStreamIndex'),
            'proxyMode': ((d_multi_after or {}).get('proxyInfo') or {}).get('proxyMode'),
            'audioPeakOnSelectedTrack': pk_m,
        })
        cdp.shot(str(EV / 'extra-multi-audio-selected-proxy.png'))
        # 关闭详情面板
        js_click(cdp, '#es-btn-close-codec-panel') if cdp.eval('!!document.getElementById("es-btn-close-codec-panel")') else None

        # X4. 硬件优先编码（勾选优先硬件加速）实际尝试并自动降级/成功完成代理
        # 先在 AMD 780M 机器上测试 preferHardware=true 的代理命令完整执行
        hw_src = str(SPEECH_DIR / 'speech_hevc_main10.mp4')
        rh = invoke(cdp, 'import_video', {'srcPath': hw_src}, timeout=60)
        pid_hw = rh['value']['projectId']
        open_project_ui(cdp, pid_hw)
        wait_terminal_playback(cdp, pid_hw, timeout=90)
        # 勾选 UI 优先硬件复选框（防面板已打开时点击徽标反而关闭）
        if not cdp.eval('!!document.getElementById("es-media-prefer-hw")'):
            js_click(cdp, '#es-playback-source-badge')
        cdp.wait_until('!!document.getElementById("es-media-prefer-hw")', timeout=6)
        if not cdp.eval("document.getElementById('es-media-prefer-hw')?.checked"):
            js_click(cdp, '#es-media-prefer-hw')
        js_click(cdp, '#es-btn-media-force-proxy')  # 清除代理缓存重新生成（会带上 preferHardware=true）
        d_hw, _ = wait_terminal_playback(cdp, pid_hw, timeout=180)
        hw_manifest = (d_hw.get('proxyInfo') or {}).get('manifest') or {}
        record('X4-优先硬件编码开启后完成有效代理（成功或自动降级均有记录且可播）', bool(
            classify_d(d_hw).startswith('proxy') and hw_manifest.get('videoEncoder') and hw_manifest.get('proxyBytes', 0) > 10000
        ), {
            'class': classify_d(d_hw), 'encoderUsed': hw_manifest.get('videoEncoder'), 'videoMode': hw_manifest.get('proxyMode'),
            'hardwareAccelerationUsed': hw_manifest.get('hardwareAccelerationUsed'),
            'fallbackApplied': hw_manifest.get('fallbackApplied'), 'elapsedMs': hw_manifest.get('elapsedMs'),
            'hwAvailableProbed': (d_hw.get('inspection') or {}).get('ffmpeg', {}).get('hwEncoderAvailable'),
            'hwProbeNotes': (d_hw.get('inspection') or {}).get('ffmpeg', {}).get('hwProbeNotes'),
        })

        # X5. 原生 H.264 与代理 HEVC→H.264、轻量音轨代理三种播放的性能与 seek 响应实测对比
        perf_rows = []
        cases_perf = [
            ('native_h264', str(SPEECH_DIR / 'speech_h264.mp4')),
            ('proxy_full_hevc_main10', str(SPEECH_DIR / 'speech_hevc_main10.mp4')),
        ]
        from e2e_mp4_compat_v106 import ResourceSampler
        for label, fpath in cases_perf:
            rp = invoke(cdp, 'import_video', {'srcPath': fpath}, timeout=60)
            pid_p = rp['value']['projectId']
            t0 = time.time()
            open_project_ui(cdp, pid_p)
            dp, _ = wait_terminal_playback(cdp, pid_p, timeout=90)
            open_to_playable = round(time.time() - t0, 3)
            # 持续 4s 播放 CPU/内存采样
            if player_state(cdp)['paused']:
                js_click(cdp, '#es-btn-play')
            with ResourceSampler(h.proc.pid, interval=0.15) as rs:
                time.sleep(4.0)
            perf = rs.summary()
            stp = player_state(cdp)
            # 连续 5 次 seek 延迟（页面内 seeked 事件计时）
            seeks = cdp.eval("""new Promise(async (resolve) => {
                const v = document.getElementById('es-video-main');
                const ts = [1.0, 3.0, 5.0, 2.0, 7.0];
                const out = [];
                for (const t of ts) {
                    const ms = await new Promise(r => {
                        const t0 = performance.now();
                        const timer = setTimeout(() => r(-1), 4000);
                        v.addEventListener('seeked', () => { clearTimeout(timer); r(performance.now() - t0); }, { once: true });
                        v.currentTime = t;
                    });
                    out.push(Math.round(ms * 10) / 10);
                }
                resolve(out);
            })""", await_promise=True)
            seek_vals = [x for x in (seeks or []) if x >= 0]
            seek_vals_sorted = sorted(seek_vals)
            median_seek = seek_vals_sorted[len(seek_vals_sorted) // 2] if seek_vals_sorted else None
            perf_rows.append({
                'label': label, 'class': classify_d(dp), 'openToPlayableSec': open_to_playable,
                'proxyManifestElapsedMs': (dp.get('proxyInfo') or {}).get('manifest', {}).get('elapsedMs') if dp.get('proxyInfo') else None,
                'proxyFileSizeMb': round(((dp.get('proxyInfo') or {}).get('manifest', {}).get('proxyBytes') or 0) / 1024 / 1024, 3) if dp.get('proxyInfo') else None,
                'playbackPerf4s': perf, 'seekedLatenciesMs': seeks, 'medianSeekMs': median_seek,
                'videoMutedFullMode': stp['muted'],
            })
            log(f'  性能 {label}: openToPlayable={open_to_playable}s perf={perf} medianSeek={median_seek}ms')
        record('X5-原生与代理播放CPU/内存/seek性能实测对比数据完整', len(perf_rows) == 2 and all(r['medianSeekMs'] is not None for r in perf_rows), {
            'rows': perf_rows,
        })
    except Exception as e:
        import traceback
        record('EXTRA-未捕获异常', False, {'error': str(e), 'trace': traceback.format_exc()[-1200:]})
    finally:
        h.close()


if __name__ == '__main__':
    run_extra()
