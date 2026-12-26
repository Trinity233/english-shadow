#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
English Shadow — 专属 ASR 推理子进程（asr_worker）。

设计目标（对应专项故障排查任务）：
1. CTranslate2 单轮 30s 窗口原生推理（large-v3 beam_size=5 实测可阻塞 10~50s）期间无法插入 Python 检查点；
   放在独立子进程后，宿主侧 AsrWorkerClient 在协作宽限期（1.5s）超时后可受控终止本子进程，立即释放 CPU/内存。
2. 协作取消：stdin 读线程按 taskId 置位该任务专属的 CancelToken（Event），绝不 reset/clear 共享标记，
   因此「取消先于任务开始」「取消发生在预处理期间」「取消与完成竞争」均不会丢取消。
3. 完整链路日志：模型完整性校验、设备/compute_type/线程参数、模型加载、VAD/预处理、显式 segments 迭代、
   时间戳与结果校验、非空强约束，全部写 stderr 供宿主采集到统一 app.log（含 taskId / projectId / 阶段）。
4. 不静默降级模型：严格使用请求的 modelId；资源不足（OOM/CUDA）与空结果均返回明确错误码，绝不生成空字幕冒充成功。

协议（stdio NDJSON）：
  请求：{"id": "...", "method": "ping|transcribe|release|cancel|shutdown", "params": {...}}
  响应：{"id": "...", "type": "result"|"error", ...}
  事件：{"type": "event", "event": "progress"|"model"|"task_state", ...}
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
from typing import Any, Dict, Optional


class WorkerToken:
    """线程安全的取消标记：stdin 读线程置位，推理循环在检查点读取。"""

    def __init__(self, event: threading.Event) -> None:
        self._event = event

    def cancel(self) -> None:
        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, seconds: float) -> bool:
        return self._event.wait(max(0.0, seconds))


class AsrCancelled(Exception):
    pass


class AsrFailure(Exception):
    def __init__(self, code: str, stage: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.stage = stage
        self.message = message


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except Exception:
            pass

    models_dir = os.environ.get("ES_MODELS_DIR")
    if not models_dir:
        sys.stderr.write("[asr_worker] 缺少 ES_MODELS_DIR\n")
        sys.stderr.flush()
        return 2
    os.makedirs(models_dir, exist_ok=True)
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

    # 主线程预导入推理库，避免请求线程与 stdin 读线程的模块导入锁互相卡住
    import ctranslate2
    import faster_whisper  # noqa: F401

    # 复用 sidecar 中的 ModelManager / split_on_silence / probe_duration 单一实现（不会执行 sidecar.main）
    import sidecar as sc  # noqa: E402

    mgr = sc.ModelManager(models_dir)
    cmd_q: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
    emit_lock = threading.Lock()

    def w_emit(payload: Dict[str, Any]) -> None:
        with emit_lock:
            sc.emit(payload)

    def w_event(event: str, **data: Any) -> None:
        p: Dict[str, Any] = {"type": "event", "event": event}
        p.update(data)
        w_emit(p)

    def w_log(message: str) -> None:
        # 直接写 UTF-8 字节到 stderr 底层 buffer，彻底避免 Windows GBK locale / -u 重配置差异造成的乱码
        try:
            sys.stderr.buffer.write(f"[asr_worker] {message}\n".encode("utf-8", errors="replace"))
            sys.stderr.buffer.flush()
        except Exception:
            pass

    # ModelManager 内部的下载/加载事件桥接到 worker stdout，并打上当前任务 ID
    current_box: Dict[str, Any] = {"taskId": None, "projectId": None, "token": None}
    box_lock = threading.Lock()

    def bridge_emit_event(event: str, **data: Any) -> None:
        with box_lock:
            tid = current_box["taskId"]
            pid = current_box["projectId"]
        if tid and "taskId" not in data:
            data["taskId"] = tid
        if pid and "projectId" not in data:
            data["projectId"] = pid
        w_event(event, **data)

    sc.emit_event = bridge_emit_event  # type: ignore[assignment]
    sc.log_stderr = w_log  # type: ignore[assignment]

    def _run_one(req_id: str, params: Dict[str, Any], token: WorkerToken) -> None:
        task_id = str(params.get("taskId") or req_id)
        project_id = str(params.get("projectId") or "")
        kind = "transcribe"
        t_start = time.time()

        def stage_log(stage: str, extra: str = "") -> None:
            w_log(
                f"taskId={task_id} projectId={project_id} kind={kind} stage={stage} "
                f"model={params.get('model') or 'small'} {extra}"
            )

        def emit_progress(stage: str, processed: float, total: float, extra: Optional[Dict[str, Any]] = None) -> None:
            payload: Dict[str, Any] = {
                "taskId": task_id,
                "projectId": project_id,
                "kind": kind,
                "stage": stage,
                "processedSec": round(processed, 2),
                "totalSec": round(total, 2),
                "percent": round(min(99.0, (processed / total * 100.0) if total > 0 else 0.0), 1),
            }
            if extra:
                payload.update(extra)
            w_event("progress", **payload)

        try:
            # 检查点 0：开始（若取消在提取/排队阶段已到达，直接退出，绝不加载模型或推理）
            if token.is_cancelled():
                raise AsrCancelled("识别已取消（开始前检查点）")

            audio_path = str(params.get("audioPath") or "")
            if not audio_path or not os.path.isfile(audio_path):
                raise AsrFailure("bad_audio", "audio_check", f"音频文件不存在：{audio_path}")

            model_id = str(params.get("model") or "small")
            language = params.get("language") or None
            want_words = bool(params.get("wordTimestamps", True))
            vad = bool(params.get("vadFilter", True))
            beam_size = max(1, min(10, int(params.get("beamSize") or 5)))
            total_sec = float(params.get("durationSec") or 0.0)
            if total_sec <= 0:
                total_sec = sc.probe_duration(audio_path)

            # 阶段 1：模型完整性校验与按需下载
            if not mgr.is_downloaded(model_id):
                stage_log("model_download", "模型未通过完整性校验，开始下载/补齐")
                w_event("model", phase="downloading", taskId=task_id, projectId=project_id, modelId=model_id,
                        message=f"正在准备模型 {model_id}（含完整性校验）")
                try:
                    mgr.ensure_downloaded(model_id, token, params.get("endpoint"))
                except Exception as exc:  # noqa: BLE001
                    if token.is_cancelled() or isinstance(exc, sc.CancelledError):
                        raise AsrCancelled("模型下载已取消") from exc
                    raise AsrFailure("model_download_failed", "model_download",
                                     f"模型下载失败：{sc.rate_limit_hint(exc)}；{exc}") from exc
            else:
                stage_log("model_integrity_ok", f"模型文件完整性校验通过 dir={mgr.model_dir(model_id)}")

            if token.is_cancelled():
                raise AsrCancelled("识别已取消（模型准备后检查点）")

            # 阶段 2：推理设备与 compute_type 参数（不静默降级模型；auto 仅按后端可用性选设备）
            requested_device = str(params.get("device") or "auto").lower()
            cuda_count = int(ctranslate2.get_cuda_device_count())
            if requested_device == "auto":
                device = "cuda" if cuda_count > 0 else "cpu"
            elif requested_device == "cuda":
                if cuda_count <= 0:
                    raise AsrFailure(
                        "device_unavailable",
                        "device_init",
                        "当前指定 CUDA GPU 推理，但未检测到可用 CUDA 设备（CTranslate2 CUDA device count=0）；请改用自动或 CPU 设备",
                    )
                device = "cuda"
            elif requested_device == "cpu":
                device = "cpu"
            else:
                raise AsrFailure("device_invalid", "device_init", f"不支持的推理设备：{requested_device}")

            compute_type = str(params.get("computeType") or ("float16" if device == "cuda" else "int8"))
            cpu_threads_raw = int(params.get("cpuThreads") or 0)
            # cpu_threads=0 在 CTranslate2 中默认 4 线程；显式按物理核心数（逻辑核一半）上限 8 优化多核 CPU
            cpu_threads = cpu_threads_raw if cpu_threads_raw > 0 else min(8, max(2, (os.cpu_count() or 4) // 2))
            model_path = mgr.model_dir(model_id)

            stage_log(
                "device_init",
                f"device={device} computeType={compute_type} cpuThreads={cpu_threads} "
                f"beamSize={beam_size} wordTimestamps={want_words} vadFilter={vad} cudaDevices={cuda_count}",
            )
            emit_progress("model_load", 0.0, total_sec, {"device": device, "computeType": compute_type})

            t_load0 = time.time()
            try:
                model = mgr.load_from_dir(
                    model_id,
                    compute_type=compute_type,
                    device=device,
                    cpu_threads=cpu_threads,
                )
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                low = msg.lower()
                code = "resource_error" if any(k in low for k in ("out of memory", "oom", "memory", "cuda", "cublas", "cudnn")) else "model_load_failed"
                hint = "；显存或系统内存不足，请关闭其他大型程序后重试（不会自动降级模型）" if code == "resource_error" else ""
                w_log(traceback.format_exc())
                raise AsrFailure(
                    code,
                    "model_load",
                    f"模型加载失败（阶段=model_load，device={device}，computeType={compute_type}，路径={model_path}）{hint}：{msg}",
                ) from exc
            load_sec = time.time() - t_load0
            stage_log("model_loaded", f"模型加载成功，耗时 {load_sec:.2f}s device={device} computeType={compute_type}")

            if token.is_cancelled():
                raise AsrCancelled("识别已取消（模型加载后检查点）")

            # 阶段 3：转写初始化（VAD、特征提取、语言检测在 transcribe() 返回生成器之前同步执行）
            emit_progress("preprocess", 0.0, total_sec, {"device": device, "computeType": compute_type})
            t_pre0 = time.time()
            try:
                segments_iter, info = model.transcribe(
                    audio_path,
                    language=language,
                    task="transcribe",
                    beam_size=beam_size,
                    word_timestamps=want_words,
                    vad_filter=vad,
                    condition_on_previous_text=True,
                )
            except Exception as exc:  # noqa: BLE001
                w_log(traceback.format_exc())
                low = str(exc).lower()
                code = "resource_error" if any(k in low for k in ("out of memory", "oom", "cuda", "cublas", "cudnn")) else "inference_init_failed"
                raise AsrFailure(code, "preprocess", f"音频预处理/推理初始化失败（VAD/特征/语言检测）：{exc}") from exc

            detected_language = getattr(info, "language", None) or language or "en"
            language_probability = float(getattr(info, "language_probability", 0.0) or 0.0)
            vad_after = float(getattr(info, "duration_after_vad", total_sec) or total_sec)
            pre_sec = time.time() - t_pre0
            stage_log("preprocess_done", f"预处理/VAD/语言检测耗时 {pre_sec:.2f}s language={detected_language} vadAudioSec={vad_after:.1f}")

            if token.is_cancelled():
                raise AsrCancelled("识别已取消（预处理完成后检查点）")

            # 阶段 4：显式消费惰性 segments 迭代器（每轮前后检查取消并记录原生阻塞时长）
            emit_progress("transcribe", 0.0, total_sec, {"device": device, "computeType": compute_type})
            cues = []
            started = time.time()
            last_emit = 0.0
            split_count = 0
            seg_steps = 0
            max_step_sec = 0.0
            it = iter(segments_iter)

            while True:
                if token.is_cancelled():
                    raise AsrCancelled("识别已取消（推理迭代检查点）")
                t_next0 = time.time()
                try:
                    seg = next(it)
                except StopIteration:
                    break
                except Exception as exc:  # noqa: BLE001
                    w_log(traceback.format_exc())
                    low = str(exc).lower()
                    code = "resource_error" if any(k in low for k in ("out of memory", "oom", "cuda", "cublas", "cudnn")) else "inference_failed"
                    raise AsrFailure(code, "transcribe", f"Whisper 推理迭代异常（第 {seg_steps + 1} 轮）：{exc}") from exc

                step_sec = time.time() - t_next0
                seg_steps += 1
                max_step_sec = max(max_step_sec, step_sec)
                if token.is_cancelled():
                    stage_log("cancel_checkpoint_hit", f"第 {seg_steps} 轮原生推理结束立即响应取消；该轮阻塞 {step_sec:.2f}s")
                    raise AsrCancelled("识别已取消（推理轮次完成即响应）")

                text = (seg.text or "").strip()
                processed = float(seg.end)
                if text:
                    words = getattr(seg, "words", None)
                    word_items = []
                    if want_words and words:
                        word_items = [
                            {
                                "startSec": round(float(w.start), 3),
                                "endSec": round(float(w.end), 3),
                                "text": (w.word or "").strip(),
                                "probability": round(float(getattr(w, "probability", 0.0) or 0.0), 4),
                            }
                            for w in words
                            if (w.word or "").strip()
                        ]
                    pieces = sc.split_on_silence(word_items, float(seg.start), float(seg.end), text)
                    for piece in pieces:
                        cues.append(piece)
                        if piece.pop("_split", False):
                            split_count += 1

                now = time.time()
                if now - last_emit >= 0.4 or processed >= total_sec:
                    last_emit = now
                    elapsed = now - started
                    eta = None
                    if processed > 0 and elapsed > 0 and total_sec > processed:
                        rate = processed / elapsed
                        eta = (total_sec - processed) / rate if rate > 0 else None
                    emit_progress(
                        "transcribe",
                        processed,
                        total_sec,
                        {
                            "etaSec": round(eta, 1) if eta is not None else None,
                            "cueCount": len(cues),
                            "device": device,
                            "computeType": compute_type,
                        },
                    )

            elapsed = time.time() - started
            if token.is_cancelled():
                raise AsrCancelled("识别已取消（结果生成前检查点）")

            # 时间戳合法性过滤 + 非空强约束：绝不允许空字幕冒充成功
            clean_cues = []
            for c in sorted(cues, key=lambda x: float(x.get("startSec", 0.0))):
                st = float(c.get("startSec", 0.0))
                en = float(c.get("endSec", 0.0))
                tx = str(c.get("text", "")).strip()
                if tx and st >= 0.0 and en > st:
                    clean_cues.append(c)
            if not clean_cues:
                raise AsrFailure(
                    "empty_result",
                    "subtitle_parse",
                    "识别完成但未产生任何有效字幕（音频可能为纯音乐/静音，或 VAD 过滤过严）；未生成空字幕文件",
                )

            w_event("progress", phase="done", taskId=task_id, projectId=project_id, kind=kind, stage="done",
                    processedSec=round(total_sec, 2), totalSec=round(total_sec, 2), percent=100.0)
            result = {
                "taskId": task_id,
                "projectId": project_id,
                "language": detected_language,
                "languageProbability": round(language_probability, 4),
                "durationSec": round(total_sec, 3),
                "cues": clean_cues,
                "cueCount": len(clean_cues),
                "wordTimestamps": any("words" in c for c in clean_cues),
                "engine": "faster-whisper",
                "model": model_id,
                "device": device,
                "computeType": compute_type,
                "elapsedSec": round(elapsed, 2),
                "boundaryFixes": split_count,
                "segSteps": seg_steps,
                "maxStepSec": round(max_step_sec, 2),
            }
            stage_log("done", f"识别完成 cues={len(clean_cues)} elapsed={elapsed:.2f}s maxStep={max_step_sec:.2f}s")
            w_emit({"id": req_id, "type": "result", "result": result})
        except AsrCancelled as exc:
            ms = round((time.time() - t_start) * 1000.0, 1)
            stage_log("cancelled", f"取消确认，任务总耗时 {ms:.0f}ms")
            w_event("task_state", taskId=task_id, projectId=project_id, kind=kind, state="cancelled",
                    stage="cancelled", workerCancelConfirmed=True, elapsedMs=ms)
            w_emit({"id": req_id, "type": "error", "error": {"code": "cancelled", "message": str(exc)}})
        except AsrFailure as exc:
            ms = round((time.time() - t_start) * 1000.0, 1)
            stage_log("failed", f"code={exc.code} stage={exc.stage} err={exc.message[:200]} 耗时 {ms:.0f}ms")
            w_event("task_state", taskId=task_id, projectId=project_id, kind=kind, state="failed",
                    stage=exc.stage, errorCode=exc.code, errorMessage=exc.message[:300], elapsedMs=ms)
            w_emit({"id": req_id, "type": "error", "error": {"code": exc.code, "message": exc.message}})
        except Exception as exc:  # noqa: BLE001
            w_log(traceback.format_exc())
            ms = round((time.time() - t_start) * 1000.0, 1)
            w_event("task_state", taskId=task_id, projectId=project_id, kind=kind, state="failed",
                    stage="unknown", errorCode="failed", errorMessage=str(exc)[:300], elapsedMs=ms)
            w_emit({"id": req_id, "type": "error", "error": {"code": "failed", "message": str(exc)}})

    def reader_loop() -> None:
        while True:
            try:
                raw = sys.stdin.readline()
            except Exception:
                raw = ""
            if not raw:
                with box_lock:
                    if current_box["token"] is not None:
                        current_box["token"].cancel()
                cmd_q.put(None)
                return
            line = raw.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception:
                continue
            method = req.get("method")
            req_id = str(req.get("id", ""))
            params = req.get("params") or {}
            if method == "cancel":
                target_id = str(params.get("taskId") or "")
                matched = False
                with box_lock:
                    if current_box["token"] is not None and (
                        not target_id or current_box["taskId"] == target_id
                    ):
                        current_box["token"].cancel()
                        matched = True
                try:
                    w_emit({"id": req_id, "type": "result", "result": {
                        "cancelled": True, "matchedRunning": matched, "taskId": target_id or None
                    }})
                except Exception:
                    pass
                continue
            if method == "shutdown":
                with box_lock:
                    if current_box["token"] is not None:
                        current_box["token"].cancel()
                try:
                    w_emit({"id": req_id, "type": "result", "result": {"bye": True}})
                except Exception:
                    pass
                cmd_q.put(None)
                return
            cmd_q.put(req)

    threading.Thread(target=reader_loop, name="asr-stdin-reader", daemon=True).start()
    w_event("worker_ready", pid=os.getpid(), cudaDevices=int(ctranslate2.get_cuda_device_count()))

    try:
        while True:
            req = cmd_q.get()
            if req is None:
                break
            method = req.get("method")
            req_id = str(req.get("id", ""))
            params = req.get("params") or {}

            if method == "ping":
                w_emit({"id": req_id, "type": "result", "result": {
                    "ok": True, "pid": os.getpid(), "modelLoaded": mgr._model is not None, "loadedModel": mgr._loaded_id
                }})
                continue
            if method == "release":
                mgr.release()
                gc.collect()
                w_emit({"id": req_id, "type": "result", "result": {"released": True}})
                continue
            if method == "transcribe":
                task_token = WorkerToken(threading.Event())
                task_id = str(params.get("taskId") or req_id)
                with box_lock:
                    current_box["taskId"] = task_id
                    current_box["projectId"] = str(params.get("projectId") or "")
                    current_box["token"] = task_token
                try:
                    _run_one(req_id, params, task_token)
                finally:
                    with box_lock:
                        current_box["taskId"] = None
                        current_box["projectId"] = None
                        current_box["token"] = None
                continue
            w_emit({"id": req_id, "type": "error", "error": {"code": "unknown_method", "message": f"未知方法：{method}"}})
    finally:
        mgr.release()
        gc.collect()
    return 0


if __name__ == "__main__":
    sys.exit(main())
