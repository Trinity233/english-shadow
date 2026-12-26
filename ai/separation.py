#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BandIt v2 语音（对白）头 ONNX 音源分离模块（产品代码）。

- 引擎：BandIt v2 speech ONNX（仅 1 个 ONNX 文件，无需 torch）。
- 权重许可：CC BY-SA 4.0（不随安装包分发；用户主动下载或导入本地文件，严格校验 SHA-256）。
- 输出：
  - original_voice.wav：模型提取的对白（单声道 48 kHz IEEE float32 WAV）。
  - background.wav：逐声道残差背景（L - dialogue, R - dialogue），保留原片背景声的立体声声场；
    满足 original_voice + background == 原始混合（float32 精度内重构误差 ~1e-7）。
- 数学参数与听评验证过的 bandit_separate.py 完全一致：
  SR=48000, n_fft=2048, hop=512, hann(periodic), center=True, pad_mode=reflect,
  normalized=True (除以 sqrt(N_FFT)), onesided=True；8s 分块、步进默认 4s。
- 内存与磁盘安全：
  - STFT/ISTFT 按块流式处理，长区间频谱用 memmap 落临时盘，RAM 不随时长线性增长；
  - 输出先写入 `<sep_id>.tmp` 目录，全部校验通过后原子重命名为 `<sep_id>`；
  - 取消或异常只清理本次 `.tmp` 目录，绝不触碰原始混合音频与历史分离版本。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import onnxruntime as ort

from wav_io import FloatWavStreamWriter, read_wav_frames, read_wav_info

SR = 48000
N_FFT = 2048
HOP = 512
CHUNK_SEC = 8.0

MODEL_ID = "bandit-v2-speech"
MODEL_LABEL = "BandIt v2 Speech（影视对白分离）"
MODEL_DIR_NAME = "bandit-v2"
MODEL_FILE_NAME = "bandit_v2_speech.onnx"
MODEL_REPO = "gagni/bandit-v2-speech-onnx"
MODEL_URLS = [
    f"https://hf-mirror.com/{MODEL_REPO}/resolve/main/{MODEL_FILE_NAME}",
    f"https://huggingface.co/{MODEL_REPO}/resolve/main/{MODEL_FILE_NAME}",
]
EXPECTED_SIZE = 80_780_627
EXPECTED_SHA256 = "33a0c717281c33d582a6d958da12c7e50aa2a91281f0e8e525784b236bf509fb"

LICENSE_NAME = "CC BY-SA 4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by-sa/4.0/"
ATTRIBUTION = (
    "BandIt v2 — Speech (Dialogue) Head, ONNX export. "
    "Model by Karn N. Watcharasupat, Chih-Wei Wu and Iroro Orife (https://arxiv.org/abs/2407.07275, "
    "weights https://zenodo.org/records/12701995). "
    "ONNX export by rostrumstudios (https://huggingface.co/rostrumstudios/bandit-v2), "
    "mirrored byte-identically by https://huggingface.co/gagni/bandit-v2-speech-onnx. "
    "Training data: DnR v3 (CC BY-SA 4.0). Licensed under CC BY-SA 4.0 "
    "(https://creativecommons.org/licenses/by-sa/4.0/). "
    "Weight file is used unmodified; Background Audio is computed locally as original mix minus separated speech."
)

ATTRIBUTION_FILENAME = "ATTRIBUTION.txt"


def write_attribution_file(model_dir: Path) -> None:
    """随模型缓存目录落地署名与许可文件（对应 THIRD_PARTY_NOTICES §四 第 1 条）。"""
    content = (
        f"{ATTRIBUTION}\n\n"
        "Upstream links:\n"
        "- Code (Apache-2.0): https://github.com/kwatcharasupat/bandit-v2\n"
        "- Original weights (CC BY-SA 4.0): https://zenodo.org/records/12701995\n"
        "- ONNX export: https://huggingface.co/rostrumstudios/bandit-v2\n"
        "- Download mirror (byte-identical): https://huggingface.co/gagni/bandit-v2-speech-onnx\n"
        f"- License: {LICENSE_NAME} {LICENSE_URL}\n\n"
        "English Shadow does not redistribute these weights with its installer. "
        "They are downloaded or imported at the user's own action and verified against the upstream SHA-256.\n"
    )
    (model_dir / ATTRIBUTION_FILENAME).write_text(content, encoding="utf-8")

EmitFn = Callable[..., None]


class SeparationCancelled(Exception):
    """分离/下载被用户取消。"""


def sha256_file(path: str | Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk_size)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# 模型状态、下载与导入
# ---------------------------------------------------------------------------


class SeparationModelManager:
    """分离权重管理与 ONNX 会话缓存（同一时刻只保留一个分离会话）。"""

    def __init__(self, models_dir: str, emit: EmitFn) -> None:
        self.models_dir = models_dir
        self.emit = emit
        self._hash_cache: Tuple[str, int, int, str] | None = None
        self._session: Any = None
        self._session_provider: Optional[str] = None
        self._session_path: Optional[str] = None

    def model_dir(self) -> Path:
        return Path(self.models_dir) / MODEL_DIR_NAME

    def model_path(self) -> Path:
        return self.model_dir() / MODEL_FILE_NAME

    def sha256_of(self, path: Path) -> str:
        st = path.stat()
        key = (str(path), int(st.st_size), int(st.st_mtime_ns))
        if self._hash_cache and self._hash_cache[:3] == key:
            return self._hash_cache[3]
        digest = sha256_file(path)
        self._hash_cache = (key[0], key[1], key[2], digest)
        return digest

    def is_valid_model(self, path: Optional[Path] = None) -> bool:
        p = path or self.model_path()
        if not p.is_file():
            return False
        if p.stat().st_size != EXPECTED_SIZE:
            return False
        try:
            return self.sha256_of(p) == EXPECTED_SHA256
        except OSError:
            return False

    def status(self) -> Dict[str, Any]:
        p = self.model_path()
        valid = self.is_valid_model(p)
        if valid:
            write_attribution_file(self.model_dir())
        providers = list(ort.get_available_providers())
        return {
            "id": MODEL_ID,
            "label": MODEL_LABEL,
            "fileName": MODEL_FILE_NAME,
            "repo": MODEL_REPO,
            "approxMb": 77,
            "sizeBytes": EXPECTED_SIZE,
            "expectedSha256": EXPECTED_SHA256,
            "downloaded": valid,
            "sha256Verified": valid,
            "sizeBytesOnDisk": int(p.stat().st_size) if p.is_file() else 0,
            "sessionLoaded": self._session is not None,
            "loadedProvider": self._session_provider,
            "availableProviders": providers,
            "dmlAvailable": "DmlExecutionProvider" in providers,
            "license": LICENSE_NAME,
            "licenseUrl": LICENSE_URL,
            "attribution": ATTRIBUTION,
            "sourceUrl": MODEL_URLS[0],
            # 仅在已就绪时返回路径，供诊断/打开目录使用
            "localPath": str(p) if valid else None,
        }

    def download(self, token: Any) -> Dict[str, Any]:
        """从镜像下载模型并校验 SHA-256。已存在有效模型时不重复下载。"""
        target = self.model_path()
        if self.is_valid_model(target):
            write_attribution_file(self.model_dir())
            self.emit("model", kind="separation", modelId=MODEL_ID, phase="downloaded",
                      message="分离模型已就绪（SHA-256 校验通过）")
            return {**self.status(), "alreadyDownloaded": True}

        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f"{MODEL_FILE_NAME}.{os.getpid()}.part")
        errors: List[str] = []

        for url in MODEL_URLS:
            downloaded = 0
            t_start = time.time()
            last_emit = 0.0
            try:
                if tmp.exists():
                    tmp.unlink()
                self.emit("model", kind="separation", modelId=MODEL_ID, phase="downloading",
                          percent=0.0, downloadedBytes=0, totalBytes=EXPECTED_SIZE,
                          message=f"开始下载分离模型（{url.split('/')[2]}）")
                req = urllib.request.Request(url, headers={"User-Agent": "EnglishShadow/0.1"})
                with urllib.request.urlopen(req, timeout=45) as resp, open(tmp, "wb") as out:
                    total = int(resp.headers.get("Content-Length") or EXPECTED_SIZE)
                    while True:
                        if token.is_cancelled():
                            raise SeparationCancelled("分离模型下载已取消")
                        buf = resp.read(256 * 1024)
                        if not buf:
                            break
                        out.write(buf)
                        downloaded += len(buf)
                        now = time.time()
                        if now - last_emit >= 0.5:
                            last_emit = now
                            elapsed = max(now - t_start, 1e-3)
                            speed = downloaded / elapsed
                            eta = (total - downloaded) / speed if speed > 0 else None
                            pct = min(99.0, downloaded / max(total, 1) * 100.0)
                            self.emit(
                                "model", kind="separation", modelId=MODEL_ID,
                                phase="downloading", percent=round(pct, 1),
                                downloadedBytes=downloaded, totalBytes=total,
                                etaSec=round(eta, 1) if eta is not None else None,
                                message=f"正在下载分离模型 {pct:.0f}%",
                            )
                self.emit("model", kind="separation", modelId=MODEL_ID, phase="verifying",
                          percent=100.0, message="正在校验模型 SHA-256…")

                size_ok = tmp.stat().st_size == EXPECTED_SIZE
                digest = sha256_file(tmp) if size_ok else ""
                if not size_ok or digest != EXPECTED_SHA256:
                    raise RuntimeError(
                        f"下载文件校验失败（大小 {tmp.stat().st_size}，SHA-256 {digest[:12]}…）"
                    )
                os.replace(tmp, target)
                self._hash_cache = None
                write_attribution_file(self.model_dir())
                self.emit("model", kind="separation", modelId=MODEL_ID, phase="downloaded",
                          percent=100.0, message="分离模型下载完成，SHA-256 校验通过")
                return {**self.status(), "alreadyDownloaded": False}
            except SeparationCancelled:
                if tmp.exists():
                    tmp.unlink(missing_ok=True)  # type: ignore[call-arg]
                raise
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{url.split('/')[2]}: {exc}")
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass

        raise RuntimeError("分离模型下载失败。" + "；".join(errors) + "。也可点击「导入本地模型」选择已下载的 bandit_v2_speech.onnx。")

    def import_local(self, src_path: str) -> Dict[str, Any]:
        """导入用户本地的 .onnx 文件，严格校验官方权重 SHA-256。"""
        src = Path(src_path)
        if not src.is_file():
            raise ValueError(f"所选模型文件不存在：{src_path}")
        if src.suffix.lower() != ".onnx":
            raise ValueError("请选择 .onnx 模型文件")
        if src.stat().st_size != EXPECTED_SIZE:
            raise ValueError(
                f"文件大小不符（{src.stat().st_size} 字节，预期 {EXPECTED_SIZE} 字节）。"
                "本功能需要 BandIt v2 speech ONNX 权重（bandit_v2_speech.onnx）。"
            )
        digest = sha256_file(src)
        if digest != EXPECTED_SHA256:
            raise ValueError(
                f"模型 SHA-256 校验不通过（实际 {digest[:16]}…）。"
                "文件可能不是官方 BandIt v2 speech 权重或已损坏，为保护分离质量已拒绝导入。"
            )

        target = self.model_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        if self.is_valid_model(target):
            write_attribution_file(self.model_dir())
            return {**self.status(), "imported": True, "alreadyPresent": True}

        tmp = target.with_name(f"{MODEL_FILE_NAME}.{os.getpid()}.part")
        try:
            shutil.copyfile(src, tmp)
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)  # type: ignore[call-arg]
        self._hash_cache = None
        write_attribution_file(self.model_dir())
        self.emit("model", kind="separation", modelId=MODEL_ID, phase="downloaded",
                  percent=100.0, message="本地分离模型导入完成（SHA-256 校验通过）")
        return {**self.status(), "imported": True, "alreadyPresent": False}

    # ------------------------------------------------------------------
    # ONNX 会话缓存
    # ------------------------------------------------------------------

    def get_session(self, provider_pref: str = "auto") -> Tuple[Any, str, Optional[str]]:
        """返回 (session, provider_used, fallback_note)。同配置直接复用缓存会话。"""
        model_path = str(self.model_path())
        providers_avail = ort.get_available_providers()
        want_dml = provider_pref in ("auto", "dml") and "DmlExecutionProvider" in providers_avail

        # 若已有同 provider 且同模型文件的缓存会话，直接复用（省去 DML 约 27s 初始化）
        if self._session is not None and self._session_path == model_path:
            if want_dml and self._session_provider == "DmlExecutionProvider":
                return self._session, self._session_provider, None
            if not want_dml and self._session_provider == "CPUExecutionProvider":
                return self._session, self._session_provider, None

        self.release_session()

        opts = ort.SessionOptions()
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        opts.enable_mem_pattern = False

        fallback_note: Optional[str] = None
        if want_dml:
            try:
                sess = ort.InferenceSession(
                    model_path, sess_options=opts,
                    providers=["DmlExecutionProvider", "CPUExecutionProvider"],
                )
                actual = sess.get_providers()[0] if sess.get_providers() else "CPUExecutionProvider"
                if actual == "DmlExecutionProvider":
                    self._session = sess
                    self._session_provider = actual
                    self._session_path = model_path
                    return sess, actual, None
                fallback_note = f"DirectML 会话主 provider 为 {actual}，已改用 CPU"
                del sess
            except Exception as exc:  # noqa: BLE001
                fallback_note = f"DirectML 初始化失败（{exc}），已自动回退 CPU"
            self.emit("model", kind="separation", modelId=MODEL_ID, phase="loading",
                      message="DirectML 不可用，正在加载 CPU 分离会话…")

        opts_cpu = ort.SessionOptions()
        opts_cpu.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        sess = ort.InferenceSession(model_path, sess_options=opts_cpu, providers=["CPUExecutionProvider"])
        self._session = sess
        self._session_provider = "CPUExecutionProvider"
        self._session_path = model_path
        return sess, "CPUExecutionProvider", fallback_note

    def release_session(self) -> None:
        self._session = None
        self._session_provider = None
        self._session_path = None


# ---------------------------------------------------------------------------
# STFT / 分块推理 / ISTFT（与听评通过的 bandit_separate.py 数学等价）
# ---------------------------------------------------------------------------


def hann_periodic(n: int) -> np.ndarray:
    k = np.arange(n, dtype=np.float64)
    return 0.5 - 0.5 * np.cos(2.0 * np.pi * k / n)


def stft_reference(x: np.ndarray) -> np.ndarray:
    """与研究脚本逐行一致的参考 STFT（供单元测试比对）。"""
    pad = N_FFT // 2
    xp = np.pad(x, (pad, pad), mode="reflect")
    win = hann_periodic(N_FFT)
    n_frames = 1 + (len(xp) - N_FFT) // HOP
    frames = np.lib.stride_tricks.sliding_window_view(xp, N_FFT)[::HOP][:n_frames]
    return np.fft.rfft(frames * win, axis=-1) / np.sqrt(N_FFT)


def istft_reference(spec: np.ndarray, length: int) -> np.ndarray:
    """与研究脚本一致的参考 ISTFT（供单元测试比对）。"""
    win = hann_periodic(N_FFT)
    frames = np.fft.irfft(spec, n=N_FFT, axis=-1) * np.sqrt(N_FFT)
    out_len = (spec.shape[0] - 1) * HOP + N_FFT
    out = np.zeros(out_len, dtype=np.float64)
    wsum = np.zeros(out_len, dtype=np.float64)
    for i in range(spec.shape[0]):
        s = i * HOP
        out[s : s + N_FFT] += frames[i] * win
        wsum[s : s + N_FFT] += win * win
    out /= np.maximum(wsum, 1e-8)
    pad = N_FFT // 2
    return out[pad : pad + length]


def _stft_block(mono_reader: Callable[[int, int], np.ndarray], total: int, k0: int, k1: int, win: np.ndarray) -> np.ndarray:
    """计算区间第 [k0, k1) 帧的 STFT（区间边界 reflect padding），返回 complex64。"""
    pad = N_FFT // 2
    a0 = k0 * HOP - pad
    a1 = (k1 - 1) * HOP + pad + N_FFT
    lo = max(0, a0)
    hi = min(total, a1)
    m = mono_reader(lo, hi)
    left_pad = lo - a0
    right_pad = a1 - hi
    if m.shape[0] < N_FFT:
        raise ValueError("音频区间过短，无法进行 STFT")
    mp = np.pad(m, (left_pad, right_pad), mode="reflect")
    frames = np.lib.stride_tricks.sliding_window_view(mp, N_FFT)[::HOP][: k1 - k0]
    spec = np.fft.rfft(frames * win, axis=-1) / np.sqrt(N_FFT)
    return spec.astype(np.complex64)


def _istft_rows_to_range(
    masked_mm: np.ndarray,
    n_frames: int,
    range_len: int,
    g0: int,
    g1: int,
    win_2d: np.ndarray,
) -> np.ndarray:
    """
    精确计算区间样本 [g0, g1) 的 ISTFT（线性 overlap-add + 窗平方归一化）。
    利用 N_FFT = 4 * HOP 的整除关系，把重叠累加转化为 4 次不重叠的二维切片加法。
    """
    pad = N_FFT // 2
    # out 坐标（未裁掉前导 pad 的坐标）；行块留足余量保证 [r0*HOP, r1*HOP) 完整覆盖 [p0, p1)
    p0 = g0 + pad
    p1 = g1 + pad
    r0 = max(0, p0 // HOP - 4)
    r1 = (p1 + HOP - 1) // HOP + 4

    # 读取覆盖这些行的全部频谱帧（行 r 由帧 r, r-1, r-2, r-3 贡献）
    k_lo = max(0, r0 - 4)
    k_hi = min(n_frames, r1 + 4)
    block_spec = np.asarray(masked_mm[k_lo:k_hi])
    time_frames = (np.fft.irfft(block_spec, n=N_FFT, axis=-1) * np.sqrt(N_FFT)).astype(np.float32)
    # 先乘合成窗再 reshape，保持与 istft_reference 的 frames[i] * win 完全一致
    time_rows = time_frames.reshape(-1, 4, 512) * win_2d[None, :, :]

    acc = np.zeros((r1 - r0, 512), dtype=np.float32)
    wacc = np.zeros((r1 - r0, 512), dtype=np.float32)

    for j in range(4):
        # 帧 k 的第 j 个子行落在 out 的第 (k + j) 行；目标行范围为 [r0, r1)
        r_lo = max(r0, k_lo + j)
        r_hi = min(r1, k_hi + j)
        if r_hi > r_lo:
            src0 = r_lo - j - k_lo
            src1 = r_hi - j - k_lo
            acc[r_lo - r0 : r_hi - r0] += time_rows[src0:src1, j, :]

        # 权重累加：目标行 r 由帧 r-j 贡献（要求 0 <= r-j < n_frames）
        w_r_lo = max(r0, j)
        w_r_hi = min(r1, n_frames + j)
        if w_r_hi > w_r_lo:
            # ISTFT 窗平方归一化：wsum += win * win
            wacc[w_r_lo - r0 : w_r_hi - r0] += (win_2d[j] * win_2d[j])[None, :]

    norm = (acc / np.maximum(wacc, 1e-8)).reshape(-1)
    return norm[p0 - r0 * HOP : p1 - r0 * HOP]


def _run_inference_chunks(
    session: Any,
    spec_mm: np.ndarray,
    masked_mm: np.ndarray,
    chunk_frames: int,
    hop_frames: int,
    is_cancelled: Callable[[], bool],
    on_chunk: Callable[[int, int, float], None],
) -> None:
    n_frames = spec_mm.shape[0]
    n_bins = spec_mm.shape[1]
    win = np.hanning(chunk_frames).astype(np.float32)
    win = np.maximum(win, 1e-3)
    weight = np.zeros(n_frames, dtype=np.float32)

    start = 0
    idx = 0
    t_infer = time.time()
    while start < n_frames:
        if is_cancelled():
            raise SeparationCancelled("音源分离已取消")

        end = min(start + chunk_frames, n_frames)
        seg = np.asarray(spec_mm[start:end])
        real = np.real(seg).astype(np.float32)
        imag = np.imag(seg).astype(np.float32)
        inp = np.stack([real, imag], axis=-1)[None, ...]  # [1, frames, bins, 2]
        res = session.run(None, {session.get_inputs()[0].name: inp})[0]
        res = np.asarray(res)[0]
        # 输出布局为 [bins, frames, 2]，转换为 [frames, bins, 2]
        if res.ndim == 3 and res.shape[0] == n_bins and res.shape[1] != n_bins:
            res = np.transpose(res, (1, 0, 2))
        if res.shape[-1] == 2:
            out_spec = res[..., 0] + 1j * res[..., 1]
        else:
            out_spec = res
        if out_spec.shape[0] != end - start:
            raise RuntimeError(f"模型输出帧数异常：期望 {end - start}，实际 {out_spec.shape[0]}")

        masked_mm[start:end] += out_spec.astype(np.complex64) * win[: masked_mm[start:end].shape[0]][:, None].astype(np.complex64)
        weight[start:end] += win[: end - start]

        idx += 1
        processed_sec = (end * HOP) / float(SR)
        on_chunk(idx, processed_sec, time.time() - t_infer)
        if end >= n_frames:
            break
        start += hop_frames

    # 分块归一化，避免一次性占用大内存
    block = 16384
    for b0 in range(0, n_frames, block):
        b1 = min(n_frames, b0 + block)
        masked_mm[b0:b1] /= np.maximum(weight[b0:b1], 1e-6)[:, None].astype(np.complex64)
    masked_mm.flush()


def _close_mmap(mm: Any) -> None:
    if mm is None:
        return
    try:
        mm.flush()
    except Exception:  # noqa: BLE001
        pass
    try:
        if hasattr(mm, "_mmap") and mm._mmap is not None:
            mm._mmap.close()
    except Exception:  # noqa: BLE001
        pass


def _remove_scratch(scratch_dir: Path) -> None:
    """只删除本模块创建的已知临时频谱文件名，不使用递归删除。"""
    if not scratch_dir.exists():
        return
    for name in ("spec.f32c", "masked.f32c"):
        f = scratch_dir / name
        if f.exists():
            try:
                f.unlink()
            except OSError:
                pass
    try:
        scratch_dir.rmdir()
    except OSError:
        pass


def _remove_tmp_tree(tmp_dir: Path) -> None:
    """清理本次分离自己的 .tmp 目录：逐文件删除已知产物并 rmdir，绝不递归删目录。"""
    try:
        _remove_scratch(tmp_dir / "_scratch")
        for item in list(tmp_dir.iterdir()):
            if item.is_file() or item.is_symlink():
                try:
                    item.unlink()
                except OSError:
                    pass
        for sub in list(tmp_dir.iterdir()):
            if sub.is_dir():
                try:
                    sub.rmdir()
                except OSError:
                    pass
        tmp_dir.rmdir()
    except OSError:
        pass


def run_separate(
    model_mgr: SeparationModelManager,
    token: Any,
    params: Dict[str, Any],
    emit: EmitFn,
) -> Dict[str, Any]:
    """执行一个分离区间，原子发布独立结果目录。绝不修改输入 WAV。"""
    input_wav = params.get("inputWav")
    if not input_wav or not os.path.isfile(input_wav):
        raise ValueError(f"原始音频文件不存在：{input_wav}")

    out_dir_raw = params.get("outDir")
    if not out_dir_raw:
        raise ValueError("缺少输出目录 outDir")

    provider_pref = str(params.get("provider") or "auto").lower()
    if provider_pref not in ("auto", "dml", "cpu"):
        raise ValueError(f"不支持的运行设备选项：{provider_pref}")

    hop_sec = float(params.get("hopSec") or 4.0)
    if not (0.5 <= hop_sec <= CHUNK_SEC):
        raise ValueError(f"步进秒数须在 0.5~{CHUNK_SEC} 之间，当前 {hop_sec}")
    chunk_sec = float(params.get("chunkSec") or CHUNK_SEC)
    if not (2.0 <= chunk_sec <= 12.0):
        raise ValueError(f"分块秒数须在 2~12 之间，当前 {chunk_sec}")

    info = read_wav_info(input_wav)
    wav_sr = int(info["sampleRate"])
    if wav_sr != SR:
        raise ValueError(f"分离要求 {SR} Hz 输入 WAV，当前 {wav_sr} Hz")
    wav_duration = float(info["durationSec"])

    start_sec = float(params.get("startSec") or 0.0)
    end_sec = float(params.get("endSec") or 0.0)
    if not (math.isfinite(start_sec) and math.isfinite(end_sec)):
        raise ValueError("分离区间时间无效")
    start_sec = max(0.0, start_sec)
    end_sec = min(wav_duration, end_sec)
    range_len_sec = end_sec - start_sec
    if start_sec >= end_sec or range_len_sec < 1.0:
        raise ValueError(f"分离区间无效：{start_sec:.3f} ~ {end_sec:.3f}（时长须 ≥ 1 秒且未超出音频）")

    if not model_mgr.is_valid_model():
        raise ValueError("分离模型未就绪或校验未通过，请先下载或导入 BandIt v2 模型")

    s0_frame = int(round(start_sec * SR))
    range_samples = min(int(round(end_sec * SR)) - s0_frame, int(info["totalFrames"]) - s0_frame)
    if range_samples < SR:
        raise ValueError("分离区间不足 1 秒")

    # 输入指纹（文件大小 + mtime + 区间头尾采样哈希），结束后再次核对未改动
    st_before = os.stat(input_wav)

    # 目标目录：<outDir>/original_voice.wav 与 background.wav
    # 先在同级的 .tmp 目录构建，成功后原子改名为正式目录。
    final_dir = Path(out_dir_raw)
    final_dir.parent.mkdir(parents=True, exist_ok=True)
    if final_dir.exists():
        raise ValueError(f"目标分离目录已存在（拒绝覆盖旧版本）：{final_dir}")
    tmp_dir = final_dir.with_name(final_dir.name + ".tmp")
    if tmp_dir.exists():
        # 仅清理同名残留 .tmp 中的文件；若目录非空残留则拒绝复用，换用带随机后缀的新目录
        _remove_tmp_tree(tmp_dir)
        if tmp_dir.exists():
            tmp_dir = final_dir.with_name(f"{final_dir.name}.{int(time.time())}.tmp")
    tmp_dir.mkdir(parents=True)
    scratch_dir = tmp_dir / "_scratch"
    scratch_dir.mkdir()

    t_begin = time.time()
    sess: Any = None
    prov_used = ""
    fallback_note: Optional[str] = None
    metrics: Dict[str, Any] = {}
    published = False
    spec_mm: Any = None
    masked_mm: Any = None

    voice_writer: Optional[FloatWavStreamWriter] = None
    bg_writer: Optional[FloatWavStreamWriter] = None

    try:
        emit("model", kind="separation", modelId=MODEL_ID, phase="loading",
             message=f"正在初始化分离引擎（{provider_pref}）…")
        t_load = time.time()
        sess, prov_used, fallback_note = model_mgr.get_session(provider_pref)
        model_load_sec = time.time() - t_load

        if token.is_cancelled():
            raise SeparationCancelled("音源分离已取消")

        n_frames = 1 + range_samples // HOP
        n_bins = N_FFT // 2 + 1
        chunk_frames = max(1, int(round(chunk_sec * SR / HOP)))
        hop_frames = max(1, int(round(hop_sec * SR / HOP)))

        spec_path = str(scratch_dir / "spec.f32c")
        masked_path = str(scratch_dir / "masked.f32c")
        spec_mm = np.memmap(spec_path, dtype=np.complex64, mode="w+", shape=(n_frames, n_bins))
        masked_mm = np.memmap(masked_path, dtype=np.complex64, mode="w+", shape=(n_frames, n_bins))
        masked_mm[:] = 0
        win = hann_periodic(N_FFT)
        win_2d = win.reshape(4, 512).astype(np.float32)

        ch = int(info["channels"])

        def mono_reader(lo: int, hi: int) -> np.ndarray:
            seg = read_wav_frames(input_wav, s0_frame + lo, hi - lo, info=info)
            if ch >= 2:
                return seg[:, 0] * 0.5 + seg[:, 1] * 0.5
            return seg[:, 0]

        # 1) 流式 STFT 写入 memmap（每批 4096 帧，峰值内存很小）
        stft_start = time.time()
        block_frames = 4096
        for b0 in range(0, n_frames, block_frames):
            if token.is_cancelled():
                raise SeparationCancelled("音源分离已取消")
            b1 = min(n_frames, b0 + block_frames)
            spec_mm[b0:b1] = _stft_block(mono_reader, range_samples, b0, b1, win)
        spec_mm.flush()
        stft_sec = time.time() - stft_start

        range_dur_actual = range_samples / float(SR)
        last_progress = [0.0]

        def on_chunk(chunk_idx: int, processed_sec: float, elapsed_infer: float) -> None:
            processed_sec = min(range_dur_actual, processed_sec)
            now = time.time()
            if now - last_progress[0] < 0.5 and processed_sec < range_dur_actual - 0.05:
                return
            last_progress[0] = now
            pct = min(99.0, processed_sec / max(range_dur_actual, 1e-6) * 100.0)
            eta = None
            if processed_sec > 0.2 and elapsed_infer > 0 and range_dur_actual > processed_sec:
                rate = processed_sec / elapsed_infer
                if rate > 0:
                    eta = (range_dur_actual - processed_sec) / rate
            emit(
                "progress",
                task="separate",
                phase="separating",
                processedSec=round(processed_sec, 2),
                totalSec=round(range_dur_actual, 3),
                rangeStartSec=round(start_sec, 3),
                rangeEndSec=round(start_sec + range_dur_actual, 3),
                percent=round(pct, 1),
                etaSec=round(eta, 1) if eta is not None else None,
                provider=prov_used,
                model=MODEL_ID,
            )

        # 2) 分块推理（内部检查取消、发出真实进度）
        emit(
            "progress",
            task="separate",
            phase="separating",
            processedSec=0.0,
            totalSec=round(range_dur_actual, 3),
            rangeStartSec=round(start_sec, 3),
            rangeEndSec=round(start_sec + range_dur_actual, 3),
            percent=0.0,
            etaSec=None,
            provider=prov_used,
            model=MODEL_ID,
        )
        t_infer0 = time.time()
        _run_inference_chunks(sess, spec_mm, masked_mm, chunk_frames, hop_frames, token.is_cancelled, on_chunk)
        infer_sec = time.time() - t_infer0

        # 3) 分块 ISTFT + 立体声残差背景流式写盘 + 客观指标在线统计
        emit("progress", task="separate", phase="writing", processedSec=round(range_dur_actual, 2),
             totalSec=round(range_dur_actual, 3), percent=99.5, etaSec=None, provider=prov_used, model=MODEL_ID)

        voice_writer = FloatWavStreamWriter(str(tmp_dir / "original_voice.wav"), SR, 1)
        bg_writer = FloatWavStreamWriter(str(tmp_dir / "background.wav"), SR, 2)

        e_mix = e_dia = e_bg = recon_sq = diff_sq_mix = corr_sum = 0.0
        peak_dia = peak_bg = 0.0
        # 统计人声非静音窗口（50ms），验证输出确实包含有效语音而非全零/直通
        voice_win_energy: List[float] = []
        win_samples = int(SR * 0.05)
        dia_tail = np.zeros(0, dtype=np.float32)

        block_samples = 131072  # 2.73 秒一块（= 256 * 512，对齐 HOP 整数倍）
        for g0 in range(0, range_samples, block_samples):
            if token.is_cancelled():
                raise SeparationCancelled("音源分离已取消")
            g1 = min(range_samples, g0 + block_samples)
            dia = _istft_rows_to_range(masked_mm, n_frames, range_samples, g0, g1, win_2d)[: g1 - g0]
            mix = read_wav_frames(input_wav, s0_frame + g0, g1 - g0, info=info)
            if ch >= 2:
                mix_l = mix[:, 0]
                mix_r = mix[:, 1]
            else:
                mix_l = mix_r = mix[:, 0]
            mid_mix = (mix_l + mix_r) * 0.5
            bg_l = mix_l - dia
            bg_r = mix_r - dia
            bg_mid = (bg_l + bg_r) * 0.5

            voice_writer.write(dia)
            bg_writer.write(np.stack([bg_l, bg_r], axis=1))

            e_mix += float(np.sum(mid_mix * mid_mix))
            e_dia += float(np.sum(dia * dia))
            e_bg += float(np.sum(bg_mid * bg_mid))
            recon_err_l = (bg_l + dia) - mix_l
            recon_err_r = (bg_r + dia) - mix_r
            recon_sq += float(np.sum(recon_err_l * recon_err_l) + np.sum(recon_err_r * recon_err_r))
            diff_sq_mix += float(np.sum((dia - mid_mix) * (dia - mid_mix)))
            corr_sum += float(np.sum(dia * mid_mix))
            peak_dia = max(peak_dia, float(np.max(np.abs(dia))))
            peak_bg = max(peak_bg, float(max(np.max(np.abs(bg_l)), np.max(np.abs(bg_r)))))

            combined = np.concatenate([dia_tail, dia])
            n_full = combined.shape[0] // win_samples
            for w in range(n_full):
                seg_w = combined[w * win_samples : (w + 1) * win_samples]
                voice_win_energy.append(float(np.sqrt(np.mean(seg_w * seg_w))))
            dia_tail = combined[n_full * win_samples :].copy()

        assert voice_writer is not None and bg_writer is not None
        voice_writer.close(publish=True)
        voice_writer = None
        bg_writer.close(publish=True)
        bg_writer = None

        n_samp = float(range_samples)
        e_mix_m = e_mix / n_samp
        e_dia_m = e_dia / n_samp
        e_bg_m = e_bg / n_samp
        eps = 1e-12
        recon_rms = math.sqrt(recon_sq / (2.0 * n_samp))
        corr_denom = math.sqrt(max(e_dia_m * e_mix_m, 1e-24)) * n_samp
        corr_mix = corr_sum / corr_denom if corr_denom > 0 else 0.0

        # 输入区间本身若有可闻声音，输出却全零则视为异常（保护用户拿到坏模型输出）
        if e_mix_m > 1e-6 and e_dia_m < 1e-12:
            raise RuntimeError("分离模型输出全为零（输入音频可闻），判定为异常结果，未保存")

        non_silent_ratio = (
            sum(1 for r in voice_win_energy if r > 0.005) / len(voice_win_energy)
            if voice_win_energy else 0.0
        )

        # 释放大数组与临时频谱文件（Windows 必须先关闭 memmap 文件句柄才能删除），再原子发布目录
        _close_mmap(spec_mm)
        _close_mmap(masked_mm)
        spec_mm = None
        masked_mm = None
        _remove_scratch(scratch_dir)

        report = {
            "engine": "bandit-v2-onnx",
            "model": MODEL_ID,
            "modelFile": MODEL_FILE_NAME,
            "modelSha256": model_mgr.sha256_of(model_mgr.model_path()),
            "providerRequested": provider_pref,
            "providerUsed": prov_used,
            "providerFallbackNote": fallback_note,
            "sampleRate": SR,
            "voiceChannels": 1,
            "backgroundChannels": 2,
            "rangeStartSec": round(start_sec, 3),
            "rangeEndSec": round(start_sec + range_samples / float(SR), 3),
            "rangeDurationSec": round(range_samples / float(SR), 3),
            "chunkSec": chunk_sec,
            "hopSec": hop_sec,
            "frames": int(n_frames),
            "modelLoadSec": round(model_load_sec, 2),
            "stftSec": round(stft_sec, 3),
            "inferSec": round(infer_sec, 3),
            "totalElapsedSec": round(time.time() - t_begin, 2),
            "realtimeFactor": round(range_dur_actual / max(infer_sec, 1e-6), 3),
            "energyMix": e_mix_m,
            "energyVoice": e_dia_m,
            "energyBackground": e_bg_m,
            "voiceEnergyRatioDb": round(10 * math.log10((e_dia_m + eps) / (e_mix_m + eps)), 2),
            "backgroundEnergyRatioDb": round(10 * math.log10((e_bg_m + eps) / (e_mix_m + eps)), 2),
            "voiceMixCorrelation": round(corr_mix, 4),
            "voiceDiffersFromMixRms": round(math.sqrt(diff_sq_mix / n_samp), 6),
            "reconstructionRmsError": recon_rms,
            "peakVoiceLinear": round(peak_dia, 4),
            "peakBackgroundLinear": round(peak_bg, 4),
            "voiceNonSilentWindowRatio": round(non_silent_ratio, 3),
            "license": LICENSE_NAME,
            "licenseUrl": LICENSE_URL,
            "attribution": ATTRIBUTION,
        }
        (tmp_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

        st_after = os.stat(input_wav)
        if st_after.st_size != st_before.st_size or int(st_after.st_mtime_ns) != int(st_before.st_mtime_ns):
            raise RuntimeError("原始混合音频在分离过程中被外部修改，已中止发布以保护素材")

        os.rename(tmp_dir, final_dir)
        published = True
        metrics = report

        emit("progress", task="separate", phase="done", processedSec=round(range_dur_actual, 3),
             totalSec=round(range_dur_actual, 3), percent=100.0, etaSec=0.0, provider=prov_used, model=MODEL_ID)

        return {
            **report,
            "outDir": str(final_dir),
            "voicePath": str(final_dir / "original_voice.wav"),
            "backgroundPath": str(final_dir / "background.wav"),
            "reportPath": str(final_dir / "report.json"),
            "durationSec": report["rangeDurationSec"],
        }
    finally:
        if voice_writer is not None:
            voice_writer.abort()
        if bg_writer is not None:
            bg_writer.abort()
        _close_mmap(spec_mm)
        _close_mmap(masked_mm)
        if not published and tmp_dir.exists():
            _remove_tmp_tree(tmp_dir)
