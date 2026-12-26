#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""核心学习功能与代理播放兼容回归（自包含、确定性的先后顺序）：
R0 模型导入 → C1 代理建立 → C2 真实 small ASR → C3 外部字幕冲突三选项（取消/未确认替换拦截/新增独立轨）
→ C4 多轨切换不改时间且高亮正确 → C5 真实 BandIt 分离原片 → C6 重开命中代理缓存并加载分离态
→ C7 代理画面下进入/退出学习片段、片段终点自动暂停与片内切字幕轨 → C8 画面级时间码同步测量
→ C9 分离背景/原人声独立试听与波形 → C10 真实录音落盘与录音试听/暂停/退出 → C11 全片导出国原HEVC
→ C12 片段导出时长/原分辨率/SRT精确归零/烧录 → C13 完整退出重启持久化 → C14 原文件哈希未变。
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import time
from pathlib import Path

from e2e_mp4_compat_v106 import (
    BANDIT_ONNX, EV, FF, FP, ROOT, SPEECH_DIR,
    AppHarness, FrameTimeReference, capture_video_png, classify_d, diag, ensure_topmost,
    BarcodeSyncReference, invoke, js_click, js_select, log, log_offset, measure_audio_peak, open_project_ui,
    player_state, read_log_tail, resolve_project_paths, sha256_file, submit_dialog_clean,
    wait_terminal_playback,
)

EXT_CUES = [(0.5, 2.4, 'EXTERNAL_PROXY_LINE_ONE alpha'), (2.6, 5.4, 'EXTERNAL_PROXY_LINE_TWO beta'), (5.6, 12.8, 'EXTERNAL_PROXY_LINE_THREE gamma')]


def run_long_invoke(cdp, slot: str, cmd: str, args: dict, timeout_sec: float = 360, on_poll=None) -> dict:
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


def wait_video_ready_for_source(cdp, source_kind: str, timeout: float = 20) -> bool:
    return cdp.wait_until(
        f"(() => {{ const v = document.getElementById('es-video-main'); return v && v.getAttribute('data-source-kind') === {json.dumps(source_kind)} && v.readyState >= 2 && v.videoWidth > 0 && !v.error; }})()",
        timeout=timeout,
    )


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
    time.sleep(0.5)
    return True


def measure_paused_screen_sync(cdp, ref: BarcodeSyncReference, times: list[float]) -> list[dict]:
    out = []
    if not player_state(cdp)['paused']:
        js_click(cdp, '#es-btn-play')
        time.sleep(0.35)
    for t in times:
        ruler_seek(cdp, t)
        cdp.wait_until("(() => { const v = document.getElementById('es-video-main'); return v && !v.seeking && v.readyState >= 2; })()", timeout=5)
        time.sleep(0.2)
        st = player_state(cdp)
        png = capture_video_png(cdp)
        dec = ref.decode_frame_pts(png)
        d = diag(cdp)
        proj_t = (d.get('storeState') or {}).get('currentTime')
        if proj_t is None:
            proj_t = st['currentTime'] or 0
        pt = dec['originalFramePtsSec']
        nxt = dec['nextFramePtsSec'] or ((pt or 0) + 0.04)
        if pt is not None:
            interval_err_ms = max(0.0, (pt - proj_t) * 1000.0, (proj_t - nxt) * 1000.0)
            raw_off_ms = (pt - proj_t) * 1000.0
        else:
            interval_err_ms = 99999.0
            raw_off_ms = 99999.0
        out.append({
            'targetProjectSec': t,
            'storeProjectCurrentTimeSec': round(proj_t, 4),
            'elementMediaCurrentTimeSec': round(st['currentTime'], 4),
            'decodedBarcodeValue': dec['decodedBarcodeValue'],
            'screenFrameOriginalPtsSec': pt,
            'nextFramePtsSec': nxt,
            'intervalErrorMs': round(interval_err_ms, 2),
            'rawFramePtsMinusProjectTimeMs': round(raw_off_ms, 2),
            'barLumaMin': dec['barLumaMin'], 'barLumaMax': dec['barLumaMax'],
            'cleanBarcodeContrast': bool(dec['decodedInTable'] and (dec['barLumaMin'] is not None and dec['barLumaMin'] < 40) and (dec['barLumaMax'] is not None and dec['barLumaMax'] > 210)),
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
            if last.get('status') in ('done', 'error', 'cancelled'):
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


def close_export_modal_if_open(cdp) -> None:
    if cdp.eval('!!document.getElementById("es-btn-close-export-modal")'):
        try:
            js_click(cdp, '#es-btn-close-export-modal')
        except Exception:
            pass
    time.sleep(0.35)


def run_core() -> None:
    results: list[dict] = []
    h = AppHarness('mp4_core_v2', port=9372)
    appdata_for_restart = h.appdata
    cdp = h.start()

    def record(name: str, passed: bool, detail: dict):
        results.append({'name': name, 'pass': bool(passed), 'detail': detail, 'at': time.strftime('%H:%M:%S')})
        json.dump({'summary': {'passed': sum(1 for r in results if r['pass']), 'total': len(results)}, 'results': results},
                  open(EV / 'core-regression-results.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
        log(f"[CORE] {name} -> {'PASS' if passed else 'FAIL'} | {json.dumps(detail, ensure_ascii=False)[:280]}")

    try:
        # R0 真实 BandIt 模型导入（原生文件对话框 + SHA-256 官方值校验）
        ensure_topmost(h.proc.pid)
        cdp.eval("window.__banditImport = null; window.__TAURI_INTERNALS__.invoke('import_separation_model').then(r => window.__banditImport = { ok: true, r }, e => window.__banditImport = { ok: false, e: String(e) }); true;")
        time.sleep(1.2)
        dlg_ok = submit_dialog_clean(h.proc.pid, str(BANDIT_ONNX), timeout=15)
        t0 = time.time()
        imp_res = None
        while time.time() - t0 < 90:
            imp_res = cdp.eval('window.__banditImport')
            if imp_res is not None:
                break
            time.sleep(1.0)
        installed_onnx = h.appdata / 'EnglishShadow' / 'models' / 'bandit-v2' / 'bandit_v2_speech.onnx'
        model_ready = installed_onnx.is_file() and sha256_file(installed_onnx) == '33a0c717281c33d582a6d958da12c7e50aa2a91281f0e8e525784b236bf509fb'
        record('R0-真实BandIt模型导入与SHA256校验', bool(dlg_ok and imp_res and imp_res.get('ok') and model_ready), {
            'dialogSubmitted': dlg_ok, 'importOk': imp_res and imp_res.get('ok'), 'installedShaVerified': model_ready,
        })

        # C1 代理播放建立（真实 315s Saul 英文台词 HEVC Main10）
        speech_hevc = str(SPEECH_DIR / 'speech_hevc_main10.mp4')
        imp_hevc = invoke(cdp, 'import_video', {'srcPath': speech_hevc}, timeout=90)
        assert imp_hevc['ok'], imp_hevc
        pid = imp_hevc['value']['projectId']
        pdir = Path(resolve_project_paths(h, pid)[0])
        orig_src_abs = pdir / imp_hevc['value']['source']['video']['relPath']
        orig_sha_before = sha256_file(orig_src_abs)

        open_project_ui(cdp, pid)
        d_hevc, _ = wait_terminal_playback(cdp, pid, timeout=120)
        vid_ready_proxy = wait_video_ready_for_source(cdp, 'proxy')
        cls_hevc = classify_d(d_hevc)
        record('C1-HEVC Main10真实台词片代理播放建立且元数据就绪', cls_hevc.startswith('proxy') and vid_ready_proxy, {
            'class': cls_hevc, 'proxyMode': (d_hevc.get('proxyInfo') or {}).get('proxyMode'),
            'videoCodecOut': (d_hevc.get('proxyInfo') or {}).get('videoCodec'), 'videoReady': vid_ready_proxy,
            'proxyElapsedMs': ((d_hevc.get('proxyInfo') or {}).get('manifest') or {}).get('elapsedMs'),
            'proxyReason': d_hevc.get('proxyReason'), 'mainVideoError': d_hevc.get('lastMainVideoError') or (d_hevc.get('nativeProbe') or {}).get('outcome'),
        })

        # C2 真实 small ASR 识别英文台词（读原文件音频）
        models = invoke(cdp, 'list_ai_models', {})
        small_models = [m for m in (models.get('value') or []) if 'small' in str(m.get('id', '')) and m.get('downloaded')]
        model_id = small_models[0]['id'] if small_models else 'small'
        asr_res = run_long_invoke(
            cdp, '__asrCore2', 'start_transcribe',
            {'projectId': pid, 'options': {'model': model_id, 'language': 'en', 'wordTimestamps': True, 'vadFilter': True, 'device': 'cpu', 'computeType': 'int8'}},
            timeout_sec=360,
        )
        _, pj_asr = resolve_project_paths(h, pid)
        ai_tracks_now = [t for t in (pj_asr.get('subtitleTracks') or []) if t['source'] == 'ai']
        ai_doc = invoke(cdp, 'load_subtitle_track_doc', {'projectId': pid, 'trackId': ai_tracks_now[0]['trackId']}) if ai_tracks_now else invoke(cdp, 'load_subtitles', {'projectId': pid})
        ai_cues = ((ai_doc.get('value') or {}).get('cues')) or []
        real_words = sum(len(c.get('words') or []) for c in ai_cues)
        text_all = ' '.join(c.get('text', '') for c in ai_cues).lower()
        keywords_hit = [w for w in ('saul', 'fight', 'goodman', 'case', 'legal', 'charge', 'better') if w in text_all]
        record('C2-真实small模型识别英文台词生成AI轨与真实词时间戳', bool(
            asr_res.get('ok') and len(ai_cues) >= 2 and real_words >= 10 and len(ai_tracks_now) == 1 and len(keywords_hit) >= 1
        ), {
            'asrOk': asr_res.get('ok'), 'error': asr_res.get('error'), 'modelId': model_id, 'cueCount': len(ai_cues),
            'realWordTimestamps': real_words, 'keywordsHit': keywords_hit, 'sampleText': text_all[:240],
            'aiTracksInProjectJson': len(ai_tracks_now),
        })

        # C3 外部字幕导入冲突三选项（取消零改动 → 未勾选确认的替换被拦截并取消 → 新增独立轨保留AI）
        ext_srt = h.run_dir / 'external_overlay.srt'
        ext_lines = []
        for i, (s, e, txt) in enumerate(EXT_CUES, 1):
            def fmt_ts(x):
                ms = int(round(x * 1000))
                hh = ms // 3600000
                mm = (ms % 3600000) // 60000
                ss = (ms % 60000) // 1000
                msec = ms % 1000
                return f"{hh:02d}:{mm:02d}:{ss:02d},{msec:03d}"
            ext_lines.append(f"{i}\n{fmt_ts(s)} --> {fmt_ts(e)}\n{txt}\n\n")
        ext_srt.write_text(''.join(ext_lines), encoding='utf-8')

        open_project_ui(cdp, pid)
        if diag(cdp).get('sourceKind') != 'proxy':
            wait_terminal_playback(cdp, pid, timeout=40)
        wait_video_ready_for_source(cdp, 'proxy')

        # 3a 打开冲突预览 → 取消（不改动任何轨道）
        js_click(cdp, '#es-btn-import-subtitle')
        submit_dialog_clean(h.proc.pid, str(ext_srt), timeout=12)
        cdp.wait_until('!!document.getElementById("es-sub-import-modal")', timeout=15)
        cdp.shot(str(EV / 'core-01-import-conflict-three-options.png'))
        mode_add_exists = cdp.eval('!!document.getElementById("es-import-mode-add")')
        mode_rep_exists = cdp.eval('!!document.getElementById("es-import-mode-replace")')
        js_click(cdp, '#es-import-modal-cancel')
        cdp.wait_until('!document.getElementById("es-sub-import-modal")', timeout=10)
        _, pj_cancel = resolve_project_paths(h, pid)
        cancel_unchanged = len(pj_cancel.get('subtitleTracks') or []) == len(ai_tracks_now)

        # 3b 选择替换但不勾选确认 → 确认被拦截 → 取消退出
        js_click(cdp, '#es-btn-import-subtitle')
        submit_dialog_clean(h.proc.pid, str(ext_srt), timeout=12)
        cdp.wait_until('!!document.getElementById("es-sub-import-modal")', timeout=15)
        js_click(cdp, '#es-import-mode-replace')
        cdp.wait_until('!!document.getElementById("es-import-confirm-replace")', timeout=5)
        # 未勾选确认时按钮可能被禁用或点击报错，两种情况都不允许关闭
        btn_disabled_rep = cdp.eval("document.getElementById('es-import-modal-confirm')?.disabled")
        if not btn_disabled_rep:
            js_click(cdp, '#es-import-modal-confirm')
        time.sleep(0.8)
        replace_blocked_open = cdp.eval('!!document.getElementById("es-sub-import-modal")')
        js_click(cdp, '#es-import-modal-cancel')
        cdp.wait_until('!document.getElementById("es-sub-import-modal")', timeout=10)
        _, pj_after_cancel2 = resolve_project_paths(h, pid)
        cancel2_unchanged = len(pj_after_cancel2.get('subtitleTracks') or []) == len(ai_tracks_now)

        # 3c 新增独立轨道确认导入
        js_click(cdp, '#es-btn-import-subtitle')
        submit_dialog_clean(h.proc.pid, str(ext_srt), timeout=12)
        cdp.wait_until('!!document.getElementById("es-sub-import-modal")', timeout=15)
        js_click(cdp, '#es-import-modal-confirm')
        cdp.wait_until('!document.getElementById("es-sub-import-modal")', timeout=25)
        time.sleep(0.8)
        ok_banner = cdp.eval("(() => { const b = document.getElementById('es-sub-import-success'); return b ? b.getAttribute('data-cue-count') : null; })()")
        _, pj_imp = resolve_project_paths(h, pid)
        tracks = pj_imp.get('subtitleTracks') or []
        ai_t = next(t for t in tracks if t['source'] == 'ai')
        imp_t = next(t for t in tracks if t['source'] == 'imported' and t['format'] == 'srt')
        active_is_ext = pj_imp.get('activeSubtitleTrackId') == imp_t['trackId']
        record('C3-冲突三选项（取消零改动/未确认替换被拦截/新增独立轨保留AI字幕）', bool(
            mode_add_exists and mode_rep_exists and cancel_unchanged and replace_blocked_open and cancel2_unchanged
            and active_is_ext and ok_banner is not None and len(tracks) >= 2
        ), {
            'cancelUnchanged': cancel_unchanged, 'replaceBlockedWithoutCheckbox': replace_blocked_open,
            'cancel2Unchanged': cancel2_unchanged, 'successBannerCueCount': ok_banner, 'activeIsImportedTrack': active_is_ext,
            'trackSummary': [{'id': t['trackId'], 'source': t['source'], 'count': t['cueCount']} for t in tracks],
        })

        # C4 切换字幕轨道不改变播放时间，并立即显示当前时刻字幕（20px 统一字号）
        ruler_seek(cdp, 2.0)
        t_before_sw = (diag(cdp).get('storeState') or {}).get('currentTime') or 0
        ai_doc_t = invoke(cdp, 'load_subtitle_track_doc', {'projectId': pid, 'trackId': ai_t['trackId']})['value']
        ext_doc_t = invoke(cdp, 'load_subtitle_track_doc', {'projectId': pid, 'trackId': imp_t['trackId']})['value']

        js_select(cdp, '#es-sub-track-select', ai_t['trackId'])
        cdp.wait_until(f'document.getElementById("es-sub-track-select")?.value === {json.dumps(ai_t["trackId"])}', timeout=10)
        time.sleep(0.4)
        t_ai = (diag(cdp).get('storeState') or {}).get('currentTime') or 0
        ai_active_dom = cdp.eval("document.getElementById('es-sub-item-active')?.getAttribute('data-cue-id')")
        font_px_ai = cdp.eval("document.getElementById('es-sub-item-active')?.getAttribute('data-font-size')")

        js_select(cdp, '#es-sub-track-select', imp_t['trackId'])
        cdp.wait_until(f'document.getElementById("es-sub-track-select")?.value === {json.dumps(imp_t["trackId"])}', timeout=10)
        time.sleep(0.4)
        t_ext = (diag(cdp).get('storeState') or {}).get('currentTime') or 0
        ext_active_dom = cdp.eval("document.getElementById('es-sub-item-active')?.getAttribute('data-cue-id')")
        font_px_ext = cdp.eval("document.getElementById('es-sub-item-active')?.getAttribute('data-font-size')")

        def expected_active_id(doc, t):
            off = 0.0
            cs = doc['cues']
            best = None
            for c in cs:
                if c['startSec'] <= t:
                    best = c
            return best['id'] if best else None

        exp_ai_id = expected_active_id(ai_doc_t, t_before_sw - (ai_t['offsetMs'] or 0) / 1000.0)
        exp_ext_id = expected_active_id(ext_doc_t, t_before_sw - (imp_t['offsetMs'] or 0) / 1000.0)
        record('C4-切换字幕轨道不改变播放时间且当前字幕与20px样式同步正确', bool(
            abs(t_ai - t_before_sw) < 0.05 and abs(t_ext - t_before_sw) < 0.05
            and ext_active_dom == exp_ext_id and (ai_active_dom == exp_ai_id or ai_active_dom is None)
            and font_px_ext == '20'
        ), {
            'timeBefore': t_before_sw, 'timeAfterAi': t_ai, 'timeAfterExt': t_ext,
            'expectedAiCue': exp_ai_id, 'actualAiCue': ai_active_dom,
            'expectedExtCue': exp_ext_id, 'actualExtCue': ext_active_dom, 'fontSizePx': font_px_ext,
        })

        # C5 真实 BandIt 人声分离（作用于原始文件音频）
        sep_res = run_long_invoke(
            cdp, '__sepCore2', 'start_separation',
            {'projectId': pid, 'options': {'startSec': 0.0, 'endSec': 12.0, 'provider': 'cpu', 'hopSec': 4.0}},
            timeout_sec=360,
        )
        _, pj_sep = resolve_project_paths(h, pid)
        sep_meta = pj_sep.get('separation') or {}
        bg_rel = (sep_meta.get('background') or {}).get('relPath')
        v_rel = (sep_meta.get('voice') or {}).get('relPath')
        bg_file = pdir / bg_rel if bg_rel else None
        v_file = pdir / v_rel if v_rel else None
        stems_exist = bool(bg_file and bg_file.is_file() and bg_file.stat().st_size > 100000 and v_file and v_file.is_file() and v_file.stat().st_size > 100000)
        record('C5-对原始MP4真实BandIt人声分离完成且生成非空stem WAV', bool(
            sep_res.get('ok') and sep_meta.get('status') == 'done' and stems_exist
        ), {
            'sepOk': sep_res.get('ok'), 'sepErr': sep_res.get('error'), 'sepStatus': sep_meta.get('status'),
            'bgRel': bg_rel, 'voiceRel': v_rel,
            'bgBytes': bg_file.stat().st_size if bg_file and bg_file.exists() else None,
            'voiceBytes': v_file.stat().st_size if v_file and v_file.exists() else None,
            'range': [sep_meta.get('rangeStartSec'), sep_meta.get('rangeEndSec')],
        })

        # C6 重开项目复用有效代理缓存（不重复转码），同时 store 获得分离状态
        proxy_fn_before = (diag(cdp).get('proxyInfo') or {}).get('proxyFileName')
        t_re = time.time()
        open_project_ui(cdp, pid)
        d_re, _ = wait_terminal_playback(cdp, pid, timeout=40)
        wait_video_ready_for_source(cdp, 'proxy')
        reopen_sec = round(time.time() - t_re, 3)
        proxy_fn_after = (d_re.get('proxyInfo') or {}).get('proxyFileName')
        record('C6-再次打开复用代理缓存且载入真实分离状态', bool(
            classify_d(d_re).startswith('proxy') and proxy_fn_before == proxy_fn_after and reopen_sec < 15.0
            and pj_sep.get('separation', {}).get('status') == 'done'
        ), {'proxyBefore': proxy_fn_before, 'proxyAfter': proxy_fn_after, 'reopenToPlayableSec': reopen_sec, 'reopenFastFlag': d_re.get('reopenUsedProxyCacheFastPath')})

        # C7 在代理视频画面上进入学习片段（此时分离已完成 → original 人声+背景可用）：验证 muted、终点自动暂停、片内切轨
        c_res = invoke(cdp, 'create_clip', {'projectId': pid, 'startSec': 2.0, 'endSec': 6.0})
        cid = next(c['clipId'] for c in c_res['value']['clips'] if abs(c['startSec'] - 2.0) < 0.05 and abs(c['endSec'] - 6.0) < 0.05)
        open_project_ui(cdp, pid)
        if classify_d(diag(cdp)) == 'unplayable' or diag(cdp).get('phase') not in ('native_ready', 'proxy_ready'):
            wait_terminal_playback(cdp, pid, timeout=40)
        wait_video_ready_for_source(cdp, diag(cdp).get('sourceKind'))

        js_click(cdp, '#es-left-tab-clips')
        cdp.wait_until(f'!!document.getElementById("es-clip-play-{cid}")', timeout=10)
        js_click(cdp, f'#es-clip-play-{cid}')
        clip_mode_on = cdp.wait_until("document.getElementById('es-player-mode-pill')?.getAttribute('data-mode') === 'clip'", timeout=8)
        cdp.wait_until("(() => { const v = document.getElementById('es-video-main'); return v && !v.paused; })()", timeout=8)
        time.sleep(0.6)
        st_clip_playing = player_state(cdp)

        # 片段播放中切换字幕轨道：playMode 仍 clip、位置不跳回片段起点
        ct_before_in_clip = (diag(cdp).get('mainVideo') or {}).get('projectTime') or 0
        js_select(cdp, '#es-sub-track-select', ai_t['trackId'])
        time.sleep(0.35)
        ct_after_in_clip = (diag(cdp).get('mainVideo') or {}).get('projectTime') or 0
        mode_during_clip_switch = cdp.eval("document.getElementById('es-player-mode-pill')?.getAttribute('data-mode')")
        js_select(cdp, '#es-sub-track-select', imp_t['trackId'])
        time.sleep(0.25)

        auto_paused_ok = cdp.wait_until("(() => { const v = document.getElementById('es-video-main'); const d = window.__esMediaCompatDiagnostics(); return v && v.paused && (d?.mainVideo?.projectTime || 0) >= 5.5; })()", timeout=14)
        d_clip_end = diag(cdp)
        clip_end_proj_t = (d_clip_end.get('mainVideo') or {}).get('projectTime')
        log_full_now = read_log_tail(h, 0)
        auto_logs = [l for l in log_full_now.splitlines() if '到达片段终点自动暂停' in l]

        js_click(cdp, '#es-btn-exit-clip-float')
        exit_mode_ok = cdp.wait_until("document.getElementById('es-player-mode-pill')?.getAttribute('data-mode') === 'full'", timeout=6)
        time.sleep(0.4)
        st_after_exit = player_state(cdp)
        record('C7-代理画面+分离音轨学习片段进出/终点自动暂停/片内切字幕轨不串状态', bool(
            clip_mode_on and st_clip_playing['muted'] is True and mode_during_clip_switch == 'clip'
            and abs(ct_after_in_clip - ct_before_in_clip) < 0.8 and auto_paused_ok
            and clip_end_proj_t is not None and abs(clip_end_proj_t - 6.0) <= 0.25
            and exit_mode_ok and st_after_exit['muted'] is False
        ), {
            'clipModeOn': clip_mode_on, 'videoMutedInClip': st_clip_playing['muted'],
            'clipTimeBeforeTrackSwitch': ct_before_in_clip, 'clipTimeAfterTrackSwitch': ct_after_in_clip,
            'modeDuringTrackSwitch': mode_during_clip_switch, 'autoPauseOk': auto_paused_ok,
            'autoPauseProjectTimeSec': clip_end_proj_t, 'expectedEndSec': 6.0,
            'exitFullModeOk': exit_mode_ok, 'videoMutedAfterExitFull': st_after_exit['muted'],
            'productionAutoPauseLog': auto_logs[-1][-170:] if auto_logs else None,
        })

        # C8 代理画面时间同步：全片模式暂停 seek 后截图匹配原片烧录 SPEECH REF 时间码帧
        ref = BarcodeSyncReference(speech_hevc)
        sync_rows = measure_paused_screen_sync(cdp, ref, [1.0, 3.0, 5.5, 9.0])
        max_interval_err = max(r['intervalErrorMs'] for r in sync_rows)
        cdp.shot(str(EV / 'core-02-proxy-paused-screen-sync.png'))
        record('C8-代理播放画面级时间轴同步误差（屏幕条码解码原片精确帧PTS）', bool(
            max_interval_err <= 20.0 and all(r['cleanBarcodeContrast'] for r in sync_rows)
        ), {
            'samples': sync_rows, 'maxIntervalErrorMs': max_interval_err,
            'method': '14位二进制黑白条帧号从播放器<video>截图解码→查原片精确帧pts_time→计算显示区间误差',
        })

        # C9 分离背景声/原人声独立试听（视频内置代理声静音）+ 时间轴波形渲染
        js_click(cdp, '#es-btn-tl-sep')
        panel_ok = cdp.wait_until('!!document.getElementById("es-sep-aud-bg")', timeout=8)
        off_bg = log_offset(h)
        js_click(cdp, '#es-sep-aud-bg')
        time.sleep(2.7)
        st_bg = player_state(cdp)
        pk_bg = measure_audio_peak(h.proc.pid, duration_sec=0.8)
        tel_bg = parse_telemetry_lines(read_log_tail(h, off_bg))
        bg_samples = [t for t in tel_bg if t.get('bgAdv') is not None and not t.get('bgPaused') and (t.get('videoAdv') or 0) > 0.15]

        # 产品交互设计：点击「仅背景声」成功后会自动关闭分离弹层，需重新打开弹层再点「仅人声」
        js_click(cdp, '#es-btn-tl-sep')
        cdp.wait_until('!!document.getElementById("es-sep-aud-voice")', timeout=8)
        off_v = log_offset(h)
        js_click(cdp, '#es-sep-aud-voice')
        time.sleep(2.5)
        st_v = player_state(cdp)
        tel_v = parse_telemetry_lines(read_log_tail(h, off_v))
        v_samples = [t for t in tel_v if t.get('voiceAdv') is not None and not t.get('voicePaused') and (t.get('videoAdv') or 0) > 0.15]

        bg_max_adv = max([(t.get('bgAdv') or 0) for t in bg_samples] or [0])
        v_max_adv = max([(t.get('voiceAdv') or 0) for t in v_samples] or [0])
        bg_only_no_voice = all(t.get('voicePaused') for t in bg_samples) if bg_samples else False
        v_only_no_bg = all(t.get('bgPaused') for t in v_samples) if v_samples else False
        bg_sync_diffs = [abs((t.get('videoAdv') or 0) - (t.get('bgAdv') or 0)) for t in bg_samples]

        cdp.eval("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); true;")
        time.sleep(0.5)
        wave_dom = cdp.eval("""(() => ({
            bg: !!document.getElementById('es-wave-bg'),
            voice: !!document.getElementById('es-wave-voice'),
            bgStart: document.getElementById('es-wave-bg')?.getAttribute('data-range-start'),
            bgEnd: document.getElementById('es-wave-bg')?.getAttribute('data-range-end'),
            bgPeaks: document.getElementById('es-wave-bg')?.getAttribute('data-peaks-ready'),
        }))()""")
        record('C9-代理视频静音下背景声/原人声试听切换互不叠音与波形渲染', bool(
            panel_ok and st_bg['muted'] and st_v['muted'] and bg_max_adv > 0.2 and v_max_adv > 0.2
            and bg_only_no_voice and v_only_no_bg and wave_dom['bg'] and wave_dom['voice']
        ), {
            'videoMutedBoth': [st_bg['muted'], st_v['muted']], 'bgMaxAdvSec': bg_max_adv, 'voiceMaxAdvSec': v_max_adv,
            'bgSoloVoicePausedAll': bg_only_no_voice, 'voiceSoloBgPausedAll': v_only_no_bg,
            'bgAudioSessionPeak': pk_bg, 'meanBgVsVideoAdvDeltaSec': round(sum(bg_sync_diffs) / len(bg_sync_diffs), 3) if bg_sync_diffs else None,
            'waveformDom': wave_dom,
        })

        # 退出分离试听恢复全片
        if cdp.eval('!!document.getElementById("es-btn-exit-clip-float")'):
            js_click(cdp, '#es-btn-exit-clip-float')
            time.sleep(0.5)

        # C10 个人录音真实落盘与录音试听（录音+背景，原人声关闭不叠音），暂停音频会话归零，退出恢复
        real_rec_wav = h.run_dir / 'personal_shadow_rec.wav'
        subprocess.run([
            FF, '-y', '-v', 'error', '-ss', '322', '-t', '4.0', '-i', str(ROOT / 'test-media' / '风骚律师 0101.mp4'),
            '-vn', '-ac', '2', '-ar', '48000', '-c:a', 'pcm_s16le', str(real_rec_wav),
        ], capture_output=True, timeout=30)
        rec_b64 = base64.b64encode(real_rec_wav.read_bytes()).decode('ascii')
        sr_res = invoke(cdp, 'save_recording', {
            'projectId': pid,
            'request': {'clipId': cid, 'audioBase64': rec_b64, 'formatExt': 'wav', 'delayMs': 0, 'durationHintSec': 4.0},
        }, timeout=60)
        _, pj_rec = resolve_project_paths(h, pid)
        target_clip = next(c for c in pj_rec['clips'] if c['clipId'] == cid)
        rec_item = (target_clip.get('recordings') or [])[-1] if target_clip.get('recordings') else {}
        rec_id = rec_item.get('recordingId')
        rec_rel = rec_item.get('relPath')
        rec_file = pdir / rec_rel.replace('/', os.sep) if rec_rel else None
        rec_on_disk = bool(rec_file and rec_file.is_file() and rec_file.stat().st_size > 50000)

        open_project_ui(cdp, pid)
        wait_terminal_playback(cdp, pid, timeout=40)
        wait_video_ready_for_source(cdp, diag(cdp).get('sourceKind'))
        js_click(cdp, '#es-left-tab-clips')
        js_click(cdp, f'#es-clip-item-{cid}')
        cdp.wait_until(f'!!document.getElementById("es-rec-play-{rec_id}")', timeout=10)
        off_rec = log_offset(h)
        js_click(cdp, f'#es-rec-play-{rec_id}')
        time.sleep(1.8)
        rec_state = player_state(cdp)
        pk_rec = measure_audio_peak(h.proc.pid, duration_sec=0.5)
        tel_rec = parse_telemetry_lines(read_log_tail(h, off_rec))
        rec_samples = [t for t in tel_rec if t.get('recAdv') is not None and not t.get('recPaused') and (t.get('videoAdv') or 0) > 0.2]
        rec_max_adv = max([(t.get('recAdv') or 0) for t in rec_samples] or [0])
        no_voice_overlap = all(t.get('voicePaused') for t in rec_samples) if rec_samples else False
        rec_sync_diffs = [abs((t.get('videoAdv') or 0) - (t.get('recAdv') or 0)) for t in rec_samples]
        mean_rec_diff = round(sum(rec_sync_diffs) / len(rec_sync_diffs), 3) if rec_sync_diffs else None

        # 确保点击暂停前处于「播放中」（若提前到片尾自动暂停，先恢复再测暂停，避免把暂停键点成重新播放）
        was_auto_paused_before_pause_step = player_state(cdp)['paused']
        if was_auto_paused_before_pause_step:
            js_click(cdp, '#es-btn-play')
            cdp.wait_until("(() => { const v = document.getElementById('es-video-main'); return v && !v.paused; })()", timeout=5)
            time.sleep(0.3)
        was_playing_before_pause_click = not player_state(cdp)['paused']
        off_pause = log_offset(h)
        js_click(cdp, '#es-btn-play')
        cdp.wait_until("document.getElementById('es-video-main')?.paused === true", timeout=4)
        time.sleep(0.35)
        pk_paused = measure_audio_peak(h.proc.pid, duration_sec=0.5)
        tel_pause = parse_telemetry_lines(read_log_tail(h, off_pause))
        pause_line = next((t for t in reversed(tel_pause) if 'pause' in (t.get('reason') or '')), None)
        st_after_pause_click = player_state(cdp)
        paused_ok = bool(st_after_pause_click['paused'] and (pk_paused.get('peakMax') is not None and pk_paused.get('peakMax') < 0.02))

        if cdp.eval('!!document.getElementById("es-btn-exit-clip-float")'):
            js_click(cdp, '#es-btn-exit-clip-float')
            time.sleep(0.5)
        st_after_rec_exit = player_state(cdp)
        record('C10-代理片段内个人录音真实文件/试听（不叠原人声）/暂停静音/退出恢复', bool(
            sr_res.get('ok') and rec_on_disk and rec_state['muted'] and rec_max_adv > 0.2 and no_voice_overlap
            and paused_ok and (pause_line is None or (pause_line.get('bgPaused') is True and pause_line.get('recPaused') is True))
            and st_after_rec_exit['muted'] is False and mean_rec_diff is not None and mean_rec_diff < 0.2
        ), {
            'saveOk': sr_res.get('ok'), 'recOnDisk': rec_on_disk, 'recId': rec_id, 'recMutedVideo': rec_state['muted'],
            'recMaxAdvSec': rec_max_adv, 'origVoicePausedAll': no_voice_overlap, 'meanVideoVsRecAdvDeltaSec': mean_rec_diff,
            'audioPeakDuringRecPlay': pk_rec, 'audioPeakAfterPause': pk_paused, 'pauseTelemetry': pause_line, 'wasAutoPausedBeforePauseStep': was_auto_paused_before_pause_step, 'wasPlayingBeforePauseClick': was_playing_before_pause_click, 'pausedAfterPauseClick': st_after_pause_click['paused'],
            'videoMutedAfterExit': st_after_rec_exit['muted'],
        })

        # C11 全片导出（不烧录）：验证输出为原片 HEVC（-c:v copy）而非代理 H.264
        js_select(cdp, '#es-sub-track-select', imp_t['trackId'])
        time.sleep(0.3)
        orig_sha_pre_exp = sha256_file(orig_src_abs)
        proxy_abs = Path((diag(cdp).get('proxyInfo') or {}).get('absPath') or '')
        proxy_sha_pre = sha256_file(proxy_abs) if proxy_abs.is_file() else None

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
        close_export_modal_if_open(cdp)
        fv = next((s for s in ((full_probe or {}).get('streams') or []) if s.get('codec_type') == 'video'), {})
        fa = next((s for s in ((full_probe or {}).get('streams') or []) if s.get('codec_type') == 'audio'), {})
        full_dur = float((full_probe or {}).get('format', {}).get('duration', 0)) if full_probe else 0
        orig_dur = (pj_rec['source']['video']['durationSec'])
        orig_sha_post_exp = sha256_file(orig_src_abs)
        proxy_sha_post = sha256_file(proxy_abs) if proxy_abs and proxy_abs.is_file() else None
        record('C11-代理播放项目全片导出使用原始HEVC素材（非H.264代理）且原文件未动', bool(
            full_exp.get('status') == 'done' and fv.get('codec_name') == 'hevc' and fa.get('codec_name') == 'aac'
            and abs(full_dur - orig_dur) < 0.2 and orig_sha_pre_exp == orig_sha_post_exp and proxy_sha_pre == proxy_sha_post
        ), {
            'status': full_exp.get('status'), 'elapsedSec': full_exp.get('_waitSec'), 'outputPath': full_out,
            'outputVCodec': fv.get('codec_name'), 'outputACodec': fa.get('codec_name'),
            'outputDurationSec': full_dur, 'originalDurationSec': orig_dur,
            'origShaUnchanged': orig_sha_pre_exp == orig_sha_post_exp, 'proxyShaUnchanged': proxy_sha_pre == proxy_sha_post,
        })

        # C12 片段导出（区间 [2.0, 6.0]）：预期外部字幕裁剪为 [(0.0,0.4), (0.6,3.4), (3.6,4.0)]，精确验证首尾跨界归零
        expected_srt_ranges = []
        for s, e, _txt in EXT_CUES:
            cs, ce = 2.0, 6.0
            isec_s = max(s, cs)
            isec_e = min(e, ce)
            if isec_e > isec_s + 1e-6:
                expected_srt_ranges.append((round(isec_s - cs, 3), round(isec_e - cs, 3)))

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
        actual_ranges = []
        if clip_out and os.path.isfile(clip_out):
            pr = subprocess.run([FP, '-v', 'error', '-show_entries', 'format=duration:stream=codec_type,codec_name,width,height,duration', '-of', 'json', clip_out], capture_output=True, text=True, timeout=20)
            clip_probe = json.loads(pr.stdout or '{}')
            srt_path = Path(clip_out).with_suffix('.srt')
            vtt_path = Path(clip_out).with_suffix('.vtt')
            if srt_path.is_file():
                txt = srt_path.read_text(encoding='utf-8')
                for m in re.findall(r'(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})', txt):
                    ss = int(m[0]) * 3600 + int(m[1]) * 60 + int(m[2]) + int(m[3]) / 1000.0
                    ee = int(m[4]) * 3600 + int(m[5]) * 60 + int(m[6]) + int(m[7]) / 1000.0
                    actual_ranges.append((round(ss, 3), round(ee, 3)))
                srt_info = {'exists': True, 'vttExists': vtt_path.is_file(), 'ranges': actual_ranges, 'head': txt[:320]}
        close_export_modal_if_open(cdp)
        cv = next((s for s in ((clip_probe or {}).get('streams') or []) if s.get('codec_type') == 'video'), {})
        ca = next((s for s in ((clip_probe or {}).get('streams') or []) if s.get('codec_type') == 'audio'), {})
        clip_dur = float((clip_probe or {}).get('format', {}).get('duration', 0)) if clip_probe else 0
        cdur_v = float(cv.get('duration') or clip_dur)
        srt_exact = len(actual_ranges) == len(expected_srt_ranges) and all(
            abs(a[0] - b[0]) < 0.002 and abs(a[1] - b[1]) < 0.002 for a, b in zip(actual_ranges, expected_srt_ranges)
        )
        cdir_ok = bool(clip_out and str(Path(clip_out).resolve()).startswith(str((pdir / 'exports').resolve())))
        record('C12-片段导出使用原片分辨率/时长准确/字幕首尾跨界精确归零/SRT+VTT/烧录', bool(
            clip_exp.get('status') == 'done' and clip_out and cdir_ok and cv.get('codec_name') == 'h264'
            and cv.get('width') == pj_rec['source']['video']['width'] and cv.get('height') == pj_rec['source']['video']['height']
            and abs(clip_dur - 4.0) < 0.18 and abs(cdur_v - 4.0) < 0.15 and srt_exact and srt_info and srt_info['vttExists']
        ), {
            'status': clip_exp.get('status'), 'outputPath': clip_out, 'inExportsDir': cdir_ok,
            'videoCodec': cv.get('codec_name'), 'width': cv.get('width'), 'height': cv.get('height'),
            'origW': pj_rec['source']['video']['width'], 'origH': pj_rec['source']['video']['height'],
            'containerDurationSec': clip_dur, 'videoStreamDurationSec': cdur_v, 'audioDurationSec': ca.get('duration'),
            'expectedSrtRanges': expected_srt_ranges, 'actualSrtRanges': actual_ranges, 'srtHead': srt_info and srt_info['head'],
        })

        # C13 完整退出软件重启后恢复代理、字幕轨、分离、片段与录音
        saved_active_track = pj_rec.get('activeSubtitleTrackId')
        proxy_fn_before_quit = (diag(cdp).get('proxyInfo') or {}).get('proxyFileName')
        close_info = h.close(graceful=True, timeout=25)

        h2 = AppHarness('mp4_core_restart', port=9373, appdata_dir=appdata_for_restart)
        cdp2 = h2.start()
        try:
            open_project_ui(cdp2, pid)
            d_rs, _ = wait_terminal_playback(cdp2, pid, timeout=60)
            wait_video_ready_for_source(cdp2, 'proxy')
            _, pj_rs = resolve_project_paths(h2, pid)
            proxy_fn_after = (d_rs.get('proxyInfo') or {}).get('proxyFileName')
            rs_info = {
                'appExitCode': close_info['exitCode'], 'classAfterRestart': classify_d(d_rs),
                'proxyFileBeforeQuit': proxy_fn_before_quit, 'proxyFileAfterRestart': proxy_fn_after,
                'reopenUsedProxyCacheFastPath': d_rs.get('reopenUsedProxyCacheFastPath'),
                'activeTrackPersisted': pj_rs.get('activeSubtitleTrackId') == saved_active_track,
                'separationDone': pj_rs.get('separation', {}).get('status') == 'done',
                'clipPersisted': any(c['clipId'] == cid for c in pj_rs['clips']),
                'recordingPersisted': any(r.get('recordingId') == rec_id for c in pj_rs['clips'] for r in c.get('recordings', [])),
            }
            cdp2.shot(str(EV / 'core-03-after-full-restart-restored.png'))
            record('C13-完整退出软件重启后代理缓存/字幕轨/分离/片段/录音完整恢复', bool(
                rs_info['classAfterRestart'].startswith('proxy') and proxy_fn_before_quit == proxy_fn_after
                and rs_info['activeTrackPersisted'] and rs_info['separationDone'] and rs_info['clipPersisted'] and rs_info['recordingPersisted']
            ), rs_info)
        finally:
            h2.close()

        record('C14-全流程原始视频文件字节SHA256未改动', sha256_file(orig_src_abs) == orig_sha_before, {
            'beforeSha': orig_sha_before, 'afterSha': sha256_file(orig_src_abs),
        })
    except Exception as e:
        import traceback
        record('CORE-未捕获异常中断', False, {'error': str(e), 'trace': traceback.format_exc()[-1200:]})
        try:
            h.cdp.shot(str(EV / 'core-failure-screenshot.png'))
        except Exception:
            pass
    finally:
        try:
            h.close()
        except Exception:
            pass
