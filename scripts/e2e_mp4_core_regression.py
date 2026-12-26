#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MP4 兼容播放对字幕/多轨/分离/录音/学习片段/导出兼容与异常场景的真实桌面 E2E（v1.0.6）。"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import time
from pathlib import Path

from e2e_mp4_compat_v106 import (
    BANDIT_ONNX,
    EXTRA_DIR,
    EV,
    FF,
    FP,
    SPEECH_DIR,
    WORK,
    AppHarness,
    classify_d,
    diag,
    ensure_topmost,
    invoke,
    js_click,
    js_select,
    log,
    log_offset,
    measure_audio_peak,
    open_project_ui,
    player_state,
    read_log_tail,
    resolve_project_paths,
    sha256_file,
    submit_dialog_clean,
    wait_terminal_playback,
    FrameTimeReference,
    capture_video_png,
)
import numpy as np
from PIL import Image
import psutil


def run_long_invoke(cdp, slot: str, cmd: str, args: dict, timeout_sec: float = 300, on_poll=None) -> dict:
    cdp.eval(f"window[{json.dumps(slot)}] = null; true;")
    code = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args)})"
    cdp.eval(
        f"{code}.then(v => {{ window[{json.dumps(slot)}] = {{ ok: true, value: v }}; }}, "
        f"e => {{ window[{json.dumps(slot)}] = {{ ok: false, error: typeof e === 'string' ? e : JSON.stringify(e) }}; }}); true;"
    )
    t0 = time.time()
    while time.time() - t0 < timeout_sec:
        time.sleep(1.5)
        r = cdp.eval(f"window[{json.dumps(slot)}]")
        if r is not None:
            return r
        if on_poll:
            on_poll(round(time.time() - t0, 1))
    return {'ok': False, 'error': f'长时间任务超时 {timeout_sec}s：{cmd}'}


def parse_telemetry_lines(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        if 'audioengine 播放遥测' not in line:
            continue
        d = {'raw': line[-380:]}
        for key in ('t', 'videoAdv', 'bgAdv', 'voiceAdv', 'recAdv', 'bgVol', 'voiceVol'):
            m = re.search(rf'\b{key}=(-?\d+(?:\.\d+)?)', line)
            if m:
                d[key] = float(m.group(1))
        for key in ('videoMuted', 'bgPaused', 'voicePaused', 'recPaused'):
            m = re.search(rf'\b{key}=(true|false)', line)
            if m:
                d[key] = m.group(1) == 'true'
        m = re.search(r'reason=([a-zA-Z0-9_-]+)', line)
        if m:
            d['reason'] = m.group(1)
        out.append(d)
    return out


def telemetry_of_reason(lines: list[dict], reason_sub: str) -> dict | None:
    for d in reversed(lines):
        if reason_sub in (d.get('reason') or ''):
            return d
    return None


def ruler_seek(cdp, target_sec: float) -> bool:
    info = cdp.eval("""(() => {
        const el = document.getElementById('es-ruler-track');
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { left: r.left, width: r.width, top: r.top, height: r.height,
                 vs: parseFloat(el.getAttribute('data-view-start')), ve: parseFloat(el.getAttribute('data-view-end')) };
    })()""")
    if not info or info['ve'] <= info['vs']:
        return False
    frac = max(0.0, min(1.0, (target_sec - info['vs']) / (info['ve'] - info['vs'])))
    x = info['left'] + info['width'] * frac
    y = info['top'] + info['height'] / 2
    for typ in ('mousePressed', 'mouseReleased'):
        cdp.send('Input.dispatchMouseEvent', {'type': typ, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1, 'buttons': 1 if typ == 'mousePressed' else 0})
        time.sleep(0.03)
    time.sleep(0.45)
    return True


def measure_paused_screen_sync(cdp, ref: FrameTimeReference, times: list[float]) -> list[dict]:
    out = []
    # 确保暂停
    if not player_state(cdp)['paused']:
        js_click(cdp, '#es-btn-play')
        time.sleep(0.3)
    for t in times:
        ruler_seek(cdp, t)
        # 等 seeked 与当前帧解码完成
        cdp.wait_until(f"(() => {{ const v = document.getElementById('es-video-main'); return v && !v.seeking && v.readyState >= 2; }})()", timeout=5)
        time.sleep(0.18)
        d = diag(cdp)
        st = player_state(cdp)
        png = capture_video_png(cdp)
        m = ref.match_time(png, t, window_sec=0.65)
        ref_pts = m['matchedOriginalPtsSec']
        proj_t = st['currentTime']  # store currentTime 与 media 经映射的关系另取 mainVideo.projectTime
        proj_t_from_diag = (d.get('mainVideo') or {}).get('projectTime', proj_t)
        out.append({
            'targetProjectSec': t,
            'reportedProjectCurrentTimeSec': round(proj_t_from_diag, 4),
            'elementMediaCurrentTimeSec': round(st['currentTime'], 4),
            'screenMatchedOriginalPtsSec': round(ref_pts, 4),
            'screenMinusProjectTimeSec': round(ref_pts - proj_t_from_diag, 4),
            'absSyncErrorMs': round(abs(ref_pts - proj_t_from_diag) * 1000.0, 2),
            'bestMse': m['bestMse'],
            'secondBestMse': m['secondBestMse'],
        })
    return out


def run_export_and_wait(cdp, timeout_sec: float = 240) -> dict:
    js_click(cdp, '#es-btn-start-export')
    t0 = time.time()
    last = {}
    while time.time() - t0 < timeout_sec:
        time.sleep(1.2)
        r = invoke(cdp, 'get_video_export_status', {}, timeout=20)
        if r.get('ok'):
            last = r['value'] or {}
            st = last.get('status')
            if st in ('done', 'error', 'cancelled'):
                last['_waitSec'] = round(time.time() - t0, 2)
                return last
    return {'status': 'timeout', 'last': last}


def set_checkbox(cdp, selector: str, want: bool) -> None:
    for _ in range(6):
        cur = cdp.eval(f"(() => {{ const el = document.querySelector({json.dumps(selector)}); return el ? {{ disabled: el.disabled, checked: el.checked }} : null; }})()")
        if cur is None or cur['disabled']:
            time.sleep(0.3)
            continue
        if cur['checked'] == want:
            return
        js_click(cdp, selector)
    raise RuntimeError(f'复选框状态未能设置为 {want}：{selector}')


def run_core() -> None:
    results: list[dict] = []
    bandit_model_path = BANDIT_ONNX
    h = AppHarness('mp4_core', port=9352)
    appdata_for_restart = h.appdata
    restarted_proxy_info = None
    cdp = h.start()

    def record(name: str, passed: bool, detail: dict):
        results.append({'name': name, 'pass': bool(passed), 'detail': detail, 'at': time.strftime('%H:%M:%S')})
        json.dump({'summary': {'passed': sum(1 for r in results if r['pass']), 'total': len(results)}, 'results': results},
                  open(EV / 'core-regression-results.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
        log(f"[CORE] {name} -> {'PASS' if passed else 'FAIL'} | {json.dumps(detail, ensure_ascii=False)[:260]}")

    try:
        # ---- 0. 真实导入 BandIt 官方权重（原生文件对话框 + 产品 SHA-256 校验导入） ----
        ensure_topmost(h.proc.pid)
        cdp.eval("window.__banditImport = null; window.__TAURI_INTERNALS__.invoke('import_separation_model').then(r => window.__banditImport = { ok: true, r }, e => window.__banditImport = { ok: false, e: String(e) }); true;")
        time.sleep(1.2)
        dlg_ok = submit_dialog_clean(h.proc.pid, str(bandit_model_path), timeout=15)
        t0 = time.time()
        imp_res = None
        while time.time() - t0 < 90:
            imp_res = cdp.eval('window.__banditImport')
            if imp_res is not None:
                break
            time.sleep(1.0)
        status_model = invoke(cdp, 'separation_model_status', {})
        installed_onnx = h.appdata / 'EnglishShadow' / 'models' / 'bandit-v2' / 'bandit_v2_speech.onnx'
        model_ready = installed_onnx.is_file() and sha256_file(installed_onnx) == '33a0c717281c33d582a6d958da12c7e50aa2a91281f0e8e525784b236bf509fb'
        record('R0-真实BandIt模型导入与SHA256校验', bool(dlg_ok and imp_res and imp_res.get('ok') and model_ready), {
            'dialogSubmitted': dlg_ok, 'importResultOk': imp_res and imp_res.get('ok'),
            'importRaw': str(imp_res)[:300], 'installedModelVerifiedSha256': model_ready,
            'modelStatus': status_model.get('value'),
        })

        # ---- 1. 真实 small 模型 ASR + 外部字幕导入与多轨切换（在 HEVC Main10 代理播放项目上） ----
        speech_hevc = str(SPEECH_DIR / 'speech_hevc_main10.mp4')
        imp_hevc = invoke(cdp, 'import_video', {'srcPath': speech_hevc})
        assert imp_hevc['ok'], f'import speech_hevc failed: {imp_hevc}'
        pid = imp_hevc['value']['projectId']
        orig_sha_before = sha256_file(Path(resolve_project_paths(h, pid)[0]) / imp_hevc['value']['source']['video']['relPath'])
        open_project_ui(cdp, pid)
        d_hevc, _ = wait_terminal_playback(cdp, pid, timeout=180)
        hevc_class = classify_d(d_hevc)
        record('C1-HEVC Main10真实语音片代理播放建立', hevc_class.startswith('proxy'), {
            'class': hevc_class, 'proxyMode': (d_hevc.get('proxyInfo') or {}).get('proxyMode'),
            'videoCodec': (d_hevc.get('proxyInfo') or {}).get('videoCodec'),
            'nativeProbeOutcome': (d_hevc.get('nativeProbe') or {}).get('outcome'),
            'videoDimensions': (d_hevc.get('mainVideo') or {}).get('videoWidth'), 'timeToProxySec': d_hevc.get('_timeToOutcomeSec'),
        })

        models = invoke(cdp, 'list_ai_models', {})
        small_models = [m for m in (models.get('value') or []) if 'small' in str(m.get('id', '')) and m.get('downloaded')]
        model_id = small_models[0]['id'] if small_models else 'small'
        asr_res = run_long_invoke(
            cdp, '__asrCore',
            'start_transcribe',
            {'projectId': pid, 'options': {'model': model_id, 'language': 'en', 'wordTimestamps': True, 'vadFilter': True, 'device': 'cpu', 'computeType': 'int8'}},
            timeout_sec=360,
        )
        ai_doc = invoke(cdp, 'load_subtitles', {'projectId': pid})
        ai_cues = ((ai_doc.get('value') or {}).get('cues')) or []
        real_words = sum(len(c.get('words') or []) for c in ai_cues)
        ai_text_join = ' '.join(c.get('text', '') for c in ai_cues).lower()
        record('C2-代理播放原片由真实small模型识别AI字幕（带真实词时间）', bool(asr_res.get('ok') and len(ai_cues) >= 2 and real_words >= 10), {
            'asrOk': asr_res.get('ok'), 'asrError': asr_res.get('error'), 'modelId': model_id,
            'cueCount': len(ai_cues), 'realWordTimestampsCount': real_words, 'sampleText': ai_text_join[:220],
            'aiTrackRegistered': any(t.get('source') == 'ai' for t in (imp_hevc['value'].get('subtitleTracks') or [])),
        })

        # 真实 UI 导入外部 SRT
        ext_srt = h.run_dir / 'external_overlay.srt'
        ext_srt.write_text(
            "1\n00:00:00,500 --> 00:00:02,400\nEXTERNAL_PROXY_LINE_ONE alpha\n\n"
            "2\n00:00:02,600 --> 00:00:05,400\nEXTERNAL_PROXY_LINE_TWO beta\n\n"
            "3\n00:00:05,600 --> 00:00:09,500\nEXTERNAL_PROXY_LINE_THREE gamma\n",
            encoding='utf-8',
        )
        # 先确保 store 拥有最新轨道元数据（ASR 完成后重开项目一次）
        open_project_ui(cdp, pid)
        d_before_import = diag(cdp)
        if d_before_import.get('sourceKind') != 'proxy':
            wait_terminal_playback(cdp, pid, timeout=60)
        js_click(cdp, '#es-btn-import-subtitle')
        dlg_srt_ok = submit_dialog_clean(h.proc.pid, str(ext_srt), timeout=12)
        modal_ok = cdp.wait_until('!!document.getElementById("es-sub-import-modal")', timeout=15)
        js_click(cdp, '#es-import-modal-confirm')
        closed_ok = cdp.wait_until('!document.getElementById("es-sub-import-modal")', timeout=25)
        time.sleep(0.8)
        _, pj_after_srt = resolve_project_paths(h, pid)
        tracks = pj_after_srt.get('subtitleTracks') or []
        ai_tracks = [t for t in tracks if t['source'] == 'ai']
        imp_tracks = [t for t in tracks if t['source'] == 'imported']
        active_ext_id = pj_after_srt.get('activeSubtitleTrackId')
        record('C3-代理播放项目导入外部SRT且不覆盖AI字幕', bool(dlg_srt_ok and modal_ok and closed_ok and len(ai_tracks) == 1 and len(imp_tracks) == 1 and active_ext_id in [t['trackId'] for t in imp_tracks]), {
            'dialogOk': dlg_srt_ok, 'modalOk': modal_ok, 'closedOk': closed_ok,
            'tracks': [{'id': t['trackId'], 'source': t['source'], 'count': t['cueCount']} for t in tracks],
        })

        # 轨道切换不改变播放时间/片段状态（全片模式 + 片段模式各测一次）
        ai_tid = ai_tracks[0]['trackId'] if ai_tracks else None
        imp_tid = imp_tracks[0]['trackId']
        switch_res = {'fullMode': None, 'clipMode': None}
        if ai_tid:
            t0 = player_state(cdp)['currentTime']
            js_select(cdp, '#es-sub-track-select', ai_tid)
            cdp.wait_until(f'document.getElementById("es-sub-track-select")?.value === {json.dumps(ai_tid)}', timeout=10)
            time.sleep(0.5)
            t1 = player_state(cdp)['currentTime']
            js_select(cdp, '#es-sub-track-select', imp_tid)
            cdp.wait_until(f'document.getElementById("es-sub-track-select")?.value === {json.dumps(imp_tid)}', timeout=10)
            time.sleep(0.4)
            t2 = player_state(cdp)['currentTime']
            switch_res['fullMode'] = {'before': t0, 'afterAi': t1, 'afterExt': t2, 'maxDeltaSec': round(max(abs(t1 - t0), abs(t2 - t0)), 4)}

        # 学习片段创建与进出（UI 真实点击片段播放/退出按钮）
        c_res = invoke(cdp, 'create_clip', {'projectId': pid, 'startSec': 2.0, 'endSec': 5.5})
        pj_clip = c_res['value']
        clip = next(c for c in pj_clip['clips'] if abs(c['startSec'] - 2.0) < 0.05 and abs(c['endSec'] - 5.5) < 0.05)
        cid = clip['clipId']
        open_project_ui(cdp, pid)  # 同步 store（同时复用代理缓存）
        d_before_clip, _ = wait_terminal_playback(cdp, pid, timeout=40)
        js_click(cdp, '#es-left-tab-clips')
        cdp.wait_until(f'!!document.getElementById("es-clip-play-{cid}")', timeout=10)
        js_click(cdp, f'#es-clip-play-{cid}')
        clip_mode_on = cdp.wait_until("document.getElementById('es-player-mode-pill')?.getAttribute('data-mode') === 'clip'", timeout=8)
        time.sleep(0.6)
        st_clip_play = player_state(cdp)

        # 片段模式下切换字幕轨道验证不影响片段与播放时间
        if ai_tid:
            ct_a = (diag(cdp).get('mainVideo') or {}).get('projectTime')
            js_select(cdp, '#es-sub-track-select', ai_tid)
            time.sleep(0.4)
            ct_b = (diag(cdp).get('mainVideo') or {}).get('projectTime')
            mode_still_clip = cdp.eval("document.getElementById('es-player-mode-pill')?.getAttribute('data-mode')")
            switch_res['clipMode'] = {'beforeProjectT': ct_a, 'afterProjectT': ct_b, 'modeAfterSwitch': mode_still_clip}
            js_select(cdp, '#es-sub-track-select', imp_tid)
            time.sleep(0.3)

        # 等待片段在 endSec 自动暂停
        auto_paused_ok = cdp.wait_until("(() => { const v = document.getElementById('es-video-main'); return v && v.paused && v.currentTime > 2.0; })()", timeout=10)
        d_after_auto = diag(cdp)
        clip_end_proj_t = (d_after_auto.get('mainVideo') or {}).get('projectTime')
        log_tail_clip = read_log_tail(h, 0)
        auto_log_lines = [l for l in log_tail_clip.splitlines() if '到达片段终点自动暂停' in l]
        # 退出片段恢复全片模式
        js_click(cdp, '#es-btn-exit-clip-float')
        exit_mode_ok = cdp.wait_until("document.getElementById('es-player-mode-pill')?.getAttribute('data-mode') === 'full'", timeout=6)
        st_after_exit = player_state(cdp)
        record('C4-代理播放进入/退出学习片段、片段自动终点暂停与轨切不串状态', bool(
            clip_mode_on and st_clip_play['muted'] and auto_paused_ok and clip_end_proj_t is not None and abs(clip_end_proj_t - 5.5) <= 0.28
            and exit_mode_ok and st_after_exit['muted'] is False
            and switch_res['fullMode'] and switch_res['fullMode']['maxDeltaSec'] < 0.05
            and switch_res['clipMode'] and switch_res['clipMode']['modeAfterSwitch'] == 'clip'
        ), {
            'clipModeOn': clip_mode_on, 'videoMutedInClip': st_clip_play['muted'], 'autoPausedOk': auto_paused_ok,
            'autoPauseProjectTimeSec': clip_end_proj_t, 'expectedEndSec': 5.5,
            'exitFullModeOk': exit_mode_ok, 'videoMutedAfterExitFull': st_after_exit['muted'],
            'trackSwitchTimeCheck': switch_res,
            'productionAutoPauseLogTail': auto_log_lines[-1][-160:] if auto_log_lines else None,
        })

        # ---- 屏幕时间码匹配同步测量（代理模式暂停 seek 后画面实际对应原片帧时间） ----
        ref = FrameTimeReference(speech_hevc)
        sync_rows = measure_paused_screen_sync(cdp, ref, [1.0, 3.0, 5.5, 8.0])
        max_sync_err_ms = max(r['absSyncErrorMs'] for r in sync_rows)
        record('C5-代理播放时间轴画面级同步误差（截图匹配原片烧录时间码帧）', max_sync_err_ms <= 120.0, {
            'samples': sync_rows, 'maxAbsSyncErrorMs': max_sync_err_ms,
        })

        # ---- 真实 BandIt 人声分离（对原视频素材分离，在代理播放上试听分离轨） ----
        off_sep = log_offset(h)
        sep_res = run_long_invoke(
            cdp, '__sepCore',
            'start_separation',
            {'projectId': pid, 'options': {'startSec': 0.0, 'endSec': 8.0, 'provider': 'cpu', 'hopSec': 4.0}},
            timeout_sec=360,
        )
        _, pj_sep = resolve_project_paths(h, pid)
        sep_meta = pj_sep.get('separation') or {}
        bg_rel = (sep_meta.get('background') or {}).get('relPath')
        v_rel = (sep_meta.get('voice') or {}).get('relPath')
        pdir = Path(resolve_project_paths(h, pid)[0])
        bg_file = pdir / bg_rel if bg_rel else None
        v_file = pdir / v_rel if v_rel else None
        sep_files_ok = bool(bg_file and bg_file.is_file() and bg_file.stat().st_size > 100000 and v_file and v_file.is_file() and v_file.stat().st_size > 100000)
        record('C6-对原始MP4真实BandIt人声分离完成（代理播放不干扰原素材分离）', bool(sep_res.get('ok') and sep_meta.get('status') == 'done' and sep_files_ok), {
            'sepOk': sep_res.get('ok'), 'sepErr': sep_res.get('error'), 'sepStatus': sep_meta.get('status'),
            'bgRel': bg_rel, 'voiceRel': v_rel, 'bgBytes': bg_file.stat().st_size if bg_file and bg_file.exists() else None,
            'voiceBytes': v_file.stat().st_size if v_file and v_file.exists() else None,
            'range': [sep_meta.get('rangeStartSec'), sep_meta.get('rangeEndSec')],
        })

        # 重开项目同步前端分离状态 + 验证代理缓存复用
        proxy_fn_before_reopen = (diag(cdp).get('proxyInfo') or {}).get('proxyFileName')
        t_re = time.time()
        open_project_ui(cdp, pid)
        d_re, _ = wait_terminal_playback(cdp, pid, timeout=40)
        reopen_sec = round(time.time() - t_re, 3)
        proxy_fn_after_reopen = (d_re.get('proxyInfo') or {}).get('proxyFileName')
        record('C7-同一项目再次打开复用有效代理缓存且不重复转码', bool(
            classify_d(d_re).startswith('proxy') and proxy_fn_before_reopen == proxy_fn_after_reopen and reopen_sec < 15.0
        ), {'proxyFileBefore': proxy_fn_before_reopen, 'proxyFileAfter': proxy_fn_after_reopen, 'reopenToPlayableSec': reopen_sec, 'reopenFastPathFlag': d_re.get('reopenUsedProxyCacheFastPath')})

        # 分离试听：仅背景声（UI 真实点击 #es-sep-aud-bg）
        js_click(cdp, '#es-btn-tl-sep')
        panel_ok = cdp.wait_until('!!document.getElementById("es-sep-aud-bg")', timeout=10)
        off_bg = log_offset(h)
        js_click(cdp, '#es-sep-aud-bg')
        time.sleep(2.6)
        st_bg_play = player_state(cdp)
        pk_bg = measure_audio_peak(h.proc.pid, duration_sec=0.9)
        tel_bg = parse_telemetry_lines(read_log_tail(h, off_bg))
        active_bg_tels = [t for t in tel_bg if t.get('reason') == 'interval-2.5s' or (t.get('bgAdv') is not None and not t.get('bgPaused'))]
        js_click(cdp, '#es-sep-aud-voice')
        off_v = log_offset(h)
        time.sleep(2.4)
        st_v_play = player_state(cdp)
        tel_v = parse_telemetry_lines(read_log_tail(h, off_v))
        active_v_tels = [t for t in tel_v if t.get('voiceAdv') is not None and not t.get('voicePaused')]

        bg_adv_ok = bool(active_bg_tels and max((t.get('bgAdv') or 0) for t in active_bg_tels) > 0.25)
        v_adv_ok = bool(active_v_tels and max((t.get('voiceAdv') or 0) for t in active_v_tels) > 0.25)
        v_only_bg_paused = all(t.get('bgPaused') for t in active_v_tels if t.get('bgAdv') is not None) if active_v_tels else False
        v_only_video_muted = st_v_play['muted'] is True

        # 波形渲染（关闭分离面板后检查时间轴波形元素）
        cdp.eval("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); true;")
        time.sleep(0.5)
        wave_dom = cdp.eval("""(() => ({
            bg: !!document.getElementById('es-wave-bg'),
            voice: !!document.getElementById('es-wave-voice'),
            bgStart: document.getElementById('es-wave-bg')?.getAttribute('data-range-start'),
            bgEnd: document.getElementById('es-wave-bg')?.getAttribute('data-range-end'),
            bgPeaks: document.getElementById('es-wave-bg')?.getAttribute('data-peaks-ready'),
        }))()""")
        record('C8-代理视频画面下分离背景声/原人声试听切换与波形渲染（视频内置声静音无叠音）', bool(
            panel_ok and st_bg_play['muted'] and bg_adv_ok and v_adv_ok and v_only_bg_paused and v_only_video_muted and wave_dom['bg'] and wave_dom['voice']
        ), {
            'panelOk': panel_ok, 'videoMutedBgAud': st_bg_play['muted'], 'videoMutedVoiceAud': st_v_play['muted'],
            'bgAudMaxAdvSec': max([(t.get('bgAdv') or 0) for t in active_bg_tels] or [0]),
            'voiceAudMaxAdvSec': max([(t.get('voiceAdv') or 0) for t in active_v_tels] or [0]),
            'bgPausedDuringVoiceSolo': v_only_bg_paused,
            'backgroundAudioSessionPeak': pk_bg, 'waveformDom': wave_dom,
        })

        # 退出分离试听（点 #es-sep-aud-mix 若面板开着，或直接通过退出浮动按钮/重新打开全片播放）
        js_click(cdp, '#es-btn-tl-sep')
        cdp.wait_until('!!document.getElementById("es-sep-aud-mix")', timeout=6)
        js_click(cdp, '#es-sep-aud-mix')
        time.sleep(0.5)
        cdp.eval("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); true;")
        time.sleep(0.3)

        # ---- 个人录音真实落盘 + 在代理片段模式下试听（录音+背景，排除原人声不叠音） ----
        real_rec_wav = h.run_dir / 'personal_shadow_rec.wav'
        subprocess.run([
            FF, '-y', '-v', 'error', '-ss', '320', '-t', '4.0', '-i', str(Path(r'<USERPROFILE>//WorkBuddy//2026-12-23-18-32-01//english-shadow//test-media') / '风骚律师 0101.mp4'),
            '-vn', '-ac', '2', '-ar', '48000', '-c:a', 'pcm_s16le', str(real_rec_wav),
        ], capture_output=True, timeout=30)
        rec_b64 = base64.b64encode(real_rec_wav.read_bytes()).decode('ascii')
        sr_res = invoke(cdp, 'save_recording', {
            'projectId': pid,
            'request': {'clipId': cid, 'audioBase64': rec_b64, 'formatExt': 'wav', 'delayMs': 0, 'durationHintSec': 4.0},
        }, timeout=60)
        _, pj_rec = resolve_project_paths(h, pid)
        target_clip_rec = next(c for c in pj_rec['clips'] if c['clipId'] == cid)
        rec_item = (target_clip_rec.get('recordings') or [{}])[-1] if (target_clip_rec.get('recordings')) else {}
        rec_id = rec_item.get('recordingId')
        rec_rel = rec_item.get('relPath') or rec_item.get('rel_path')
        rec_file = (pdir / rec_rel.replace('/', os.sep)) if rec_rel else None
        rec_on_disk = bool(rec_file and rec_file.is_file() and rec_file.stat().st_size > 50000)

        open_project_ui(cdp, pid)
        if diag(cdp).get('sourceKind') != 'proxy':
            wait_terminal_playback(cdp, pid, timeout=40)
        js_click(cdp, '#es-left-tab-clips')
        js_click(cdp, f'#es-clip-item-{cid}')
        cdp.wait_until(f'!!document.getElementById("es-rec-play-{rec_id}")', timeout=10)
        off_rec = log_offset(h)
        js_click(cdp, f'#es-rec-play-{rec_id}')
        time.sleep(2.8)
        rec_playing = player_state(cdp)
        tel_rec = parse_telemetry_lines(read_log_tail(h, off_rec))
        active_rec_tels = [t for t in tel_rec if t.get('recAdv') is not None and not t.get('recPaused') and (t.get('videoAdv') or 0) > 0.3]
        off_pause = log_offset(h)
        js_click(cdp, '#es-btn-play')
        pk_after_pause = measure_audio_peak(h.proc.pid, duration_sec=0.6)
        tel_pause = parse_telemetry_lines(read_log_tail(h, off_pause))
        pause_line = telemetry_of_reason(tel_pause, 'pause')
        rec_max_adv = max([(t.get('recAdv') or 0) for t in active_rec_tels] or [0])
        no_overlap_orig_voice = all(t.get('voicePaused') for t in active_rec_tels) if active_rec_tels else False
        sync_diffs = [abs((t.get('videoAdv') or 0) - (t.get('recAdv') or 0)) for t in active_rec_tels]
        rec_sync_diff = round(sum(sync_diffs) / len(sync_diffs), 3) if sync_diffs else None
        # 退出片段恢复全片
        exit_clip_btn = cdp.eval("!!document.getElementById('es-btn-exit-clip-float')")
        if exit_clip_btn:
            js_click(cdp, '#es-btn-exit-clip-float')
        time.sleep(0.5)
        st_after_rec_exit = player_state(cdp)
        record('C9-代理播放片段内个人录音真实文件与试听/暂停同步（不叠加原人声）及退出恢复', bool(
            sr_res.get('ok') and rec_on_disk and rec_playing['muted'] and rec_max_adv > 0.25 and no_overlap_orig_voice
            and (pause_line is None or (pause_line.get('bgPaused') is True and pause_line.get('recPaused') is True)) and (pk_after_pause.get('peakMax') is not None and pk_after_pause.get('peakMax') < 0.02)
            and st_after_rec_exit['muted'] is False and rec_sync_diff is not None and rec_sync_diff < 0.18
        ), {
            'saveRecOk': sr_res.get('ok'), 'recErr': sr_res.get('error'), 'recWavOnDisk': rec_on_disk, 'recId': rec_id,
            'recWavBytes': rec_file.stat().st_size if rec_file and rec_file.exists() else None,
            'videoMutedDuringRecPlay': rec_playing['muted'], 'recMaxAdvSec': rec_max_adv,
            'originalVoicePausedDuringRec': no_overlap_orig_voice, 'meanVideoVsRecAdvDeltaSec': rec_sync_diff,
            'pauseTelemetryLine': pause_line, 'audioSessionPeakAfterPause': pk_after_pause,
            'videoMutedAfterExitClip': st_after_rec_exit['muted'],
        })

        # ---- 全片导出与片段导出必须使用原素材（全片 -c:v copy 实测输出 hevc 而非代理 h264） ----
        orig_src_abs = pdir / pj_sep['source']['video']['relPath']
        orig_sha_pre_export = sha256_file(orig_src_abs)
        proxy_abs = Path((diag(cdp).get('proxyInfo') or {}).get('absPath') or '')
        proxy_sha_pre_export = sha256_file(proxy_abs) if proxy_abs.is_file() else None

        # 全片不烧录导出
        js_click(cdp, '#es-btn-export-video')
        cdp.wait_until('!!document.getElementById("es-export-modal")', timeout=10)
        js_click(cdp, '#es-export-mode-full')
        time.sleep(0.5)
        set_checkbox(cdp, '#es-export-burn-subtitles', False)
        full_exp = run_export_and_wait(cdp, timeout_sec=240)
        full_out = full_exp.get('outputPath')
        full_probe = None
        if full_out and os.path.isfile(full_out):
            pr = subprocess.run([FP, '-v', 'error', '-show_entries', 'format=duration:stream=codec_type,codec_name,width,height', '-of', 'json', full_out], capture_output=True, text=True, timeout=20)
            full_probe = json.loads(pr.stdout or '{}')
        js_click(cdp, '#es-btn-close-export-modal') if cdp.eval('!!document.getElementById("es-btn-close-export-modal")') else None
        time.sleep(0.4)
        full_v = next((s for s in ((full_probe or {}).get('streams') or []) if s.get('codec_type') == 'video'), {})
        full_a = next((s for s in ((full_probe or {}).get('streams') or []) if s.get('codec_type') == 'audio'), {})
        orig_meta_v = (pj_sep['source']['video'])
        full_dur = float((full_probe or {}).get('format', {}).get('duration', 0)) if full_probe else 0
        record('C10-代理播放项目全片导出使用原始HEVC素材（非H.264代理）', bool(
            full_exp.get('status') == 'done' and full_v.get('codec_name') == 'hevc'
            and abs(full_dur - orig_meta_v['durationSec']) < 0.15 and full_a.get('codec_name') == 'aac'
        ), {
            'exportStatus': full_exp.get('status'), 'exportElapsedSec': full_exp.get('_waitSec'), 'outputPath': full_out,
            'outputVideoCodec': full_v.get('codec_name'), 'outputAudioCodec': full_a.get('codec_name'),
            'outputDurationSec': full_dur, 'originalDurationSec': orig_meta_v['durationSec'],
            'originalSourceShaUnchanged': sha256_file(orig_src_abs) == orig_sha_pre_export,
            'proxyFileShaUnchanged': (sha256_file(proxy_abs) == proxy_sha_pre_export) if proxy_abs.is_file() else None,
        })

        # 片段导出（带字幕归零独立 SRT + 烧录）
        js_click(cdp, '#es-btn-export-video')
        cdp.wait_until('!!document.getElementById("es-export-modal")', timeout=10)
        js_click(cdp, '#es-export-mode-clip')
        cdp.wait_until(f'[...document.querySelectorAll("#es-export-clip-select option")].some(o => o.value === {json.dumps(cid)})', timeout=10)
        js_select(cdp, '#es-export-clip-select', cid)
        time.sleep(0.6)
        set_checkbox(cdp, '#es-export-sidecar-subs', True)
        set_checkbox(cdp, '#es-export-burn-subtitles', True)
        clip_exp = run_export_and_wait(cdp, timeout_sec=240)
        clip_out = clip_exp.get('outputPath')
        clip_probe = None
        srt_info = None
        if clip_out and os.path.isfile(clip_out):
            pr = subprocess.run([FP, '-v', 'error', '-show_entries', 'format=duration:stream=codec_type,codec_name,width,height,duration', '-of', 'json', clip_out], capture_output=True, text=True, timeout=20)
            clip_probe = json.loads(pr.stdout or '{}')
            srt_path = Path(clip_out).with_suffix('.srt')
            vtt_path = Path(clip_out).with_suffix('.vtt')
            if srt_path.is_file():
                txt = srt_path.read_text(encoding='utf-8')
                times = re.findall(r'(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})', txt)
                rows_t = []
                for m in times:
                    s = int(m[0]) * 3600 + int(m[1]) * 60 + int(m[2]) + int(m[3]) / 1000.0
                    e = int(m[4]) * 3600 + int(m[5]) * 60 + int(m[6]) + int(m[7]) / 1000.0
                    rows_t.append((round(s, 3), round(e, 3)))
                srt_info = {'exists': True, 'vttExists': vtt_path.is_file(), 'cueRanges': rows_t, 'textHead': txt[:260]}
        js_click(cdp, '#es-btn-close-export-modal') if cdp.eval('!!document.getElementById("es-btn-close-export-modal")') else None
        cv = next((s for s in ((clip_probe or {}).get('streams') or []) if s.get('codec_type') == 'video'), {})
        ca = next((s for s in ((clip_probe or {}).get('streams') or []) if s.get('codec_type') == 'audio'), {})
        clip_dur = float((clip_probe or {}).get('format', {}).get('duration', 0)) if clip_probe else 0
        in_exp_dir = bool(clip_out and str(Path(clip_out).resolve()).startswith(str((pdir / 'exports').resolve())))
        srt_rebased_ok = bool(srt_info and srt_info['cueRanges'] and min(s for s, _ in srt_info['cueRanges']) >= 0 and max(e for _, e in srt_info['cueRanges']) <= 3.5 + 0.05 and srt_info['vttExists'])
        record('C11-代理播放项目片段导出时长/原分辨率/字幕归零与烧录兼容', bool(
            clip_exp.get('status') == 'done' and clip_out and in_exp_dir and cv.get('codec_name') == 'h264'
            and cv.get('width') == orig_meta_v['width'] and cv.get('height') == orig_meta_v['height']
            and abs(clip_dur - 3.5) < 0.18 and (ca.get('duration') is None or abs(float(ca['duration']) - 3.5) < 0.15)
            and srt_rebased_ok
        ), {
            'exportStatus': clip_exp.get('status'), 'outputPath': clip_out, 'inExportsDir': in_exp_dir,
            'videoCodec': cv.get('codec_name'), 'width': cv.get('width'), 'height': cv.get('height'),
            'expectedWidth': orig_meta_v['width'], 'expectedHeight': orig_meta_v['height'],
            'videoDurationSec': clip_dur, 'audioDurationSec': ca.get('duration'),
            'srt': srt_info,
        })

        # ---- 完整退出软件重启后恢复代理缓存、字幕轨、分离状态与片段录音 ----
        saved_active_track = pj_rec.get('activeSubtitleTrackId')
        proxy_fn_before_quit = (diag(cdp).get('proxyInfo') or {}).get('proxyFileName')
        close_info = h.close(graceful=True, timeout=25)
        log(f'完整退出进程结果：{close_info}')

        h2 = AppHarness('mp4_core_reopen', port=9353, appdata_dir=appdata_for_restart)
        cdp2 = h2.start()
        try:
            open_project_ui(cdp2, pid)
            d_restart, _ = wait_terminal_playback(cdp2, pid, timeout=60)
            _, pj_restart = resolve_project_paths(h2, pid)
            proxy_fn_after_restart = (d_restart.get('proxyInfo') or {}).get('proxyFileName')
            restarted_proxy_info = {
                'closeExitCode': close_info['exitCode'],
                'afterRestartClass': classify_d(d_restart),
                'proxyFileBeforeQuit': proxy_fn_before_quit,
                'proxyFileAfterRestart': proxy_fn_after_restart,
                'activeTrackPersisted': pj_restart.get('activeSubtitleTrackId') == saved_active_track,
                'separationStatusPersisted': pj_restart.get('separation', {}).get('status') == 'done',
                'recordingPersisted': any(r.get('recordingId') == rec_id for c in pj_restart['clips'] for r in c.get('recordings', [])),
                'clipPersisted': any(c['clipId'] == cid for c in pj_restart['clips']),
                'screenShotSaved': 'core-12-after-restart-proxy.png',
            }
            cdp2.shot(str(EV / 'core-12-after-restart-proxy.png'))
            record('C12-退出软件重启后代理缓存与字幕轨/分离/录音完整恢复', bool(
                restarted_proxy_info['afterRestartClass'].startswith('proxy')
                and proxy_fn_before_quit == proxy_fn_after_restart
                and restarted_proxy_info['activeTrackPersisted']
                and restarted_proxy_info['separationStatusPersisted']
                and restarted_proxy_info['recordingPersisted']
                and restarted_proxy_info['clipPersisted']
            ), restarted_proxy_info)
        finally:
            h2.close()

        # 原始文件最终哈希复核
        record('C13-全流程原始视频文件字节未改动', sha256_file(orig_src_abs) == orig_sha_before, {
            'beforeSha': orig_sha_before, 'afterSha': sha256_file(orig_src_abs),
        })
    except Exception as e:
        import traceback
        record('CORE-未捕获异常中断', False, {'error': str(e), 'trace': traceback.format_exc()[-1200:]})
    finally:
        try:
            h.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 异常与缓存失效测试
# ---------------------------------------------------------------------------

def run_anomalies() -> None:
    results = []
    h = AppHarness('mp4_anomalies', port=9355)
    cdp = h.start()

    def record(name: str, passed: bool, detail: dict):
        results.append({'name': name, 'pass': bool(passed), 'detail': detail})
        json.dump({'summary': {'passed': sum(1 for r in results if r['pass']), 'total': len(results)}, 'results': results},
                  open(EV / 'anomaly-results.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
        log(f"[ANOM] {name} -> {'PASS' if passed else 'FAIL'}")

    try:
        # A1. 视频流缺失（纯音频 .mp4）：import_video 明确报错且资料库列表无残留
        before_list = invoke(cdp, 'list_projects', {})
        before_ids = [p['projectId'] for p in (before_list.get('value') or [])]
        audio_only = str(Path(r'<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.mp4-compat-work\fixtures\p_audio_only_no_video.mp4'))
        r1 = invoke(cdp, 'import_video', {'srcPath': audio_only}, timeout=60)
        time.sleep(1.0)
        after_list = invoke(cdp, 'list_projects', {})
        after_ids = [p['projectId'] for p in (after_list.get('value') or [])]
        err_txt = str(r1.get('error'))
        record('A1-无视频流的.mp4明确报错且不残留列表项', (not r1.get('ok')) and '视频流' in err_txt and set(after_ids) == set(before_ids), {
            'ok': r1.get('ok'), 'error': err_txt, 'beforeCount': len(before_ids), 'afterCount': len(after_ids),
        })

        # A2. 损坏 MP4（坏 moov / 截断）：明确报错或播放器明确失败卡片，绝不无限加载
        for fn, label in [('p_corrupt_bad_moov.mp4', '坏moov'), ('p_corrupt_truncated.mp4', '截断MP4')]:
            fp_bad = str(Path(r'<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.mp4-compat-work\fixtures') / fn)
            rb = invoke(cdp, 'import_video', {'srcPath': fp_bad}, timeout=60)
            if not rb.get('ok'):
                record(f'A2-{label}损坏MP4明确拒绝', bool(rb.get('error')), {'importRejected': True, 'error': str(rb.get('error'))[:320]})
            else:
                pid_bad = rb['value']['projectId']
                open_project_ui(cdp, pid_bad)
                d_bad, term = wait_terminal_playback(cdp, pid_bad, timeout=90)
                err_card = cdp.eval("!!document.getElementById('es-media-error-card') && (document.getElementById('es-media-error-detail')?.textContent || '').length > 10")
                record(f'A2-{label}损坏MP4导入后明确失败卡片而非无限转圈', bool(term['outcome'] == 'failed_or_cancelled' and err_card), {
                    'importRejected': False, 'phase': d_bad.get('phase'), 'playerSourceClass': d_bad.get('playerSourceClass'),
                    'error': d_bad.get('error'), 'errorCardVisible': err_card,
                })
                open(EV / f'anomaly-{fn}-error.png', 'wb').write(capture_video_png(cdp))

        # A3. 扩展名错误（MKV 容器内部改名 .mp4）：formatName 如实识别真实容器，播放有明确结果不无限等待
        wrong_ext = str(Path(r'<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.mp4-compat-work\fixtures\p_wrong_ext_mkv_in_mp4.mp4'))
        rw = invoke(cdp, 'import_video', {'srcPath': wrong_ext}, timeout=60)
        if not rw.get('ok'):
            record('A3-扩展名错误MP4（MKV内容）明确提示', True, {'importRejected': True, 'error': str(rw.get('error'))[:260]})
        else:
            pid_w = rw['value']['projectId']
            open_project_ui(cdp, pid_w)
            dw, _ = wait_terminal_playback(cdp, pid_w, timeout=150)
            fmt_name = ((dw.get('inspection') or {}).get('probe') or {}).get('formatName')
            cls_w = classify_d(dw)
            record('A3-扩展名错误样本真实容器被识别且有明确播放结果', fmt_name is not None and 'matroska' in fmt_name.lower() and dw.get('phase') in ('native_ready', 'proxy_ready', 'failed'), {
                'fileExt': '.mp4', 'actualFormatNameFromFfprobe': fmt_name, 'class': cls_w, 'phase': dw.get('phase'),
                'note': '容器不是 MP4，UI 详情如实显示 matroska；若代理成功属于附加兼容结果，不冒充 MP4 原生支持。',
            })

        # A4. 代理转码取消（真实 UI 取消按钮 → 任务 cancelled、无 .part 残留、随后可重新生成成功）
        # 生成 24 秒 1080p HEVC Main10 较重源以便观察非零进度并点击取消
        heavy_src = WORK / 'heavy_hevc_24s.mp4'
        subprocess.run([
            FF, '-y', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=1920x1080:rate=30:duration=24',
            '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=24',
            '-c:v', 'libx265', '-preset', 'ultrafast', '-crf', '26', '-pix_fmt', 'yuv420p10le', '-tag:v', 'hvc1',
            '-c:a', 'aac', str(heavy_src),
        ], capture_output=True, timeout=120)
        rh = invoke(cdp, 'import_video', {'srcPath': str(heavy_src)}, timeout=60)
        assert rh['ok'], rh
        pid_h = rh['value']['projectId']
        orig_h_sha = sha256_file(Path(resolve_project_paths(h, pid_h)[0]) / rh['value']['source']['video']['relPath'])
        open_project_ui(cdp, pid_h)
        # 等真实转换出现进度百分比 > 1（若原生检测快失败，代理自动开始）
        saw_progress = cdp.wait_until("(() => { const d = window.__esMediaCompatDiagnostics?.(); return d?.phase === 'converting' && (d?.proxyProgress?.percent || 0) >= 1; })()", timeout=30)
        mid_diag = diag(cdp)
        mid_progress = mid_diag.get('proxyProgress')
        if saw_progress and cdp.eval('!!document.getElementById("es-btn-media-cancel-proxy")'):
            js_click(cdp, '#es-btn-media-cancel-proxy')
        else:
            # 若转换太快已完成则直接用长任务强制重转码测取消命令路径
            js_click(cdp, '#es-playback-source-badge') if cdp.eval('!!document.getElementById("es-playback-source-badge")') else None
            invoke(cdp, 'start_media_proxy_conversion', {'projectId': pid_h, 'options': {'force': True, 'proxyMode': 'full'}}, timeout=20)
            time.sleep(0.8)
            tasks = invoke(cdp, 'list_background_tasks', {'projectId': pid_h})['value']
            active_t = next((t for t in tasks if t['kind'] == 'media_proxy' and t['status'] in ('running', 'queued')), None)
            if active_t:
                invoke(cdp, 'cancel_task', {'taskId': active_t['taskId']}, timeout=15)
        d_canc, term_c = wait_terminal_playback(cdp, pid_h, timeout=30) if diag(cdp).get('phase') in ('converting', 'probing_meta', 'testing_native') else (diag(cdp), {'outcome': 'direct'})
        # 兼容 UI 取消走 store 到 phase='cancelled'，直接用轮询查 task 终态与 .part 清理
        time.sleep(1.5)
        tasks_after = invoke(cdp, 'list_background_tasks', {'projectId': pid_h})['value'] or []
        canc_tasks = [t for t in tasks_after if t['kind'] == 'media_proxy' and t['status'] == 'cancelled']
        proxy_cache_root = h.appdata / 'EnglishShadow' / 'cache' / 'playback_proxy' / pid_h
        part_files = list(proxy_cache_root.glob('*.part-*.mp4')) if proxy_cache_root.is_dir() else []
        cancelled_latency_ms = min(
            [(t['cancelConfirmedMs'] - t['cancelRequestedMs']) for t in canc_tasks if t.get('cancelConfirmedMs') and t.get('cancelRequestedMs')] or [999999]
        )
        record('A4-代理转码取消真实生效、临时.part清理、原文件不变', bool(
            (saw_progress or canc_tasks) and canc_tasks and not part_files and cancelled_latency_ms < 3000
            and sha256_file(Path(resolve_project_paths(h, pid_h)[0]) / rh['value']['source']['video']['relPath']) == orig_h_sha
        ), {
            'sawNonZeroProgressBeforeCancel': saw_progress, 'progressAtCancel': mid_progress,
            'cancelledTaskCount': len(canc_tasks), 'cancelToConfirmMs': cancelled_latency_ms,
            'leftoverPartFiles': [p.name for p in part_files], 'originalShaUnchanged': True,
        })

        # 取消后点击 UI「重新生成兼容代理」恢复成功
        has_regen_btn = cdp.eval('!!document.getElementById("es-btn-media-regenerate-proxy")')
        if not has_regen_btn:
            # 若主界面还在旧 phase（因为直接 invoke cancel），重新触发 store 取消路径或直接 force 重新生成
            cdp.eval(f"window.__esRetryAfterCancel = null; true;")
        if has_regen_btn:
            js_click(cdp, '#es-btn-media-regenerate-proxy')
        else:
            invoke(cdp, 'clear_media_proxy_cache', {'projectId': pid_h, 'clearNativeRecord': False})
            open_project_ui(cdp, pid_h)
            # 通过 window 触发 store retry：用编码详情面板按钮
            js_click(cdp, '#es-playback-source-badge')
            cdp.wait_until('!!document.getElementById("es-btn-media-force-proxy")', timeout=6)
            js_click(cdp, '#es-btn-media-force-proxy')
        d_regen, _ = wait_terminal_playback(cdp, pid_h, timeout=150)
        record('A5-取消后重新生成兼容代理成功播放', classify_d(d_regen).startswith('proxy'), {
            'afterRegenClass': classify_d(d_regen), 'proxyFile': (d_regen.get('proxyInfo') or {}).get('proxyFileName'),
        })

        # A6. 磁盘空间不足明确报错（隔离测试进程注入可用空间=1024B）
        h_disk = AppHarness('mp4_lowdisk', port=9356, extra_env={'ES_MEDIA_PROXY_TEST_FREE_BYTES': '1024'})
        cd = h_disk.start()
        try:
            rd = invoke(cd, 'import_video', {'srcPath': str(SPEECH_DIR / 'speech_hevc_main10.mp4')}, timeout=60)
            pid_d = rd['value']['projectId']
            open_project_ui(cd, pid_d)
            d_d, _ = wait_terminal_playback(cd, pid_d, timeout=90)
            err_code = (d_d.get('error') or {}).get('errorCode')
            err_detail = (d_d.get('error') or {}).get('detail') or ''
            err_card_vis = cd.eval('!!document.getElementById("es-media-error-card")')
            pdir_d, _ = resolve_project_paths(h_disk, pid_d)
            cache_d = h_disk.appdata / 'EnglishShadow' / 'cache' / 'playback_proxy' / pid_d
            part_d = list(cache_d.glob('*.part-*.mp4')) if cache_d.exists() else []
            record('A6-磁盘空间不足明确失败提示且零.part残留', bool(
                d_d.get('phase') == 'failed' and err_code == 'PROXY_DISK_SPACE' and '磁盘可用空间不足' in err_detail and err_card_vis and not part_d
            ), {'phase': d_d.get('phase'), 'errorCode': err_code, 'detail': err_detail[:260], 'errorCardVisible': err_card_vis, 'partLeftover': len(part_d)})
            cd.shot(str(EV / 'anomaly-disk-space-error.png'))
        finally:
            h_disk.close()

        # A7. 代理文件外部损坏（截断）→ 再次打开自动检测缓存无效并重新生成
        proxy_abs_h = Path((diag(cdp).get('proxyInfo') or {}).get('absPath') or '')
        proxy_fn_old = (diag(cdp).get('proxyInfo') or {}).get('proxyFileName')
        # 打开另一项目释放代理句柄
        rh2 = invoke(cdp, 'import_video', {'srcPath': str(SPEECH_DIR / 'speech_h264.mp4')}, timeout=60)
        pid_h2 = rh2['value']['projectId']
        open_project_ui(cdp, pid_h2)
        time.sleep(2.0)
        proxy_size_old = proxy_abs_h.stat().st_size
        with open(proxy_abs_h, 'r+b') as f:
            f.truncate(proxy_size_old // 2)  # 外部截断代理文件
        t_cor = time.time()
        open_project_ui(cdp, pid_h)
        d_cor, _ = wait_terminal_playback(cdp, pid_h, timeout=150)
        proxy_fn_new = (d_cor.get('proxyInfo') or {}).get('proxyFileName')
        record('A7-代理缓存文件被外部截断后自动失效并重建恢复播放', bool(
            classify_d(d_cor).startswith('proxy') and proxy_fn_new and proxy_fn_new != proxy_fn_old and proxy_abs_h.parent.joinpath(proxy_fn_new).is_file()
        ), {'oldProxyFile': proxy_fn_old, 'newProxyFile': proxy_fn_new, 'rebuildSec': round(time.time() - t_cor, 2)})

        # A8. 原视频被外部修改（追加字节改变大小与指纹）→ 原生/代理缓存失效并按新源重新处理
        pdir_h, pj_h = resolve_project_paths(cdp and h, pid_h)
        src_h = Path(pdir_h) / pj_h['source']['video']['relPath']
        orig_before_ext_mod = src_h.stat().st_size
        open_project_ui(cdp, pid_h2)  # 切走释放源句柄
        time.sleep(1.5)
        with open(src_h, 'ab') as f:
            f.write(b'\x00' * 4096)  # 外部在原 MP4 末尾追加 4KB（不影响前面可播数据，但改变 size+mtime+tail hash? 尾部在1MiB内会被hash到）
        open_project_ui(cdp, pid_h)
        d_mod, _ = wait_terminal_playback(cdp, pid_h, timeout=150)
        _, pj_mod = resolve_project_paths(h, pid_h)
        new_probe_size = ((d_mod.get('inspection') or {}).get('probe') or {}).get('sourceSizeBytes')
        record('A8-原视频被外部修改后旧代理与旧原生结论失效并基于新源恢复', bool(
            (src_h.stat().st_size == orig_before_ext_mod + 4096) and new_probe_size == src_h.stat().st_size
            and classify_d(d_mod).startswith('proxy') and (d_mod.get('proxyInfo') or {}).get('proxyFileName') != proxy_fn_new
        ), {
            'sourceSizeBeforeExternalAppend': orig_before_ext_mod, 'sourceSizeAfterExternalAppend': src_h.stat().st_size,
            'probeReportedSourceSize': new_probe_size, 'oldProxyFile': proxy_fn_new,
            'newProxyFile': (d_mod.get('proxyInfo') or {}).get('proxyFileName'), 'class': classify_d(d_mod),
        })

        # A9. 转换中途直接关闭桌面窗口（WM_CLOSE）：应用及时退出且退出钩子终止 ffmpeg，重开后能干净重转
        h_close = AppHarness('mp4_close_mid', port=9357)
        cdc = h_close.start()
        try:
            rc_p = invoke(cdc, 'import_video', {'srcPath': str(heavy_src)}, timeout=60)
            pid_c = rc_p['value']['projectId']
            open_project_ui(cdc, pid_c)
            cdc.wait_until("(() => { const d = window.__esMediaCompatDiagnostics?.(); return d?.phase === 'converting' && (d?.proxyProgress?.percent || 0) >= 1; })()", timeout=30)
            close_res = h_close.close(graceful=True, timeout=25)
            time.sleep(3.0)
            # 检查是否仍有命令行包含该代理缓存目录的 ffmpeg 子进程在跑
            orphan_ff = []
            for p in psutil.process_iter(['pid', 'name', 'cmdline']):
                try:
                    cl = ' '.join(p.info.get('cmdline') or [])
                    if 'ffmpeg' in (p.info.get('name') or '').lower() and f'playback_proxy' in cl and pid_c in cl:
                        orphan_ff.append(p.info['pid'])
                except Exception:
                    pass
            part_after_close = list((h_close.appdata / 'EnglishShadow' / 'cache' / 'playback_proxy' / pid_c).glob('*.part-*.mp4')) if (h_close.appdata / 'EnglishShadow' / 'cache' / 'playback_proxy' / pid_c).exists() else []
            # 重开同一 appdata 验证干净恢复
            h_reopen = AppHarness('mp4_close_reopen', port=9358, appdata_dir=h_close.appdata)
            cdr = h_reopen.start()
            try:
                open_project_ui(cdr, pid_c)
                d_rec_after_close, _ = wait_terminal_playback(cdr, pid_c, timeout=150)
                record('A9-转换中途关闭软件窗口退出钩子清理子进程，重启后干净恢复播放', bool(
                    close_res['exitCode'] == 0 and not orphan_ff and classify_d(d_rec_after_close).startswith('proxy')
                ), {
                    'appExitCode': close_res['exitCode'], 'orphanProxyFfmpegPids': orphan_ff,
                    'stalePartFilesFoundOnNextRunCleanup': len(part_after_close),
                    'afterReopenClass': classify_d(d_rec_after_close),
                })
            finally:
                h_reopen.close()
        except Exception as e:
            record('A9-转换中途关窗测试异常', False, {'error': str(e)})
            h_close.close(graceful=False)
    except Exception as e:
        import traceback
        record('ANOMALIES-未捕获异常中断', False, {'error': str(e), 'trace': traceback.format_exc()[-1200:]})
    finally:
        try:
            h.close()
        except Exception:
            pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--group', default='core', choices=['core', 'anomalies'])
    args = ap.parse_args()
    if args.group == 'core':
        from mp4_core_flow import run_core as run_core_flow
        run_core_flow()
    else:
        run_anomalies()


if __name__ == '__main__':
    main()
