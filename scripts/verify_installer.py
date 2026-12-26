#!/usr/bin/env python3
"""正式版 NSIS 安装包全链路实测：静默安装 -> 干净环境启动 -> 资源自包含核查 -> 静默卸载。

证据输出：docs/stage7-evidence/installer-verify.json
注意：所有测试写入临时安装目录，测试后卸载并恢复用户 JSON 备份；用户资料库与模型不被删除。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import winreg

APP_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
WORKSPACE = os.path.abspath(os.path.join(APP_ROOT, '..'))
sys.path.insert(0, os.path.join(APP_ROOT, 'scripts'))
from es_e2e_lib import CdpSession, find_app_hwnd, user32  # noqa: E402

INSTALLER = None  # 在 main 中按 --version / --installer 解析
APPDATA = os.path.expandvars(r'%LOCALAPPDATA%\EnglishShadow')
DESKTOP_LNK = os.path.join(os.path.expandvars(r'%USERPROFILE%'), 'Desktop', 'English Shadow.lnk')
START_LNK = os.path.join(
    os.path.expandvars(r'%APPDATA%'), 'Microsoft', 'Windows', 'Start Menu',
    'Programs', 'English Shadow', 'English Shadow.lnk'
)
UNINST_LNK = os.path.join(os.path.dirname(START_LNK), '卸载 English Shadow.lnk')
UNINST_KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\EnglishShadow'
EVIDENCE = os.path.join(APP_ROOT, 'docs', 'stage7-evidence', 'installer-verify.json')


def reg_uninstall_entry() -> dict:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINST_KEY) as k:
            out = {}
            for name in ('DisplayName', 'DisplayVersion', 'UninstallString', 'InstallLocation', 'EstimatedSize'):
                try:
                    out[name] = winreg.QueryValueEx(k, name)[0]
                except OSError:
                    pass
            return out
    except OSError:
        return {}


def main() -> int:
    global INSTALLER
    ap = argparse.ArgumentParser()
    ap.add_argument('--version', default='1.0.1')
    ap.add_argument('--installer', default=None)
    args = ap.parse_args()
    INSTALLER = args.installer or os.path.join(WORKSPACE, 'dist-release', f'EnglishShadow-Setup-{args.version}-win64.exe')
    if not os.path.isfile(INSTALLER):
        raise FileNotFoundError(INSTALLER)
    tmp_root = os.path.join(os.environ['TEMP'], 'es_installer_verify')
    shutil.rmtree(tmp_root, ignore_errors=True)
    install_dir = os.path.join(tmp_root, 'EnglishShadowInstalled')
    os.makedirs(install_dir, exist_ok=True)

    backup = os.path.join(tmp_root, 'json_backup')
    os.makedirs(backup, exist_ok=True)
    bfiles = {
        'settings.json': os.path.join(APPDATA, 'settings.json'),
        'layout.json': os.path.join(APPDATA, 'layout.json'),
        'library.json': os.path.join(APPDATA, 'Library', 'library.json'),
        'project.json': os.path.join(APPDATA, 'Library', 'Video_004', 'project.json'),
    }
    for k, p in bfiles.items():
        if os.path.exists(p):
            shutil.copy2(p, os.path.join(backup, k))

    result = {}
    pre_uninst = reg_uninstall_entry()
    # 清理可能存在的旧快捷方式与卸载注册项，确保本次安装真实创建
    for lnk in (DESKTOP_LNK, START_LNK, UNINST_LNK):
        if os.path.isfile(lnk):
            os.remove(lnk)
    if pre_uninst:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINST_KEY)
        except OSError:
            pass

    try:
        r = subprocess.run([INSTALLER, '/S', f'/D={install_dir}'], capture_output=True, timeout=600)
        print('silent install rc =', r.returncode)
        if r.returncode != 0:
            raise RuntimeError(f'静默安装失败 rc={r.returncode}: {r.stderr.decode(errors="replace")[-1000:]}')

        exe = os.path.join(install_dir, 'EnglishShadow.exe')
        py = os.path.join(install_dir, 'ai', 'runtime-python', 'python.exe')
        ffprobe = os.path.join(install_dir, 'ffmpeg', 'ffprobe.exe')
        sidecar_py = os.path.join(install_dir, 'ai', 'sidecar.py')
        uninstaller = os.path.join(install_dir, 'Uninstall.exe')
        post_uninst = reg_uninstall_entry()
        result.update({
            'installDir': install_dir,
            'files': {k: os.path.isfile(v) for k, v in {
                'exe': exe, 'python': py, 'ffprobe': ffprobe,
                'sidecarPy': sidecar_py, 'uninstaller': uninstaller,
                'ffmpegExe': os.path.join(install_dir, 'ffmpeg', 'ffmpeg.exe'),
                'thirdPartyNotices': os.path.join(install_dir, 'THIRD_PARTY_NOTICES.md'),
                'gpl3LicenseText': os.path.join(install_dir, 'licenses', 'GPL-3.0.txt'),
                'ffmpegSourceBuildInfo': os.path.join(install_dir, 'licenses', 'FFMPEG-SOURCE-AND-BUILD.txt'),
                'libmpvDll': os.path.join(install_dir, 'libmpv-2.dll'),
                'lgpl3LicenseText': os.path.join(install_dir, 'licenses', 'LGPL-3.0.txt'),
                'lgpl21LicenseText': os.path.join(install_dir, 'licenses', 'LGPL-2.1.txt'),
                'libmpvSourceInfo': os.path.join(install_dir, 'licenses', 'LIBMPV-SOURCE-AND-LICENSE.txt'),
            }.items()},
            'licenseContentChecks': {
                'gpl3FullTextPresent': os.path.isfile(os.path.join(install_dir, 'licenses', 'GPL-3.0.txt'))
                and os.path.getsize(os.path.join(install_dir, 'licenses', 'GPL-3.0.txt')) > 30000,
                'bothCommitsInSourceInfo': all(c in open(os.path.join(install_dir, 'licenses', 'FFMPEG-SOURCE-AND-BUILD.txt'), encoding='utf-8').read()
                                               for c in ('f22fcd4483fca8dda10e035906b8f8bc60f8b69c', '22960783978d9e0b6d4a4ed21f503bd24662aa7e'))
                if os.path.isfile(os.path.join(install_dir, 'licenses', 'FFMPEG-SOURCE-AND-BUILD.txt')) else False,
                'lgpl3FullTextPresent': os.path.isfile(os.path.join(install_dir, 'licenses', 'LGPL-3.0.txt'))
                and os.path.getsize(os.path.join(install_dir, 'licenses', 'LGPL-3.0.txt')) == 7652,
                'lgpl21FullTextPresent': os.path.isfile(os.path.join(install_dir, 'licenses', 'LGPL-2.1.txt'))
                and os.path.getsize(os.path.join(install_dir, 'licenses', 'LGPL-2.1.txt')) == 26410,
            },
            'shortcuts': {
                'desktop': os.path.isfile(DESKTOP_LNK),
                'startMenu': os.path.isfile(START_LNK),
                'uninstallShortcut': os.path.isfile(UNINST_LNK),
            },
            'uninstallRegistry': post_uninst,
        })

        # 干净隔离 LOCALAPPDATA 启动已安装 exe（不读/写用户真实资料库；清除开发环境变量）
        env = dict(os.environ)
        for k in ('ES_AI_DIR', 'ES_FFMPEG_DIR', 'PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV', 'ES_LIBMPV_DLL'):
            env.pop(k, None)
        iso_appdata = os.path.join(tmp_root, 'isolated_appdata')
        os.makedirs(iso_appdata, exist_ok=True)
        env['LOCALAPPDATA'] = iso_appdata
        env['WEBVIEW2_USER_DATA_FOLDER'] = os.path.join(tmp_root, 'isolated_udf')
        env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
            '--no-sandbox --disable-background-networking --remote-debugging-port=9338 --remote-allow-origins=*'
        )
        log_path = os.path.join(iso_appdata, 'EnglishShadow', 'logs', 'app.log')
        p = subprocess.Popen([exe], cwd=os.environ['TEMP'], env=env)
        try:
            cdp = CdpSession(port=9338, timeout=45)
            ok_dom = cdp.wait_until("typeof window.__esLibmpvDiagnostics === 'function' && !!document.querySelector('.app-shell')", timeout=35)
            time.sleep(2.0)
            href = cdp.eval('location.href')
            mpv_init = cdp.eval("window.__TAURI_INTERNALS__.invoke('mpv_init', {}).then(v => ({ok:true,v}), e => ({ok:false,e:String(e)}))", await_promise=True)
            mpv_v = (mpv_init or {}).get('v') or {}
            status = cdp.eval("window.__TAURI_INTERNALS__.invoke('ai_runtime_status')", await_promise=True)
            models = cdp.eval("window.__TAURI_INTERNALS__.invoke('list_ai_models')", await_promise=True)
            new_log = open(log_path, 'rb').read().decode('utf-8', errors='ignore') if os.path.isfile(log_path) else ''
            sidecar_line = next((l for l in new_log.splitlines() if 'sidecar started python=' in l), '')
            init_line = next((l for l in new_log.splitlines() if 'init ok' in l and 'ffprobe=' in l), '')
            norm_install = os.path.normcase(install_dir).lower()
            result['app'] = {
                'domOk': ok_dom,
                'pageHref': href,
                'libmpvInitOk': bool(mpv_init and mpv_init.get('ok') and mpv_v.get('mpvVersion')),
                'libmpvDllPath': mpv_v.get('dllPath'),
                'libmpvDllFromInstallDir': norm_install in str(mpv_v.get('dllPath') or '').lower(),
                'sidecarLogLine': sidecar_line,
                'initLogLine': init_line,
                'pythonInsideInstallDir': norm_install in str(status.get('pythonPath') or '').lower(),
                'ffprobeInsideInstallDir': norm_install in init_line.lower(),
                'sidecarRunning': bool(status.get('sidecarRunning') or status.get('sidecar_running')),
                'models': [(m.get('id'), m.get('downloaded')) for m in (models or [])] if isinstance(models, list) else models,
                'largeV3Ready': any(
                    m.get('id') == 'large-v3' and m.get('downloaded') for m in (models or [])
                ) if isinstance(models, list) else False,
            }
        finally:
            cdp.close()
            import psutil
            try:
                root = psutil.Process(p.pid)
                children = root.children(recursive=True)
                for child in children:
                    try:
                        child.kill()
                    except Exception:
                        pass
                root.kill()
                psutil.wait_procs([root] + children, timeout=10)
            except Exception:
                pass
            time.sleep(2)
        # 卸载前确保该安装目录派生的应用与 Python sidecar 全部退出，避免文件占用导致 RMDir 失败
        import psutil
        t_kill = time.time()
        while time.time() - t_kill < 15:
            alive = []
            for proc in psutil.process_iter(['pid', 'name', 'cmdline', 'exe']):
                try:
                    exe_p = str(proc.info.get('exe') or '')
                    cmd = ' '.join(proc.info.get('cmdline') or [])
                    in_install = os.path.normcase(install_dir).lower() in (exe_p + ' ' + cmd).lower()
                    proc_name = (proc.info.get('name') or '').lower()
                    if in_install and (
                        proc_name == 'englishshadow.exe'
                        or os.path.basename(exe_p).lower() == 'englishshadow.exe'
                        or 'python' in proc_name
                    ):
                        alive.append(proc)
                except Exception:
                    continue
            if not alive:
                break
            print('terminating installed processes:', [(p.pid, p.name(), (p.info.get('exe') or '')[:90]) for p in alive], flush=True)
            for proc in alive:
                try:
                    proc.kill()
                except Exception:
                    pass
            time.sleep(0.5)
        print('installed processes remaining at uninstall:', [
            (p.pid, p.name()) for p in psutil.process_iter(['pid', 'name', 'cmdline', 'exe'])
            if os.path.normcase(install_dir).lower() in (
                str(p.info.get('exe') or '') + ' ' + ' '.join(p.info.get('cmdline') or [])
            ).lower()
        ], flush=True)
        # 等待系统即时防护/文件句柄释放后再卸载
        time.sleep(3)

        # 静默卸载
        u = subprocess.run([uninstaller, '/S'], capture_output=True, timeout=300)
        print('silent uninstall rc =', u.returncode)
        # NSIS 卸载程序会把自身复制到临时目录后自删除并逐个删除 3000+ Python 运行时文件，
        # 等待最多 90 秒直到安装目录彻底清空
        t_wait = time.time()
        while os.path.exists(install_dir) and time.time() - t_wait < 90:
            time.sleep(0.5)
        leftover = []
        if os.path.isdir(install_dir):
            for root, dirs, files in os.walk(install_dir):
                for fn in files:
                    leftover.append(os.path.relpath(os.path.join(root, fn), install_dir))
        result['afterUninstall'] = {
            'rc': u.returncode,
            'installDirRemoved': not os.path.exists(install_dir),
            'leftover': leftover[:20],
            'desktopShortcutRemoved': not os.path.isfile(DESKTOP_LNK),
            'startMenuShortcutRemoved': not os.path.isfile(START_LNK),
            'uninstallRegistryRemoved': not reg_uninstall_entry(),
            'userDataPreserved': os.path.isdir(os.path.join(APPDATA, 'Library'))
            and os.path.isfile(os.path.join(APPDATA, 'Library', 'library.json')),
        }

        # 恢复用户 JSON 备份（防止安装验证期间应用写入）
        for k, dst in bfiles.items():
            src = os.path.join(backup, k)
            if os.path.exists(src):
                shutil.copy2(src, dst)

        checks = [
            all(result['files'].values()) and all(result.get('licenseContentChecks', {}).values()),
            all(result['shortcuts'].values()),
            bool(post_uninst.get('UninstallString')),
            result['app']['domOk'],
            result['app']['pageHref'] == 'http://tauri.localhost/',
            result['app']['pythonInsideInstallDir'],
            result['app']['ffprobeInsideInstallDir'],
            result['app']['sidecarRunning'],
            result['app'].get('libmpvInitOk'),
            result['app'].get('libmpvDllFromInstallDir'),
            result['afterUninstall']['installDirRemoved'],
            result['afterUninstall']['desktopShortcutRemoved'],
            result['afterUninstall']['startMenuShortcutRemoved'],
            result['afterUninstall']['uninstallRegistryRemoved'],
            result['afterUninstall']['userDataPreserved'],
        ]
        result['passed'] = all(checks)
        with open(EVIDENCE, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print('INSTALLER_VERIFY:', json.dumps({k: v for k, v in result.items() if k != 'app'}, ensure_ascii=False))
        print('APP:', json.dumps(result['app'], ensure_ascii=False))
        print('CHECKS:', sum(checks), '/', len(checks), 'PASSED =', result['passed'])
        return 0 if result['passed'] else 2
    finally:
        subprocess.run(['taskkill', '/F', '/IM', 'EnglishShadow.exe', '/T'], capture_output=True)
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == '__main__':
    raise SystemExit(main())
