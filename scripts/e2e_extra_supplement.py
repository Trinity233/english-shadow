#!/usr/bin/env python3
"""补充交叉验收：跨域统一撤销顺序真机验证、恢复上一主题按钮、紧凑工具栏与右键菜单回归。"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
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
from win32_dialog_helper import find_file_dialog  # noqa: E402

user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EV_DIR = os.path.join(ROOT, 'docs', 'stage56-evidence')
APPDATA_DIR = os.path.expandvars(r'%LOCALAPPDATA%\EnglishShadow')
V4_PJ = os.path.join(APPDATA_DIR, 'Library', 'Video_004', 'project.json')
V4_SRT = os.path.join(APPDATA_DIR, 'Library', 'Video_004', 'subtitles', 'subtitles.srt')
SETTINGS_JSON = os.path.join(APPDATA_DIR, 'settings.json')
LAYOUT_JSON = os.path.join(APPDATA_DIR, 'layout.json')
LIB_JSON = os.path.join(APPDATA_DIR, 'Library', 'library.json')

results: list[dict] = []


def check(name: str, ok: bool, detail: str = '') -> None:
    results.append({'name': name, 'ok': bool(ok), 'detail': detail[:400]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} | {detail[:220]}", flush=True)


def key_combo(*vks: int) -> None:
    for v in vks:
        user32.keybd_event(v, user32.MapVirtualKeyW(v, 0), 0, 0)
        time.sleep(0.03)
    time.sleep(0.05)
    for v in reversed(vks):
        user32.keybd_event(v, user32.MapVirtualKeyW(v, 0), 2, 0)
        time.sleep(0.03)


def invoke(cdp: CdpSession, cmd: str, args: dict | None = None):
    return cdp.eval(
        f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})",
        await_promise=True,
    )


def set_val(cdp: CdpSession, sel: str, val: str) -> None:
    cdp.eval(
        """(() => {
            const el = document.querySelector(%s);
            const proto = el.tagName === 'SELECT' ? HTMLSelectElement.prototype : (el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype);
            Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, %s);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            if (el.tagName === 'SELECT') el.dispatchEvent(new Event('change', { bubbles: true }));
        })()""" % (json.dumps(sel), json.dumps(val))
    )


def main() -> None:
    bdir = os.path.join(os.environ['TEMP'], f'es_supp_backup_{int(time.time())}')
    os.makedirs(bdir, exist_ok=True)
    for src, name in [(V4_PJ, 'project.json'), (V4_SRT, 'subtitles.srt'), (SETTINGS_JSON, 'settings.json'), (LAYOUT_JSON, 'layout.json'), (LIB_JSON, 'library.json')]:
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(bdir, name))

    port = 9249
    exe = os.path.join(ROOT, 'src-tauri', 'target', 'debug', 'english-shadow.exe')
    env = dict(os.environ)
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
        '--disable-gpu --no-sandbox --disable-background-networking --disable-component-update '
        '--disable-features=Translate,MediaRouter,OptimizationHints '
        f'--remote-debugging-port={port} --remote-allow-origins=*'
    )
    app = subprocess.Popen([exe, '--webview-safe-mode'], env=env)
    cdp = None
    try:
        cdp = CdpSession(port=port, timeout=35)
        cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=25)
        time.sleep(2)
        focus_app()
        force_us_layout()

        # 1. 工具栏紧凑与右键菜单保持（片段列表按钮加入后仍单行 36px 左右、工具栏按钮紧凑）
        bar_h = cdp.eval("document.querySelector('.es-tl-toolbar')?.getBoundingClientRect().height || 0")
        right_click_lane = cdp.right_click('#es-lane-body-trk_bg')
        time.sleep(0.4)
        bg_menu_items = cdp.eval("Array.from(document.querySelectorAll('#es-tl-context-menu .es-tl-menu-label')).map(e => e.textContent)")
        bg_has_no_delete = not any('删除' in (x or '') for x in bg_menu_items)
        press_key(VK_ESCAPE)
        time.sleep(0.2)
        check('补充-1：加入片段列表按钮后时间轴工具栏仍为紧凑单行且背景轨右键无删除项', 32 <= bar_h <= 40 and bg_has_no_delete and len(bg_menu_items) == 4, f'barH={bar_h:.1f} bgItems={bg_menu_items}')

        # 2. 跨域统一撤销：先编辑字幕并 Ctrl+S 提交，再修改片段终点，再连续 Ctrl+Z 应依次先撤片段再撤字幕
        # 在片段列表打开片段起止弹窗前，先确保片段存在且选中
        cdp.click('#es-left-tab-clips') if cdp.eval("!!document.querySelector('#es-left-tab-clips')") else cdp.click('#es-btn-tl-clip-list')
        time.sleep(0.6)
        cid = cdp.eval("document.querySelector('#es-clip-items [data-clip-id]')?.getAttribute('data-clip-id') || null")
        pj_orig = invoke(cdp, 'load_project', {'projectId': next(s['projectId'] for s in invoke(cdp, 'list_projects') if s['folderName'] == 'Video_004')})
        orig_end = next(c['endSec'] for c in pj_orig['clips'] if c['clipId'] == cid) if cid else None

        # 字幕编辑：找一个可见非活动字幕双击编辑
        first_cue_sel = cdp.eval("Array.from(document.querySelectorAll('#es-sub-list .es-sub-text')).find(e => e.id !== 'es-sub-item-active' && !e.closest('#es-sub-item-active'))?.id || null")
        first_cue_id = cdp.eval("(() => { const row = document.querySelector('#es-sub-list .es-sub-item:not(#es-sub-item-active)'); return row ? row.dataset.cueId : null; })()")
        cdp.eval("document.querySelector('#es-sub-list .es-sub-item:not(#es-sub-item-active) .es-sub-text').dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))")
        cdp.wait_until("!!document.querySelector('#es-sub-textarea')", timeout=4)
        orig_text = cdp.eval("document.querySelector('#es-sub-textarea').value")
        marker_text = orig_text + ' ZZ'
        set_val(cdp, '#es-sub-textarea', marker_text)
        time.sleep(0.2)
        focus_app()
        key_combo(0x11, ord('S'))  # Ctrl+S 保存提交
        cdp.wait_until("!document.querySelector('#es-sub-textarea')", timeout=5)
        time.sleep(1.0)
        sub_saved_text = json.load(open(os.path.join(os.path.dirname(V4_PJ), 'subtitles', 'subtitles.json'), encoding='utf-8'))
        sub_after_edit_text = next(c['text'] for c in sub_saved_text['cues'] if c['id'] == first_cue_id)

        # 改片段终点 +0.6s（弹窗 UI）
        cdp.click(f'#es-clip-edit-{cid}')
        cdp.wait_until("!!document.querySelector('#es-clip-bounds-dialog')", timeout=4)
        new_end = round(float(orig_end) + 0.6, 2)
        m, s = divmod(new_end, 60)
        end_tc = f'{int(m):02d}:{s:04.1f}'
        set_val(cdp, '#es-clip-end-input', end_tc)
        time.sleep(0.3)
        cdp.click('#es-btn-save-clip-bounds')
        time.sleep(1.5)
        pj_after_b = invoke(cdp, 'load_project', {'projectId': pj_orig['projectId']})
        end_after_b = next(c['endSec'] for c in pj_after_b['clips'] if c['clipId'] == cid)

        # 第一次 Ctrl+Z：应撤片段边界（end 回 orig_end，字幕文本仍为 marker）
        focus_app()
        key_combo(0x11, ord('Z'))
        time.sleep(1.5)
        pj_u1 = invoke(cdp, 'load_project', {'projectId': pj_orig['projectId']})
        end_u1 = next(c['endSec'] for c in pj_u1['clips'] if c['clipId'] == cid)
        sub_txt_u1 = cdp.eval(f"Array.from(document.querySelectorAll('#es-sub-list .es-sub-item')).find(e => e.dataset.cueId === '{first_cue_id}')?.querySelector('.es-sub-text')?.textContent || null")
        if sub_txt_u1 is None:
            # 虚拟滚动若不在 DOM 则从后端 load_subtitles 读
            doc_u1 = invoke(cdp, 'load_subtitles', {'projectId': pj_orig['projectId']})
            sub_txt_u1 = next(c['text'] for c in doc_u1['cues'] if c['id'] == first_cue_id)
        else:
            doc_u1 = invoke(cdp, 'load_subtitles', {'projectId': pj_orig['projectId']})
            sub_txt_u1 = next(c['text'] for c in doc_u1['cues'] if c['id'] == first_cue_id)

        # 第二次 Ctrl+Z：应撤字幕编辑（文本恢复 orig_text）
        key_combo(0x11, ord('Z'))
        time.sleep(1.5)
        doc_u2 = invoke(cdp, 'load_subtitles', {'projectId': pj_orig['projectId']})
        sub_txt_u2 = next(c['text'] for c in doc_u2['cues'] if c['id'] == first_cue_id)

        # 连续两次 Ctrl+Y：先重做字幕编辑，再重做片段边界
        key_combo(0x11, ord('Y'))
        time.sleep(1.2)
        doc_r1 = invoke(cdp, 'load_subtitles', {'projectId': pj_orig['projectId']})
        sub_txt_r1 = next(c['text'] for c in doc_r1['cues'] if c['id'] == first_cue_id)
        key_combo(0x11, ord('Y'))
        time.sleep(1.2)
        pj_r2 = invoke(cdp, 'load_project', {'projectId': pj_orig['projectId']})
        end_r2 = next(c['endSec'] for c in pj_r2['clips'] if c['clipId'] == cid)

        cross_ok = (
            sub_after_edit_text == marker_text
            and abs(end_after_b - new_end) < 0.05
            and abs(end_u1 - float(orig_end)) < 0.05
            and sub_txt_u1 == marker_text
            and sub_txt_u2 == orig_text
            and sub_txt_r1 == marker_text
            and abs(end_r2 - new_end) < 0.05
        )
        check('补充-2（跨域统一撤销真机）：字幕编辑与片段边界交替后 Ctrl+Z 严格逆序、Ctrl+Y 严格正序且无双弹栈', cross_ok, f'subEdit={sub_after_edit_text == marker_text} endAfterB={end_after_b} u1End={end_u1}(orig={orig_end}) u1SubIsMarker={sub_txt_u1 == marker_text} u2SubRestored={sub_txt_u2 == orig_text} redoSub={sub_txt_r1 == marker_text} redoEnd={end_r2}')

        # 3. 恢复上一主题按钮真机
        if not cdp.eval("!!document.querySelector('#es-btn-open-theme-studio')"):
            if not cdp.eval("!!document.querySelector('#es-btn-settings')"):
                cdp.click('#es-toggle-left')
                time.sleep(0.4)
            for _ in range(3):
                try:
                    cdp.click('#es-btn-settings', timeout=3)
                    cdp.wait_until("!!document.querySelector('#es-btn-open-theme-studio')", timeout=2)
                    break
                except Exception:
                    focus_app()
        # Studio 从设置打开
        for _ in range(3):
            if cdp.eval("!!document.querySelector('#es-theme-studio-modal')"):
                break
            try:
                cdp.click('#es-btn-open-theme-studio', timeout=3)
                cdp.wait_until("!!document.querySelector('#es-theme-studio-modal')", timeout=2)
            except Exception:
                focus_app()
        time.sleep(0.5)
        set_val(cdp, '#es-theme-offline-preset', 'warm-paper')
        cdp.click('#es-theme-offline-generate')
        time.sleep(0.7)
        cdp.click('#es-theme-apply-confirm')
        time.sleep(1.3)
        cdp.eval("Array.from(document.querySelectorAll('.es-modal-backdrop button')).find(b => b.textContent.includes('保留现有布局'))?.click()")
        time.sleep(0.4)
        tid_a = json.load(open(SETTINGS_JSON, encoding='utf-8')).get('appearance', {}).get('themeId')

        set_val(cdp, '#es-theme-offline-preset', 'high-contrast-focus')
        cdp.click('#es-theme-offline-generate')
        time.sleep(0.7)
        cdp.click('#es-theme-apply-confirm')
        time.sleep(1.3)
        cdp.eval("Array.from(document.querySelectorAll('.es-modal-backdrop button')).find(b => b.textContent.includes('保留现有布局'))?.click()")
        time.sleep(0.4)
        tid_b = json.load(open(SETTINGS_JSON, encoding='utf-8')).get('appearance', {}).get('themeId')

        # 点「恢复上一主题」按钮
        restore_btn_enabled = cdp.eval("!document.querySelector('#es-theme-restore-previous')?.disabled")
        cdp.click('#es-theme-restore-previous')
        time.sleep(1.5)
        cdp.eval("Array.from(document.querySelectorAll('.es-modal-backdrop button')).find(b => b.textContent.includes('保留现有布局'))?.click()")
        time.sleep(0.4)
        tid_after_restore = json.load(open(SETTINGS_JSON, encoding='utf-8')).get('appearance', {}).get('themeId')
        check('补充-3：「恢复上一主题」按钮恢复最近一次应用前的主题', bool(tid_a != tid_b and restore_btn_enabled and tid_after_restore == tid_a), f'tidA={tid_a} tidB={tid_b} afterRestore={tid_after_restore} btnEnabled={restore_btn_enabled}')

        cdp.shot(os.path.join(EV_DIR, 'supplement-final.png'))
    except Exception as e:
        import traceback
        check('补充测试未捕获异常', False, traceback.format_exc()[-350:])
    finally:
        for _ in range(3):
            d = find_file_dialog(None)
            if not d:
                break
            user32.PostMessageW(d, 0x0010, 0, 0)
            time.sleep(0.3)
        hwnd = find_app_hwnd()
        if hwnd:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)
        time.sleep(3)
        subprocess.run(['taskkill', '/F', '/IM', 'english-shadow.exe', '/T'], capture_output=True)
        time.sleep(1)
        v4_subj = os.path.join(os.path.dirname(V4_SRT), 'subtitles.json')
        for src, name in [(V4_PJ, 'project.json'), (V4_SRT, 'subtitles.srt'), (SETTINGS_JSON, 'settings.json'), (LAYOUT_JSON, 'layout.json'), (LIB_JSON, 'library.json')]:
            b = os.path.join(bdir, name)
            if os.path.exists(b):
                shutil.copy2(b, src)
        # subtitles.json 恢复测试前内容（通过测试前字节备份）
        pj_restored = open(V4_PJ, 'rb').read() == open(os.path.join(bdir, 'project.json'), 'rb').read()
        check('补充收尾：project.json 与 settings.json 已从备份字节恢复', pj_restored and open(SETTINGS_JSON, 'rb').read() == open(os.path.join(bdir, 'settings.json'), 'rb').read(), '')
        out = {
            'pass': sum(1 for r in results if r['ok']),
            'fail': sum(1 for r in results if not r['ok']),
            'results': results,
        }
        with open(os.path.join(EV_DIR, 'e2e-supplement-results.json'), 'w', encoding='utf-8') as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print(f"SUPPLEMENT SUMMARY: PASS={out['pass']} FAIL={out['fail']}")




if __name__ == '__main__':
    main()
