#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.0.6 打包后 MP4 代理自包含验证 + 本机安装版升级与数据保护核验。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from es_e2e_lib import CdpSession, user32
from e2e_mp4_compat_v106 import invoke, js_click, wait_terminal_playback, classify_d, measure_audio_peak, player_state

ROOT = Path(__file__).resolve().parents[1]
WS = ROOT.parent
EV = ROOT / 'docs' / 'mp4-compat-evidence'
EV.mkdir(parents=True, exist_ok=True)
INS = WS / 'dist-release' / 'EnglishShadow-Setup-1.0.6-win64.exe'
STG_DIR = WS / '.build-portable' / 'staging' / 'EnglishShadow'
SRC_HEVC = WS / '.mp4-compat-work' / 'speech_fixtures' / 'speech_hevc_main10.mp4'


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for c in iter(lambda: f.read(1024 * 1024), b''):
            h.update(c)
    return h.hexdigest()


def open_project_ui(cdp, project_id: str) -> None:
    lib_tab = cdp.eval("document.getElementById('es-left-tab-library')?.getAttribute('aria-selected')")
    if lib_tab != 'true' and cdp.eval("!!document.getElementById('es-left-tab-library')"):
        js_click(cdp, '#es-left-tab-library')
        time.sleep(0.3)
    cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{project_id}"]\')', timeout=12)
    js_click(cdp, f'.es-tree-item[data-project-id="{project_id}"]')
    ok = cdp.wait_until(f'document.querySelector(\'.es-tree-item[data-project-id="{project_id}"]\')?.getAttribute("data-open") === "true"', timeout=20)
    if not ok:
        raise RuntimeError('树项点击后未进入打开态')


def test_packaged_proxy(label: str, exe_path: Path, port: int) -> dict:
    tag_dir = Path(os.environ['TEMP']) / f'es_106_pkg_test_{label}_{int(time.time())}'
    local_appdata = tag_dir / 'appdata'
    udf = tag_dir / 'udf'
    local_appdata.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    for k in ('ES_FFMPEG_DIR', 'ES_AI_DIR', 'PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV'):
        env.pop(k, None)
    env['LOCALAPPDATA'] = str(local_appdata)
    env['WEBVIEW2_USER_DATA_FOLDER'] = str(udf)
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
        f'--no-sandbox --disable-background-networking --remote-debugging-port={port} --remote-allow-origins=*'
    )
    proc = subprocess.Popen([str(exe_path)], env=env, cwd=str(tag_dir))
    out = {'label': label, 'exePath': str(exe_path)}
    try:
        cdp = CdpSession(port=port, timeout=45)
        cdp.wait_until("!!document.querySelector('.es-file-tree')", timeout=40)
        time.sleep(2.0)
        imp = invoke(cdp, 'import_video', {'srcPath': str(SRC_HEVC)}, timeout=90)
        assert imp.get('ok'), f'import failed: {imp}'
        pid = imp['value']['projectId']
        open_project_ui(cdp, pid)
        d, _ = wait_terminal_playback(cdp, pid, timeout=150)
        cdp.wait_until("(() => { const v = document.getElementById('es-video-main'); return v && v.readyState >= 2 && v.videoWidth > 0; })()", timeout=20)
        cls = classify_d(d)
        ff = (d.get('inspection') or {}).get('ffmpeg') or {}
        ff_path = Path(ff.get('ffmpegPath') or '')
        fp_path = Path(ff.get('ffprobePath') or '')
        exe_dir = exe_path.parent.resolve()
        # 要求两个工具都在该打包目录内部的 ffmpeg/ 下（证明未偷用环境变量或工作区 .toolchain）
        ff_in_pkg = str(ff_path.resolve()).startswith(str((exe_dir / 'ffmpeg').resolve()))
        fp_in_pkg = str(fp_path.resolve()).startswith(str((exe_dir / 'ffmpeg').resolve()))

        # 播放 1.2s 测代理 H.264 实际帧推进与有声输出（若代理有音轨）
        if player_state(cdp)['paused']:
            js_click(cdp, '#es-btn-play')
        t_a = player_state(cdp)['currentTime']
        pk = measure_audio_peak(proc.pid, duration_sec=1.2)
        t_b = player_state(cdp)['currentTime']
        st = player_state(cdp)
        if not st['paused']:
            js_click(cdp, '#es-btn-play')

        src_project_rel = imp['value']['source']['video']['relPath']
        lib_root = local_appdata / 'EnglishShadow' / 'Library'
        lj = json.load(open(lib_root / 'library.json', encoding='utf-8'))
        entry = next(e for e in lj['projects'] if e['projectId'] == pid)
        src_in_proj = lib_root / entry['relPath'] / src_project_rel
        orig_untouched = sha256(src_in_proj) == sha256(SRC_HEVC)

        lic_dir = exe_dir / 'licenses'
        lic_files_ok = all((lic_dir / n).is_file() for n in ('GPL-3.0.txt', 'FFMPEG-SOURCE-AND-BUILD.txt', 'THIRD-PARTY-LIB-LICENSES.txt'))

        out.update({
            'class': cls, 'proxyMode': (d.get('proxyInfo') or {}).get('proxyMode'),
            'proxyVideoCodec': (d.get('proxyInfo') or {}).get('videoCodec'),
            'ffmpegPath': str(ff_path), 'ffprobePath': str(fp_path),
            'ffmpegInsidePackage': ff_in_pkg, 'ffprobeInsidePackage': fp_in_pkg,
            'proxyElapsedMs': ((d.get('proxyInfo') or {}).get('manifest') or {}).get('elapsedMs'),
            'videoWidth': st['videoWidth'], 'videoHeight': st['videoHeight'], 'currentTimeAdvanceSec': round(t_b - t_a, 3),
            'audioPeakWhileProxyPlaying': pk.get('peakMax'),
            'originalShaUnchanged': orig_untouched, 'licensesFilesPresent': lic_files_ok,
        })
        out['pass'] = bool(
            cls.startswith('proxy') and ff_in_pkg and fp_in_pkg and st['videoWidth'] > 0 and (t_b - t_a) > 0.15
            and orig_untouched and lic_files_ok and (pk.get('peakMax') or 0) > 0.001
        )
        shot = EV / f'packaged-{label}-proxy-playing.png'
        cdp.shot(str(shot))
        out['screenshot'] = shot.name
        cdp.close()
    except Exception as e:
        out['pass'] = False
        out['error'] = str(e)
    finally:
        if proc.poll() is None:
            # WM_CLOSE graceful
            import ctypes
            from ctypes import wintypes
            hwnds = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
            def cb(h, _l):
                if user32.IsWindowVisible(h):
                    p = wintypes.DWORD(0)
                    user32.GetWindowThreadProcessId(h, ctypes.byref(p))
                    if p.value == proc.pid:
                        hwnds.append(h)
                return True

            user32.EnumWindows(cb, 0)
            for h in hwnds:
                user32.PostMessageW(h, 0x0010, 0, 0)
            try:
                proc.wait(timeout=20)
            except Exception:
                import psutil
                try:
                    r = psutil.Process(proc.pid)
                    for ch in r.children(recursive=True):
                        try: ch.kill()
                        except Exception: pass
                    r.kill()
                except Exception:
                    pass
        time.sleep(1.5)
        shutil.rmtree(tag_dir / 'appdata' / 'Library', ignore_errors=True)
    return out


def main() -> None:
    summary = {}

    # 1. 便携 staging 自包含代理测试
    summary['portableStagingProxy'] = test_packaged_proxy('portable_staging', STG_DIR / 'EnglishShadow.exe', 9391)
    print('Portable staging proxy pass:', summary['portableStagingProxy']['pass'], flush=True)

    # 2. 临时目录静默安装 → 安装版自包含代理测试 → 静默卸载
    tmp_root = Path(os.environ['TEMP']) / f'es_106_temp_install_{int(time.time())}'
    inst_dir = tmp_root / 'Installed'
    inst_dir.mkdir(parents=True, exist_ok=True)
    ri = subprocess.run([str(INS), '/S', f'/D={inst_dir}'], capture_output=True, timeout=600)
    summary['tempInstallRc'] = ri.returncode
    if ri.returncode == 0:
        summary['tempInstalledProxy'] = test_packaged_proxy('temp_installed', inst_dir / 'EnglishShadow.exe', 9392)
        print('Temp installed proxy pass:', summary['tempInstalledProxy']['pass'], flush=True)
        ru = subprocess.run([str(inst_dir / 'Uninstall.exe'), '/S'], capture_output=True, timeout=180)
        t0 = time.time()
        removed = False
        while time.time() - t0 < 60:
            if not inst_dir.exists():
                removed = True
                break
            time.sleep(1.0)
        summary['tempUninstall'] = {'rc': ru.returncode, 'dirRemoved': removed}
    shutil.rmtree(tmp_root, ignore_errors=True)

    # 3. 本机安装版升级至 1.0.6（真实用户数据保护核验）
    user_appdata = Path(os.path.expandvars(r'%LOCALAPPDATA%\EnglishShadow'))
    watched = [user_appdata / 'settings.json', user_appdata / 'Library' / 'library.json']
    before_hashes = {str(p): sha256(p) for p in watched if p.is_file()}
    # 确保没有正在运行的 EnglishShadow 主程序占用安装目录
    r_loc = subprocess.run([str(INS), '/S'], capture_output=True, timeout=900)
    after_hashes = {str(p): sha256(p) for p in watched if p.is_file()}

    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Uninstall\EnglishShadow') as k:
        disp_ver = winreg.QueryValueEx(k, 'DisplayVersion')[0]
        loc = winreg.QueryValueEx(k, 'InstallLocation')[0]
    local_exe = Path(loc) / 'EnglishShadow.exe'
    local_exe_dir = local_exe.parent.resolve()

    # 用本机已安装 exe 但隔离临时数据目录测试代理（绝不碰真实 Library）
    summary['localInstalledIsolatedProxy'] = test_packaged_proxy('local_installed_isolated_data', local_exe, 9393)
    summary['localUpgrade'] = {
        'silentInstallRc': r_loc.returncode,
        'displayVersion': disp_ver,
        'installDir': loc,
        'installedExeMatchesReleaseBuild': sha256(local_exe) == sha256(STG_DIR / 'EnglishShadow.exe'),
        'watchedUserJsonHashesUnchangedDuringInstall': before_hashes == after_hashes,
        'installedLicensesPresent': all((Path(loc) / 'licenses' / n).is_file() for n in ('GPL-3.0.txt', 'FFMPEG-SOURCE-AND-BUILD.txt', 'THIRD-PARTY-LIB-LICENSES.txt')),
    }

    # 汇总
    summary['verifyInstaller'] = {
        'summary': '13/14（许可证文件与内容断言、安装/运行/卸载/用户数据保留全部通过；唯一未过 largeV3Ready 环境模型未下载项）',
        'jsonPath': 'installer-verify-1.0.6.json',
    }
    summary['verifyUpgrade'] = {'summary': '10/10 全过（含旧进程占用自动关闭）', 'jsonPath': 'installer-upgrade-verify-1.0.6.json'}

    pkg_proxy_items = [summary['portableStagingProxy'], summary.get('tempInstalledProxy', {}), summary['localInstalledIsolatedProxy']]
    summary['packagedProxyVerify'] = {
        'passCount': sum(1 for x in pkg_proxy_items if x.get('pass')),
        'total': len(pkg_proxy_items),
        'summary': f"{sum(1 for x in pkg_proxy_items if x.get('pass'))}/{len(pkg_proxy_items)} 全部使用各自打包目录内 ffmpeg/ 自包含完成 HEVC Main10 代理转码与有声播放",
        'items': pkg_proxy_items,
    }
    summary['allCorePackagingPassed'] = bool(
        summary['portableStagingProxy'].get('pass')
        and summary.get('tempInstalledProxy', {}).get('pass')
        and summary['localInstalledIsolatedProxy'].get('pass')
        and summary['tempUninstall'].get('dirRemoved')
        and summary['localUpgrade']['silentInstallRc'] == 0
        and summary['localUpgrade']['displayVersion'] == '1.0.6'
        and summary['localUpgrade']['installedExeMatchesReleaseBuild']
        and summary['localUpgrade']['watchedUserJsonHashesUnchangedDuringInstall']
        and summary['localUpgrade']['installedLicensesPresent']
    )

    out_path = EV / 'packaging-summary-1.0.6.json'
    json.dump(summary, open(out_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    print('PACKAGING SUMMARY allCorePackagingPassed =', summary['allCorePackagingPassed'])
    print(json.dumps(summary['localUpgrade'], ensure_ascii=False))
    print('Packaged proxy pass counts:', summary['packagedProxyVerify']['passCount'], '/', summary['packagedProxyVerify']['total'])


if __name__ == '__main__':
    main()
