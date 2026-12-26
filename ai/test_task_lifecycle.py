"""统一任务生命周期与取消机制单元/子进程集成测试。

覆盖：
1. 专属任务 token 独立，无 token reset 清标记问题（取消先到不丢取消）；
2. 按 taskId 精确取消：取消 A 不影响并行的 B（字幕识别与人声分离可并行，互不中断）；
3. 同类任务重复并发互斥 busy；
4. 重复取消幂等（不重置取消请求时间）；
5. 已完成任务收到迟到取消保持 completed 终态不回滚；
6. 不可协作的 worker（模拟原生 CTranslate2 卡死 60s 完全忽略取消）在宽限后被受控终止进程树，
   取消到实际停止 ≤3s，且取消后立即启动同类新任务成功（worker 自动重拉）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import sidecar  # noqa: E402
from asr_client import AsrCancelledError, AsrWorkerClient  # noqa: E402


FAKE_WORKER_CODE = r'''
import json, sys, time
for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    req = json.loads(raw)
    m = req.get("method")
    rid = req.get("id")
    p = req.get("params") or {}
    if m == "transcribe":
        if p.get("mode") == "hang":
            # 模拟原生推理卡死：永不检查取消、永不读 stdin（直到进程被 OS 杀死）
            while True:
                time.sleep(0.5)
        out = {"cues": [{"startSec": 0.1, "endSec": 1.5, "text": "ok"}], "cueCount": 1, "model": p.get("model", "tiny")}
        sys.stdout.write(json.dumps({"id": rid, "type": "result", "result": out}) + "\n")
        sys.stdout.flush()
    elif m == "release":
        sys.stdout.write(json.dumps({"id": rid, "type": "result", "result": {"released": True}}) + "\n")
        sys.stdout.flush()
'''


class SidecarSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="es_sched_test_")
        self.sc = sidecar.Sidecar(self.tmp)
        self.responses = []
        self.events = []
        self._rlock = threading.Lock()

        orig_result = sidecar.emit_result
        orig_error = sidecar.emit_error
        orig_event = sidecar.emit_event

        def cap_result(rid, result):
            with self._rlock:
                self.responses.append((rid, "result", result))

        def cap_error(rid, msg, code="error"):
            with self._rlock:
                self.responses.append((rid, "error", {"code": code, "message": msg}))

        def cap_event(ev, **kw):
            with self._rlock:
                self.events.append((ev, kw))

        self._origs = (orig_result, orig_error, orig_event)
        sidecar.emit_result = cap_result
        sidecar.emit_error = cap_error
        sidecar.emit_event = cap_event
        # sep_client 构造不启动子进程（懒启动），无需真实 ONNX 权重

    def tearDown(self):
        sidecar.emit_result, sidecar.emit_error, sidecar.emit_event = self._origs
        try:
            self.sc.asr_client.close()
        except Exception:
            pass

    def _send(self, req):
        t = threading.Thread(target=self.sc.handle, args=(req,), daemon=True)
        t.start()
        return t

    def _find_error(self, rid):
        for r, kind, payload in self.responses:
            if r == rid and kind == "error":
                return payload
        return None

    def test_parallel_transcribe_and_separate_cancel_independently_and_idempotent(self):
        stop_a = threading.Event()
        a_cancel_seen = threading.Event()

        class FakeAsr:
            def run_transcribe(self, params, token, task_id, hard_timeout_sec=100):
                # 模拟长推理循环，每个检查点检查 token
                while not token.is_cancelled():
                    if token.wait(0.02):
                        break
                a_cancel_seen.set()
                raise sidecar.CancelledError("识别已取消")

            def close(self):
                pass

            def release(self):
                pass

        class FakeSepClient:
            def run_separate(self, params, token, hard_timeout_sec=100):
                deadline = time.time() + 8
                while time.time() < deadline and not token.is_cancelled():
                    time.sleep(0.02)
                if token.is_cancelled():
                    raise sidecar.separation_mod.SeparationCancelled("分离已取消")
                return {"done": True}

            def release_for_transcribe(self):
                pass

        self.sc.asr_client = FakeAsr()  # type: ignore[assignment]
        self.sc.sep_client = FakeSepClient()  # type: ignore[assignment]

        ta = self._send({"id": "rA", "method": "transcribe", "params": {"taskId": "task_A", "projectId": "p1", "audioPath": __file__}})
        # 给 task_A 一点时间登记到 _active
        time.sleep(0.1)
        # 并行启动分离 B（不应返回 busy）
        tb = self._send({"id": "rB", "method": "separate", "params": {"taskId": "task_B", "projectId": "p1", "startSec": 0, "endSec": 10}})
        time.sleep(0.1)

        # 重复提交另一个 transcribe 应被拒绝 busy（同类互斥）
        self.sc.handle({"id": "rA2", "method": "transcribe", "params": {"taskId": "task_A2"}})
        err_a2 = self._find_error("rA2")
        self.assertIsNotNone(err_a2)
        self.assertEqual(err_a2["code"], "busy")

        # 取消 A 两次（幂等）——B 不受影响继续运行
        self.sc.handle({"id": "c1", "method": "cancel", "params": {"taskId": "task_A"}})
        self.sc.handle({"id": "c2", "method": "cancel", "params": {"taskId": "task_A"}})
        ta.join(timeout=3)
        self.assertFalse(ta.is_alive(), "取消 A 后 A 任务应及时结束")
        err_a = self._find_error("rA")
        self.assertEqual(err_a["code"], "cancelled")
        self.assertTrue(tb.is_alive(), "取消 A 绝不能影响并行分离任务 B")

        cancel_results = [p for rid, k, p in self.responses if k == "result" and rid in ("c1", "c2")]
        self.assertEqual(len(cancel_results), 2)
        # 第二次取消要么命中 cancelling（idempotent=true），要么任务已极快完成取消而命中终态（cancelled=False, idempotent=True, state='cancelled'）
        c2r = cancel_results[1]
        if "results" in c2r:
            self.assertTrue(c2r["results"][0]["idempotent"])
        else:
            self.assertTrue(c2r["idempotent"])
            self.assertIn(c2r["state"], ("cancelled", "cancelling"))

        # 随后取消 B
        self.sc.handle({"id": "c3", "method": "cancel", "params": {"taskId": "task_B"}})
        tb.join(timeout=3)
        self.assertFalse(tb.is_alive())
        self.assertEqual(self._find_error("rB")["code"], "cancelled")
        _ = stop_a

        # 取消后再次发起同类型任务可正常执行（不被残留 busy/token 卡住）
        class QuickAsr(FakeAsr):
            def run_transcribe(self, params, token, task_id, hard_timeout_sec=100):
                if token.is_cancelled():
                    raise sidecar.CancelledError("取消")
                return {"cues": [{"startSec": 0.1, "endSec": 1.0, "text": "hello"}], "cueCount": 1}

        self.sc.asr_client = QuickAsr()  # type: ignore[assignment]
        self.sc.handle({"id": "rA3", "method": "transcribe", "params": {"taskId": "task_A3", "audioPath": __file__}})
        ok_a3 = [p for rid, k, p in self.responses if rid == "rA3" and k == "result"]
        self.assertEqual(len(ok_a3), 1)
        self.assertEqual(ok_a3[0]["cueCount"], 1)

    def test_late_cancel_after_completion_does_not_rollback_completed(self):
        class QuickAsr:
            def run_transcribe(self, params, token, task_id, hard_timeout_sec=100):
                return {"cues": [{"startSec": 0.0, "endSec": 0.5, "text": "hi"}], "cueCount": 1}

            def close(self):
                pass

        self.sc.asr_client = QuickAsr()  # type: ignore[assignment]
        # 直接同步执行确保结果已提交
        self.sc.handle({"id": "r1", "method": "transcribe", "params": {"taskId": "task_done1", "audioPath": __file__}})
        ok = [p for rid, k, p in self.responses if rid == "r1" and k == "result"]
        self.assertEqual(len(ok), 1)

        # 迟到取消：必须幂等返回 completed，不修改终态、不发 cancelled error
        self.sc.handle({"id": "late_c", "method": "cancel", "params": {"taskId": "task_done1"}})
        res_c = [p for rid, k, p in self.responses if rid == "late_c" and k == "result"][0]
        self.assertFalse(res_c["cancelled"])
        self.assertTrue(res_c["idempotent"])
        self.assertEqual(res_c["state"], "completed")
        self.assertIsNone(self._find_error("r1"))
        term = self.sc._recent_terminal.get("task_done1")
        self.assertEqual(term["state"], "completed")


class AsrWorkerClientHardCancelTests(unittest.TestCase):
    def test_unresponsive_worker_killed_within_3s_and_restartable(self):
        tmp = tempfile.mkdtemp(prefix="es_fake_asr_")
        script = os.path.join(tmp, "fake_asr_worker.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(FAKE_WORKER_CODE)

        events = []
        client = AsrWorkerClient(tmp, lambda ev, **kw: events.append((ev, kw)), lambda m: None, script_path=script)
        try:
            tok = sidecar.CancelToken()
            holder = {}

            def run_hang():
                try:
                    client.run_transcribe({"mode": "hang", "taskId": "t_hang"}, tok, "t_hang", hard_timeout_sec=120)
                    holder["done"] = True
                except Exception as e:  # noqa: BLE001
                    holder["err"] = e

            th = threading.Thread(target=run_hang, daemon=True)
            th.start()
            time.sleep(0.8)  # 确认 worker 已进入死循环推理
            t_cancel = time.monotonic()
            tok.cancel()
            th.join(timeout=6.0)
            stop_sec = time.monotonic() - t_cancel

            self.assertFalse(th.is_alive(), "不可协作 worker 必须在受控超时内终止调用")
            self.assertIsInstance(holder.get("err"), AsrCancelledError)
            self.assertLessEqual(stop_sec, 3.0, f"非协作子进程取消停止耗时 {stop_sec:.3f}s 超过 3s 目标")
            self.assertFalse(client.is_alive(), "被杀死的旧 worker 不应继续存活占用 CPU")

            # 取消后立即重启同类任务：客户端自动重拉新 worker 并成功完成
            tok2 = sidecar.CancelToken()
            res = client.run_transcribe({"mode": "ok", "taskId": "t_after", "model": "tiny"}, tok2, "t_after", hard_timeout_sec=60)
            self.assertEqual(res["cueCount"], 1)
        finally:
            client.close()
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
