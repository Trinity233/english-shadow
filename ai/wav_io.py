#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
轻量 WAV 读写（仅依赖 numpy，不引入额外音频库）。

支持：
- 读取 RIFF/WAVE：PCM 16/24/32 位整型、IEEE float32、WAVE_FORMAT_EXTENSIBLE；
  支持按帧区间流式读取（切片不加载整个大文件）。
- 写入 IEEE float32 WAV（带 fact chunk），支持一次性写入与分块流式写入，
  临时文件写完后 os.replace 原子替换，异常时不产生半文件。
"""

from __future__ import annotations

import os
import struct
from typing import Any, Dict, Optional, Tuple

import numpy as np

WAVE_FORMAT_PCM = 1
WAVE_FORMAT_IEEE_FLOAT = 3
WAVE_FORMAT_EXTENSIBLE = 0xFFFE


def read_wav_info(path: str) -> Dict[str, Any]:
    """解析 WAV 头，返回采样率、声道数、数据偏移与总帧数。不读取音频数据。"""
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise ValueError(f"不是有效的 RIFF/WAVE 文件：{path}")

        fmt: Optional[Tuple[int, int, int, int, int, int]] = None
        data_offset: Optional[int] = None
        data_size = 0

        while True:
            hdr = f.read(8)
            if len(hdr) < 8:
                break
            chunk_id = hdr[:4]
            chunk_size = struct.unpack("<I", hdr[4:8])[0]

            if chunk_id == b"fmt ":
                raw = f.read(chunk_size)
                if len(raw) < 16:
                    raise ValueError("WAV fmt chunk 不完整")
                audio_format, channels, sample_rate, byte_rate, block_align, bits = struct.unpack(
                    "<HHIIHH", raw[:16]
                )
                if audio_format == WAVE_FORMAT_EXTENSIBLE:
                    if len(raw) < 40:
                        raise ValueError("WAVE_FORMAT_EXTENSIBLE fmt chunk 长度不足")
                    # SubFormat GUID 的前 2 字节即真实格式码（1=PCM，3=IEEE float）
                    audio_format = struct.unpack("<H", raw[24:26])[0]
                fmt = (audio_format, channels, sample_rate, byte_rate, block_align, bits)
                # 只跳过奇数长度对齐填充（内容已被 read 消费，不能再跳 chunk_size）
                if chunk_size & 1:
                    f.seek(1, os.SEEK_CUR)
            elif chunk_id == b"data":
                data_offset = f.tell()
                data_size = chunk_size
                break  # data 之后无需继续扫描
            else:
                # 未消费的 chunk（如 fact、LIST）：跳过内容并按偶数字节对齐
                f.seek(chunk_size + (chunk_size & 1), os.SEEK_CUR)

        if fmt is None or data_offset is None:
            raise ValueError("WAV 缺少 fmt 或 data chunk")

        audio_format, channels, sample_rate, _byte_rate, block_align, bits = fmt
        if audio_format not in (WAVE_FORMAT_PCM, WAVE_FORMAT_IEEE_FLOAT):
            raise ValueError(f"不支持的 WAV 编码格式：{audio_format}")
        if channels < 1 or channels > 32 or sample_rate < 8000:
            raise ValueError(f"WAV 参数异常：channels={channels} sample_rate={sample_rate}")
        if block_align < 1 or block_align != channels * (bits // 8):
            raise ValueError(f"WAV blockAlign 异常：{block_align}（channels={channels}, bits={bits}）")
        if audio_format == WAVE_FORMAT_PCM and bits not in (16, 24, 32):
            raise ValueError(f"不支持的 PCM 位深：{bits}")
        if audio_format == WAVE_FORMAT_IEEE_FLOAT and bits != 32:
            raise ValueError(f"不支持的浮点 WAV 位深：{bits}")

        total_frames = data_size // block_align
        return {
            "sampleRate": sample_rate,
            "channels": channels,
            "bitsPerSample": bits,
            "audioFormat": audio_format,
            "blockAlign": block_align,
            "dataOffset": data_offset,
            "dataSize": data_size,
            "totalFrames": total_frames,
            "durationSec": total_frames / float(sample_rate),
        }


def _decode_frames(raw: bytes, audio_format: int, bits: int, channels: int) -> np.ndarray:
    """把原始字节解码为 (frames, channels) 的 float32，整型归一化到 [-1, 1]。"""
    if audio_format == WAVE_FORMAT_IEEE_FLOAT:
        arr = np.frombuffer(raw, dtype="<f4").astype(np.float32).reshape(-1, channels)
        return arr.copy()

    if bits == 16:
        arr = np.frombuffer(raw, dtype="<i2").reshape(-1, channels).astype(np.float32)
        return arr / 32768.0

    if bits == 32:
        arr = np.frombuffer(raw, dtype="<i4").reshape(-1, channels).astype(np.float64)
        return (arr / 2147483648.0).astype(np.float32)

    if bits == 24:
        u8 = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        vals = u8[:, 0] | (u8[:, 1] << 8) | (u8[:, 2] << 16)
        vals = np.where(vals & 0x800000 != 0, vals - 0x1000000, vals)
        return (vals.astype(np.float64) / 8388608.0).astype(np.float32).reshape(-1, channels)

    raise ValueError(f"不支持的位深：{bits}")


def read_wav_frames(
    path: str,
    start_frame: int = 0,
    num_frames: Optional[int] = None,
    info: Optional[Dict[str, Any]] = None,
) -> np.ndarray:
    """按帧区间读取 WAV，返回 (frames, channels) float32。超出部分不补齐。"""
    inf = info or read_wav_info(path)
    total = int(inf["totalFrames"])
    start = max(0, int(start_frame))
    if start >= total:
        return np.zeros((0, int(inf["channels"])), dtype=np.float32)
    count = total - start if num_frames is None else max(0, min(int(num_frames), total - start))
    if count <= 0:
        return np.zeros((0, int(inf["channels"])), dtype=np.float32)

    block_align = int(inf["blockAlign"])
    byte_offset = int(inf["dataOffset"]) + start * block_align
    with open(path, "rb") as f:
        f.seek(byte_offset)
        raw = f.read(count * block_align)
    return _decode_frames(raw, int(inf["audioFormat"]), int(inf["bitsPerSample"]), int(inf["channels"]))


def write_wav_float32(path: str, data: np.ndarray, sample_rate: int) -> None:
    """一次性原子写入 float32 WAV（用于测试与小片段）。data 形状 (N,) 或 (N, C)。"""
    arr = np.asarray(data, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr[:, None]
    if arr.ndim != 2 or arr.shape[1] < 1:
        raise ValueError("data 必须是 (N,) 或 (N, C) 形状")
    if not np.isfinite(arr).all():
        raise ValueError("音频包含 NaN/Inf，拒绝写入")

    tmp = f"{path}.{os.getpid()}.part"
    try:
        with open(tmp, "wb") as f:
            _write_header(f, int(sample_rate), int(arr.shape[1]), int(arr.shape[0]) * int(arr.shape[1]) * 4, int(arr.shape[0]))
            f.write(np.ascontiguousarray(arr, dtype="<f4").tobytes())
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _write_header(f: Any, sample_rate: int, channels: int, data_bytes: int, frames: int) -> None:
    """写入 RIFF + fmt(IEEE float) + fact + data 头（共 56 字节）。"""
    block_align = channels * 4
    byte_rate = sample_rate * block_align
    riff_size = 48 + data_bytes
    f.write(b"RIFF")
    f.write(struct.pack("<I", riff_size))
    f.write(b"WAVE")
    f.write(b"fmt ")
    f.write(struct.pack("<IHHIIHH", 16, WAVE_FORMAT_IEEE_FLOAT, channels, sample_rate, byte_rate, block_align, 32))
    f.write(b"fact")
    f.write(struct.pack("<II", 4, frames))
    f.write(b"data")
    f.write(struct.pack("<I", data_bytes))


class FloatWavStreamWriter:
    """流式 float32 WAV 写入器：边算边写磁盘，内存占用与总时长无关。关闭时补齐头部长度。"""

    def __init__(self, path: str, sample_rate: int, channels: int) -> None:
        self.path = path
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.frames = 0
        self.tmp = f"{path}.{os.getpid()}.part"
        self._f = open(self.tmp, "wb")
        _write_header(self._f, self.sample_rate, self.channels, 0, 0)
        self._closed = False

    def write(self, block: np.ndarray) -> None:
        if self._closed:
            raise RuntimeError("WAV writer 已关闭")
        arr = np.asarray(block, dtype=np.float32)
        if arr.ndim == 1:
            arr = arr[:, None]
        if arr.shape[1] != self.channels:
            raise ValueError(f"声道数不符：期望 {self.channels}，实际 {arr.shape[1]}")
        if not np.isfinite(arr).all():
            raise ValueError("音频包含 NaN/Inf，拒绝写入")
        self._f.write(np.ascontiguousarray(arr, dtype="<f4").tobytes())
        self.frames += int(arr.shape[0])

    def close(self, publish: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._f.seek(0)
            data_bytes = self.frames * self.channels * 4
            _write_header(self._f, self.sample_rate, self.channels, data_bytes, self.frames)
            self._f.flush()
            os.fsync(self._f.fileno())
        finally:
            self._f.close()
        if publish:
            os.replace(self.tmp, self.path)
        elif os.path.exists(self.tmp):
            os.remove(self.tmp)

    def abort(self) -> None:
        self.close(publish=False)
