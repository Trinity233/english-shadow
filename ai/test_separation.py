#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
阶段 3：wav_io 与 BandIt v2 分离模块测试（unittest，纯本地真实推理，无模拟结果）。

运行方式（在 ai/ 目录）：
    venv/Scripts/python.exe -m unittest -v test_separation

测试产物写入 gitignored 的 `test-clips/sep_tests/`，便于复查且不入库。
"""

from __future__ import annotations

import hashlib
import math
import os
import shutil
import subprocess
import time
import unittest
import wave
from pathlib import Path

import numpy as np

import separation as S
import wav_io as W

HERE = Path(__file__).resolve().parent
TEST_ROOT = HERE / "test-clips" / "sep_tests"
MODELS_DIR = Path(os.environ.get("ES_MODELS_DIR") or (Path(os.environ.get("LOCALAPPDATA", str(HERE))) / "EnglishShadow" / "models"))


def find_ffmpeg() -> str | None:
    env = os.environ.get("ES_FFMPEG_DIR")
    candidates = []
    if env:
        candidates.append(Path(env) / "ffmpeg.exe")
    for up in [HERE, *HERE.parents]:
        candidates.append(up / ".toolchain" / "ffmpeg" / "ffmpeg.exe")
    for c in candidates:
        if c.is_file():
            return str(c)
    return shutil.which("ffmpeg")


class Token:
    def __init__(self) -> None:
        self.cancelled = False

    def is_cancelled(self) -> bool:
        return self.cancelled


class WavIoTests(unittest.TestCase):
    def test_01_float32_roundtrip_and_slice_exact(self) -> None:
        TEST_ROOT.mkdir(parents=True, exist_ok=True)
        rng = np.random.default_rng(11)
        data = rng.normal(0, 0.4, (48000 * 2 + 123, 2)).astype(np.float32)
        p = TEST_ROOT / "roundtrip_f32.wav"
        W.write_wav_float32(str(p), data, 48000)
        inf = W.read_wav_info(str(p))
        self.assertEqual(inf["channels"], 2)
        self.assertEqual(inf["sampleRate"], 48000)
        self.assertEqual(inf["audioFormat"], W.WAVE_FORMAT_IEEE_FLOAT)
        self.assertEqual(inf["totalFrames"], data.shape[0])
        back = W.read_wav_frames(str(p))
        self.assertTrue(np.array_equal(back, data), "float32 往返必须逐位一致")
        part = W.read_wav_frames(str(p), start_frame=1000, num_frames=777, info=inf)
        self.assertTrue(np.array_equal(part, data[1000:1777]))
        out_of_range = W.read_wav_frames(str(p), start_frame=10_000_000, num_frames=10)
        self.assertEqual(out_of_range.shape[0], 0)

    def test_02_pcm16_stdlib_wave_and_bad_header(self) -> None:
        TEST_ROOT.mkdir(parents=True, exist_ok=True)
        p = TEST_ROOT / "pcm16.wav"
        pcm = np.clip(np.sin(np.linspace(0, 200, 16000)) * 30000, -32768, 32767).astype("<i2")
        stereo = np.stack([pcm, -pcm], axis=1)
        with wave.open(str(p), "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(stereo.tobytes())
        inf = W.read_wav_info(str(p))
        self.assertEqual(inf["sampleRate"], 16000)
        arr = W.read_wav_frames(str(p))
        self.assertEqual(arr.shape, (16000, 2))
        np.testing.assert_allclose(arr[:, 0], -arr[:, 1], atol=1e-6)

        bad = TEST_ROOT / "bad.wav"
        bad.write_bytes(b"not a wave file at all")
        with self.assertRaises(ValueError):
            W.read_wav_info(str(bad))

    def test_03_stft_istft_block_matches_reference(self) -> None:
        rng = np.random.default_rng(42)
        win = S.hann_periodic(S.N_FFT)
        win_2d = win.reshape(4, 512).astype(np.float32)
        for n in (48000, 123457, 480000):
            x = rng.normal(0, 0.2, n).astype(np.float64)
            ref = S.stft_reference(x)
            n_frames = 1 + n // S.HOP
            got = np.zeros((n_frames, 1025), dtype=np.complex64)
            for b0 in range(0, n_frames, 4096):
                b1 = min(n_frames, b0 + 4096)
                got[b0:b1] = S._stft_block(lambda lo, hi: x[lo:hi], n, b0, b1, win)
            stft_err = float(np.max(np.abs(got - ref)))
            self.assertLess(stft_err, 1e-4)

            masked = (rng.normal(size=ref.shape) + 1j * rng.normal(size=ref.shape)).astype(np.complex64) * 0.05
            ref_t = S.istft_reference(masked.astype(np.complex128), n)
            got_t = np.zeros(n, dtype=np.float32)
            for g0 in range(0, n, 131072):
                g1 = min(n, g0 + 131072)
                seg = S._istft_rows_to_range(masked, n_frames, n, g0, g1, win_2d)
                self.assertEqual(seg.shape[0], g1 - g0)
                got_t[g0:g1] = seg
            istft_err = float(np.max(np.abs(got_t - ref_t)))
            self.assertLess(istft_err, 1e-4)


class SeparationIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        TEST_ROOT.mkdir(parents=True, exist_ok=True)
        cls.mgr = S.SeparationModelManager(str(MODELS_DIR), cls._noop_emit)
        cls.events: list[dict] = []
        cls.video = (
            Path(os.environ.get("LOCALAPPDATA", ""))
            / "EnglishShadow"
            / "Library"
            / "Video_004"
            / "source"
            / "original_video.mp4"
        )
        cls.clip_wav = TEST_ROOT / "speech_music_316_346_48k_stereo.wav"
        ff = find_ffmpeg()
        if cls.video.is_file() and ff:
            subprocess.run(
                [ff, "-y", "-hide_banner", "-loglevel", "error", "-ss", "316", "-t", "30",
                 "-i", str(cls.video), "-vn", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(cls.clip_wav)],
                check=True,
            )
        elif not cls.clip_wav.is_file():
            raise unittest.SkipTest("找不到用户真实视频与 ffmpeg，无法执行真实分离测试（不虚报通过）")
        cls.input_sha_before = hashlib.sha256(cls.clip_wav.read_bytes()).hexdigest()

    @staticmethod
    def _noop_emit(event: str, **kw: object) -> None:
        SeparationIntegrationTests.events.append({"event": event, **kw})

    def test_10_model_status_and_hash_verified(self) -> None:
        st = self.mgr.status()
        self.assertTrue(st["downloaded"], "分离模型应已下载到应用模型目录")
        self.assertTrue(st["sha256Verified"])
        self.assertEqual(st["license"], "CC BY-SA 4.0")
        self.assertIn("DmlExecutionProvider", st["availableProviders"])
        # 伪造同大小但内容不符的稀疏文件：必须被 SHA-256 拒绝且不留临时文件
        fake_dir = TEST_ROOT / "fake_model"
        fake_dir.mkdir(exist_ok=True)
        fake = fake_dir / "fake.onnx"
        with open(fake, "wb") as f:
            f.truncate(S.EXPECTED_SIZE)
        with self.assertRaises(ValueError) as ctx:
            self.mgr.import_local(str(fake))
        self.assertIn("SHA-256", str(ctx.exception))
        fake.unlink()

    def test_11_dml_real_separation_and_metrics(self) -> None:
        SeparationIntegrationTests.events = []
        out_dir = TEST_ROOT / f"run_dml_{int(time.time())}"
        # 测试片段 [316,346]：317s 起为密集广告对白 + 背景音乐
        res = S.run_separate(
            self.mgr, Token(),
            {"inputWav": str(self.clip_wav), "outDir": str(out_dir),
             "startSec": 1.0, "endSec": 13.0, "provider": "auto", "hopSec": 4.0},
            self._noop_emit,
        )
        type(self).dml_out_dir = out_dir
        type(self).dml_voice_sha = hashlib.sha256(Path(res["voicePath"]).read_bytes()).hexdigest()

        self.assertEqual(res["providerUsed"], "DmlExecutionProvider")
        self.assertTrue(Path(res["voicePath"]).is_file())
        self.assertTrue(Path(res["backgroundPath"]).is_file())
        self.assertTrue(Path(res["reportPath"]).is_file())
        # 发布目录只含 3 个交付文件（无残留 memmap 临时文件）
        self.assertEqual(sorted(os.listdir(out_dir)), ["background.wav", "original_voice.wav", "report.json"])

        v_inf = W.read_wav_info(res["voicePath"])
        b_inf = W.read_wav_info(res["backgroundPath"])
        self.assertEqual(v_inf["channels"], 1)
        self.assertEqual(b_inf["channels"], 2)
        self.assertAlmostEqual(v_inf["durationSec"], 12.0, places=2)
        # 物理判据（不依赖某段素材的具体响度比）：
        # 1) 背景+人声精确重构原混合；
        # 2) 背景不是全零静音（峰值明显高于噪声底），也不是未分离的原混合直通（能量比 < -0.5dB）；
        # 3) 人声与原混合存在显著差异（非简单复制直通）。
        self.assertLess(res["reconstructionRmsError"], 1e-5, "背景+人声必须与原始混合精确重构")
        self.assertGreater(res["peakBackgroundLinear"], 0.01, "背景轨峰值接近零，背景未被保留")
        self.assertGreater(res["backgroundEnergyRatioDb"], -25.0, "背景能量低于 -25dB，几乎被抹除")
        self.assertLess(res["backgroundEnergyRatioDb"], -0.5, "背景能量接近 0dB 等于未分离的原混合直通")
        self.assertLess(res["voiceMixCorrelation"], 0.999, "人声轨与原混合相关性接近 1，疑似直通")
        self.assertGreater(res["voiceEnergyRatioDb"], -20.0, "人声能量过低，分离结果异常")

        # 真实进度：percent 单调不减且最终结果文件真实非空
        prog = [e for e in self.events if e.get("event") == "progress" and e.get("task") == "separate"]
        self.assertGreaterEqual(len(prog), 3)
        pcts = [float(e["percent"]) for e in prog]
        self.assertEqual(pcts, sorted(pcts), "进度百分比必须单调不减")
        self.assertAlmostEqual(pcts[-1], 100.0)
        # 输入文件未改变
        self.assertEqual(hashlib.sha256(self.clip_wav.read_bytes()).hexdigest(), self.input_sha_before)

    def test_12_session_cache_reuse_and_non_overwrite(self) -> None:
        out2 = TEST_ROOT / f"run_dml_cached_{int(time.time())}"
        res2 = S.run_separate(
            self.mgr, Token(),
            {"inputWav": str(self.clip_wav), "outDir": str(out2),
             "startSec": 13.0, "endSec": 21.0, "provider": "auto", "hopSec": 4.0},
            self._noop_emit,
        )
        # 会话缓存命中：不再付出约 27s 的 DML 初始化
        self.assertLess(res2["modelLoadSec"], 1.0, f"会话未复用：{res2['modelLoadSec']}s")
        # 拒绝覆盖已有目录
        with self.assertRaises(ValueError):
            S.run_separate(
                self.mgr, Token(),
                {"inputWav": str(self.clip_wav), "outDir": str(type(self).dml_out_dir),
                 "startSec": 1.0, "endSec": 13.0},
                self._noop_emit,
            )
        self.assertEqual(
            hashlib.sha256(Path(type(self).dml_out_dir / "original_voice.wav").read_bytes()).hexdigest(),
            type(self).dml_voice_sha,
            "旧分离版本文件被改动",
        )

    def test_13_cpu_mode_and_invalid_range(self) -> None:
        out_cpu = TEST_ROOT / f"run_cpu_{int(time.time())}"
        res = S.run_separate(
            self.mgr, Token(),
            {"inputWav": str(self.clip_wav), "outDir": str(out_cpu),
             "startSec": 2.0, "endSec": 5.0, "provider": "cpu", "hopSec": 4.0},
            self._noop_emit,
        )
        self.assertEqual(res["providerUsed"], "CPUExecutionProvider")
        self.assertLess(res["reconstructionRmsError"], 1e-5)

        with self.assertRaises(ValueError):
            S.run_separate(
                self.mgr, Token(),
                {"inputWav": str(self.clip_wav), "outDir": str(TEST_ROOT / "bad_range"),
                 "startSec": 10.0, "endSec": 5.0},
                self._noop_emit,
            )
        with self.assertRaises(ValueError):
            S.run_separate(
                self.mgr, Token(),
                {"inputWav": str(self.clip_wav), "outDir": str(TEST_ROOT / "short_range"),
                 "startSec": 1.0, "endSec": 1.3},
                self._noop_emit,
            )

    def test_14_cancel_cleans_partial_without_touching_original(self) -> None:
        out_cancel = TEST_ROOT / f"run_cancel_{int(time.time())}"
        t0 = time.time()
        tok = Token()

        class TimeToken:
            def is_cancelled(self) -> bool:
                return (time.time() - t0) > 1.8

        with self.assertRaises(S.SeparationCancelled):
            S.run_separate(
                self.mgr, TimeToken(),
                {"inputWav": str(self.clip_wav), "outDir": str(out_cancel),
                 "startSec": 0.0, "endSec": 30.0, "provider": "cpu", "hopSec": 1.0},
                self._noop_emit,
            )
        self.assertFalse(out_cancel.exists(), "取消后不应发布半成品目录")
        self.assertFalse(out_cancel.with_name(out_cancel.name + ".tmp").exists(), "取消后不应残留 .tmp 目录")
        self.assertEqual(hashlib.sha256(self.clip_wav.read_bytes()).hexdigest(), self.input_sha_before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
