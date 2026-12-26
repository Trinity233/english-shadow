#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BandIt v2 分离工作子进程（由 sidecar.py 按需启动与管理）。

为什么需要独立子进程：
onnxruntime-directml 1.24.4 在创建 InferenceSession 的原生初始化阶段持有 GIL 约 26 秒
（实测与图优化级别、.ort 缓存、线程数无关；纯 CPU onnxruntime 1.32 仅需 3.6s）。
若直接在 sidecar 主进程创建会话，26s 内 stdin 读线程与 cancel 处理线程全部冻结。
放进独立工作进程后，主 sidecar 的协议、取消与心跳完全不受原生 GIL 停顿影响。

协议（stdio NDJSON）：
- sidecar -> worker：{"id": "...", "method": "separate"|"release"|"ping"|"cancel"|"shutdown", "params": {...}}
- worker -> sidecar：与 sidecar 相同的 result / error / event NDJSON
- 会话缓存：mgr 常驻于本进程主线程，连续多次 separate 复用同一个 ONNX session（省去 26s 重载）。
- 父进程死亡保护：stdin EOF 时主循环立即退出；Windows 下另有 Job Object KILL_ON_JOB_CLOSE 兜底。
"""

from __future__ import annotations

import gc
import json
import os
import queue
import sys
import threading
import time
import traceback

import separation as S


class WorkerToken:
    def __init__(self, event: threading.Event) -> None:
        self._event = event

    def is_cancelled(self) -> bool:
        return self._event.is_set()


def emit(obj: dict) -> None:
    line = json.dumps(obj, ensure_ascii=False, default=str)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def emit_event(event: str, **kw: object) -> None:
    obj = {"type": "event", "event": event}
    obj.update(kw)
    emit(obj)


def emit_result(req_id: str, result: object) -> None:
    emit({"id": req_id, "type": "result", "result": result})


def emit_error(req_id: str, message: str, code: str = "failed") -> None:
    emit({"id": req_id, "type": "error", "error": {"code": code, "message": message}})


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except Exception:  # noqa: BLE001
            pass

    models_dir = os.environ.get("ES_MODELS_DIR")
    if not models_dir:
        sys.stderr.write("[worker] 缺少 ES_MODELS_DIR\n")
        sys.stderr.flush()
        return 2

    mgr = S.SeparationModelManager(models_dir, emit_event)
    cancel_event = threading.Event()
    token = WorkerToken(cancel_event)
    cmd_q: "queue.Queue" = queue.Queue()

    def reader_loop() -> None:
        while True:
            try:
                raw = sys.stdin.readline()
            except Exception:  # noqa: BLE001
                raw = ""
            if not raw:
                # 父进程关闭管道或退出：通知主循环尽快退出
                cmd_q.put(None)
                return
            line = raw.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError:
                continue
            method = req.get("method")
            req_id = str(req.get("id", ""))
            if method == "cancel":
                # 在独立标记上置位，不等待主循环锁；主循环在分块之间检查
                cancel_event.set()
                try:
                    emit_result(req_id, {"cancelled": True})
                except Exception:  # noqa: BLE001
                    pass
                continue
            cmd_q.put(req)

    rt = threading.Thread(target=reader_loop, name="worker-stdin-reader", daemon=True)
    rt.start()
    emit({"type": "event", "event": "worker_ready", "pid": os.getpid()})

    exit_code = 0
    try:
        while True:
            req = cmd_q.get()
            if req is None:
                break
            method = req.get("method")
            req_id = str(req.get("id", ""))
            params = req.get("params") or {}

            if method == "shutdown":
                emit_result(req_id, {"bye": True})
                break
            if method == "ping":
                emit_result(req_id, {"ok": True, "pid": os.getpid(), "sessionLoaded": mgr._session is not None})
                continue
            if method == "release":
                mgr.release_session()
                gc.collect()
                emit_result(req_id, {"released": True})
                continue
            if method == "separate":
                cancel_event.clear()
                try:
                    res = S.run_separate(mgr, token, params, emit_event)
                    emit_result(req_id, res)
                except S.SeparationCancelled as exc:
                    emit_error(req_id, str(exc) or "音源分离已取消", code="cancelled")
                except Exception as exc:  # noqa: BLE001
                    sys.stderr.write(f"[worker] separate 异常：{traceback.format_exc()}\n")
                    sys.stderr.flush()
                    emit_error(req_id, str(exc), code="failed")
                continue

            emit_error(req_id, f"worker 未知方法：{method}", code="unknown_method")
    finally:
        mgr.release_session()
        gc.collect()

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
