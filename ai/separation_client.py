#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sidecar 侧的分离工作子进程客户端（代理 + 取消看门狗 + 进程守护）。

职责：
- 按需启动并复用 separation_worker.py（通过环境变量 ES_WORKER_SCRIPT 可覆盖脚本路径）；
- 转发 separate 请求并实时转发 worker 的进度/模型事件到 sidecar stdout；
- 取消逻辑：
  1) 立即向 worker 发送 cancel（worker 若未卡在原生初始化，会在当前分块结束后 3.5s 内响应）；
  2) 超过 3.5s 未响应（典型为 ONNX 原生会话初始化持 GIL 26s），直接杀死 worker 进程（内核立即终止），
     并安全清理本次 `<outDir>.tmp` 临时目录（只删自己创建的已知文件，不用递归删除）；
- 内存互斥：调用 release_for_transcribe() 释放分离模型；若 worker 忙/无响应则终止 worker；
- 父进程守护：Windows Job Object(KILL_ON_JOB_CLOSE) + worker stdin EOF 双重保证不留孤儿进程。
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import separation as S

EmitEventFn = Callable[..., None]


class SeparationWorkerClient:
    def __init__(self, models_dir: str, emit_event: EmitEventFn) -> None:
        self.models_dir = models_dir
        self.emit_event = emit_event
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._pending: Dict[str, "queue.Queue[dict]"] = {}
        self._pending_lock = threading.Lock()
        self._seq = 1
        self._ready_event = threading.Event()
        self._job_handle: Optional[int] = None

    # ------------------------------------------------------------------
    # Windows Job Object（sidecar 退出时内核自动终止 worker，不依赖 Python GIL）
    # ------------------------------------------------------------------

    def _assign_job(self, pid: int) -> None:
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [(n, ctypes.c_ulonglong) for n in (
                    "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                    "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
                )]

            class BASIC_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class EXT_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", BASIC_LIMIT),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
            JobObjectExtendedLimitInformation = 9

            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            h_job = k32.CreateJobObjectW(None, None)
            if not h_job:
                return
            info = EXT_LIMIT()
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            ok = k32.SetInformationJobObject(h_job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info))

            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            # PROCESS_SET_QUOTA | PROCESS_TERMINATE = 0x0100 | 0x0001
            h_proc = k32.OpenProcess(0x0101, False, int(pid))
            assigned = False
            if ok and h_proc:
                k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
                assigned = bool(k32.AssignProcessToJobObject(h_job, h_proc))
            if h_proc:
                k32.CloseHandle(h_proc)
            if assigned:
                self._job_handle = int(h_job)  # 保持句柄打开直到 worker 结束/sidecar 退出
            else:
                k32.CloseHandle(h_job)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"[sidecar] Job Object 绑定失败（不影响 stdin EOF 保护）：{exc}\n")
            sys.stderr.flush()

    def _close_job(self) -> None:
        if self._job_handle and os.name == "nt":
            try:
                import ctypes
                ctypes.windll.kernel32.CloseHandle(self._job_handle)
            except Exception:  # noqa: BLE001
                pass
        self._job_handle = None

    # ------------------------------------------------------------------
    # 进程生命周期
    # ------------------------------------------------------------------

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            self._cleanup_old_proc()

            script = os.environ.get("ES_WORKER_SCRIPT") or str(
                Path(os.path.abspath(__file__)).with_name("separation_worker.py")
            )
            if not os.path.isfile(script):
                raise RuntimeError(f"找不到分离子进程脚本：{script}")

            env = dict(os.environ)
            env["ES_MODELS_DIR"] = self.models_dir
            env["PYTHONUNBUFFERED"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"

            creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
            proc = subprocess.Popen(
                [sys.executable, "-u", script],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
                cwd=os.path.dirname(os.path.abspath(script)),
                creationflags=creationflags,
            )
            self._proc = proc
            self._ready_event = threading.Event()
            self._assign_job(proc.pid)

            threading.Thread(target=self._stdout_loop, args=(proc,), name="sep-worker-stdout", daemon=True).start()
            threading.Thread(target=self._stderr_loop, args=(proc,), name="sep-worker-stderr", daemon=True).start()

            if not self._ready_event.wait(timeout=60.0):
                self._kill_worker(proc)
                raise RuntimeError("分离子进程启动超时（60 秒未完成初始化）")

    def _stdout_loop(self, proc: subprocess.Popen) -> None:
        try:
            while True:
                line = proc.stdout.readline()  # type: ignore[union-attr]
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind = obj.get("type")
                if kind == "event":
                    ev = obj.get("event", "")
                    if ev == "worker_ready":
                        self._ready_event.set()
                        continue
                    payload = {k: v for k, v in obj.items() if k not in ("type", "event")}
                    tid = getattr(self, "_cur_task_id", "")
                    if tid and not payload.get("taskId"):
                        payload["taskId"] = tid
                    try:
                        self.emit_event(ev, **payload)
                    except Exception:  # noqa: BLE001
                        pass
                elif kind in ("result", "error"):
                    rid = str(obj.get("id", ""))
                    with self._pending_lock:
                        q = self._pending.get(rid)
                    if q is not None:
                        q.put(obj)
        except Exception:  # noqa: BLE001
            pass
        finally:
            # EOF：通知所有仍在等待的请求，避免调用方傻等超时
            with self._pending_lock:
                queues = list(self._pending.values())
            for q in queues:
                q.put({"type": "error", "error": {"code": "worker_exited", "message": "分离子进程意外退出或已终止"}})
            with self._lock:
                if self._proc is proc:
                    self._proc = None
                    self._close_job()

    def _stderr_loop(self, proc: subprocess.Popen) -> None:
        try:
            while True:
                line = proc.stderr.readline()  # type: ignore[union-attr]
                if not line:
                    break
                sys.stderr.write(f"[sep-worker] {line.rstrip()}\n")
                sys.stderr.flush()
        except Exception:  # noqa: BLE001
            pass

    def _kill_worker(self, proc: subprocess.Popen) -> None:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:  # noqa: BLE001
                    pass
        with self._lock:
            if self._proc is proc:
                self._proc = None
                self._close_job()

    def _cleanup_old_proc(self) -> None:
        if self._proc is not None:
            self._kill_worker(self._proc)

    def close(self) -> None:
        """正常关闭 worker（优先发 shutdown，1.5s 内不退出则 kill）。"""
        with self._lock:
            proc = self._proc
            if proc is None:
                return
            if proc.poll() is None and not self._pending:
                try:
                    self._write_to_worker(proc, {"id": "bye", "method": "shutdown", "params": {}})
                    deadline = time.time() + 1.5
                    while time.time() < deadline and proc.poll() is None:
                        time.sleep(0.05)
                except Exception:  # noqa: BLE001
                    pass
            self._kill_worker(proc)
            with self._pending_lock:
                self._pending.clear()

    def release_for_transcribe(self) -> None:
        """字幕识别前释放分离模型，保证单大模型常驻；无响应则直接终止子进程。"""
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                return
            if self._pending:
                # 理论上前置 busy 锁已阻止并发；若仍有未完成请求，直接终止以确保释放内存
                self._kill_worker(proc)
                return
            w_id = self._next_id("rel")
            q: "queue.Queue[dict]" = queue.Queue()
            with self._pending_lock:
                self._pending[w_id] = q
            try:
                self._write_to_worker(proc, {"id": w_id, "method": "release", "params": {}})
                try:
                    q.get(timeout=5.0)
                    return
                except queue.Empty:
                    self._kill_worker(proc)
            finally:
                with self._pending_lock:
                    self._pending.pop(w_id, None)

    # ------------------------------------------------------------------
    # 请求执行与取消看门狗
    # ------------------------------------------------------------------

    def _next_id(self, prefix: str) -> str:
        with self._lock:
            i = self._seq
            self._seq += 1
        return f"{prefix}_{i}"

    @staticmethod
    def _write_to_worker(proc: subprocess.Popen, payload: dict) -> None:
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        proc.stdin.write(line)  # type: ignore[union-attr]
        proc.stdin.flush()  # type: ignore[union-attr]

    def _raise_from_error(self, msg: dict) -> None:
        err = msg.get("error") or {}
        code = err.get("code", "failed")
        text = err.get("message", "分离失败")
        if code == "cancelled":
            raise S.SeparationCancelled(text or "音源分离已取消")
        raise RuntimeError(f"{text}（{code}）")

    def run_separate(self, params: Dict[str, Any], cancel_token: Any, hard_timeout_sec: float = 7200.0) -> Dict[str, Any]:
        out_dir = str(params.get("outDir") or "")
        self._cur_task_id = str(params.get("taskId") or "")
        with self._lock:
            self._ensure_worker()
            proc = self._proc
            assert proc is not None
            w_id = self._next_id("sep")
            q: "queue.Queue[dict]" = queue.Queue()
            with self._pending_lock:
                self._pending[w_id] = q
            try:
                self._write_to_worker(proc, {"id": w_id, "method": "separate", "params": params})
            except Exception as exc:  # noqa: BLE001
                with self._pending_lock:
                    self._pending.pop(w_id, None)
                self._kill_worker(proc)
                raise RuntimeError(f"无法向分离子进程发送请求：{exc}") from exc

        deadline = time.time() + max(120.0, hard_timeout_sec)
        cancel_deadline: Optional[float] = None
        cancel_sent = False

        try:
            while True:
                try:
                    msg = q.get(timeout=0.2)
                    with self._pending_lock:
                        self._pending.pop(w_id, None)
                    if msg.get("type") == "result":
                        return msg["result"]
                    self._raise_from_error(msg)
                except queue.Empty:
                    pass

                now = time.time()
                # 协作取消请求
                if cancel_token.is_cancelled() and not cancel_sent:
                    cancel_sent = True
                    cancel_deadline = now + 1.5
                    try:
                        self._write_to_worker(proc, {"id": self._next_id("cancel"), "method": "cancel", "params": {}})
                    except Exception:  # noqa: BLE001
                        pass

                # 取消看门狗超时：终止整个 worker 进程（内核级立即生效，不受原生 GIL 停顿影响）
                if cancel_deadline is not None and now >= cancel_deadline:
                    self._kill_worker(proc)
                    self._cleanup_tmp_dir(out_dir)
                    raise S.SeparationCancelled("音源分离已取消（已强制终止未响应的分离子进程）")

                # 子进程异常退出（_stdout_loop 也会投递错误，此处兜底防管道异常漏投）
                if proc.poll() is not None:
                    time.sleep(0.2)
                    try:
                        msg = q.get_nowait()
                        if msg.get("type") == "result":
                            return msg["result"]
                    except queue.Empty:
                        pass
                    self._kill_worker(proc)
                    self._cleanup_tmp_dir(out_dir)
                    raise RuntimeError("分离子进程意外退出，已保护原始素材并终止本次任务")

                if now >= deadline:
                    self._kill_worker(proc)
                    self._cleanup_tmp_dir(out_dir)
                    raise TimeoutError(f"音源分离超过最长时限（{int(hard_timeout_sec)} 秒），已终止并清理临时文件")
        finally:
            with self._pending_lock:
                self._pending.pop(w_id, None)

    @staticmethod
    def _cleanup_tmp_dir(out_dir: str) -> None:
        """只清理指定正式目录对应的 `<outDir>.tmp` 中本模块生成的文件，不使用递归删除。"""
        if not out_dir:
            return
        tmp_dir = Path(out_dir + ".tmp")
        if not tmp_dir.exists() or not tmp_dir.is_dir():
            return
        # 等待 OS 释放被杀进程的句柄
        for _ in range(10):
            try:
                scratch = tmp_dir / "_scratch"
                if scratch.is_dir():
                    for name in ("spec.f32c", "masked.f32c"):
                        f = scratch / name
                        if f.exists():
                            f.unlink()
                    try:
                        scratch.rmdir()
                    except OSError:
                        pass
                for item in list(tmp_dir.iterdir()):
                    if item.is_file():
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
                return
            except OSError:
                time.sleep(0.2)
