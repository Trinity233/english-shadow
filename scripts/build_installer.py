#!/usr/bin/env python3
"""使用 NSIS 3.10 编译 English Shadow 正式版 Windows 安装程序。

前置：先执行 scripts/build-release-msvc.bat 与
      python scripts/build_portable_package.py --package --reuse-runtime
      （需要 .build-portable/staging/EnglishShadow 完整目录）。
      NSIS 3.10 便携工具链（.toolchain/nsis/nsis-3.10/Bin/makensis.exe）可从
      https://sourceforge.net/projects/nsis/files/NSIS%203/3.10/nsis-3.10.zip/download 获取并解压。

输出：dist-release/EnglishShadow-Setup-<VERSION>-win64.exe
证据：docs/stage7-evidence/installer-package-info.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

WORKSPACE = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
APP_ROOT = os.path.join(WORKSPACE, 'english-shadow')
STAGE_DIR = os.path.join(WORKSPACE, '.build-portable', 'staging', 'EnglishShadow')
DIST_DIR = os.path.join(WORKSPACE, 'dist-release')
MAKENSIS = os.path.join(WORKSPACE, '.toolchain', 'nsis', 'nsis-3.10', 'Bin', 'makensis.exe')
NSI = os.path.join(APP_ROOT, 'scripts', 'installer', 'EnglishShadow.nsi')
EVIDENCE = os.path.join(APP_ROOT, 'docs', 'stage7-evidence', 'installer-package-info.json')
DEFAULT_VERSION = '1.1.1'


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--version', default=DEFAULT_VERSION)
    args = ap.parse_args()
    for p in (MAKENSIS, NSI, os.path.join(STAGE_DIR, 'EnglishShadow.exe')):
        if not os.path.isfile(p):
            raise FileNotFoundError(f'缺少必要文件：{p}')

    os.makedirs(DIST_DIR, exist_ok=True)
    out = os.path.join(DIST_DIR, f'EnglishShadow-Setup-{args.version}-win64.exe')
    if os.path.exists(out):
        os.remove(out)

    cmd = [
        MAKENSIS,
        f'/DSTAGE_DIR={STAGE_DIR}',
        f'/DOUTFILE={out}',
        f'/DAPPVERSION={args.version}',
        NSI,
    ]
    t0 = time.time()
    print('Running makensis:', ' '.join(cmd), flush=True)
    res = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace')
    print((res.stdout or '')[-4000:])
    if res.returncode != 0:
        print('makensis STDERR:', (res.stderr or '')[-3000:], file=sys.stderr)
        raise RuntimeError(f'NSIS 编译失败 exit={res.returncode}')
    if not os.path.isfile(out):
        raise RuntimeError('NSIS 返回 0 但未生成安装包')

    info = {
        'product': 'English Shadow',
        'version': args.version,
        'installerPath': out,
        'installerSizeBytes': os.path.getsize(out),
        'installerSizeMB': round(os.path.getsize(out) / (1024 * 1024), 2),
        'installerSha256': sha256_file(out),
        'compileSeconds': round(time.time() - t0, 1),
        'installMode': '单用户安装（$LOCALAPPDATA\\Programs\\EnglishShadow，无需管理员权限/UAC）',
        'shortcuts': ['桌面 English Shadow.lnk', '开始菜单 English Shadow.lnk', '开始菜单 卸载 English Shadow.lnk'],
        'uninstallEntry': 'HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\EnglishShadow',
        'bundledResources': ['EnglishShadow.exe (release + custom-protocol)', 'ffmpeg/ (ffmpeg.exe, ffprobe.exe)', 'ai/ (脚本 + runtime-python 自包含运行时)', 'README / THIRD_PARTY_NOTICES'],
        'preservedOnUninstall': '%LOCALAPPDATA%\\EnglishShadow（资料库、模型、设置、日志与回收站记录）',
    }
    os.makedirs(os.path.dirname(EVIDENCE), exist_ok=True)
    with open(EVIDENCE, 'w', encoding='utf-8') as f:
        json.dump(info, f, ensure_ascii=False, indent=2)
    print('INSTALLER_OK', json.dumps(info, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
