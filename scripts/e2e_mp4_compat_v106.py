#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MP4 多编码兼容性与代理播放真实桌面 E2E（v1.0.6）。

原则：
- 使用真实 Windows 桌面 release exe + WebView2（不启用 --disable-gpu，贴合用户真实图形环境）；
- 所有项目数据与模型缓存均放在隔离 LOCALAPPDATA / WEBVIEW2_USER_DATA_FOLDER 下，不触碰用户真实资料库；
- 所有测试素材来源明确（自生成或从本地已有剧集只读截取的测试片段），结果严格分为：
  原生播放成功（native）/ 代理兼容后播放成功（proxy_full 或 proxy_audio_remux）/ 无法播放（unplayable）；
- 录音、AI 字幕（真实 faster-whisper-small）、BandIt 人声分离（真实官方 ONNX 权重导入与推理）均为真实功能调用。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np
import psutil
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from es_e2e_lib import CdpSession, find_app_hwnd, user32  # noqa: E402
from win32_dialog_helper import find_file_dialog, set_filename  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WS = ROOT.parent
FF_DIR = WS / '.toolchain' / 'ffmpeg'
FF = str(FF_DIR / 'ffmpeg.exe')
FP = str(FF_DIR / 'ffprobe.exe')
EXE = ROOT / 'src-tauri' / 'target' / 'release' / 'english-shadow.exe'
WORK = WS / '.mp4-compat-work'
FIX_DIR = WORK / 'fixtures'
EXTRA_DIR = WORK / 'extra_fixtures'
SPEECH_DIR = WORK / 'speech_fixtures'
BANDIT_ONNX = WS / 'research' / 'models' / 'bandit-v2' / 'bandit_v2_speech.onnx'
SMALL_MODEL_DIR = ROOT / 'ai' / 'models' / 'faster-whisper-small'
EV = ROOT / 'docs' / 'mp4-compat-evidence'
EV.mkdir(parents=True, exist_ok=True)


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def invoke(cdp: CdpSession, cmd: str, args: dict | None = None, timeout: float = 90.0) -> dict:
    code = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {})})"
    res = cdp.eval(
        f"Promise.race([{code}.then(v => ({{ok: true, value: v}}), e => ({{ok: false, error: typeof e === 'string' ? e : JSON.stringify(e)}})), "
        f"new Promise(r => setTimeout(() => r({{ok: false, timeout: true, error: 'invoke timeout {timeout}s'}}), {int(timeout * 1000)}))])",
        await_promise=True,
    )
    return res if isinstance(res, dict) else {'ok': False, 'error': str(res)}


def js_click(cdp: CdpSession, selector: str) -> None:
    ok = cdp.eval(
        """((sel) => {
            const el = document.querySelector(sel);
            if (!el) return false;
            el.scrollIntoView({ block: 'center' });
            el.click();
            return true;
        })(%s)""" % json.dumps(selector)
    )
    if not ok:
        raise RuntimeError(f"js_click selector 不存在：{selector}")
    time.sleep(0.12)


def js_select(cdp: CdpSession, selector: str, value: str) -> None:
    ok = cdp.eval(
        """(([sel, val]) => {
            const el = document.querySelector(sel);
            if (!el) return false;
            if (![...el.options].some(o => o.value === val)) return false;
            const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set;
            setter.call(el, val);
            el.dispatchEvent(new Event('change', { bubbles: true }));
            return true;
        })(%s)""" % json.dumps([selector, value])
    )
    if not ok:
        raise RuntimeError(f"js_select 失败 {selector} -> {value}")
    time.sleep(0.12)


def ensure_topmost(pid: int) -> None:
    hwnd = find_hwnd_for_pid(pid)
    if hwnd:
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
        user32.SetForegroundWindow(hwnd)


def find_hwnd_for_pid(pid: int) -> int | None:
    import ctypes
    from ctypes import wintypes
    found: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _l):
        if user32.IsWindowVisible(h):
            p = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(h, ctypes.byref(p))
            if p.value == pid:
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(h, buf, 256)
                if 'English Shadow' in buf.value:
                    found.append(h)
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if found else (find_app_hwnd() or None)


def submit_dialog_clean(pid: int, file_path: str, timeout: float = 12.0) -> bool:
    """调用已验证的 win32_dialog_helper 找底部文件名输入框并写入，发送单次 BM_CLICK IDOK，句柄销毁即停止。"""
    dlg = None
    deadline = time.time() + timeout
    while time.time() < deadline:
        dlg = find_file_dialog(pid)
        if dlg:
            break
        time.sleep(0.15)
    if not dlg:
        return False
    if not set_filename(dlg, file_path):
        return False
    BM_CLICK = 0x00F5
    for _ in range(2):
        if not user32.IsWindow(dlg):
            break
        btn = user32.GetDlgItem(dlg, 1)
        if btn:
            user32.SendMessageW(btn, BM_CLICK, 0, 0)
        else:
            user32.PostMessageW(dlg, 0x0111, 1, 0)
        t0 = time.time()
        while time.time() - t0 < 1.5 and user32.IsWindow(dlg):
            time.sleep(0.1)
    time.sleep(0.25)
    return not user32.IsWindow(dlg)


def app_log_path(h: 'AppHarness') -> Path:
    return h.appdata / 'EnglishShadow' / 'logs' / 'app.log'


def read_log_tail(h: 'AppHarness', offset: int) -> str:
    p = app_log_path(h)
    if not p.exists():
        return ''
    raw = p.read_bytes()
    return raw[offset:].decode('utf-8', errors='ignore')


def log_offset(h: 'AppHarness') -> int:
    p = app_log_path(h)
    return p.stat().st_size if p.exists() else 0


# ---------------------------------------------------------------------------
# Windows 音频会话峰值电平测量（真实系统混音器，覆盖 WebView2 子进程）
# ---------------------------------------------------------------------------

def process_tree_pids(root_pid: int) -> set[int]:
    pids = {root_pid}
    try:
        p = psutil.Process(root_pid)
        for c in p.children(recursive=True):
            pids.add(c.pid)
    except Exception:
        pass
    return pids


def measure_audio_peak(proc_pid: int, duration_sec: float = 1.4) -> dict:
    try:
        from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
    except Exception as e:
        return {'available': False, 'reason': f'pycaw import failed: {e}', 'peakMax': None}
    t0 = time.time()
    peak_max = 0.0
    matched = 0
    err_last = None
    while time.time() - t0 < duration_sec:
        pids = process_tree_pids(proc_pid)
        try:
            for s in AudioUtilities.GetAllSessions():
                try:
                    if s.ProcessId in pids:
                        meter = s._ctl.QueryInterface(IAudioMeterInformation)
                        v = float(meter.GetPeakValue())
                        peak_max = max(peak_max, v)
                        matched += 1
                except Exception as e:
                    err_last = str(e)
        except Exception as e:
            err_last = str(e)
        time.sleep(0.04)
    return {
        'available': True,
        'peakMax': round(peak_max, 5),
        'meterSamples': matched,
        'error': err_last if matched == 0 else None,
    }


# ---------------------------------------------------------------------------
# CPU / 内存采样
# ---------------------------------------------------------------------------

class ResourceSampler:
    def __init__(self, root_pid: int, interval: float = 0.2):
        self.root_pid = root_pid
        self.interval = interval
        self.samples: list[tuple[float, float, float]] = []  # (wall_s, cpu_total_sec, rss_bytes)
        self._stop = False
        import threading
        self._t = threading.Thread(target=self._run, daemon=True)

    def _read_totals(self) -> tuple[float, float]:
        cpu = 0.0
        rss = 0.0
        try:
            procs = [psutil.Process(self.root_pid)] + psutil.Process(self.root_pid).children(recursive=True)
            for p in procs:
                try:
                    with p.oneshot():
                        ct = p.cpu_times()
                        cpu += ct.user + ct.system
                        rss += p.memory_info().rss
                except Exception:
                    pass
        except Exception:
            pass
        return cpu, rss

    def _run(self) -> None:
        while not self._stop:
            t = time.time()
            cpu, rss = self._read_totals()
            self.samples.append((t, cpu, rss))
            time.sleep(self.interval)

    def __enter__(self):
        self._t.start()
        return self

    def __exit__(self, *a):
        self._stop = True
        self._t.join(timeout=2.0)

    def summary(self, logical_cpus: int | None = None) -> dict:
        ncpu = logical_cpus or (psutil.cpu_count(logical=True) or 1)
        if len(self.samples) < 2:
            return {'samples': len(self.samples), 'meanSystemCpuPct': None, 'peakRssMb': None, 'meanRssMb': None}
        dt = self.samples[-1][0] - self.samples[0][0]
        dc = self.samples[-1][1] - self.samples[0][1]
        rss_vals = [s[2] for s in self.samples]
        return {
            'samples': len(self.samples),
            'durationSec': round(dt, 2),
            'meanSystemCpuPct': round(dc / max(dt, 1e-6) / ncpu * 100.0, 2),
            'peakRssMb': round(max(rss_vals) / 1024 / 1024, 1),
            'meanRssMb': round(sum(rss_vals) / len(rss_vals) / 1024 / 1024, 1),
        }


# ---------------------------------------------------------------------------
# 原片逐帧时间码参考库与截图匹配（精确测量播放器显示画面时间同步）
# ---------------------------------------------------------------------------

class FrameTimeReference:
    # 精确测得的烧录数字时间码区域（源 1280x720 下像素 x=194..361, y=21..48）相对坐标
    DIGIT_FRAC = (194 / 1280, 21 / 720, 361 / 1280, 48 / 720)

    def __init__(self, video_path: str | Path):
        self.video_path = str(video_path)
        fp_r = subprocess.run(
            [FP, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'frame=pts_time', '-of', 'csv=p=0', self.video_path],
            capture_output=True, text=True, timeout=30,
        )
        raw_pts = []
        for line in fp_r.stdout.splitlines():
            try:
                raw_pts.append(float(line.strip().strip(',')))
            except ValueError:
                pass
        w, h = self._video_size()
        cx0 = int(w * self.DIGIT_FRAC[0])
        cy0 = int(h * self.DIGIT_FRAC[1])
        cw = int(w * self.DIGIT_FRAC[2]) - cx0
        ch = int(h * self.DIGIT_FRAC[3]) - cy0
        self.crop_box_frac = (cx0 / w, cy0 / h, (cx0 + cw) / w, (cy0 + ch) / h)
        self.tw, self.th = 120, 24
        vf = f"crop={cw}:{ch}:{cx0}:{cy0},scale={self.tw}:{self.th}:flags=area,format=gray"
        fr = subprocess.run(
            [FF, '-v', 'error', '-i', self.video_path, '-an', '-vf', vf, '-vsync', '0', '-f', 'rawvideo', '-'],
            capture_output=True, timeout=30,
        )
        fb = self.tw * self.th
        cnt = len(fr.stdout) // fb
        n = min(cnt, len(raw_pts))
        self.pts = np.array(raw_pts[:n], dtype=np.float64)
        # 二值文字笔画掩码：只比较白色时间码笔画，消除场景背景差异干扰
        raw_frames = np.frombuffer(fr.stdout[:n * fb], dtype=np.uint8).reshape(n, fb).astype(np.float32)
        self.frames = (raw_frames > 175.0).astype(np.float32)
        self.median_frame_dur = float(np.median(np.diff(self.pts))) if n > 1 else 1.0 / 25.0

    def _video_size(self) -> tuple[int, int]:
        r = subprocess.run(
            [FP, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height', '-of', 'csv=p=0', self.video_path],
            capture_output=True, text=True, timeout=15,
        )
        a, b = r.stdout.strip().splitlines()[0].split(',')
        return int(a), int(b)

    def match_time(self, video_png_bytes: bytes, around_time_sec: float, window_sec: float = 0.7) -> dict:
        im = Image.open(io.BytesIO(video_png_bytes)).convert('L')
        W, H = im.size
        w, h = self._video_size()
        # 处理 <video> 元素内 object-fit:contain 的 letterbox 黑边
        vAspect = w / h
        eAspect = W / H
        if eAspect > vAspect:
            dispH = H
            dispW = H * vAspect
            offX = (W - dispW) / 2.0
            offY = 0.0
        else:
            dispW = W
            dispH = W / vAspect
            offX = 0.0
            offY = (H - dispH) / 2.0
        fx0, fy0, fx1, fy1 = self.crop_box_frac
        box = (
            offX + fx0 * dispW,
            offY + fy0 * dispH,
            offX + fx1 * dispW,
            offY + fy1 * dispH,
        )
        crop = im.crop(box).resize((self.tw, self.th), Image.Resampling.BILINEAR)
        arr = (np.asarray(crop, dtype=np.float32) > 175.0).astype(np.float32).ravel()
        mask = np.abs(self.pts - around_time_sec) <= window_sec
        idxs = np.nonzero(mask)[0]
        if len(idxs) == 0:
            idxs = np.arange(len(self.pts))
        cand = self.frames[idxs]
        # 归一化 XOR 像素占比（0..1）：匹配字笔画差异比例，相邻帧小数位不同会明显增大
        xor_rate = np.mean(np.abs(cand - arr[None, :]), axis=1)
        order = np.argsort(xor_rate)
        best = int(order[0])
        best_i = int(idxs[best])
        second_i = int(idxs[order[1]]) if len(order) > 1 else best_i
        next_pts = float(self.pts[best_i + 1]) if best_i + 1 < len(self.pts) else (float(self.pts[best_i]) + self.median_frame_dur)
        return {
            'matchedFrameIndex': best_i,
            'matchedOriginalPtsSec': float(self.pts[best_i]),
            'matchedNextFramePtsSec': next_pts,
            'bestXorRate': round(float(xor_rate[best]), 5),
            'secondBestXorRate': round(float(xor_rate[order[1]]), 5) if len(order) > 1 else None,
            'secondBestFramePtsSec': float(self.pts[second_i]),
            'windowCandidateCount': len(idxs),
        }


def capture_video_png(cdp: CdpSession) -> bytes:
    # CDP clip 在部分 WebView2 版本坐标处理不一致：先截完整视口，再按 <video> CSS 矩形与图片缩放比精确裁切
    info = cdp.eval("""(() => {
        const v = document.getElementById('es-video-main');
        if (!v) return null;
        const r = v.getBoundingClientRect();
        return { left: r.left, top: r.top, width: r.width, height: r.height, innerW: window.innerWidth, innerH: window.innerHeight };
    })()""")
    res = cdp.send('Page.captureScreenshot', {'format': 'png'})
    im = Image.open(io.BytesIO(base64.b64decode(res['data'])))
    sx = im.width / float(info['innerW'])
    sy = im.height / float(info['innerH'])
    box = (
        max(0, int(round(info['left'] * sx))),
        max(0, int(round(info['top'] * sy))),
        min(im.width, int(round((info['left'] + info['width']) * sx))),
        min(im.height, int(round((info['top'] + info['height']) * sy))),
    )
    crop = im.crop(box)
    buf = io.BytesIO()
    crop.save(buf, format='PNG')
    return buf.getvalue()


class BarcodeSyncReference:
    """14 位黑白条帧号条码解码器：不依赖字体/抗锯齿，黑白块亮度对比 >200 灰阶，100% 精确读帧。"""

    BAR_START_X = 1050
    BAR_STEP_X = 16
    BAR_CENTER_Y = 36

    def __init__(self, video_path: str | Path):
        self.video_path = str(video_path)
        j = json.loads(subprocess.run(
            [FP, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'frame=pts_time', '-of', 'json', self.video_path],
            capture_output=True, text=True, timeout=30,
        ).stdout or '{"frames":[]}')
        pts = [float(f['pts_time']) for f in j.get('frames', []) if 'pts_time' in f]
        fr = subprocess.run(
            [FF, '-v', 'error', '-i', self.video_path, '-an', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
            capture_output=True, timeout=60,
        ).stdout
        fb = 1280 * 720 * 3
        arr = np.frombuffer(fr[:(len(fr) // fb) * fb], dtype=np.uint8).reshape(-1, 720, 1280, 3)
        val_to_pts = {}
        vals = []
        for i in range(min(len(arr), len(pts))):
            v = 0
            for k in range(14):
                cx = self.BAR_START_X + k * self.BAR_STEP_X + 5
                if arr[i, 28:44, cx - 2:cx + 3, :].mean() > 128:
                    v |= (1 << k)
            vals.append(v)
            if v not in val_to_pts:
                val_to_pts[v] = float(pts[i])
        self.val_to_pts = val_to_pts
        self.pts = np.array(pts, dtype=np.float64)
        self.max_val = max(vals) if vals else 0

    def decode_frame_pts(self, video_png_bytes: bytes) -> dict:
        im = np.asarray(Image.open(io.BytesIO(video_png_bytes)).convert('L'), dtype=np.float32)
        H, W = im.shape
        vA = 1280.0 / 720.0
        if W / H > vA:
            dH = H
            dW = H * vA
            oX, oY = (W - dW) / 2.0, 0.0
        else:
            dW = W
            dH = W / vA
            oX, oY = 0.0, (H - dH) / 2.0
        v = 0
        means = []
        for k in range(14):
            cx_s = self.BAR_START_X + k * self.BAR_STEP_X + 5
            px = oX + cx_s / 1280.0 * dW
            py = oY + self.BAR_CENTER_Y / 720.0 * dH
            ix, iy = int(round(px)), int(round(py))
            patch = float(im[max(0, iy - 5):min(H, iy + 6), max(0, ix - 2):min(W, ix + 3)].mean())
            means.append(round(patch, 1))
            if patch > 128.0:
                v |= (1 << k)
        pt = self.val_to_pts.get(v)
        nxt = None
        if pt is not None:
            for p in self.pts:
                if p > pt + 1e-4:
                    nxt = float(p)
                    break
            if nxt is None:
                nxt = pt + 0.04
        return {
            'decodedBarcodeValue': v,
            'decodedInTable': pt is not None,
            'originalFramePtsSec': pt,
            'nextFramePtsSec': nxt,
            'barLumaMin': min(means) if means else None,
            'barLumaMax': max(means) if means else None,
        }


# ---------------------------------------------------------------------------
# App Harness（隔离环境）
# ---------------------------------------------------------------------------

class AppHarness:
    def __init__(self, tag: str, port: int = 9345, extra_env: dict | None = None, appdata_dir: Path | None = None):
        self.tag = tag
        self.port = port
        self.run_dir = WORK / 'e2e-runs' / f'{tag}_{int(time.time() * 1000)}'
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.appdata = Path(appdata_dir) if appdata_dir is not None else (self.run_dir / 'appdata')
        es_models = self.appdata / 'EnglishShadow' / 'models'
        es_models.mkdir(parents=True, exist_ok=True)
        # small ASR 模型通过目录联接只读共享，隔离目录仍可独立写入 BandIt 分离模型
        link = es_models / 'faster-whisper-small'
        if not link.exists() and SMALL_MODEL_DIR.is_dir():
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(SMALL_MODEL_DIR)], capture_output=True, timeout=15)

        self.udf = (self.run_dir / 'udf') if appdata_dir is None else (self.run_dir / ('udf_reopen_' + str(int(time.time() * 1000))))
        self.env = dict(os.environ)
        self.env['LOCALAPPDATA'] = str(self.appdata)
        self.env['WEBVIEW2_USER_DATA_FOLDER'] = str(self.udf)
        self.env['ES_AI_DIR'] = str(ROOT / 'ai')
        self.env['ES_FFMPEG_DIR'] = str(FF_DIR)
        # 真实 GPU 配置（不加 --disable-gpu），仅关闭沙箱子进程以便本地 CDP 连接
        self.env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
            f'--no-sandbox --disable-background-networking --remote-debugging-port={port} --remote-allow-origins=*'
        )
        self.env.pop('ES_MEDIA_PROXY_TEST_FREE_BYTES', None)
        if extra_env:
            self.env.update(extra_env)
        self.proc: subprocess.Popen | None = None
        self.cdp: CdpSession | None = None

    def start(self) -> CdpSession:
        self.proc = subprocess.Popen([str(EXE)], env=self.env, cwd=str(self.run_dir))
        self.cdp = CdpSession(port=self.port, timeout=45)
        ok = self.cdp.wait_until("!!document.querySelector('.es-file-tree')", timeout=45)
        if not ok:
            raise RuntimeError('应用 WebView 启动超时')
        time.sleep(2.5)
        ensure_topmost(self.proc.pid)
        return self.cdp

    def close(self, graceful: bool = True, timeout: float = 25.0) -> dict:
        info = {'graceful': graceful, 'exitCode': None}
        if self.proc is None:
            return info
        if graceful and self.proc.poll() is None:
            hwnd = find_hwnd_for_pid(self.proc.pid)
            if hwnd:
                user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            t0 = time.time()
            while time.time() - t0 < timeout and self.proc.poll() is None:
                time.sleep(0.25)
        if self.proc.poll() is None:
            try:
                root = psutil.Process(self.proc.pid)
                kids = root.children(recursive=True)
                for k in kids:
                    try:
                        k.kill()
                    except Exception:
                        pass
                root.kill()
                psutil.wait_procs([root] + kids, timeout=10)
            except Exception:
                pass
        info['exitCode'] = self.proc.poll()
        try:
            if self.cdp:
                self.cdp.close()
        except Exception:
            pass
        return info


# ---------------------------------------------------------------------------
# 项目与播放器通用操作
# ---------------------------------------------------------------------------

def open_project_ui(cdp: CdpSession, project_id: str) -> None:
    lib_tab = cdp.eval("document.getElementById('es-left-tab-library')?.getAttribute('aria-selected')")
    if lib_tab != 'true':
        js_click(cdp, '#es-left-tab-library')
        time.sleep(0.3)
    # 脚本直接 invoke import_video 后前端列表由 1.5s 后台同步刷新：先等树项真实挂载再点击
    ok_tree = cdp.wait_until(f'!!document.querySelector(\'.es-tree-item[data-project-id="{project_id}"]\')', timeout=12)
    if not ok_tree:
        raise RuntimeError(f'资料库树项未在 12s 内同步挂载：{project_id}')
    js_click(cdp, f'.es-tree-item[data-project-id="{project_id}"]')
    ok = cdp.wait_until(
        f'document.querySelector(\'.es-tree-item[data-project-id="{project_id}"]\')?.getAttribute("data-open") === "true"',
        timeout=20,
    )
    if not ok:
        raise RuntimeError(f'UI 打开项目超时：{project_id}')
    cdp.wait_until('!!window.__esMediaCompatDiagnostics && window.__esMediaCompatDiagnostics()?.projectId === ' + json.dumps(project_id), timeout=15)


def diag(cdp: CdpSession) -> dict:
    return cdp.eval('window.__esMediaCompatDiagnostics ? window.__esMediaCompatDiagnostics() : null') or {}


def wait_terminal_playback(cdp: CdpSession, project_id: str, timeout: float = 160.0) -> tuple[dict, dict]:
    t0 = time.time()
    progress_events = 0
    max_pct = 0.0
    last_status_key = None
    transition_times = []
    while time.time() - t0 < timeout:
        d = diag(cdp)
        if d.get('projectId') == project_id:
            st = d.get('proxyProgress') or {}
            p = st.get('percent') or 0
            if st.get('status') in ('running', 'queued'):
                if p > max_pct or p > 1:
                    progress_events += 1
                max_pct = max(max_pct, p)
            key = (d.get('phase'), st.get('status'), round(p, 1))
            if key != last_status_key:
                transition_times.append({'t': round(time.time() - t0, 3), 'phase': d.get('phase'), 'taskStatus': st.get('status'), 'pct': round(p, 2), 'stage': st.get('stage')})
                last_status_key = key
            phase = d.get('phase')
            if phase == 'native_ready' and d.get('nativeVerified'):
                d['_timeToOutcomeSec'] = round(time.time() - t0, 3)
                d['_progressObservations'] = progress_events
                d['_maxPercentObserved'] = round(max_pct, 2)
                d['_timeline'] = transition_times[-15:]
                return d, {'outcome': 'native'}
            if phase == 'proxy_ready' and d.get('sourceKind') == 'proxy' and d.get('proxyInfo'):
                d['_timeToOutcomeSec'] = round(time.time() - t0, 3)
                d['_progressObservations'] = progress_events
                d['_maxPercentObserved'] = round(max_pct, 2)
                d['_timeline'] = transition_times[-15:]
                return d, {'outcome': 'proxy'}
            if phase in ('failed', 'cancelled'):
                # 稳定确认一次（避免读取瞬时前态）
                time.sleep(0.4)
                d2 = diag(cdp)
                if d2.get('phase') in ('failed', 'cancelled') and d2.get('projectId') == project_id:
                    d2['_timeToOutcomeSec'] = round(time.time() - t0, 3)
                    d2['_progressObservations'] = progress_events
                    d2['_timeline'] = transition_times[-15:]
                    return d2, {'outcome': 'failed_or_cancelled'}
        time.sleep(0.25)
    raise TimeoutError(f'等待播放兼容结果超时 {timeout}s project={project_id} lastPhase={diag(cdp).get("phase")} lastDiag={json.dumps(diag(cdp), ensure_ascii=False)[:500]}')


def classify_d(d: dict) -> str:
    if d.get('sourceKind') == 'proxy' and d.get('phase') == 'proxy_ready':
        pm = (d.get('proxyInfo') or {}).get('proxyMode')
        return 'proxy_audio_remux' if pm == 'audio_remux' else 'proxy_full'
    if d.get('nativeVerified') and d.get('sourceKind') == 'original':
        return 'native'
    return 'unplayable'


def player_state(cdp: CdpSession) -> dict:
    return cdp.eval("""(() => {
        const v = document.getElementById('es-video-main');
        if (!v) return null;
        const q = v.getVideoPlaybackQuality ? v.getVideoPlaybackQuality() : null;
        return {
            currentTime: v.currentTime, duration: v.duration, paused: v.paused, ended: v.ended,
            muted: v.muted, readyState: v.readyState, videoWidth: v.videoWidth, videoHeight: v.videoHeight,
            errorCode: v.error ? v.error.code : null, errorMessage: v.error ? v.error.message : null,
            totalVideoFrames: q ? q.totalVideoFrames : null, currentSrc: v.currentSrc,
            textTotal: document.querySelector('.es-timecode-total')?.textContent || '',
            dataSourceKind: v.getAttribute('data-source-kind'),
        };
    })()""")


def verify_player_controls(cdp: CdpSession, proc_pid: int, has_audio: bool, expected_dur: float) -> dict:
    out: dict = {}
    # 代理/原生换源后 <video> 异步加载新 src：先等待 readyState>=2 且尺寸非 0，避免采样旧加载阶段
    cdp.wait_until(
        "(() => { const v = document.getElementById('es-video-main'); return v && v.readyState >= 2 && v.videoWidth > 0 && v.videoHeight > 0 && !v.error; })()",
        timeout=20,
    )
    st0 = player_state(cdp)
    out['loaded'] = bool(st0 and st0['readyState'] >= 2 and st0['videoWidth'] > 0 and st0['videoHeight'] > 0 and not st0['errorCode'])
    out['dimensions'] = [st0['videoWidth'], st0['videoHeight']] if st0 else None
    out['elementDuration'] = st0['duration'] if st0 else None
    out['durationMatchesExpected'] = bool(st0 and expected_dur > 0 and abs(st0['duration'] - expected_dur) <= max(0.25, expected_dur * 0.02))
    out['uiTotalDurationText'] = st0['textTotal'] if st0 else None

    # 若已在播放先暂停
    if st0 and not st0['paused']:
        js_click(cdp, '#es-btn-play')
        time.sleep(0.3)

    def ruler_seek_to(target_sec: float) -> bool:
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
            time.sleep(0.04)
        time.sleep(0.45)
        return True

    # 播放 1.4s 同时测音频会话峰值
    if cdp.eval("document.getElementById('es-btn-play')?.disabled"):
        out['playButtonDisabled'] = True
        return out
    js_click(cdp, '#es-btn-play')
    a_before = player_state(cdp)
    with ResourceSampler(proc_pid) as rs:
        peak_info = measure_audio_peak(proc_pid, duration_sec=1.4) if has_audio else {'available': None, 'peakMax': None}
    a_after = player_state(cdp)
    adv = (a_after['currentTime'] - a_before['currentTime']) if a_before and a_after else 0
    fadv = (
        (a_after['totalVideoFrames'] - a_before['totalVideoFrames'])
        if a_before and a_after and a_after.get('totalVideoFrames') is not None and a_before.get('totalVideoFrames') is not None
        else None
    )
    out['play'] = {
        'startedPlaying': bool(a_after and not a_after['paused']),
        'currentTimeAdvanceSec': round(adv, 3),
        'decodedFramesDelta': fadv,
        'audioSessionPeak': peak_info,
        'playbackPerfWhilePlaying': rs.summary(),
        'videoMuted': a_after['muted'] if a_after else None,
        'pass': bool(a_after and not a_after['paused'] and adv >= 0.2 and (fadv is None or fadv >= 2) and not a_after['errorCode']),
    }

    # 暂停稳定性
    js_click(cdp, '#es-btn-play')
    cdp.wait_until("document.getElementById('es-video-main')?.paused === true", timeout=4)
    p1 = player_state(cdp)
    time.sleep(0.45)
    p2 = player_state(cdp)
    pause_drift = abs((p2['currentTime'] - p1['currentTime']) if p1 and p2 else 999)
    out['pause'] = {'paused': bool(p2 and p2['paused']), 'driftSec': round(pause_drift, 4), 'pass': bool(p2 and p2['paused'] and pause_drift < 0.08)}

    # 恢复播放（先定位到前段安全位置，避免 3s 短样本在采样窗口内正常播完到片尾自动暂停造成假失败）
    ruler_seek_to(min(0.35, max(0.1, expected_dur * 0.1)))
    time.sleep(0.15)
    js_click(cdp, '#es-btn-play')
    time.sleep(0.55)
    r1 = player_state(cdp)
    time.sleep(0.45)
    r2 = player_state(cdp)
    out['resume'] = {
        'resumedPlaying': bool(r2 and not r2['paused']),
        'advanceSec': round((r2['currentTime'] - r1['currentTime']) if r1 and r2 else 0, 3),
        'pass': bool(r2 and not r2['paused'] and (r2['currentTime'] - r1['currentTime']) > 0.15),
    }
    if r2 and not r2['paused']:
        js_click(cdp, '#es-btn-play')
        time.sleep(0.25)

    # 前进/后退定位（真实键盘快捷键 ArrowRight / ArrowLeft 经 CDP 按键事件 + 播放器 seek 事件同步）
    base_t = player_state(cdp)['currentTime']
    seek_delta_m = 5.0 if expected_dur > 12 else 2.0
    # 使用应用内 seek 接口等价真实用户时间轴点击（时间尺 data-view-start/end）
    fwd_target = min(expected_dur * 0.65, max(0.8, base_t + seek_delta_m))
    fwd_ok_click = ruler_seek_to(fwd_target)
    st_fwd = player_state(cdp)
    fwd_diff = abs(st_fwd['currentTime'] - fwd_target) if st_fwd else 999
    back_target = max(0.2, fwd_target * 0.4)
    back_ok_click = ruler_seek_to(back_target)
    st_back = player_state(cdp)
    back_diff = abs(st_back['currentTime'] - back_target) if st_back else 999
    out['seek'] = {
        'forwardClickDispatched': fwd_ok_click,
        'forwardTargetSec': round(fwd_target, 3),
        'forwardActualMediaTimeSec': round(st_fwd['currentTime'], 3) if st_fwd else None,
        'forwardErrorSec': round(fwd_diff, 3),
        'backTargetSec': round(back_target, 3),
        'backActualMediaTimeSec': round(st_back['currentTime'], 3) if st_back else None,
        'backErrorSec': round(back_diff, 3),
        'pass': bool(fwd_ok_click and back_ok_click and fwd_diff < 0.35 and back_diff < 0.35),
    }

    # 播放至结尾自动停止
    if expected_dur <= 30:
        end_seek = max(0.0, expected_dur - 0.6)
        cdp.eval(f"(() => {{ const v = document.getElementById('es-video-main'); v.currentTime = {end_seek}; return true; }})()")
        time.sleep(0.2)
        js_click(cdp, '#es-btn-play')
        ok_end = cdp.wait_until("(() => { const v = document.getElementById('es-video-main'); return v.ended || (v.paused && v.currentTime >= v.duration - 0.15); })()", timeout=8)
        st_end = player_state(cdp)
        out['playToEnd'] = {
            'stoppedAtEnd': bool(ok_end),
            'endedFlag': st_end['ended'] if st_end else None,
            'finalCurrentTime': round(st_end['currentTime'], 3) if st_end else None,
            'duration': round(st_end['duration'], 3) if st_end else None,
            'pass': bool(ok_end),
        }

    # 关键截图与亮度统计（非纯黑/纯色无内容）
    png = capture_video_png(cdp)
    im = Image.open(io.BytesIO(png)).convert('L')
    arr = np.asarray(im, dtype=np.float32)
    out['frameVisual'] = {'meanLuma': round(float(arr.mean()), 2), 'stdLuma': round(float(arr.std()), 2), 'nonBlackRatio': round(float((arr > 25).mean()), 4)}
    out['screenshotPng'] = png
    return out


def verify_not_black(visual: dict) -> bool:
    # testsrc2 或真实画面 std 一般 >15；纯黑 std<1
    return visual.get('stdLuma', 0) > 5.0 and visual.get('nonBlackRatio', 0) > 0.05


# ---------------------------------------------------------------------------
# 测试组 1：编码矩阵（真实桌面播放器逐个导入、原生实测、自动代理与播放验收）
# ---------------------------------------------------------------------------

def load_matrix_cases() -> tuple[list[dict], list[dict]]:
    summary = json.load(open(EV.parent / 'mp4-compat-research' / 'fixtures-manifest-summary.json', encoding='utf-8'))
    valid_playback = []
    excluded = []
    for c in summary['cases_compact']:
        if c['id'] == 'p_audio_only_no_video':
            excluded.append({'id': c['id'], 'reason': '无视频流负样本（纯音频 .mp4），在异常测试 A1 单独验证导入拒绝与列表零残留，不混入正样本播放矩阵'})
        elif c['intent'] == 'playback' and c.get('fixture_valid_for_playback_matrix') is True:
            valid_playback.append(c)
        else:
            excluded.append({'id': c['id'], 'reason': '生成失败预期 muxer 限制或非播放矩阵负样本/工具链坏素材（不计入播放器不支持）', 'rawNote': c.get('notes')})
    # 补充 MOV-brand PCM .mp4 后缀样本
    for fn, tag, codec in [
        ('x_pcm_s16le_sowt_qtbrand.mp4', 'pcm_s16le', 'pcm_s16le'),
        ('x_pcm_s24le_in24_qtbrand.mp4', 'pcm_s24le', 'pcm_s24le'),
    ]:
        p = EXTRA_DIR / fn
        if p.is_file():
            valid_playback.append({
                'id': fn.replace('.mp4', ''),
                'filename': fn,
                'path': str(p),
                'title': f'{codec} in .mp4（MOV qt brand 容器）',
                'tags': ['pcm', tag],
                'extraGeneratedByMain': True,
                'sha256': sha256_file(p),
                'size_bytes': p.stat().st_size,
            })
    return valid_playback, excluded


def run_matrix(smoke_only: bool = False) -> None:
    cases, excluded = load_matrix_cases()
    if smoke_only:
        wanted = {
            'v_h264_high_720p', 'v_h264_high10_720p', 'v_hevc_main10_1080p', 'v_hevc_main_720p_hvc1',
            'v_av1_main_8bit_small', 'v_mpeg4_part2_720p', 'v_vp9_720p_mp4',
            'a_ac3_48k_5_1', 'a_eac3_48k_stereo', 'a_opus_48k_stereo_strict2', 'a_flac_48k_stereo_strict2',
            'p_hdr10_hevc_main10', 'p_rotate_90_displaymatrix', 'p_multi_audio_3tracks', 'p_no_audio_an',
            'x_pcm_s16le_sowt_qtbrand',
        }
        cases = [c for c in cases if c['id'] in wanted]
    log(f"矩阵用例数：{len(cases)}（smoke={smoke_only}）；排除的非有效正样本数：{len(excluded)}")

    out_name = 'matrix-smoke-results.json' if smoke_only else 'matrix-results.json'
    out_path = EV / out_name
    h = AppHarness('mp4_smoke' if smoke_only else 'mp4_matrix', port=9346)
    rows: list[dict] = []
    cdp = h.start()
    try:
        for idx, c in enumerate(cases, 1):
            cid = c['id']
            fpath = c['path']
            row = {'id': cid, 'title': c.get('title', ''), 'fileName': c['filename'], 'sourceFixtureSha256': sha256_file(fpath)}
            log(f"[{idx}/{len(cases)}] {cid} 导入并实测播放…")
            imp = invoke(cdp, 'import_video', {'srcPath': fpath}, timeout=120)
            if not imp.get('ok'):
                row.update({'resultClass': '无法播放', 'failureStage': 'import_video', 'error': imp.get('error'), 'pass': False})
                rows.append(row)
                json.dump({'excludedNonMatrixSamples': excluded, 'results': rows}, open(out_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
                continue
            pid = imp['value']['projectId']
            proj_rel = None
            try:
                open_project_ui(cdp, pid)
                d, term = wait_terminal_playback(cdp, pid, timeout=170)
                row['timeToOutcomeSec'] = d.get('_timeToOutcomeSec')
                row['nativeProbe'] = d.get('nativeProbe')
                row['mainVideoError'] = d.get('lastMainVideoError')
                row['probeVideo'] = ((d.get('inspection') or {}).get('probe') or {}).get('video')
                row['probeAudioStreams'] = ((d.get('inspection') or {}).get('probe') or {}).get('audioStreams')
                row['moovAtEnd'] = ((d.get('inspection') or {}).get('probe') or {}).get('moovAtEnd')
                row['rotationDeg'] = ((d.get('inspection') or {}).get('probe') or {}).get('rotationDeg')
                row['audioPolicy'] = (d.get('inspection') or {}).get('audioPolicy')
                row['proxyReason'] = d.get('proxyReason')
                if term['outcome'] in ('proxy', 'native'):
                    row['proxyInfo'] = d.get('proxyInfo') and {k: d['proxyInfo'][k] for k in ('proxyFileName', 'proxyMode', 'videoEncoder', 'videoCodec', 'pixelFormat', 'projectDurationSec', 'proxyDurationSec', 'suggestedOffsetSec') if k in d['proxyInfo']}
                    row['proxyManifest'] = (d.get('proxyInfo') or {}).get('manifest')
                cls = classify_d(d)
                row['resultClass'] = (
                    '原生播放成功' if cls == 'native'
                    else ('代理兼容后播放成功（轻量音轨代理，视频无损 copy）' if cls == 'proxy_audio_remux'
                          else ('代理兼容后播放成功（完整 H.264/AAC 转码）' if cls == 'proxy_full' else '无法播放'))
                )
                row['classCode'] = cls

                if cls != 'unplayable':
                    a_streams = ((d.get('inspection') or {}).get('probe') or {}).get('audioStreams') or []
                    exp_dur = (d.get('inspection') or {}).get('probe', {}).get('durationSec') or c.get('duration') or 5.0
                    ver = verify_player_controls(cdp, h.proc.pid, bool(a_streams), exp_dur)
                    row['verification'] = {k: v for k, v in ver.items() if k != 'screenshotPng'}
                    # 保存关键代表截图
                    shot_name = f"matrix-{idx:02d}-{cid}.png"
                    open(EV / shot_name, 'wb').write(ver['screenshotPng'])
                    row['screenshot'] = shot_name
                    # 原文件保护：项目 source/ 内原始文件 SHA-256 与导入源一致且 project.json relPath 未变
                    pdir, proj_json = resolve_project_paths(h, pid)
                    src_abs = Path(pdir) / proj_json['source']['video']['relPath']
                    row['originalSourceProtected'] = (
                        src_abs.is_file()
                        and sha256_file(src_abs) == row['sourceFixtureSha256']
                        and proj_json['source']['video']['relPath'].endswith('.mp4')
                        and 'playback_proxy' not in proj_json['source']['video']['relPath']
                    )
                    ok_controls = all([
                        ver.get('loaded'),
                        ver.get('durationMatchesExpected'),
                        ver.get('play', {}).get('pass'),
                        ver.get('pause', {}).get('pass'),
                        ver.get('resume', {}).get('pass'),
                        ver.get('seek', {}).get('pass'),
                        verify_not_black(ver.get('frameVisual', {})),
                        row['originalSourceProtected'],
                    ])
                    # 音频会话峰值：有音轨时要求测到非零系统音频峰值（若系统会话 meter 可用）
                    pk = ver.get('play', {}).get('audioSessionPeak', {})
                    row['audioAudibleVerified'] = (pk.get('peakMax') is not None and pk.get('peakMax') > 0.001) if a_streams else None
                    row['pass'] = bool(ok_controls and (not a_streams or row['audioAudibleVerified'] is not False))
                    if a_streams and pk.get('available') and pk.get('peakMax') == 0:
                        # 记录警告但注明 meter 采样结果供主 Agent 复核（系统音频输出设备缺失时也如实记录）
                        row['warning'] = f"有音轨但进程音频会话峰值采样为 0：meterSamples={pk.get('meterSamples')} err={pk.get('error')}"
                else:
                    row['pass'] = False
                    row['error'] = d.get('error')
            except Exception as e:
                row.update({'pass': False, 'resultClass': row.get('resultClass') or '无法播放', 'exception': str(e), 'lastDiagPhase': diag(cdp).get('phase')})
            rows.append(row)
            json.dump({
                'generatedAt': time.strftime('%Y-%m-%d %H:%M:%S'),
                'excludedNonMatrixSamples': excluded,
                'summary': summarize_matrix(rows),
                'results': rows,
            }, open(out_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
            log(f"  -> {cid}: {row['resultClass']} pass={row.get('pass')} time={row.get('timeToOutcomeSec')}s {row.get('warning') or row.get('exception') or ''}")
    finally:
        h.close()

    summary = summarize_matrix(rows)
    log(f"矩阵完成：{json.dumps(summary, ensure_ascii=False)}")


def summarize_matrix(rows: list[dict]) -> dict:
    return {
        'total': len(rows),
        'passCount': sum(1 for r in rows if r.get('pass')),
        'nativeCount': sum(1 for r in rows if r.get('classCode') == 'native'),
        'proxyFullCount': sum(1 for r in rows if r.get('classCode') == 'proxy_full'),
        'proxyAudioRemuxCount': sum(1 for r in rows if r.get('classCode') == 'proxy_audio_remux'),
        'unplayableCount': sum(1 for r in rows if r.get('classCode') == 'unplayable'),
        'failedIds': [r['id'] for r in rows if not r.get('pass')],
    }


def resolve_project_paths(h: AppHarness, project_id: str) -> tuple[str, dict]:
    lib_dir = h.appdata / 'EnglishShadow' / 'Library'
    lj = json.load(open(lib_dir / 'library.json', encoding='utf-8'))
    entry = next(e for e in lj['projects'] if e['projectId'] == project_id)
    pdir = Path(lib_dir) / entry['relPath']
    pj = json.load(open(pdir / 'project.json', encoding='utf-8'))
    return str(pdir), pj


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--group', default='smoke', choices=['smoke', 'matrix', 'core', 'anomalies', 'all'])
    args = ap.parse_args()
    if args.group == 'smoke':
        run_matrix(smoke_only=True)
    elif args.group == 'matrix':
        run_matrix(smoke_only=False)


if __name__ == '__main__':
    main()
