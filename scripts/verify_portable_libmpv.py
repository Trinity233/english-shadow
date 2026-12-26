# -*- coding: utf-8 -*-
"""libmpv 便携包（zip）隔离运行验证：
- 解压到全新临时目录（清空 ES_AI_DIR/ES_FFMPEG_DIR/ES_LIBMPV_DLL），使用隔离 LOCALAPPDATA；
- 验证 libmpv-2.dll 与许可证文件随包就位、SHA-256 匹配官方 LGPL 固定值；
- 验证 sidecar Python、ffmpeg 与 libmpv DLL 均解析自便携包目录；
- 在便携版上直接打开并播放 54.42 分钟 HEVC Main10 原片（非黑、硬解、零代理、DOM 零 <video>）并干净退出。
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from ctypes import wintypes
from pathlib import Path

import psutil
from PIL import ImageGrab, ImageStat

ES = Path(__file__).resolve().parents[1]
WS = ES.parent
sys.path.insert(0, str(ES / "scripts"))
import es_e2e_lib as lib  # noqa: E402

user32 = lib.user32
ZIP_PATH = WS / "dist-portable" / "EnglishShadow-portable-win64.zip"
S05 = Path(r"<USERPROFILE>\Downloads\Better.Call.Saul.S05E01.1080p.BluRay.x265-RARBG.mp4")
EXPECTED_DLL_SHA = "94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4"
EVIDENCE = ES / "docs" / "libmpv-migration-evidence" / "portable-libmpv-verify.json"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for ch in iter(lambda: f.read(1 << 20), b""):
            h.update(ch)
    return h.hexdigest()


def find_pid_main_hwnd(pid: int) -> int:
    out = []
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        p = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(h):
            b = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(h, b, 256)
            if b.value == "English Shadow":
                out.append(h)
        return True
    user32.EnumWindows(cb, 0)
    return out[0] if out else 0


def invoke(cdp, cmd: str, args: dict | None = None, timeout: float = 60.0) -> dict:
    code = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})"
    return cdp.eval(
        f"Promise.race([{code}.then(v => ({{ok: true, value: v}}), e => ({{ok: false, error: String(e)}})), "
        f"new Promise(r => setTimeout(() => r({{ok: false, error: 'timeout'}}), {int(timeout*1000)}))])",
        await_promise=True,
    )


def main():
    assert ZIP_PATH.is_file(), f"缺少便携包：{ZIP_PATH}"
    extract_root = Path(os.environ.get("TEMP", str(WS / ".libmpv-proto-work"))) / f"es_portable_libmpv_verify_{int(time.time())}"
    extract_root.mkdir(parents=True, exist_ok=True)

    checks = []
    def check(name: str, ok: bool, detail=""):
        checks.append({"name": name, "pass": bool(ok), "detail": detail})
        print(f"[PORTABLE-VERIFY] [{'PASS' if ok else 'FAIL'}] {name} | {str(detail)[:260]}", flush=True)

    proc = None
    try:
        t0 = time.time()
        with zipfile.ZipFile(ZIP_PATH, "r") as zf:
            zf.extractall(extract_root)
        ext_sec = round(time.time() - t0, 2)
        pkg_dir = extract_root / "EnglishShadow"
        exe = pkg_dir / "EnglishShadow.exe"
        dll = pkg_dir / "libmpv-2.dll"
        check("P1-便携 zip 解压目录结构完整（EnglishShadow.exe / libmpv-2.dll / ffmpeg / ai / licenses）", bool(
            exe.is_file() and dll.is_file() and sha256(dll) == EXPECTED_DLL_SHA
            and (pkg_dir / "ffmpeg" / "ffprobe.exe").is_file()
            and (pkg_dir / "ai" / "runtime-python" / "python.exe").is_file()
            and (pkg_dir / "licenses" / "LGPL-3.0.txt").is_file()
            and (pkg_dir / "licenses" / "LIBMPV-SOURCE-AND-LICENSE.txt").is_file()
        ), {"extractSec": ext_sec, "dllShaMatch": dll.is_file() and sha256(dll) == EXPECTED_DLL_SHA})

        appdata = extract_root / "isolated_appdata"
        udf = extract_root / "udf"
        appdata.mkdir(exist_ok=True)
        env = dict(os.environ)
        for k in ("ES_AI_DIR", "ES_FFMPEG_DIR", "ES_LIBMPV_DLL", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
            env.pop(k, None)
        env["LOCALAPPDATA"] = str(appdata)
        env["WEBVIEW2_USER_DATA_FOLDER"] = str(udf)
        port = 9483
        env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--no-sandbox --disable-background-networking --remote-debugging-port={port} --remote-allow-origins=*"
        proc = subprocess.Popen([str(exe)], cwd=str(extract_root), env=env)

        cdp = lib.CdpSession(port=port, timeout=60)
        hwnd = 0
        t0 = time.time()
        while time.time() - t0 < 25 and not hwnd:
            hwnd = find_pid_main_hwnd(proc.pid)
            time.sleep(0.15)
        assert hwnd
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
        user32.SetForegroundWindow(hwnd)
        cdp.wait_until("typeof window.__esLibmpvDiagnostics === 'function'", timeout=40)
        time.sleep(1.0)

        mpv_init = invoke(cdp, "mpv_init", {}, timeout=30)
        mi = mpv_init.get("value") or {}
        py_stat = invoke(cdp, "ai_runtime_status", {}, timeout=20).get("value") or {}
        norm_pkg = os.path.normcase(str(pkg_dir)).lower()
        check("P2-清除开发环境变量后 libmpv DLL、AI Python 运行时均严格来自便携包目录", bool(
            mpv_init.get("ok") and norm_pkg in str(mi.get("dllPath") or "").lower()
            and norm_pkg in str(py_stat.get("pythonPath") or "").lower()
            and py_stat.get("sidecarRunning") or py_stat.get("sidecar_running")
        ), {"dllPath": mi.get("dllPath"), "pythonPath": py_stat.get("pythonPath"), "pyStatus": py_stat})

        imp = invoke(cdp, "import_video", {"srcPath": str(S05)}, timeout=300)
        pid = imp["value"]["projectId"]
        cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{pid}"]\')', timeout=15)
        t_open = time.time()
        cdp.eval(f'document.querySelector(\'.es-tree-item[data-project-id="{pid}"]\').click()')
        ok_open = cdp.wait_until("window.__esMediaCompatDiagnostics()?.phase === 'native_ready' && window.__esLibmpvDiagnostics()?.clock?.loaded === true", timeout=40)
        open_ms = round((time.time() - t_open) * 1000, 1)
        invoke(cdp, "mpv_seek", {"sec": 420.0, "exact": True})
        time.sleep(0.6)
        invoke(cdp, "mpv_play")
        time.sleep(1.0)
        t1 = (invoke(cdp, "mpv_get_state").get("value") or {}).get("timePos") or 0
        time.sleep(1.5)
        st2 = invoke(cdp, "mpv_get_state").get("value") or {}
        mc = cdp.eval("window.__esMediaCompatDiagnostics()") or {}
        cr = st2["childRect"]
        box = (int(cr["left"] + (cr["right"]-cr["left"])*0.25), int(cr["top"] + (cr["bottom"]-cr["top"])*0.3), int(cr["left"] + (cr["right"]-cr["left"])*0.75), int(cr["top"] + (cr["bottom"]-cr["top"])*0.7))
        im = ImageGrab.grab(bbox=box).convert("L")
        st_i = ImageStat.Stat(im)
        shot_dest = ES / "docs" / "libmpv-migration-evidence" / "portable-playing-S05.png"
        ImageGrab.grab().save(str(shot_dest))
        check("P3-便携包直接播放 54.42 分钟 HEVC Main10 原片：非黑推进、d3d11va 硬解、零代理、DOM 零 <video>", bool(
            ok_open and (st2.get("timePos") or 0) - t1 > 0.8 and st_i.stddev[0] > 10 and st_i.mean[0] > 10
            and "d3d11va" in (st2.get("hwdecCurrent") or "") and mc.get("sourceKind") == "original" and not mc.get("usingProxy")
            and cdp.eval("document.querySelectorAll('video').length") == 0
        ), {
            "openMs": open_ms, "timePos": st2.get("timePos"), "duration": st2.get("duration"), "hwdec": st2.get("hwdecCurrent"),
            "pixelMean": round(st_i.mean[0], 2), "pixelStd": round(st_i.stddev[0], 2), "screenshot": shot_dest.name,
        })
        user32.PostMessageW(hwnd, 0x0010, 0, 0)
        t_c = time.time()
        while time.time() - t_c < 25 and proc.poll() is None:
            time.sleep(0.2)
        check("P4-便携包关闭窗口后以退出码 0 干净退出", proc.poll() is not None and proc.poll() == 0, {"exitCode": proc.poll(), "waitSec": round(time.time()-t_c, 2)})
    except Exception as e:
        import traceback
        check("EXCEPTION-便携包验证异常", False, {"error": str(e), "trace": traceback.format_exc()[-1000:]})
    finally:
        if proc is not None and proc.poll() is None:
            try:
                rp = psutil.Process(proc.pid)
                for c in rp.children(recursive=True):
                    try: c.kill()
                    except Exception: pass
                rp.kill()
            except Exception:
                pass
        shutil.rmtree(extract_root, ignore_errors=True)

    summary = {"passed": sum(1 for c in checks if c["pass"]), "total": len(checks), "allPassed": all(c["pass"] for c in checks)}
    EVIDENCE.write_text(json.dumps({"summary": summary, "checks": checks}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PORTABLE-VERIFY SUMMARY:", json.dumps(summary, ensure_ascii=False), flush=True)
    sys.exit(0 if summary["allPassed"] else 1)


if __name__ == "__main__":
    main()
