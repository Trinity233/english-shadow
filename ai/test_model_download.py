"""模型下载修复（方案 B）单元测试：词表兼容、镜像校验、限流退避重试。

不触发真实网络请求，纯本地验证 sidecar.ModelManager 的下载与校验逻辑。
"""
import os
import shutil
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import sidecar  # noqa: E402


class ModelDownloadFixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="es_model_dl_test_")
        self.manager = sidecar.ModelManager(self.tmp)
        self.token = sidecar.CancelToken()
        # 测试环境下用精确字节数映射到小假文件大小，走与生产完全一致的大小校验分支（避免创建 3GB 稀疏文件）
        self._orig_exact = dict(sidecar.MODEL_BIN_EXACT_BYTES)
        sidecar.MODEL_BIN_EXACT_BYTES["large-v3"] = 4
        sidecar.MODEL_BIN_EXACT_BYTES["small"] = 4

    def tearDown(self):
        sidecar.MODEL_BIN_EXACT_BYTES.clear()
        sidecar.MODEL_BIN_EXACT_BYTES.update(self._orig_exact)
        shutil.rmtree(self.tmp, ignore_errors=True)
        sys.modules.pop("huggingface_hub", None)

    def _write_model_files(self, model_id, vocab_name, model_bin_bytes=b"modl"):
        base = self.manager.model_dir(model_id)
        os.makedirs(base, exist_ok=True)
        contents = {
            "config.json": b'{"model_type": "whisper"}',
            "model.bin": model_bin_bytes,
            "tokenizer.json": b"{}",
            vocab_name: b"x",
        }
        for name, data in contents.items():
            with open(os.path.join(base, name), "wb") as f:
                f.write(data)
        return base

    def test_large_v3_vocabulary_json_is_accepted(self):
        """large-v3 官方仓库只有 vocabulary.json，不再误判为未下载。"""
        self._write_model_files("large-v3", "vocabulary.json")
        self.assertTrue(self.manager.is_downloaded("large-v3"))
        self.assertIn("large-v3", [m["id"] for m in self.manager.catalog() if m["downloaded"]])

    def test_small_vocabulary_txt_still_accepted(self):
        self._write_model_files("small", "vocabulary.txt")
        self.assertTrue(self.manager.is_downloaded("small"))

    def test_missing_model_bin_still_detected(self):
        base = self.manager.model_dir("large-v3")
        os.makedirs(base, exist_ok=True)
        for name in ("config.json", "tokenizer.json", "vocabulary.json"):
            with open(os.path.join(base, name), "wb") as f:
                f.write(b"x")
        self.assertFalse(self.manager.is_downloaded("large-v3"))

    def test_half_downloaded_or_corrupt_model_bin_rejected(self):
        """文件存在但字节数不完整（半包）或 config.json 损坏时不得误判为已下载。"""
        self._write_model_files("large-v3", "vocabulary.json", model_bin_bytes=b"xx")
        self.assertFalse(self.manager.is_downloaded("large-v3"))
        self.assertIn("不完整", self.manager.model_integrity_problem("large-v3"))
        self._write_model_files("large-v3", "vocabulary.json", model_bin_bytes=b"modl")
        self.assertTrue(self.manager.is_downloaded("large-v3"))
        with open(os.path.join(self.manager.model_dir("large-v3"), "config.json"), "wb") as f:
            f.write(b"{broken json")
        self.assertFalse(self.manager.is_downloaded("large-v3"))

    def test_sanitize_endpoint(self):
        self.assertEqual(
            sidecar.sanitize_endpoint("https://hf-mirror.com///"),
            "https://hf-mirror.com",
        )
        self.assertEqual(sidecar.sanitize_endpoint(None), sidecar.DEFAULT_HF_ENDPOINT)
        for bad in ("http://hf-mirror.com", "https://user@host", "https://host/path", "ftp://x"):
            with self.assertRaises(ValueError):
                sidecar.sanitize_endpoint(bad)

    def test_rate_limit_hint(self):
        self.assertIn("429", sidecar.rate_limit_hint(Exception("429 Too Many Requests")))
        self.assertIn("不完整", sidecar.rate_limit_hint(RuntimeError("IncompleteSnapshotError")))

    def test_retry_on_429_then_download_success(self):
        """模拟两次 429 后成功，验证退避重试事件、端点透传与文件校验。"""
        calls = []
        original_sleep = sidecar.DOWNLOAD_BACKOFF_SEC
        sidecar.DOWNLOAD_BACKOFF_SEC = (0, 0, 0, 0)
        try:
            def fake_snapshot_download(repo_id, local_dir, allow_patterns, endpoint, max_workers):
                calls.append((repo_id, endpoint, max_workers))
                if len(calls) <= 2:
                    raise RuntimeError("429 Too Many Requests: api rate limit")
                self._write_model_files("large-v3", "vocabulary.json", model_bin_bytes=b"modl")

            sys.modules["huggingface_hub"] = types.SimpleNamespace(
                snapshot_download=fake_snapshot_download
            )
            events = []
            original_emit = sidecar.emit_event
            sidecar.emit_event = lambda event, **data: events.append((event, data))
            try:
                result = self.manager._download("large-v3", self.token, "https://hf-mirror.com")
            finally:
                sidecar.emit_event = original_emit
            self.assertEqual(result, self.manager.model_dir("large-v3"))
            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[0][0], "Systran/faster-whisper-large-v3")
            self.assertEqual(calls[0][1], "https://hf-mirror.com")
            self.assertEqual(calls[0][2], 2)
            phases = [d.get("phase") for _, d in events]
            self.assertEqual(phases.count("retrying"), 2)
            self.assertIn("downloaded", phases)
        finally:
            sidecar.DOWNLOAD_BACKOFF_SEC = original_sleep

    def test_cancel_stops_retry(self):
        self.token.cancel()
        with self.assertRaises(sidecar.CancelledError):
            self.manager._download("large-v3", self.token)


if __name__ == "__main__":
    unittest.main()
