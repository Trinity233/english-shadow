#!/usr/bin/env python3
"""
English Shadow 阶段 7 自包含便携运行包组装与实测脚本。

组成：release 桌面 exe（已内嵌前端）+ FFmpeg/FFprobe + AI Python 脚本 + 自包含 Python 运行时
（基础 Python 标准库/DLLs/解释器 DLL + venv 的 site-packages，重写路径布局、无外部绝对路径 pyvenv.cfg）。

用法：
  python scripts/build_portable_package.py --prepare-runtime-only   # 先单独构建并验证 Python 运行时
  python scripts/build_portable_package.py --package                # 组装完整便携目录 + zip
  python scripts/build_portable_package.py --verify-app             # 从干净 cwd 与无环境变量覆盖下启动便携 exe 实测
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile

WORKSPACE = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
APP_ROOT = os.path.join(WORKSPACE, 'english-shadow')
BUILD_ROOT = os.path.join(WORKSPACE, '.build-portable')
PKG_PARENT = os.path.join(BUILD_ROOT, 'staging')
PKG_DIR = os.path.join(PKG_PARENT, 'EnglishShadow')
RUNTIME_DIR = os.path.join(PKG_DIR, 'ai', 'runtime-python')
DIST_DIR = os.path.join(WORKSPACE, 'dist-portable')
FF_DIR = os.path.join(WORKSPACE, '.toolchain', 'ffmpeg')


def read_base_python_home() -> str:
    cfg = os.path.join(APP_ROOT, 'ai', 'venv', 'pyvenv.cfg')
    for line in open(cfg, encoding='utf-8').read().splitlines():
        if line.startswith('home'):
            return line.split('=', 1)[1].strip()
    raise RuntimeError('pyvenv.cfg 未找到 home 字段')


def ignore_stdlib(dirname: str, names: list[str]) -> set[str]:
    # 标准库目录跳过 site-packages（随后由 venv 的 site-packages 提供）和字节码缓存
    if os.path.basename(dirname.rstrip(os.sep)) == 'Lib':
        return {n for n in names if n == 'site-packages' or n == '__pycache__'}
    return {n for n in names if n == '__pycache__' or n.endswith('.pyc')}


def ignore_site(dirname: str, names: list[str]) -> set[str]:
    return {n for n in names if n == '__pycache__' or n.endswith('.pyc')}


def build_runtime() -> None:
    home = read_base_python_home()
    print('Base Python home:', home)
    assert os.path.isfile(os.path.join(home, 'python.exe')), 'base python.exe 缺失'
    assert os.path.isdir(os.path.join(home, 'Lib')), 'base Lib 缺失'
    assert os.path.isdir(os.path.join(home, 'DLLs')), 'base DLLs 缺失'

    os.makedirs(os.path.join(PKG_DIR, 'ai'), exist_ok=True)
    if os.path.isdir(RUNTIME_DIR):
        shutil.rmtree(RUNTIME_DIR)
    os.makedirs(RUNTIME_DIR, exist_ok=True)

    t0 = time.time()
    # 1) 根目录解释器与 DLL（含 VC 运行库 DLL）
    for fn in os.listdir(home):
        src = os.path.join(home, fn)
        if os.path.isfile(src) and (fn.endswith('.exe') or fn.endswith('.dll') or fn.lower().startswith('license')):
            shutil.copy2(src, os.path.join(RUNTIME_DIR, fn))

    # 2) DLLs 目录（_ssl/_ctypes 等扩展模块）与标准库 Lib（排除 site-packages 与 pyc）
    shutil.copytree(os.path.join(home, 'DLLs'), os.path.join(RUNTIME_DIR, 'DLLs'), ignore=ignore_stdlib, dirs_exist_ok=True)
    shutil.copytree(os.path.join(home, 'Lib'), os.path.join(RUNTIME_DIR, 'Lib'), ignore=ignore_stdlib, dirs_exist_ok=True)

    # 3) 叠加 ai/venv 的 site-packages（第三方依赖编译扩展与纯 Python 包）
    venv_sp = os.path.join(APP_ROOT, 'ai', 'venv', 'Lib', 'site-packages')
    assert os.path.isdir(venv_sp), 'venv site-packages 不存在'
    shutil.copytree(venv_sp, os.path.join(RUNTIME_DIR, 'Lib', 'site-packages'), ignore=ignore_site, dirs_exist_ok=True)

    # 同步复制 AI 运行脚本到 <便携>/ai 根下，使隔离导入测试也覆盖真实 sidecar 入口
    dst_ai = os.path.join(PKG_DIR, 'ai')
    os.makedirs(dst_ai, exist_ok=True)
    for fn in os.listdir(os.path.join(APP_ROOT, 'ai')):
        if fn.startswith('test_') or not fn.endswith('.py'):
            continue
        shutil.copy2(os.path.join(APP_ROOT, 'ai', fn), os.path.join(dst_ai, fn))

    # 确保不存在 pyvenv.cfg（避免相对/绝对外部 home 绑定）
    for parent in (RUNTIME_DIR, os.path.dirname(RUNTIME_DIR), os.path.dirname(os.path.dirname(RUNTIME_DIR))):
        cfg = os.path.join(parent, 'pyvenv.cfg')
        if os.path.exists(cfg):
            os.remove(cfg)

    dt = time.time() - t0
    print(f'Runtime assembled in {dt:.1f}s at {RUNTIME_DIR}')

    # 隔离模式实测（清除 PYTHONHOME/PYTHONPATH/VIRTUAL_ENV，PATH 仅系统目录）
    clean_env = {
        'SystemRoot': os.environ.get('SystemRoot', r'C:\Windows'),
        'PATH': r'C:\Windows\System32',
        'TEMP': os.environ.get('TEMP', ''),
        'TMP': os.environ.get('TMP', ''),
        'USERPROFILE': os.environ.get('USERPROFILE', ''),
        'LOCALAPPDATA': os.path.join(os.environ.get('TEMP', ''), 'es_portable_isolated_localappdata'),
        'PYTHONDONTWRITEBYTECODE': '1',
    }
    os.makedirs(clean_env['LOCALAPPDATA'], exist_ok=True)
    py_exe = os.path.join(RUNTIME_DIR, 'python.exe')
    code = (
        "import sys; sys.path.insert(0, r'" + os.path.join(PKG_DIR, 'ai') + "'); "
        "import ssl, ctypes, sqlite3, encodings; "
        "import numpy, av, faster_whisper, onnxruntime; "
        "import sidecar; "
        "print('PORTABLE_RUNTIME_OK', sys.executable, sys.prefix, onnxruntime.get_available_providers())"
    )
    res = subprocess.run(
        [py_exe, '-I', '-B', '-c', code],
        cwd=os.environ.get('TEMP'),
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    print('isolated runtime stdout:', (res.stdout or '').strip())
    if res.returncode != 0:
        print('isolated runtime stderr:', (res.stderr or '')[-1500:])
        raise RuntimeError(f'便携 Python 隔离导入失败 exit={res.returncode}')
    print('Portable standalone Python runtime verification PASSED.')


def copy_runtime_files_and_ai() -> None:
    rel_exe = os.path.join(APP_ROOT, 'src-tauri', 'target', 'release', 'english-shadow.exe')
    if not os.path.isfile(rel_exe):
        raise FileNotFoundError('release exe 未生成：请先执行 scripts/build-release-msvc.bat')

    os.makedirs(PKG_DIR, exist_ok=True)
    shutil.copy2(rel_exe, os.path.join(PKG_DIR, 'EnglishShadow.exe'))

    # 官方 LGPL libmpv-2.dll：放 EnglishShadow.exe 同级，构建期固定 SHA-256 校验（防误打包 GPL 或损坏 DLL）；
    # 运行期不锁定哈希，遵循 LGPL 允许用户自行替换同名 DLL。
    libmpv_src = os.environ.get(
        'ES_LIBMPV_SRC',
        os.path.join(WORKSPACE, '.libmpv-runtime', 'official-lgpl-v0.42.0', 'libmpv-2.dll'),
    )
    expected_dll_sha = '94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4'
    if not os.path.isfile(libmpv_src):
        raise FileNotFoundError(f'缺少官方 LGPL libmpv-2.dll：{libmpv_src}')
    h_dll = hashlib.sha256()
    with open(libmpv_src, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h_dll.update(chunk)
    if h_dll.hexdigest().lower() != expected_dll_sha:
        raise RuntimeError(f'libmpv-2.dll SHA-256 不匹配官方 LGPL 固定值：{h_dll.hexdigest()} != {expected_dll_sha}（拒绝打包非核验 DLL）')
    shutil.copy2(libmpv_src, os.path.join(PKG_DIR, 'libmpv-2.dll'))
    for req_lic in ('LGPL-3.0.txt', 'LGPL-2.1.txt', 'LIBMPV-SOURCE-AND-LICENSE.txt'):
        p_lic = os.path.join(APP_ROOT, 'licenses', req_lic)
        if not os.path.isfile(p_lic):
            raise FileNotFoundError(f'缺少 libmpv 许可证文件：{p_lic}')

    # ffmpeg / ffprobe
    dst_ff = os.path.join(PKG_DIR, 'ffmpeg')
    os.makedirs(dst_ff, exist_ok=True)
    for name in ('ffmpeg.exe', 'ffprobe.exe'):
        src = os.path.join(FF_DIR, name)
        assert os.path.isfile(src), f'缺少 {src}'
        shutil.copy2(src, os.path.join(dst_ff, name))

    # ai 运行脚本（排除测试脚本与 __pycache__，保留 runtime-python 子目录）
    dst_ai = os.path.join(PKG_DIR, 'ai')
    os.makedirs(dst_ai, exist_ok=True)
    for fn in os.listdir(os.path.join(APP_ROOT, 'ai')):
        if fn.startswith('test_') or not fn.endswith('.py'):
            continue
        shutil.copy2(os.path.join(APP_ROOT, 'ai', fn), os.path.join(dst_ai, fn))
    req = os.path.join(APP_ROOT, 'ai', 'requirements.txt')
    if os.path.exists(req):
        shutil.copy2(req, os.path.join(dst_ai, 'requirements.txt'))

    # 随包内置的轻量第三方解析库（ai/vendor/pysubs2，MIT）及其许可证元数据
    src_vendor = os.path.join(APP_ROOT, 'ai', 'vendor')
    if os.path.isdir(src_vendor):
        dst_vendor = os.path.join(dst_ai, 'vendor')
        shutil.copytree(
            src_vendor,
            dst_vendor,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns('__pycache__', '*.pyc', 'bin'),
        )

    # 许可与使用说明
    for doc in ('THIRD_PARTY_NOTICES.md', 'README.md'):
        src = os.path.join(APP_ROOT, doc)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(PKG_DIR, doc))

    # GPL 合规材料与第三方许可证文本（真实随包分发，绝不只写声明不带文件）
    src_lic = os.path.join(APP_ROOT, 'licenses')
    if os.path.isdir(src_lic):
        shutil.copytree(
            src_lic,
            os.path.join(PKG_DIR, 'licenses'),
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns('__pycache__', '*.tmp'),
        )

    readme_txt = f'''English Shadow 便携运行包（自包含 Python 运行时 + FFmpeg + AI 脚本）
======================================================================

启动方式：双击本目录 EnglishShadow.exe（不要单独拷贝 exe 到别处运行，保持目录结构完整）。

目录结构：
- EnglishShadow.exe      桌面主程序（release 优化构建，已内嵌前端）
- libmpv-2.dll           视频播放引擎 libmpv（官方 v0.42.0 LGPL 构建，与主程序同级；许可证见 licenses/）
- ffmpeg/                FFmpeg 与 FFprobe 媒体工具（均为 GPL-3.0-or-later 静态构建，异版本组合，见 THIRD_PARTY_NOTICES.md 与 licenses/）
- ai/                    AI 分离/字幕/主题 LLM 客户端 Python 脚本
  - runtime-python/      自包含 Python 3.13 运行时及依赖（onnxruntime-directml / faster-whisper / av / numpy 等）

数据与模型保存位置：
- 项目与设置数据默认保存在 %LOCALAPPDATA%\\EnglishShadow\\ 下（与原开发版一致）；
- AI 模型权重不随包分发（BandIt v2 权重为 CC BY-SA 4.0 需单独下载并遵守相同方式共享条款；Whisper 模型首次识别按需下载）：
  首次使用请在软件内按提示下载模型，模型缓存在 %LOCALAPPDATA%\\EnglishShadow\\models\\ 下。

系统前置要求：
- Windows 10 / Windows 11（64 位），建议已安装 Microsoft Edge WebView2 Runtime（Win11 及新版 Win10 通常已内置）；
- 使用 DirectML GPU 加速需显卡驱动正常；异常时可在「设置 → AI 与处理」切纯 CPU 模式。

许可与分发说明：
- 随附 `ffmpeg/ffmpeg.exe` 与 `ffmpeg/ffprobe.exe` 均为 GPL-3.0-or-later 二进制（原样未修改，开启 --enable-gpl --enable-version3）；
  本包已附带 GPL-3.0 许可证全文与 3 年 Corresponding Source 书面获取承诺（见 `licenses/GPL-3.0.txt` 与 `licenses/FFMPEG-SOURCE-AND-BUILD.txt`）。
- 视频播放使用 `libmpv-2.dll`（官方 v0.42.0 `-Dgpl=false` LGPL 构建，整体按 LGPL-3.0-or-later 分发，含 LGPL-2.1+ 组件）；已随附 `licenses/LGPL-3.0.txt`、`licenses/LGPL-2.1.txt`、`licenses/GPL-3.0.txt` 与 `licenses/LIBMPV-SOURCE-AND-LICENSE.txt`（源码获取与用户替换 DLL 说明）。
- 主程序对音频抽取/探测/导出仅以独立子进程调用 FFmpeg，不与主程序发生 GPL 代码链接；AI 模型权重不随包分发，首次使用按提示单独下载并遵守各自模型许可证。
'''
    open(os.path.join(PKG_DIR, 'README-便携版说明.txt'), 'w', encoding='utf-8-sig').write(readme_txt)


def make_zip() -> tuple[str, str]:
    os.makedirs(DIST_DIR, exist_ok=True)
    zip_path = os.path.join(DIST_DIR, 'EnglishShadow-portable-win64.zip')
    if os.path.exists(zip_path):
        os.remove(zip_path)
    t0 = time.time()
    with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=5, allowZip64=True) as zf:
        for root, dirs, files in os.walk(PKG_DIR):
            dirs[:] = [d for d in dirs if d != '__pycache__']
            for fn in files:
                if fn.endswith('.pyc'):
                    continue
                full = os.path.join(root, fn)
                arc = os.path.relpath(full, PKG_PARENT).replace(os.sep, '/')
                zf.write(full, arc)
    dt = time.time() - t0
    h = hashlib.sha256()
    with open(zip_path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    size_mb = os.path.getsize(zip_path) / (1024 * 1024)
    print(f'ZIP created in {dt:.1f}s: {zip_path} ({size_mb:.1f} MB), sha256={h.hexdigest()}')
    return zip_path, h.hexdigest()


def verify_app(port: int = 9253) -> None:
    """便携包整包隔离验证（不触碰用户真实 %LOCALAPPDATA% 数据，只按 PID 关闭本次测试进程树）。"""
    sys.path.insert(0, os.path.join(APP_ROOT, 'scripts'))
    from es_e2e_lib import CdpSession  # noqa: E402
    import ctypes
    from ctypes import wintypes

    libmpv_dll = os.path.join(PKG_DIR, 'libmpv-2.dll')
    if not os.path.isfile(libmpv_dll):
        raise SystemExit('Portable package missing libmpv-2.dll next to exe')
    for req_lic in ('LGPL-3.0.txt', 'LGPL-2.1.txt', 'LIBMPV-SOURCE-AND-LICENSE.txt'):
        if not os.path.isfile(os.path.join(PKG_DIR, 'licenses', req_lic)):
            raise SystemExit(f'Portable package missing license file: {req_lic}')

    iso_root = os.path.join(os.environ['TEMP'], f'es_portable_iso_verify_{int(time.time())}')
    shutil.rmtree(iso_root, ignore_errors=True)
    os.makedirs(os.path.join(iso_root, 'appdata'), exist_ok=True)
    udf = os.path.join(iso_root, 'udf')
    cwd_tmp = os.path.join(iso_root, 'cwd')
    os.makedirs(cwd_tmp, exist_ok=True)

    exe = os.path.join(PKG_DIR, 'EnglishShadow.exe')
    env = dict(os.environ)
    for k in ('ES_AI_DIR', 'ES_FFMPEG_DIR', 'PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV'):
        env.pop(k, None)
    env['LOCALAPPDATA'] = os.path.join(iso_root, 'appdata')
    env['WEBVIEW2_USER_DATA_FOLDER'] = udf
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
        f'--no-sandbox --disable-background-networking --remote-debugging-port={port} --remote-allow-origins=*'
    )
    p = subprocess.Popen([exe], cwd=cwd_tmp, env=env)
    result = {}
    try:
        cdp = CdpSession(port=port, timeout=45)
        ok_dom = cdp.wait_until("typeof window.__esLibmpvDiagnostics === 'function' && !!document.querySelector('.app-shell')", timeout=35)
        page_href = cdp.eval('location.href')
        if not ok_dom or str(page_href).startswith('chrome-error://'):
            raise RuntimeError(f'便携 release 页面未正常加载（href={page_href}, okDom={ok_dom}）')
        # 初始化 libmpv 证明随包 DLL 可在隔离目录加载并驱动
        mpv_init = cdp.eval("window.__TAURI_INTERNALS__.invoke('mpv_init', {}).then(v => ({ok:true, v}), e => ({ok:false, e:String(e)}))", await_promise=True)
        time.sleep(2.0)
        status = cdp.eval("window.__TAURI_INTERNALS__.invoke('ai_runtime_status')", await_promise=True)
        log_path = os.path.join(env['LOCALAPPDATA'], 'EnglishShadow', 'logs', 'app.log')
        new_log = open(log_path, 'rb').read().decode('utf-8', errors='ignore') if os.path.isfile(log_path) else ''
        sidecar_line = next((l for l in new_log.splitlines() if 'sidecar started python=' in l), '')
        init_line = next((l for l in new_log.splitlines() if 'init ok' in l and 'ffprobe=' in l), '')
        py_ok = os.path.normcase(RUNTIME_DIR).lower() in sidecar_line.lower()
        ff_ok = os.path.normcase(os.path.join(PKG_DIR, 'ffmpeg')).lower() in init_line.lower()
        rt = str(status.get('pythonPath') or '').lower()
        status_py_in_portable = os.path.normcase(RUNTIME_DIR).lower() in rt
        mpv_info = (mpv_init or {}).get('v') or {}
        result = {
            'statusField': status,
            'mpvInitOk': bool(mpv_init and mpv_init.get('ok') and mpv_info.get('mpvVersion')),
            'mpvVersion': mpv_info.get('mpvVersion'),
            'mpvDllPath': mpv_info.get('dllPath'),
            'mpvDllInPortableDir': os.path.normcase(PKG_DIR).lower() in str(mpv_info.get('dllPath') or '').lower(),
            'libmpvDllPresent': os.path.isfile(libmpv_dll),
            'sidecarLogLine': sidecar_line,
            'initLogLine': init_line,
            'portablePythonUsed': py_ok and status_py_in_portable,
            'portableFfprobeUsed': ff_ok,
            'sidecarRunning': bool(status.get('sidecarRunning') or status.get('sidecar_running')),
            'pageHref': page_href,
        }
        print('VERIFY_PORTABLE_APP:', json.dumps({k: v for k, v in result.items() if k != 'statusField'}, ensure_ascii=False))
        os.makedirs(os.path.join(APP_ROOT, 'docs', 'libmpv-migration-evidence'), exist_ok=True)
        with open(os.path.join(APP_ROOT, 'docs', 'libmpv-migration-evidence', 'portable-verify.json'), 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        cdp.close()
    finally:
        # 只按本次启动 PID 关闭窗口与进程树，绝不按映像名 taskkill 其他实例
        import psutil
        try:
            if p.poll() is None:
                u32 = ctypes.windll.user32
                target_hwnds = []
                @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
                def cb(h, _):
                    pid_v = wintypes.DWORD(0)
                    u32.GetWindowThreadProcessId(h, ctypes.byref(pid_v))
                    if pid_v.value == p.pid and u32.IsWindowVisible(h):
                        target_hwnds.append(h)
                    return True
                u32.EnumWindows(cb, 0)
                for h in target_hwnds:
                    u32.PostMessageW(h, 0x0010, 0, 0)
                t0 = time.time()
                while time.time() - t0 < 12 and p.poll() is None:
                    time.sleep(0.3)
            if p.poll() is None:
                proc_obj = psutil.Process(p.pid)
                for c in proc_obj.children(recursive=True):
                    try: c.kill()
                    except Exception: pass
                proc_obj.kill()
                p.wait(timeout=10)
        except Exception:
            pass
        shutil.rmtree(iso_root, ignore_errors=True)

    if not (result.get('portablePythonUsed') and result.get('portableFfprobeUsed') and result.get('sidecarRunning') and result.get('mpvDllInPortableDir') and result.get('mpvInitOk')):
        raise SystemExit('Portable verification failed: sidecar / ffmpeg / libmpv resolution mismatch')
    print('Portable full app + libmpv verification PASSED (isolated LOCALAPPDATA, no user data touched).')


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--prepare-runtime-only', action='store_true')
    parser.add_argument('--package', action='store_true')
    parser.add_argument('--reuse-runtime', action='store_true')
    parser.add_argument('--verify-app', action='store_true')
    args = parser.parse_args()

    if args.prepare_runtime_only:
        build_runtime()
        return
    if args.package:
        if not args.reuse_runtime or not os.path.isfile(os.path.join(RUNTIME_DIR, 'python.exe')):
            build_runtime()
        copy_runtime_files_and_ai()
        zpath, sha = make_zip()
        info = {'zipPath': zpath, 'zipSha256': sha, 'sizeBytes': os.path.getsize(zpath)}
        with open(os.path.join(BUILD_ROOT, 'package-info.json'), 'w', encoding='utf-8') as f:
            json.dump(info, f, ensure_ascii=False, indent=2)
        return
    if args.verify_app:
        verify_app()
        return
    parser.error('请指定 --prepare-runtime-only / --package / --verify-app')


if __name__ == '__main__':
    main()
