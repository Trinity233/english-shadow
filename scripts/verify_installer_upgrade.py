#!/usr/bin/env python3
"""NSIS 安装程序「覆盖升级」专项实测。

验证点：
1. 静默安装到隔离目录，安装日志与文件齐全；
2. 预置旧版残留文件，覆盖安装后残留被清除；
3. 启动已安装程序与 sidecar 子进程制造真实文件占用，再次覆盖安装可自动关闭旧版进程且无半覆盖；
4. 卸载后用户数据（隔离 LOCALAPPDATA 内的 Library/models/settings）完整保留；
5. 全过程的 installer.log 行归档到 docs/stage7-evidence/installer-upgrade-verify.json。

用法：python scripts/verify_installer_upgrade.py --installer <path> [--version 1.0.2]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

import psutil

WORKSPACE = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
APP_ROOT = os.path.join(WORKSPACE, 'english-shadow')
EVIDENCE = os.path.join(APP_ROOT, 'docs', 'stage7-evidence', 'installer-upgrade-verify.json')


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def log_lines(version: str) -> list[str]:
    # NSIS 安装器以当前用户的 %LOCALAPPDATA% 写版本化日志（不读进程 LOCALAPPDATA 覆写）
    real_appdata = os.path.expandvars(r'%LOCALAPPDATA%\EnglishShadow\logs')
    path = os.path.join(real_appdata, f'installer-{version}.log')
    if not os.path.isfile(path):
        return []
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        return [l.strip() for l in f if l.strip()]


def kill_test_tree(root_dir: str) -> None:
    for p in psutil.process_iter(['pid', 'name', 'exe', 'cmdline']):
        try:
            exe = str(p.info.get('exe') or '')
            cmd = ' '.join(p.info.get('cmdline') or [])
            if root_dir.lower() in (exe + ' ' + cmd).lower():
                for ch in p.children(recursive=True):
                    try:
                        ch.kill()
                    except Exception:
                        pass
                p.kill()
        except Exception:
            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--installer', required=True)
    ap.add_argument('--version', default='1.0.2')
    ap.add_argument('--cdp-port', type=int, default=9349)
    args = ap.parse_args()
    if not os.path.isfile(args.installer):
        raise FileNotFoundError(args.installer)

    root = os.path.join(os.environ['TEMP'], 'es_installer_upgrade_verify')
    shutil.rmtree(root, ignore_errors=True)
    isolated_appdata = os.path.join(root, 'LocalAppData')
    install_dir = os.path.join(root, 'Installed')
    os.makedirs(os.path.join(isolated_appdata, 'EnglishShadow', 'Library'), exist_ok=True)
    os.makedirs(os.path.join(isolated_appdata, 'EnglishShadow', 'models'), exist_ok=True)
    os.makedirs(install_dir, exist_ok=True)
    # 预置用户数据，验证升级/卸载均不触碰
    user_marker = os.path.join(isolated_appdata, 'EnglishShadow', 'Library', 'library.json')
    with open(user_marker, 'w', encoding='utf-8') as f:
        f.write('{"entries": []}')
    user_hash_before = sha256(user_marker)

    env = dict(os.environ)
    env['LOCALAPPDATA'] = isolated_appdata
    env['WEBVIEW2_USER_DATA_FOLDER'] = os.path.join(root, 'WebView2UDF')
    for k in ('ES_AI_DIR', 'ES_FFMPEG_DIR', 'PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV'):
        env.pop(k, None)

    results: list[dict] = []

    def check(name: str, ok: bool, detail: str = '') -> None:
        results.append({'name': name, 'ok': bool(ok), 'detail': detail})
        print(('[PASS] ' if ok else '[FAIL] ') + name + (' | ' + detail if detail else ''), flush=True)

    log_baseline = len(log_lines(args.version))
    def delta_lines() -> list[str]:
        return log_lines(args.version)[log_baseline:]

    app_exe = os.path.join(install_dir, 'EnglishShadow.exe')
    proc = None
    try:
        # 1) 首次静默安装
        r1 = subprocess.run([args.installer, '/S', f'/D={install_dir}'], env=env, capture_output=True, timeout=900)
        check('U1 首次静默安装成功', r1.returncode == 0 and os.path.isfile(app_exe), f'rc={r1.returncode}')
        first_exe_hash = sha256(app_exe) if os.path.isfile(app_exe) else ''
        check('U2 安装日志完整记录版本与路径',
              any(f'install start version={args.version}' in l and 'mode=silent' in l for l in delta_lines())
              and any('install done' in l for l in delta_lines()),
              '; '.join(delta_lines()[-4:]))

        # 2) 预置旧版程序子目录残留文件 + 根目录未知文件 + 修改用户配置标记
        legacy_root = os.path.join(install_dir, 'legacy_user_file.dat')
        legacy_ai = os.path.join(install_dir, 'ai', '_obsolete_old_version.py')
        legacy_ffmpeg = os.path.join(install_dir, 'ffmpeg', '_obsolete_tool.exe')
        with open(legacy_root, 'wb') as f:
            f.write(b'user file')
        with open(legacy_ai, 'wb') as f:
            f.write(b'legacy')
        with open(legacy_ffmpeg, 'wb') as f:
            f.write(b'legacy')
        with open(user_marker, 'w', encoding='utf-8') as f:
            f.write('{"entries": ["user_edit_marker"]}')
        user_hash_pre_upgrade = sha256(user_marker)

        r2 = subprocess.run([args.installer, '/S', f'/D={install_dir}'], env=env, capture_output=True, timeout=900)
        check('U3 覆盖升级成功（无旧版运行）', r2.returncode == 0, f'rc={r2.returncode}')
        check('U4 旧版程序子目录残留已清理且不误删根目录未知文件',
              not os.path.exists(legacy_ai) and not os.path.exists(legacy_ffmpeg) and os.path.isfile(legacy_root),
              f'legacyAi={os.path.exists(legacy_ai)} legacyFfmpeg={os.path.exists(legacy_ffmpeg)} unknownRootPreserved={os.path.isfile(legacy_root)}')
        check('U5 用户数据未被覆盖', sha256(user_marker) == user_hash_pre_upgrade)
        libmpv_after = os.path.join(install_dir, 'libmpv-2.dll')
        expected_libmpv_sha = '94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4'
        check('U5b 覆盖升级后官方 LGPL libmpv-2.dll 与许可证文件完整就位',
              os.path.isfile(libmpv_after) and sha256(libmpv_after) == expected_libmpv_sha
              and os.path.isfile(os.path.join(install_dir, 'licenses', 'LGPL-3.0.txt')),
              f'dllSha={sha256(libmpv_after) if os.path.isfile(libmpv_after) else None}')

        # 3) 启动已安装程序 + sidecar，制造真实运行中文件占用
        run_env = dict(env)
        run_env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
            f'--disable-gpu --no-sandbox --remote-debugging-port={args.cdp_port} --remote-allow-origins=*'
        )
        proc = subprocess.Popen([app_exe, '--webview-safe-mode'], cwd=root, env=run_env)
        cdp_ready = False
        try:
            sys.path.insert(0, os.path.join(APP_ROOT, 'scripts'))
            from es_e2e_lib import CdpSession
            cdp = CdpSession(port=args.cdp_port, timeout=45)
            cdp_ready = cdp.wait_until("typeof window.__esLibmpvDiagnostics === 'function' && !!document.querySelector('.app-shell')", timeout=40)
            cdp.close()
        except Exception as e:
            print('app cdp wait note:', type(e).__name__, e, flush=True)

        time.sleep(2.0)
        alive_before = []
        for p in psutil.process_iter(['pid', 'name', 'exe', 'cmdline']):
            try:
                blob = str(p.info.get('exe') or '') + ' ' + ' '.join(p.info.get('cmdline') or [])
                if install_dir.lower() in blob.lower():
                    alive_before.append((p.pid, p.info.get('name')))
            except Exception:
                pass
        names_before = [n for _, n in alive_before]
        check('U6 升级前已安装主程序与 sidecar 子进程真实运行',
              any('englishshadow' in (n or '').lower() for n in names_before)
              and any('python' in (n or '').lower() for n in names_before),
              f'cdpReady={cdp_ready} processes={alive_before[:6]}')

        # 4) 进程占用状态下再次覆盖安装：安装器应自动关闭旧版并完成覆盖
        t0 = time.time()
        r3 = subprocess.run([args.installer, '/S', f'/D={install_dir}'], env=env, capture_output=True, timeout=900)
        elapsed = round(time.time() - t0, 1)
        alive_after = []
        for p in psutil.process_iter(['pid', 'name', 'exe', 'cmdline']):
            try:
                blob = str(p.info.get('exe') or '') + ' ' + ' '.join(p.info.get('cmdline') or [])
                if install_dir.lower() in blob.lower():
                    alive_after.append((p.pid, p.info.get('name')))
            except Exception:
                pass
        lines = delta_lines()
        check('U7 进程占用下自动关闭旧版并覆盖成功',
              r3.returncode == 0 and not alive_after and sha256(app_exe) == first_exe_hash,
              f'rc={r3.returncode} elapsed={elapsed}s aliveAfter={alive_after} exeHashMatch={sha256(app_exe) == first_exe_hash}')
        check('U8 安装日志确认精确关闭方式与原因',
              any('old processes closed method=path-exact' in l for l in lines)
              and any('install done' in l for l in lines),
              '; '.join(lines[-6:]))

        # 5) 卸载并确认用户数据保留
        uninstaller = os.path.join(install_dir, 'Uninstall.exe')
        r4 = subprocess.run([uninstaller, '/S'], env=env, capture_output=True, timeout=300)
        t_wait = time.time()
        while os.path.exists(install_dir) and time.time() - t_wait < 90:
            time.sleep(0.5)
        check('U9 卸载干净且用户数据保留',
              r4.returncode == 0 and not os.path.exists(install_dir)
              and sha256(user_marker) == user_hash_pre_upgrade,
              f'rc={r4.returncode} installDirRemoved={not os.path.exists(install_dir)} userDataIntact={sha256(user_marker) == user_hash_pre_upgrade}')
        time.sleep(1.5)
        check('U10 卸载日志已记录', any('uninstall done' in l for l in delta_lines()),
              '; '.join(delta_lines()[-3:]))
    finally:
        kill_test_tree(install_dir)
        kill_test_tree(root)
        if proc is not None:
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
        shutil.rmtree(root, ignore_errors=True)

    passed = sum(1 for r in results if r['ok'])
    report = {
        'installer': args.installer,
        'version': args.version,
        'installerSha256': sha256(args.installer),
        'passed': passed,
        'total': len(results),
        'allPassed': passed == len(results),
        'results': results,
        'installerLogTail': delta_lines()[-30:],
    }
    os.makedirs(os.path.dirname(EVIDENCE), exist_ok=True)
    with open(EVIDENCE, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print('UPGRADE_VERIFY:', passed, '/', len(results), 'allPassed=', report['allPassed'], flush=True)
    return 0 if report['allPassed'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
