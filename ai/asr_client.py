#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AsrWorkerClient — sidecar 主进程内的专属 ASR 子进程管理器。

职责：
- 懒启动并复用 asr_worker 子进程（模型常驻在子进程内，sidecar 主进程不被原生推理/GIL 阻塞）；
- 协作取消：收到 cancel_token 置位后，向 worker 发送按 taskId 的 cancel，进入 1.5s 协作宽限期；
- 受控超时终止：宽限期结束仍未返回终态时，强制终止 worker 进程树并回收退出码，保证 ≤3s 内 CPU/内存停止占用；
- 超时/崩溃兜底：硬超时也终止 worker（修复旧版宿主 recv_timeout 后后台任务继续空跑的孤儿问题）；
- 只清理本任务引用，不触碰其他子进程（分离 worker / 导出 FFmpeg）与任何已有字幕文件。
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, Optional


class AsrCancelledError(Exception):
    pass


class AsrWorkerError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


CREATE_NO_WINDOW = 0x08000000


class AsrWorkerClient:
    # 协作取消宽限秒数：给单轮 CTranslate2 推理返回后自行清理的机会；超时立即终止专属进程
    COOP_GRACE_SEC = 1.0

    def __init__(
        self,
        models_dir: str,
        emit_event_cb: Callable[..., None],
        log_cb: Callable[[str], None],
        script_path: Optional[str] = None,
    ) -> None:
        self.models_dir = models_dir
        self.emit_event_cb = emit_event_cb
        self.log_cb = log_cb
        self._script_path = script_path
        self._proc: Optional[subprocess.Popen] = None
        self._io_lock = threading.Lock()  # 写 stdin 互斥，防多行字节交错
        self._pending_lock = threading.Lock()
        self._pending: Dict[str, "queue.Queue[dict]"] = {}
        self._seq = 0
        self._cur_lock = threading.Lock()
        self._current_task: Optional[Dict[str, Any]] = None
        self.loaded_model_id: Optional[str] = None

    def _next_id(self, prefix: str) -> str:
        with self._io_lock:
            self._seq += 1
            return f"{prefix}_{os.getpid()}_{self._seq}"

    @property
    def worker_pid(self) -> Optional[int]:
        p = self._proc
        return p.pid if p is not None and p.poll() is None else None

    def is_alive(self) -> bool:
        p = self._proc
        return p is not None and p.poll() is None

    def _ensure_worker(self) -> subprocess.Popen:
        with self._io_lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._proc
            old = self._proc
            self._proc = None
            if old is not None:
                self._kill_worker_tree(old)
            script = self._script_path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "asr_worker.py")
            env = dict(os.environ)
            env["ES_MODELS_DIR"] = self.models_dir
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUNBUFFERED"] = "1"
            env.setdefault("HF_HUB_DISABLE_XET", "1")
            proc = subprocess.Popen(
                [sys.executable, "-u", script],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=os.path.dirname(script),
                env=env,
                bufsize=0,
                creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            self._proc = proc
            self.log_cb(f"AsrWorkerClient 启动专属 ASR 子进程 pid={proc.pid} script={script}")
            threading.Thread(target=self._stdout_loop, args=(proc,), daemon=True).start()
            threading.Thread(target=self._stderr_loop, args=(proc,), daemon=True).start()
            return proc

    def _stdout_loop(self, proc: subprocess.Popen) -> None:
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                mtype = msg.get("type")
                if mtype == "event":
                    ev_name = str(msg.get("event") or "progress")
                    fields = {k: v for k, v in msg.items() if k not in ("type", "event")}
                    with self._cur_lock:
                        cur = dict(self._current_task) if self._current_task else {}
                    for k in ("taskId", "projectId"):
                        if not fields.get(k) and cur.get(k):
                            fields[k] = cur[k]
                    if ev_name == "model":
                        ph = str(fields.get("phase") or "")
                        mid = fields.get("modelId")
                        if ph == "loaded" and mid:
                            self.loaded_model_id = str(mid)
                        elif ph == "releasing" and mid and self.loaded_model_id == str(mid):
                            self.loaded_model_id = None
                    try:
                        self.emit_event_cb(ev_name, **fields)
                    except Exception:
                        pass
                elif mtype in ("result", "error"):
                    rid = str(msg.get("id", ""))
                    q: Optional["queue.Queue[dict]"] = None
                    with self._pending_lock:
                        q = self._pending.pop(rid, None)
                    if q is not None:
                        q.put(msg)
        except Exception as exc:  # noqa: BLE001
            self.log_cb(f"AsrWorkerClient 读取 worker stdout 异常：{exc}")
        finally:
            # 管道断开：唤醒所有等待队列，避免宿主傻等超时
            with self._pending_lock:
                pending = list(self._pending.values())
            for q in pending:
                q.put({"type": "error", "error": {"code": "worker_exit", "message": "ASR 子进程输出管道关闭"}})

    def _stderr_loop(self, proc: subprocess.Popen) -> None:
        try:
            for raw in iter(proc.stderr.readline, b""):
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line:
                    self.log_cb(f"[asr_stderr pid={proc.pid}] {line}")
        except Exception:
            pass

    def _write(self, proc: subprocess.Popen, payload: Dict[str, Any]) -> None:
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        with self._io_lock:
            if proc.stdin is None or proc.poll() is not None:
                raise RuntimeError("ASR 子进程 stdin 不可用")
            proc.stdin.write(data)
            proc.stdin.flush()

    def _kill_worker_tree(self, proc: subprocess.Popen) -> Optional[int]:
        """受控强制终止整个专属 worker 进程树并回收退出码；绝不影响其他子进程。"""
        pid = proc.pid
        if proc.poll() is None and os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    timeout=5,
                    creationflags=CREATE_NO_WINDOW,
                )
            except Exception as exc:  # noqa: BLE001
                self.log_cb(f"taskkill /T /F 调用异常 pid={pid} err={exc}")
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass
        try:
            rc = proc.wait(timeout=3)
        except Exception:
            rc = proc.poll()
        with self._io_lock:
            if self._proc is proc:
                self._proc = None
        self.loaded_model_id = None
        return rc

    def run_transcribe(
        self,
        params: Dict[str, Any],
        cancel_token: Any,
        task_id: str,
        hard_timeout_sec: float = 7200.0,
    ) -> Dict[str, Any]:
        t0 = time.monotonic()
        deadline = time.monotonic() + max(60.0, hard_timeout_sec)
        proc = self._ensure_worker()
        w_id = self._next_id("asrw")
        q: "queue.Queue[dict]" = queue.Queue()
        with self._pending_lock:
            self._pending[w_id] = q
        with self._cur_lock:
            self._current_task = {"taskId": task_id, "projectId": params.get("projectId")}

        try:
            self._write(proc, {"id": w_id, "method": "transcribe", "params": params})
        except Exception as exc:  # noqa: BLE001
            with self._pending_lock:
                self._pending.pop(w_id, None)
            self._kill_worker_tree(proc)
            raise AsrWorkerError("worker_write_failed", f"无法向 ASR 子进程发送识别请求：{exc}") from exc

        cancel_deadline: Optional[float] = None
        cancel_sent_mono: Optional[float] = None

        try:
            while True:
                try:
                    msg = q.get(timeout=0.05)
                except queue.Empty:
                    msg = None

                now_m = time.monotonic()

                # 处理 worker 返回结果/错误（若取消在 worker 完成前已到达，worker 侧会返回 cancelled）
                if msg is not None:
                    mtype = msg.get("type")
                    if mtype == "result":
                        return msg.get("result") or {}
                    err = msg.get("error") or {}
                    code = str(err.get("code") or "failed")
                    text = str(err.get("message") or "ASR 识别失败")
                    if code == "cancelled":
                        raise AsrCancelledError(text)
                    raise AsrWorkerError(code, text)

                # 协作取消通知（只发一次，幂等）
                if cancel_token.is_cancelled() and cancel_deadline is None:
                    cancel_sent_mono = now_m
                    cancel_deadline = now_m + self.COOP_GRACE_SEC
                    try:
                        self._write(proc, {
                            "id": self._next_id("asc"),
                            "method": "cancel",
                            "params": {"taskId": task_id},
                        })
                    except Exception as exc:  # noqa: BLE001
                        self.log_cb(f"taskId={task_id} 写入取消消息失败（worker 可能已退出）：{exc}")
                    self.log_cb(
                        f"taskId={task_id} stage=cancel_dispatched 已向 ASR 子进程 pid={proc.pid} 发送取消，"
                        f"协作宽限 {self.COOP_GRACE_SEC}s"
                    )

                # 协作宽限超时：受控强制终止专属 ASR 子进程树
                if cancel_deadline is not None and now_m >= cancel_deadline:
                    exit_code = self._kill_worker_tree(proc)
                    stop_ms = int((time.monotonic() - (cancel_sent_mono or now_m)) * 1000)
                    self.log_cb(
                        f"taskId={task_id} stage=worker_terminated reason=cancel_grace_timeout "
                        f"pid={proc.pid} exitCode={exit_code} workerStopMs={stop_ms}"
                    )
                    raise AsrCancelledError(
                        f"识别已取消（协作宽限 {self.COOP_GRACE_SEC}s 未结束，已受控终止专属推理子进程，释放 CPU/内存）"
                    )

                # worker 进程异常退出兜底
                if proc.poll() is not None:
                    # 给 stdout 读线程 0.2s 投递最后一条终态消息
                    try:
                        msg = q.get(timeout=0.2)
                        if msg.get("type") == "result":
                            return msg.get("result") or {}
                        err = msg.get("error") or {}
                        if err.get("code") == "cancelled":
                            raise AsrCancelledError(str(err.get("message") or "识别已取消"))
                        raise AsrWorkerError(str(err.get("code") or "failed"), str(err.get("message") or "识别失败"))
                    except queue.Empty:
                        pass
                    self._kill_worker_tree(proc)
                    raise AsrWorkerError(
                        "worker_exit",
                        f"ASR 推理子进程意外退出（退出码 {proc.returncode}），本次任务已终止，未写入字幕文件",
                    )

                # 硬超时：必须终止推理子进程，不能放任后台继续占用 CPU
                if now_m >= deadline:
                    self._kill_worker_tree(proc)
                    raise AsrWorkerError(
                        "timeout",
                        f"ASR 任务超过最长时限（{int(hard_timeout_sec)} 秒），已终止推理子进程并保护既有字幕",
                    )
        finally:
            with self._pending_lock:
                self._pending.pop(w_id, None)
            with self._cur_lock:
                if self._current_task and self._current_task.get("taskId") == task_id:
                    self._current_task = None
            _ = t0

    def release(self) -> None:
        """请求 worker 释放已加载模型；worker 不在运行则无操作。"""
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        w_id = self._next_id("asrr")
        q: "queue.Queue[dict]" = queue.Queue()
        with self._pending_lock:
            self._pending[w_id] = q
        try:
            self._write(proc, {"id": w_id, "method": "release", "params": {}})
            q.get(timeout=5.0)
        except Exception:
            pass
        finally:
            with self._pending_lock:
                self._pending.pop(w_id, None)

    def close(self) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            self._write(proc, {"id": self._next_id("asc_sh"), "method": "shutdown", "params": {}})
            proc.wait(timeout=2.0)
        except Exception:
            pass
        self._kill_worker_tree(proc)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
