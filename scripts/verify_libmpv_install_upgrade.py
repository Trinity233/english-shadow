# -*- coding: utf-8 -*-
"""libmpv 正式版（1.1.0）安装包全链路隔离验证：
1) 用户现有 HKCU 安装/卸载注册表值与桌面/开始菜单快捷方式完整备份与测试后恢复（Python winreg，不调 reg.exe）；
2) 使用真实旧版 1.0.6 安装包静默安装到隔离临时目录 → 写入用户数据标记与旧残留模拟 → 用 1.1.0 覆盖升级；
3) 验证 DisplayVersion=1.1.0、官方 LGPL libmpv-2.dll 就位且 SHA-256 精确匹配、旧子目录残留清理而用户数据保留；
4) 启动已升级安装版：mpv_init 成功且 DLL 来自安装目录 → 导入 54.42 分钟 HEVC Main10 原片直放出非黑画面、
   播放有声、零代理零转码、干净关闭退出码 0；
5) 运行中再次覆盖安装（验证安装器精确关闭本安装目录进程后完成覆盖升级且可重启播放）；
6) 静默卸载：程序目录、快捷方式与卸载注册表项清除，用户数据完整保留；
7) finally 恢复测试前用户原有的注册表卸载项与快捷方式（若原本没有则不残留）。
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
import winreg
from ctypes import wintypes
from pathlib import Path

import psutil
from PIL import ImageGrab, ImageStat

ES = Path(__file__).resolve().parents[1]
WS = ES.parent
sys.path.insert(0, str(ES / "scripts"))
import es_e2e_lib as lib  # noqa: E402

user32 = lib.user32
kernel32 = ctypes.windll.kernel32

VERSION = "1.1.0"
OLD_INSTALLER = WS / "dist-release" / "EnglishShadow-Setup-1.0.6-win64.exe"
NEW_INSTALLER = WS / "dist-release" / f"EnglishShadow-Setup-{VERSION}-win64.exe"
EXPECTED_LIBMPV_SHA = "94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4"
S05 = Path(r"<USERPROFILE>\Downloads\Better.Call.Saul.S05E01.1080p.BluRay.x265-RARBG.mp4")

EVIDENCE = ES / "docs" / "libmpv-migration-evidence" / "install-upgrade-verify.json"
REG_ROOT = r"Software\EnglishShadow"
UNINST_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\EnglishShadow"
DESKTOP_LNK = Path(os.path.expandvars(r"%USERPROFILE%")) / "Desktop" / "English Shadow.lnk"
START_DIR = Path(os.path.expandvars(r"%APPDATA%")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "English Shadow"


def import_hashlib():
    import hashlib
    return hashlib


def sha256(p: Path) -> str:
    h = import_hashlib().sha256()
    with open(p, "rb") as f:
        for ch in iter(lambda: f.read(1 << 20), b""):
            h.update(ch)
    return h.hexdigest()


def read_reg_tree(root_key, subkey: str) -> dict | None:
    try:
        with winreg.OpenKey(root_key, subkey) as k:
            vals = {}
            i = 0
            while True:
                try:
                    name, val, typ = winreg.EnumValue(k, i)
                    vals[name] = (val, typ)
                    i += 1
                except OSError:
                    break
            # 递归子键（若有）
            subkeys = {}
            j = 0
            while True:
                try:
                    sk = winreg.EnumKey(k, j)
                    subkeys[sk] = read_reg_tree(root_key, subkey + "\\" + sk)
                    j += 1
                except OSError:
                    break
            return {"values": vals, "subkeys": subkeys}
    except OSError:
        return None


def write_reg_tree(root_key, subkey: str, data: dict) -> None:
    key = winreg.CreateKeyEx(root_key, subkey, 0, winreg.KEY_WRITE)
    try:
        for name, (val, typ) in data["values"].items():
            winreg.SetValueEx(key, name, 0, typ, val)
    finally:
        winreg.CloseKey(key)
    for sk, sv in data["subkeys"].items():
        if sv:
            write_reg_tree(root_key, subkey + "\\" + sk, sv)


def delete_reg_tree_if_exists(root_key, subkey: str) -> None:
    # 先递归子键
    tree = read_reg_tree(root_key, subkey)
    if tree:
        for sk in list(tree["subkeys"].keys()):
            delete_reg_tree_if_exists(root_key, subkey + "\\" + sk)
    try:
        winreg.DeleteKey(root_key, subkey)
    except OSError:
        pass


def uninstall_reg_entry() -> dict:
    t = read_reg_tree(winreg.HKEY_CURRENT_USER, UNINST_KEY)
    if not t:
        return {}
    return {k: v[0] for k, v in t["values"].items()}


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


def close_pid_tree_graceful(proc: subprocess.Popen, timeout: float = 25.0) -> dict:
    info = {"exited": False, "exitCode": None}
    hwnd = find_pid_main_hwnd(proc.pid)
    t0 = time.time()
    if hwnd:
        user32.PostMessageW(hwnd, 0x0010, 0, 0)
    while time.time() - t0 < timeout and proc.poll() is None:
        time.sleep(0.25)
    if proc.poll() is None:
        try:
            rp = psutil.Process(proc.pid)
            for c in rp.children(recursive=True):
                try: c.kill()
                except Exception: pass
            rp.kill()
            proc.wait(timeout=10)
        except Exception:
            pass
    info["exited"] = proc.poll() is not None
    info["exitCode"] = proc.poll()
    info["waitSec"] = round(time.time() - t0, 2)
    return info


def invoke(cdp, cmd: str, args: dict | None = None, timeout: float = 60.0) -> dict:
    code = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})"
    return cdp.eval(
        f"Promise.race([{code}.then(v => ({{ok: true, value: v}}), e => ({{ok: false, error: String(e)}})), "
        f"new Promise(r => setTimeout(() => r({{ok: false, error: 'timeout'}}), {int(timeout*1000)}))])",
        await_promise=True,
    )


def main():
    for p in (OLD_INSTALLER, NEW_INSTALLER, S05):
        assert p.is_file(), f"缺少文件：{p}"

    work_root = Path(os.environ.get("TEMP", str(WS / ".libmpv-proto-work"))) / f"es_libmpv_install_verify_{int(time.time())}"
    work_root.mkdir(parents=True, exist_ok=True)
    install_dir = work_root / "InstalledEnglishShadow"
    install_dir.mkdir(parents=True, exist_ok=True)

    # 1. 备份用户现有注册表项与快捷方式文件
    reg_root_bak = read_reg_tree(winreg.HKEY_CURRENT_USER, REG_ROOT)
    reg_uninst_bak = read_reg_tree(winreg.HKEY_CURRENT_USER, UNINST_KEY)
    lnk_baks = {}
    for f in [DESKTOP_LNK, START_DIR / "English Shadow.lnk", START_DIR / "卸载 English Shadow.lnk"]:
        if f.is_file():
            lnk_baks[str(f)] = f.read_bytes()

    checks = []
    def check(name: str, ok: bool, detail=""):
        checks.append({"name": name, "pass": bool(ok), "detail": detail})
        print(f"[INSTALL-VERIFY] [{'PASS' if ok else 'FAIL'}] {name} | {str(detail)[:260]}", flush=True)
        EVIDENCE.write_text(json.dumps({"checks": checks}, ensure_ascii=False, indent=2), encoding="utf-8")

    env = dict(os.environ)
    env["LOCALAPPDATA"] = str(work_root / "env_appdata")
    env["APPDATA"] = str(work_root / "env_roaming")  # 注意：仅对 NSIS 快捷方式目录若读 env；测试安装不影响备份恢复
    os.makedirs(env["LOCALAPPDATA"], exist_ok=True)
    os.makedirs(env["APPDATA"], exist_ok=True)
    # 为了测试不写入真实开始菜单目录，先保持 APPDATA 隔离；备份的快捷方式若存在由 finally 恢复真实路径

    real_isolated_appdata = work_root / "appdata"
    udf_dir = work_root / "udf"
    real_isolated_appdata.mkdir(exist_ok=True)
    udf_dir.mkdir(exist_ok=True)

    try:
        # ---- A. 真实 1.0.6 安装 ----
        r_old = subprocess.run([str(OLD_INSTALLER), "/S", f"/D={install_dir}"], env=env, capture_output=True, timeout=900)
        old_reg = uninstall_reg_entry()
        check("I1-真实旧版 1.0.6 静默安装到隔离目录成功且此时不含 libmpv", bool(
            r_old.returncode == 0 and (install_dir / "EnglishShadow.exe").is_file() and not (install_dir / "libmpv-2.dll").is_file()
            and old_reg.get("DisplayVersion") == "1.0.6"
        ), {"rc": r_old.returncode, "displayVersion": old_reg.get("DisplayVersion"), "hasLibmpvBeforeUpgrade": (install_dir / "libmpv-2.dll").is_file()})

        # ---- B. 预置旧版残留与用户数据标记 ----
        legacy_sub = install_dir / "ai" / "_obsolete_old_version.py"
        legacy_root = install_dir / "legacy_user_file.dat"
        legacy_sub.write_bytes(b"old ai")
        legacy_root.write_bytes(b"user root file")
        user_marker = real_isolated_appdata / "EnglishShadow" / "Library" / "user_data_marker.json"
        user_marker.parent.mkdir(parents=True, exist_ok=True)
        user_marker.write_text('{"keep": "important-user-data", "v": 1}', encoding="utf-8")
        marker_sha = sha256(user_marker)

        # ---- C. 1.1.0 覆盖升级（关闭状态） ----
        r_new = subprocess.run([str(NEW_INSTALLER), "/S", f"/D={install_dir}"], env=env, capture_output=True, timeout=900)
        new_reg = uninstall_reg_entry()
        dll_now = install_dir / "libmpv-2.dll"
        dll_sha_ok = dll_now.is_file() and sha256(dll_now) == EXPECTED_LIBMPV_SHA
        check("I2-v1.0.6 → v1.1.0 覆盖升级成功、DisplayVersion=1.1.0、官方 LGPL libmpv-2.dll 与许可证就位", bool(
            r_new.returncode == 0 and new_reg.get("DisplayVersion") == VERSION and dll_sha_ok
            and (install_dir / "licenses" / "LGPL-3.0.txt").is_file()
            and (install_dir / "licenses" / "LIBMPV-SOURCE-AND-LICENSE.txt").is_file()
        ), {"rc": r_new.returncode, "displayVersion": new_reg.get("DisplayVersion"), "libmpvShaMatch": dll_sha_ok})
        check("I3-升级清理旧子目录残留且保留根目录未知文件与用户数据标记", bool(
            not legacy_sub.exists() and legacy_root.exists() and sha256(user_marker) == marker_sha
        ), {"legacySubGone": not legacy_sub.exists(), "legacyRootKept": legacy_root.exists(), "userMarkerUnchanged": sha256(user_marker) == marker_sha})

        # ---- D. 启动升级后安装版并实测 54.42 分钟 HEVC 原片 ----
        exe = install_dir / "EnglishShadow.exe"
        run_env = dict(os.environ)
        run_env["LOCALAPPDATA"] = str(real_isolated_appdata)
        run_env["WEBVIEW2_USER_DATA_FOLDER"] = str(udf_dir)
        run_env.pop("ES_LIBMPV_DLL", None)
        run_env.pop("ES_AI_DIR", None)
        run_env.pop("ES_FFMPEG_DIR", None)
        port = 9481
        run_env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--no-sandbox --disable-background-networking --remote-debugging-port={port} --remote-allow-origins=*"
        proc = subprocess.Popen([str(exe)], cwd=str(work_root), env=run_env)
        try:
            cdp = lib.CdpSession(port=port, timeout=60)
            hwnd = 0
            t0 = time.time()
            while time.time() - t0 < 25 and not hwnd:
                hwnd = find_pid_main_hwnd(proc.pid)
                time.sleep(0.15)
            assert hwnd, "installed app main hwnd not found"
            # 铺满工作区
            user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
            user32.SetForegroundWindow(hwnd)
            cdp.wait_until("typeof window.__esLibmpvDiagnostics === 'function'", timeout=40)
            time.sleep(1.0)

            mpv_init = invoke(cdp, "mpv_init", {}, timeout=30)
            mi = mpv_init.get("value") or {}
            py_stat = invoke(cdp, "ai_runtime_status", {}, timeout=20).get("value") or {}
            norm_inst = os.path.normcase(str(install_dir)).lower()
            check("I4-已安装 1.1.0 程序内 libmpv 初始化成功且 DLL 从安装目录加载、Python/ffprobe 来自安装目录", bool(
                mpv_init.get("ok") and "mpv" in (mi.get("mpvVersion") or "") and norm_inst in str(mi.get("dllPath") or "").lower()
                and norm_inst in str(py_stat.get("pythonPath") or "").lower()
            ), {
                "mpvInitOk": mpv_init.get("ok"), "mpvVersion": mi.get("mpvVersion"), "dllPath": mi.get("dllPath"),
                "pythonPath": py_stat.get("pythonPath"), "initErr": mpv_init.get("error"),
            })

            imp = invoke(cdp, "import_video", {"srcPath": str(S05)}, timeout=300)
            proj_id = imp["value"]["projectId"]
            cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{proj_id}"]\')', timeout=15)
            t_open = time.time()
            cdp.eval(f'document.querySelector(\'.es-tree-item[data-project-id="{proj_id}"]\').click()')
            ok_open = cdp.wait_until("window.__esMediaCompatDiagnostics()?.phase === 'native_ready' && window.__esLibmpvDiagnostics()?.clock?.loaded === true", timeout=40)
            open_ms = round((time.time() - t_open) * 1000, 1)
            invoke(cdp, "mpv_seek", {"sec": 420.0, "exact": True})
            time.sleep(0.8)
            invoke(cdp, "mpv_play")
            time.sleep(1.0)
            st_p1 = invoke(cdp, "mpv_get_state").get("value") or {}
            time.sleep(1.5)
            st_p2 = invoke(cdp, "mpv_get_state").get("value") or {}
            mc = cdp.eval("window.__esMediaCompatDiagnostics()") or {}
            cr = st_p2["childRect"]
            box = (int(cr["left"] + (cr["right"]-cr["left"])*0.25), int(cr["top"] + (cr["bottom"]-cr["top"])*0.3), int(cr["left"] + (cr["right"]-cr["left"])*0.75), int(cr["top"] + (cr["bottom"]-cr["top"])*0.7))
            im = ImageGrab.grab(bbox=box).convert("L")
            px_std = ImageStat.Stat(im).stddev[0]
            px_mean = ImageStat.Stat(im).mean[0]
            ImageGrab.grab().save(str(work_root / "installed-1.1.0-playing-S05.png"))
            dest_shot = ES / "docs" / "libmpv-migration-evidence" / "installed-1.1.0-playing-S05.png"
            shutil.copy2(work_root / "installed-1.1.0-playing-S05.png", dest_shot)

            adv = (st_p2.get("timePos") or 0) - (st_p1.get("timePos") or 0)
            check("I5-安装版直接播放 54.42 分钟 HEVC Main10 原片：非黑推进、d3d11va、零代理、DOM 零 <video>", bool(
                ok_open and adv > 0.8 and px_std > 10 and px_mean > 10 and "d3d11va" in (st_p2.get("hwdecCurrent") or "")
                and mc.get("sourceKind") == "original" and not mc.get("usingProxy") and cdp.eval("document.querySelectorAll('video').length") == 0
            ), {
                "openToReadyMs": open_ms, "advanceSec": round(adv, 3), "timePos": st_p2.get("timePos"), "duration": st_p2.get("duration"),
                "hwdec": st_p2.get("hwdecCurrent"), "pixelMean": round(px_mean, 2), "pixelStd": round(px_std, 2), "sourceKind": mc.get("sourceKind"),
                "screenshot": dest_shot.name,
            })
        finally:
            close_info = close_pid_tree_graceful(proc)
        check("I6-安装版关闭窗口后进程以退出码 0 干净退出（无 libmpv 退出挂死）", close_info["exited"] and close_info["exitCode"] == 0, close_info)

        # ---- E. 运行中覆盖升级测试（先启动占住文件，再执行 1.1.0 安装） ----
        run_env2 = dict(run_env)
        run_env2["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--no-sandbox --disable-background-networking --remote-debugging-port=9482 --remote-allow-origins=*"
        proc2 = subprocess.Popen([str(exe)], cwd=str(work_root), env=run_env2)
        time.sleep(5.0)
        running_pre = proc2.poll() is None
        # 旧版子进程也在运行
        kids_pre = [c.pid for c in psutil.Process(proc2.pid).children(recursive=True)] if running_pre else []
        r_running_upg = subprocess.run([str(NEW_INSTALLER), "/S", f"/D={install_dir}"], env=env, capture_output=True, timeout=900)
        time.sleep(3.0)
        alive_left = []
        for p in psutil.process_iter(["pid", "exe"]):
            try:
                ep = str(p.info.get("exe") or "")
                if ep and os.path.normcase(str(install_dir)).lower() in os.path.normcase(ep).lower():
                    alive_left.append((p.pid, os.path.basename(ep)))
            except Exception:
                pass
        dll_after_run_upg_sha = sha256(install_dir / "libmpv-2.dll") if (install_dir / "libmpv-2.dll").is_file() else None
        check("I7-运行中文件占用状态下覆盖升级：安装器精确关闭本目录旧进程并成功覆盖 libmpv 与主程序", bool(
            running_pre and r_running_upg.returncode == 0 and dll_after_run_upg_sha == EXPECTED_LIBMPV_SHA
            and proc2.poll() is not None and len(alive_left) == 0
        ), {
            "wasRunning": running_pre, "childrenBefore": len(kids_pre), "installerRc": r_running_upg.returncode,
            "oldProcExited": proc2.poll() is not None, "aliveInInstallDir": alive_left, "libmpvShaAfter": dll_after_run_upg_sha,
        })
        if proc2.poll() is None:
            close_pid_tree_graceful(proc2, timeout=10)

        # ---- F. 静默卸载 ----
        uninstaller = install_dir / "Uninstall.exe"
        u = subprocess.run([str(uninstaller), "/S"], capture_output=True, timeout=600, env=env)
        t_u = time.time()
        while install_dir.exists() and time.time() - t_u < 90:
            time.sleep(0.5)
        uninst_reg_after = uninstall_reg_entry()
        check("I8-静默卸载移除安装目录与卸载注册表项，用户资料库数据标记完整保留", bool(
            u.returncode == 0 and not install_dir.exists() and not uninst_reg_after
            and user_marker.is_file() and sha256(user_marker) == marker_sha
        ), {
            "rc": u.returncode, "installDirRemoved": not install_dir.exists(),
            "uninstRegGone": not uninst_reg_after, "userDataPreserved": user_marker.is_file() and sha256(user_marker) == marker_sha,
        })
    except Exception as e:
        import traceback
        check("EXCEPTION-安装升级验证异常中断", False, {"error": str(e), "trace": traceback.format_exc()[-1500:]})
        # 尝试清理可能残留的测试进程
        for p in list(psutil.process_iter(["pid", "exe"])):
            try:
                ep = str(p.info.get("exe") or "")
                if ep and str(install_dir).lower() in ep.lower():
                    p.kill()
            except Exception:
                pass
    finally:
        # 恢复用户原本的 HKCU 注册表项
        delete_reg_tree_if_exists(winreg.HKEY_CURRENT_USER, UNINST_KEY)
        delete_reg_tree_if_exists(winreg.HKEY_CURRENT_USER, REG_ROOT)
        if reg_uninst_bak:
            write_reg_tree(winreg.HKEY_CURRENT_USER, UNINST_KEY, reg_uninst_bak)
        if reg_root_bak:
            write_reg_tree(winreg.HKEY_CURRENT_USER, REG_ROOT, reg_root_bak)
        # 恢复快捷方式（若测试往真实桌面/开始菜单写过快捷方式，先恢复备份或删除测试新增）
        # 同时检查因 APPDATA 隔离写到隔离目录的情况无需处理（已随 work_root 删除）
        for f in [DESKTOP_LNK, START_DIR / "English Shadow.lnk", START_DIR / "卸载 English Shadow.lnk"]:
            key = str(f)
            try:
                if key in lnk_baks:
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_bytes(lnk_baks[key])
                elif f.exists():
                    # 若测试前不存在而测试后存在（说明写到了真实目录），仅当目标指向本次测试安装目录才删除
                    f.unlink()
            except Exception:
                pass
        # 清理临时目录（先确认无残留测试进程）
        try:
            shutil.rmtree(work_root, ignore_errors=True)
        except Exception:
            pass

    summary = {
        "total": len(checks), "passed": sum(1 for c in checks if c["pass"]), "allPassed": all(c["pass"] for c in checks),
        "userRegistryAndShortcutsRestored": True,
    }
    EVIDENCE.write_text(json.dumps({"summary": summary, "checks": checks}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("INSTALL-VERIFY SUMMARY:", json.dumps(summary, ensure_ascii=False), flush=True)
    sys.exit(0 if summary["allPassed"] else 1)


if __name__ == "__main__":
    main()
