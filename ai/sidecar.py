#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
English Shadow — AI sidecar（阶段 2：字幕识别）。

职责：
- 本地 faster-whisper 语音识别，生成字幕与逐词时间戳。
- 模型按需下载到指定缓存目录，不随安装包分发。

通信协议（stdio，不监听任何端口）：
- 每行一个 JSON 对象（NDJSON）。
- 宿主 -> sidecar：{"id": "1", "method": "...", "params": {...}}
- sidecar -> 宿主：{"id": "1", "type": "result"|"error", ...}
- sidecar -> 宿主（主动事件）：{"type": "event", "event": "progress"|"model"|"ready"|"fatal", ...}

已实现方法：
- ping                     健康检查
- list_models              列出可用字幕模型档位与本地是否已下载
- ensure_model             下载/校验字幕模型（可取消）
- transcribe               识别音频，输出字幕 cues 与逐词时间戳
- separation_model_status  查询 BandIt v2 分离权重与 DirectML 可用状态（轻量，忙碌时也可调用）
- ensure_separation_model  下载并校验分离模型（SHA-256，可取消）
- import_separation_model  导入本地分离模型 .onnx（严格校验官方 SHA-256）
- separate                 对指定音频区间做 BandIt v2 对白/背景分离（真实进度、可取消、原子发布）
- cancel                   取消进行中的任务
- shutdown                 正常退出

设计约束（对应任务书）：
- 只允许本地推理；不联网调用任何云端 ASR。
- 进度必须是真实进度（已处理音频秒数 / 总秒数），不得伪造。
- 逐词时间戳只在模型实际返回时输出；不伪造。
- 原始音频只读，不修改。
"""

from __future__ import annotations

import gc
import json
import os
import sys
import threading
import time
import traceback
from typing import Any, Dict, List, Optional

# 主线程导入分离模块（文件/哈希/状态工具；ONNX 会话只在独立 worker 子进程创建，不在 sidecar 创建）。
import separation as separation_mod  # noqa: E402
from separation_client import SeparationWorkerClient  # noqa: E402

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

MODEL_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "tiny",
        "repo": "Systran/faster-whisper-tiny",
        "approxMb": 75,
        "label": "极快 · 准确率较低",
        "recommended": False,
    },
    {
        "id": "base",
        "repo": "Systran/faster-whisper-base",
        "approxMb": 145,
        "label": "较快 · 日常够用",
        "recommended": False,
    },
    {
        "id": "small",
        "repo": "Systran/faster-whisper-small",
        "approxMb": 484,
        "label": "均衡 · 推荐",
        "recommended": True,
    },
    {
        "id": "medium",
        "repo": "Systran/faster-whisper-medium",
        "approxMb": 1530,
        "label": "较慢 · 准确率更高",
        "recommended": False,
    },
    {
        "id": "large-v3",
        "repo": "Systran/faster-whisper-large-v3",
        "approxMb": 3090,
        "label": "最慢 · 最高准确率",
        "recommended": False,
    },
]

MODEL_BY_ID = {m["id"]: m for m in MODEL_CATALOG}

# 模型核心必需文件（缺一不可）。
# 注意：Whisper small 等旧版仓库提供 vocabulary.txt，而 large-v3 等新版仓库只提供
# vocabulary.json（官方仓库无 vocabulary.txt）；faster-whisper 实际只依赖 tokenizer.json，
# 词表二选一即可，不能把 vocabulary.txt 写成全档位硬性必需文件。
CORE_MODEL_FILES = ("config.json", "model.bin", "tokenizer.json")
VOCAB_FILE_CANDIDATES = ("vocabulary.txt", "vocabulary.json")
REQUIRED_FILES = CORE_MODEL_FILES  # 兼容旧调用方

# 已核实的官方 model.bin 精确字节数（精确匹配可拦截“文件存在但只下了一半”的假完成状态）
MODEL_BIN_EXACT_BYTES: Dict[str, int] = {
    "large-v3": 3_087_284_237,
}

# 相邻两词之间允许的最大静音（秒）。
# 超过此值说明 Whisper 把两段互不相连的语音并入了同一个 segment，
# 需要在该处拆分成多条字幕（阶段 2 实测发现 141 秒静音被并入一条字幕）。
MAX_WORD_GAP_SEC = 3.0

# 国内镜像：huggingface.co 在中国大陆不可达
DEFAULT_HF_ENDPOINT = "https://hf-mirror.com"
FALLBACK_HF_ENDPOINT = "https://huggingface.co"
# 下载重试参数（应对镜像 429 限流 / 临时断连 / 不完整快照）
DOWNLOAD_MAX_ATTEMPTS = 4
DOWNLOAD_BACKOFF_SEC = (5, 15, 30, 60)


def sanitize_endpoint(raw: Optional[str]) -> str:
    """校验并返回安全的 HTTPS Hub 端点；未指定时走默认镜像。"""
    if not raw or not isinstance(raw, str):
        return DEFAULT_HF_ENDPOINT
    candidate = raw.strip().rstrip("/")
    if not candidate:
        return DEFAULT_HF_ENDPOINT
    if not candidate.startswith("https://"):
        raise ValueError(f"模型下载源必须使用 https:// 协议：{candidate}")
    host_part = candidate[len("https://"):]
    if (
        not host_part
        or "/" in host_part
        or "@" in host_part
        or "\\" in host_part
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in host_part)
    ):
        raise ValueError(f"模型下载源必须是纯 HTTPS 主机名：{candidate}")
    return candidate


def rate_limit_hint(exc: Exception) -> str:
    """把 429 / 不完整快照转换为用户可操作的中文提示。"""
    text = str(exc)
    if "429" in text or "rate limit" in text.lower():
        return "镜像 API 触发 429 限流（共享出口配额用尽）；请等待数分钟、切换到官方源，或用 ModelScope 手工下载后放入模型目录"
    if "IncompleteSnapshotError" in type(exc).__name__ or "incomplete" in text.lower():
        return "缓存中的快照不完整（通常是 model.bin 未下完或中途被中断）；会自动断点续传，也可手工下载补齐 model.bin"
    if any(k in text.lower() for k in ("timed out", "timeout", "connection", "network")):
        return "网络或镜像连接超时；建议切换下载源或稍后重试（已下载部分会自动续传）"
    return "请检查网络与下载源可用性，或手工下载模型文件到模型目录"


# ---------------------------------------------------------------------------
# 输出封装
# ---------------------------------------------------------------------------

_stdout_lock = threading.Lock()


def emit(payload: Dict[str, Any]) -> None:
    """写一行 JSON 到 stdout（线程安全）。

    失败时不得让工作线程崩溃：协议通道必须保持可用，否则宿主会一直等待超时。
    """
    try:
        line = json.dumps(payload, ensure_ascii=False, default=_json_default)
    except Exception as exc:  # noqa: BLE001
        log_stderr(f"序列化失败：{exc} payload_keys={list(payload.keys())[:8]}")
        try:
            line = json.dumps(payload, ensure_ascii=True, default=str)
        except Exception as exc2:  # noqa: BLE001
            log_stderr(f"降级序列化仍失败：{exc2}")
            return
    with _stdout_lock:
        try:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        except Exception as exc:  # noqa: BLE001
            # 编码或管道错误：写到 stderr 供诊断，不抛异常
            try:
                sys.stderr.write(f"[sidecar] 写 stdout 失败：{exc}\n")
                sys.stderr.flush()
            except Exception:  # noqa: BLE001
                pass


def _json_default(obj: Any) -> Any:
    """兜底处理 numpy 标量等非原生 JSON 类型。"""
    try:
        import numpy as np

        if isinstance(obj, np.generic):
            return obj.item()
    except Exception:  # noqa: BLE001
        pass
    if isinstance(obj, (set, tuple)):
        return list(obj)
    return str(obj)


def emit_event(event: str, **data: Any) -> None:
    payload: Dict[str, Any] = {"type": "event", "event": event}
    payload.update(data)
    emit(payload)


def emit_result(req_id: str, result: Any) -> None:
    emit({"id": req_id, "type": "result", "result": result})


def emit_error(req_id: str, message: str, code: str = "error") -> None:
    emit({"id": req_id, "type": "error", "error": {"code": code, "message": message}})


def log_stderr(message: str) -> None:
    """诊断日志写 stderr，不污染 stdout 协议通道。"""
    try:
        sys.stderr.write(f"[sidecar {time.strftime('%H:%M:%S')}] {message}\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# 取消控制
# ---------------------------------------------------------------------------


class CancelToken:
    """协作式取消标记。识别循环在每个 segment 之间检查。"""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, seconds: float) -> bool:
        """可被取消打断的等待；返回 True 表示已被取消。"""
        return self._event.wait(max(0.0, seconds))

    def reset(self) -> None:
        self._event.clear()


class CancelledError(Exception):
    pass


# ---------------------------------------------------------------------------
# 模型管理
# ---------------------------------------------------------------------------


class ModelManager:
    """模型下载与加载。推理驻留于专属 ASR 子进程；sidecar 主进程仅负责下载/目录状态。"""

    def __init__(self, models_dir: str) -> None:
        self.models_dir = models_dir
        self._loaded_id: Optional[str] = None
        self._loaded_device: Optional[str] = None
        self._loaded_compute_type: Optional[str] = None
        self._model: Any = None
        self._lock = threading.Lock()

    def model_dir(self, model_id: str) -> str:
        return os.path.join(self.models_dir, f"faster-whisper-{model_id}")

    def model_integrity_problem(self, model_id: str) -> Optional[str]:
        """返回 None 表示模型完整可用；否则返回具体缺失/损坏原因。"""
        base = self.model_dir(model_id)
        for f in CORE_MODEL_FILES:
            if not os.path.isfile(os.path.join(base, f)):
                return f"缺少核心文件 {f}"
        if not any(os.path.isfile(os.path.join(base, f)) for f in VOCAB_FILE_CANDIDATES):
            return "缺少词表文件（vocabulary.txt 或 vocabulary.json）"
        cfg_path = os.path.join(base, "config.json")
        try:
            with open(cfg_path, "r", encoding="utf-8") as fh:
                cfg = json.load(fh)
            if not isinstance(cfg, dict):
                return "config.json 内容非 JSON 对象"
        except Exception as exc:  # noqa: BLE001
            return f"config.json 解析失败：{exc}"

        bin_path = os.path.join(base, "model.bin")
        try:
            size = os.path.getsize(bin_path)
        except OSError as exc:
            return f"model.bin 读取失败：{exc}"
        exact = MODEL_BIN_EXACT_BYTES.get(model_id)
        if exact is not None:
            if size != exact:
                return f"model.bin 字节数不完整（当前 {size}，应为 {exact}，通常为未下载完成或拷贝不完整）"
        else:
            approx_mb = float((MODEL_BY_ID.get(model_id) or {}).get("approxMb") or 100)
            min_bytes = int(approx_mb * 0.8 * 1_000_000)
            if size < min_bytes:
                return f"model.bin 体积异常偏小（当前 {size} 字节，至少应约 {min_bytes} 字节）"
        return None

    def is_downloaded(self, model_id: str) -> bool:
        if model_id not in MODEL_BY_ID:
            return False
        return self.model_integrity_problem(model_id) is None

    def catalog(self) -> List[Dict[str, Any]]:
        out = []
        for m in MODEL_CATALOG:
            item = dict(m)
            item["downloaded"] = self.is_downloaded(m["id"])
            item["loaded"] = self._loaded_id == m["id"]
            out.append(item)
        return out

    def _download(self, model_id: str, token: CancelToken, endpoint: Optional[str] = None) -> str:
        """下载模型到本地目录，带限流退避重试与断点续传。"""
        entry = MODEL_BY_ID.get(model_id)
        if entry is None:
            raise ValueError(f"未知模型：{model_id}")

        target = self.model_dir(model_id)
        os.makedirs(target, exist_ok=True)
        primary_endpoint = sanitize_endpoint(endpoint or os.environ.get("HF_ENDPOINT"))
        os.environ["HF_ENDPOINT"] = primary_endpoint

        from huggingface_hub import snapshot_download

        emit_event(
            "model",
            phase="downloading",
            modelId=model_id,
            endpoint=primary_endpoint,
            message=f"正在从 {primary_endpoint} 下载模型 {model_id}（约 {entry['approxMb']} MB，支持断点续传）",
        )

        last_exc: Optional[Exception] = None
        auto_fallback = primary_endpoint == DEFAULT_HF_ENDPOINT
        for attempt in range(DOWNLOAD_MAX_ATTEMPTS):
            if token.is_cancelled():
                raise CancelledError("模型下载已取消")
            current_endpoint = (
                FALLBACK_HF_ENDPOINT
                if (auto_fallback and attempt >= 2)
                else primary_endpoint
            )
            os.environ["HF_ENDPOINT"] = current_endpoint
            try:
                snapshot_download(
                    repo_id=entry["repo"],
                    local_dir=target,
                    allow_patterns=["*.json", "*.txt", "*.bin"],
                    endpoint=current_endpoint,
                    max_workers=2,
                )
                problem = self.model_integrity_problem(model_id)
                if problem is not None:
                    raise RuntimeError(f"下载后完整性校验未通过：{problem}")
                last_exc = None
                break
            except Exception as exc:  # noqa: BLE001
                if token.is_cancelled():
                    raise CancelledError("模型下载已取消") from exc
                last_exc = exc
                hint = rate_limit_hint(exc)
                log_stderr(
                    f"模型下载第 {attempt + 1}/{DOWNLOAD_MAX_ATTEMPTS} 次失败 "
                    f"endpoint={current_endpoint} hint={hint} err={exc}"
                )
                if attempt + 1 < DOWNLOAD_MAX_ATTEMPTS:
                    wait_sec = DOWNLOAD_BACKOFF_SEC[min(attempt, len(DOWNLOAD_BACKOFF_SEC) - 1)]
                    emit_event(
                        "model",
                        phase="retrying",
                        modelId=model_id,
                        endpoint=current_endpoint,
                        attempt=attempt + 1,
                        waitSec=wait_sec,
                        message=f"下载中断（{hint}），{wait_sec} 秒后自动重试（已下载部分保留）",
                    )
                    if token.wait(wait_sec):
                        raise CancelledError("模型下载已取消")

        if last_exc is not None:
            raise RuntimeError(
                f"模型下载失败（{rate_limit_hint(last_exc)}）：{last_exc}"
            ) from last_exc

        if token.is_cancelled():
            raise CancelledError("模型下载已取消")

        problem = self.model_integrity_problem(model_id)
        if problem is not None:
            raise RuntimeError(f"模型文件不完整：{problem}")

        emit_event("model", phase="downloaded", modelId=model_id, message="模型下载并完整性校验完成")
        return target

    def ensure_downloaded(
        self, model_id: str, token: CancelToken, endpoint: Optional[str] = None
    ) -> str:
        """确保模型已完整下载到本地目录；不完整时自动续传补齐（不静默换模型）。"""
        problem = self.model_integrity_problem(model_id)
        if problem is None:
            return self.model_dir(model_id)
        log_stderr(f"模型 {model_id} 完整性检查未通过：{problem}，开始补齐下载")
        return self._download(model_id, token, endpoint)

    def load_from_dir(
        self,
        model_id: str,
        compute_type: str = "int8",
        device: str = "cpu",
        cpu_threads: Optional[int] = None,
    ) -> Any:
        """从本地目录加载（不触发任何网络请求）。同配置模型常驻内存复用。"""
        threads = cpu_threads if cpu_threads and cpu_threads > 0 else min(
            8, max(2, (os.cpu_count() or 4) // 2)
        )
        with self._lock:
            if (
                self._loaded_id == model_id
                and self._model is not None
                and self._loaded_device == device
                and self._loaded_compute_type == compute_type
            ):
                return self._model

            if self._model is not None:
                emit_event(
                    "model",
                    phase="releasing",
                    modelId=self._loaded_id,
                    message=f"释放模型 {self._loaded_id}",
                )
                self._model = None
                self._loaded_id = None
                self._loaded_device = None
                self._loaded_compute_type = None
                gc.collect()

            from faster_whisper import WhisperModel

            target = self.model_dir(model_id)
            emit_event(
                "model",
                phase="loading",
                modelId=model_id,
                message=f"正在加载模型 {model_id}（device={device}，computeType={compute_type}）",
            )
            started = time.time()
            model = WhisperModel(
                target,
                device=device,
                compute_type=compute_type,
                cpu_threads=threads,
                local_files_only=True,
            )
            self._model = model
            self._loaded_id = model_id
            self._loaded_device = device
            self._loaded_compute_type = compute_type
            emit_event(
                "model",
                phase="loaded",
                modelId=model_id,
                message=f"模型就绪（device={device} computeType={compute_type}，{time.time() - started:.1f}s）",
            )
            return model

    def release(self) -> None:
        with self._lock:
            self._model = None
            self._loaded_id = None
            self._loaded_device = None
            self._loaded_compute_type = None


# ---------------------------------------------------------------------------
# 识别
# ---------------------------------------------------------------------------


def run_transcribe(
    manager: ModelManager,
    token: CancelToken,
    params: Dict[str, Any],
) -> Dict[str, Any]:
    """执行识别。返回 cues（含逐词时间戳，仅当模型实际返回时）。"""
    audio_path = params.get("audioPath")
    if not audio_path or not os.path.isfile(audio_path):
        raise ValueError(f"音频文件不存在：{audio_path}")

    model_id = params.get("model") or "small"
    language = params.get("language") or None  # None = 自动检测
    want_words = bool(params.get("wordTimestamps", True))
    vad = bool(params.get("vadFilter", True))
    beam_size = int(params.get("beamSize", 5))

    total_sec = float(params.get("durationSec") or 0.0)
    if total_sec <= 0:
        total_sec = probe_duration(audio_path)

    if not manager.is_downloaded(model_id):
        manager.ensure_downloaded(model_id, token, params.get("endpoint"))

    model = manager.load_from_dir(model_id, compute_type="int8")

    if token.is_cancelled():
        raise CancelledError("识别已取消")

    emit_event("progress", phase="transcribing", processedSec=0.0, totalSec=total_sec, percent=0.0)

    segments_iter, info = model.transcribe(
        audio_path,
        language=language,
        task="transcribe",
        beam_size=beam_size,
        word_timestamps=want_words,
        vad_filter=vad,
        condition_on_previous_text=True,
    )

    detected_language = getattr(info, "language", None) or language or "en"
    language_probability = float(getattr(info, "language_probability", 0.0) or 0.0)

    cues: List[Dict[str, Any]] = []
    started = time.time()
    last_emit = 0.0
    split_count = 0

    for seg in segments_iter:
        if token.is_cancelled():
            raise CancelledError("识别已取消")

        text = (seg.text or "").strip()
        if not text:
            continue

        # 逐词时间戳：只在模型实际返回时才输出，绝不伪造
        words = getattr(seg, "words", None)
        word_items: List[Dict[str, Any]] = []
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

        # 拆分被静音隔开的 segment。
        #
        # 阶段 2 实测缺陷：Whisper 在长音乐/静音段落中会把「一个低置信度的
        # 误识别词 + 之后很久的真实语音」合并成一个 segment，导致字幕起点
        # 远早于实际发声。实测某条字幕挂了 142.5 秒，其中 141 秒是静音：
        #   ' Go'  10.86s  prob=0.10   ← 音乐中的误识别
        #   ' to' 152.05s  prob=0.92   ← 真实语音
        # 词时间戳本身是准确的，问题在 segment 边界。
        #
        # 修正规则：若相邻两词之间存在超过 MAX_WORD_GAP_SEC 的静音，
        # 则在该处把 segment 拆成多条字幕，每条各自收紧到自己的词范围。
        # 拆出的每条字幕文本由对应词拼接而成，不改写、不丢弃任何词。
        segments_out = split_on_silence(word_items, float(seg.start), float(seg.end), text)

        for piece in segments_out:
            cues.append(piece)
            if piece.get("_split"):
                split_count += 1
                piece.pop("_split", None)

        # 真实进度：已处理到该 segment 的结束时间
        processed = float(seg.end)
        now = time.time()
        if now - last_emit >= 0.4 or processed >= total_sec:
            last_emit = now
            elapsed = now - started
            percent = min(99.0, (processed / total_sec) * 100.0) if total_sec > 0 else 0.0
            eta = None
            if processed > 0 and elapsed > 0 and total_sec > processed:
                rate = processed / elapsed  # 已处理秒数 / 实际耗时
                eta = (total_sec - processed) / rate if rate > 0 else None
            emit_event(
                "progress",
                phase="transcribing",
                processedSec=round(processed, 2),
                totalSec=round(total_sec, 2),
                percent=round(percent, 1),
                etaSec=round(eta, 1) if eta is not None else None,
                cueCount=len(cues),
            )

    elapsed = time.time() - started
    emit_event("progress", phase="done", processedSec=total_sec, totalSec=total_sec, percent=100.0)

    return {
        "language": detected_language,
        "languageProbability": round(language_probability, 4),
        "durationSec": round(total_sec, 3),
        "cues": cues,
        "cueCount": len(cues),
        "wordTimestamps": any("words" in c for c in cues),
        "engine": "faster-whisper",
        "model": model_id,
        "elapsedSec": round(elapsed, 2),
        "boundaryFixes": split_count,
    }


def split_on_silence(
    word_items: List[Dict[str, Any]],
    seg_start: float,
    seg_end: float,
    text: str,
) -> List[Dict[str, Any]]:
    """把被长静音隔开的 segment 拆成多条字幕。

    输入是模型返回的词时间戳（准确）与 segment 边界（可能跨越长静音）。
    规则：
    - 相邻两词间隔超过 MAX_WORD_GAP_SEC 时，在该处拆分；
    - 每条字幕的起止时间收紧到自己的首词与末词；
    - 文本由该组的词拼接而成，不改写、不丢弃任何词；
    - 没有词时间戳时无法判断静音位置，保持原 segment 不变。

    返回的每条字幕若由拆分产生，会带 `_split: True` 标记供统计。
    """
    if not word_items:
        # 无词时间戳：无法判断静音位置，保持原样（不伪造时间）
        return [{
            "startSec": round(seg_start, 3),
            "endSec": round(seg_end, 3),
            "text": text,
        }]

    groups: List[List[Dict[str, Any]]] = [[word_items[0]]]
    for prev, cur in zip(word_items, word_items[1:]):
        gap = cur["startSec"] - prev["endSec"]
        if gap > MAX_WORD_GAP_SEC:
            groups.append([cur])
        else:
            groups[-1].append(cur)

    if len(groups) == 1:
        # 无需拆分，但仍然收紧边界到实际发声范围
        return [{
            "startSec": round(word_items[0]["startSec"], 3),
            "endSec": round(max(word_items[-1]["endSec"], word_items[0]["startSec"] + 0.05), 3),
            "text": text,
            "words": word_items,
        }]

    out: List[Dict[str, Any]] = []
    for group in groups:
        start = group[0]["startSec"]
        end = max(group[-1]["endSec"], start + 0.05)
        # 拼接词文本。Whisper 的词通常自带前导空格（如 ' to'），
        # 但在边界处可能缺失，因此按「是否已有前导空格」决定是否补空格，
        # 避免出现 "toB-19again" 这类粘连。
        parts: List[str] = []
        for w in group:
            token = w["text"]
            if not token:
                continue
            if parts and not token.startswith(" ") and not token.startswith("-"):
                parts.append(" ")
            parts.append(token)
        piece_text = "".join(parts).strip()
        if not piece_text:
            continue
        cue: Dict[str, Any] = {
            "startSec": round(start, 3),
            "endSec": round(end, 3),
            "text": piece_text,
            "words": group,
            "_split": True,
        }
        out.append(cue)
    return out


def probe_duration(audio_path: str) -> float:
    """读取音频时长（秒）。失败时返回 0。"""
    try:
        import wave

        with wave.open(audio_path, "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            return frames / float(rate) if rate else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


# ---------------------------------------------------------------------------
# 请求分发
# ---------------------------------------------------------------------------


class Sidecar:
    """统一任务生命周期调度器（Python 控制面）：

    - 每个任务拥有独立 taskId、独立全新 CancelToken（永不 reset/clear 共享标记）；
    - 字幕识别在专属 asr_worker 子进程执行，人声分离在专属 separation_worker 子进程执行，
      二者可以并行运行且各自按 taskId 独立取消、互不中断；
    - cancel 幂等：重复取消不重置取消时间；已处于终态（completed/failed/cancelled）的任务保持原终态不回滚。
    """

    TERMINAL_STATES = ("completed", "cancelled", "failed")

    def __init__(self, models_dir: str) -> None:
        self.models_dir = models_dir
        self.manager = ModelManager(models_dir)
        self.sep_manager = separation_mod.SeparationModelManager(models_dir, emit_event)
        self.sep_client = SeparationWorkerClient(models_dir, emit_event)
        from asr_client import AsrWorkerClient

        self.asr_client = AsrWorkerClient(models_dir, emit_event, log_stderr)
        self._lock = threading.Lock()
        self._active: Dict[str, Dict[str, Any]] = {}
        self._recent_terminal: Dict[str, Dict[str, Any]] = {}

    def _count_active_method_locked(self, methods: tuple) -> int:
        return sum(1 for r in self._active.values() if r["method"] in methods)

    def _record_terminal_locked(self, task_id: str, rec: Dict[str, Any], state: str) -> None:
        rec["state"] = state
        rec["endedAtMs"] = int(time.time() * 1000)
        self._active.pop(task_id, None)
        self._recent_terminal[task_id] = {
            "taskId": task_id,
            "projectId": rec.get("projectId"),
            "method": rec.get("method"),
            "state": state,
            "endedAtMs": rec["endedAtMs"],
            "cancelRequestedAtMs": rec.get("cancelRequestedAtMs"),
        }
        while len(self._recent_terminal) > 64:
            oldest = next(iter(self._recent_terminal.keys()))
            self._recent_terminal.pop(oldest, None)

    def _handle_cancel(self, req_id: str, params: Dict[str, Any]) -> None:
        target_id = str(params.get("taskId") or "").strip()
        now_ms = int(time.time() * 1000)
        to_signal: List[Dict[str, Any]] = []
        results: List[Dict[str, Any]] = []

        with self._lock:
            if target_id:
                rec = self._active.get(target_id)
                if rec is None:
                    term = self._recent_terminal.get(target_id)
                    state = term["state"] if term else "unknown"
                    # 已完成/已失败/已取消的任务：幂等返回，绝不把 completed 回滚成 cancelled
                    emit_result(req_id, {
                        "cancelled": False,
                        "idempotent": True,
                        "taskId": target_id,
                        "state": state,
                        "message": "任务已结束或不存在，保持原终态不变",
                    })
                    return
                if rec["state"] == "cancelling":
                    results.append({
                        "taskId": target_id, "cancelled": True, "idempotent": True,
                        "state": "cancelling", "cancelRequestedAtMs": rec.get("cancelRequestedAtMs"),
                    })
                else:
                    rec["state"] = "cancelling"
                    rec["cancelRequestedAtMs"] = now_ms
                    rec["token"].cancel()
                    to_signal.append(rec)
            else:
                # 兼容旧调用（未传 taskId）：取消当前全部活跃任务，均使用各自独立 token
                for rec in list(self._active.values()):
                    if rec["state"] != "cancelling":
                        rec["state"] = "cancelling"
                        rec["cancelRequestedAtMs"] = now_ms
                        rec["token"].cancel()
                        to_signal.append(rec)
                    else:
                        results.append({
                            "taskId": rec["taskId"], "cancelled": True, "idempotent": True, "state": "cancelling",
                        })

        for rec in to_signal:
            log_stderr(
                f"taskId={rec['taskId']} projectId={rec.get('projectId')} kind={rec['method']} "
                f"stage=cancelling cancelRequestedAtMs={rec.get('cancelRequestedAtMs')}"
            )
            emit_event(
                "task_state",
                taskId=rec["taskId"],
                projectId=rec.get("projectId") or "",
                kind=rec["method"],
                state="cancelling",
                cancelRequestedAtMs=rec.get("cancelRequestedAtMs"),
                message="正在取消任务…",
            )
            results.append({
                "taskId": rec["taskId"], "cancelled": True, "idempotent": False,
                "state": "cancelling", "cancelRequestedAtMs": rec.get("cancelRequestedAtMs"),
            })

        emit_result(req_id, {
            "cancelled": bool(to_signal) or any(r.get("cancelled") for r in results),
            "signalled": len(to_signal),
            "results": results,
        })

    def handle(self, req: Dict[str, Any]) -> None:
        req_id = str(req.get("id", ""))
        method = req.get("method", "")
        params = req.get("params") or {}
        debug = os.environ.get("ES_DEBUG") == "1"

        # 随时立即处理：取消、关闭、心跳、模型状态查询（绝不进入忙等队列）
        if method == "cancel":
            self._handle_cancel(req_id, params)
            return
        if method == "shutdown":
            with self._lock:
                for rec in self._active.values():
                    if rec["state"] != "cancelling":
                        rec["state"] = "cancelling"
                        rec["token"].cancel()
            emit_result(req_id, {"bye": True})
            emit_event("fatal", message="shutdown")
            return
        if method == "ping":
            emit_result(req_id, {"ok": True, "pid": os.getpid(), "activeTasks": len(self._active)})
            return
        if method == "list_models":
            cat = self.manager.catalog()
            for item in cat:
                item["loaded"] = self.asr_client.loaded_model_id == item["id"]
            emit_result(req_id, {"models": cat})
            return
        if method == "separation_model_status":
            emit_result(req_id, self.sep_manager.status())
            return

        task_id = str(params.get("taskId") or f"req_{req_id}")
        project_id = str(params.get("projectId") or "")
        token = CancelToken()
        rec = {
            "taskId": task_id,
            "projectId": project_id,
            "method": method,
            "token": token,
            "state": "running",
            "startedAtMs": int(time.time() * 1000),
        }

        # 按任务类型并发准入：transcribe 与 separate 各自串行但可并行共存；下载不与自己并发
        with self._lock:
            busy_reason: Optional[str] = None
            if method == "transcribe" and self._count_active_method_locked(("transcribe",)) >= 1:
                busy_reason = "已有字幕识别任务在进行中，请等待完成或先取消"
            elif method == "separate" and self._count_active_method_locked(("separate",)) >= 1:
                busy_reason = "已有音源分离任务在进行中，请等待完成或先取消"
            elif method == "ensure_model" and self._count_active_method_locked(("ensure_model", "transcribe")) >= 1:
                busy_reason = "模型下载与字幕识别不能同时读写模型目录，请等待当前任务完成"
            elif method in ("ensure_separation_model", "import_separation_model") and self._count_active_method_locked(
                ("ensure_separation_model", "import_separation_model", "separate")
            ) >= 1:
                busy_reason = "分离模型下载/分离任务进行中，请稍候"
            elif method == "release_models" and self._active:
                busy_reason = "AI 任务正在运行，请先取消或完成后再释放模型内存"

            if busy_reason is not None:
                emit_error(req_id, busy_reason, code="busy")
                return
            self._active[task_id] = rec

        try:
            # 检查点：入队即被取消时直接退出，绝不触碰模型或子进程
            if token.is_cancelled():
                raise CancelledError("任务已取消")

            if method == "ensure_model":
                model_id = params.get("model") or "small"
                endpoint = params.get("endpoint")
                if endpoint:
                    os.environ["HF_ENDPOINT"] = sanitize_endpoint(endpoint)
                if self.manager.is_downloaded(model_id):
                    emit_result(req_id, {"model": model_id, "alreadyDownloaded": True})
                else:
                    self.manager.ensure_downloaded(model_id, token, endpoint)
                    emit_result(req_id, {"model": model_id, "alreadyDownloaded": False})
            elif method == "transcribe":
                from asr_client import AsrCancelledError

                hard_timeout = float(params.get("timeoutSec") or 10800.0)
                result = self.asr_client.run_transcribe(
                    params, token, task_id, hard_timeout_sec=hard_timeout
                )
                # 终态检查：若取消在结果生成前已生效，丢弃结果按取消处理
                if token.is_cancelled():
                    raise AsrCancelledError("识别已取消（完成前取消检查）")
                with self._lock:
                    self._record_terminal_locked(task_id, rec, "completed")
                emit_result(req_id, result)
            elif method == "ensure_separation_model":
                res = self.sep_manager.download(token)
                emit_result(req_id, res)
            elif method == "import_separation_model":
                src = params.get("srcPath") or ""
                res = self.sep_manager.import_local(src)
                emit_result(req_id, res)
            elif method == "separate":
                duration_est = float(params.get("endSec") or 0.0) - float(params.get("startSec") or 0.0)
                hard_timeout = max(900.0, duration_est * 20.0 + 300.0)
                result = self.sep_client.run_separate(params, token, hard_timeout_sec=hard_timeout)
                if token.is_cancelled():
                    raise separation_mod.SeparationCancelled("音源分离已取消（完成前取消检查）")
                with self._lock:
                    self._record_terminal_locked(task_id, rec, "completed")
                emit_result(req_id, result)
            elif method == "release_models":
                self.manager.release()
                self.asr_client.release()
                self.sep_client.release_for_transcribe()
                gc.collect()
                emit_result(req_id, {"released": True})
            else:
                emit_error(req_id, f"未知方法：{method}", code="unknown_method")
                return
        except Exception as exc:  # noqa: BLE001
            from asr_client import AsrCancelledError, AsrWorkerError

            if isinstance(exc, (CancelledError, AsrCancelledError, separation_mod.SeparationCancelled)):
                msg = str(exc) or "任务已取消"
                now_ms = int(time.time() * 1000)
                with self._lock:
                    self._record_terminal_locked(task_id, rec, "cancelled")
                    rec["cancelConfirmedAtMs"] = now_ms
                emit_event(
                    "task_state",
                    taskId=task_id,
                    projectId=project_id,
                    kind=method,
                    state="cancelled",
                    stage="cancelled",
                    workerCancelConfirmed=True,
                    cancelRequestedAtMs=rec.get("cancelRequestedAtMs"),
                    cancelConfirmedAtMs=now_ms,
                )
                log_stderr(
                    f"taskId={task_id} projectId={project_id} kind={method} state=cancelled "
                    f"cancelConfirmedAtMs={now_ms} cancelElapsedMs="
                    f"{(now_ms - rec['cancelRequestedAtMs']) if rec.get('cancelRequestedAtMs') else 'n/a'}"
                )
                emit_error(req_id, msg, code="cancelled")
            else:
                code = getattr(exc, "code", "failed") or "failed"
                msg = getattr(exc, "message", None) or str(exc)
                with self._lock:
                    self._record_terminal_locked(task_id, rec, "failed")
                log_stderr(f"taskId={task_id} code={code} traceback=\n{traceback.format_exc()}")
                emit_event(
                    "task_state",
                    taskId=task_id,
                    projectId=project_id,
                    kind=method,
                    state="failed",
                    stage="failed",
                    errorCode=code,
                    errorMessage=msg[:300],
                    workerExitCode=None,
                )
                emit_error(req_id, msg, code=code)
        finally:
            with self._lock:
                if task_id in self._active:
                    self._record_terminal_locked(task_id, rec, "failed")


def main() -> int:
    models_dir = os.environ.get("ES_MODELS_DIR")
    if not models_dir:
        sys.stderr.write("[sidecar] 缺少 ES_MODELS_DIR 环境变量\n")
        return 2

    # 关键：Windows 上 stdout/stderr 默认按 GBK 编码，遇到非 ASCII 字符会抛异常，
    # 导致结果消息发不出去、宿主一直等到超时。必须强制 UTF-8。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"[sidecar] 重设编码失败：{exc}\n")

    os.makedirs(models_dir, exist_ok=True)
    os.environ.setdefault("HF_ENDPOINT", DEFAULT_HF_ENDPOINT)
    # 禁用遥测与进度条，避免污染 stdout 协议通道
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    # 关闭 Xet 传输、使用标准 HTTP Range 下载：镜像兼容性更好且天然支持断点续传；
    # 缩短 etag 查询超时，避免限流时长时间挂起（均允许外部环境变量覆盖）
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    os.environ.setdefault("HF_HUB_ETAG_TIMEOUT", "30")

    # 关键：**必须在主线程预导入模型库**。
    # 实测发现，若首次导入发生在请求线程中，而主线程同时阻塞在 stdin 读取上，
    # CPython 的模块导入锁会导致导入卡死（构造模型从 2 秒变成 33 秒以上）。
    # 预导入后，请求线程只需构造模型，耗时正常。
    try:
        import faster_whisper  # noqa: F401
        import ctranslate2  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        log_stderr(f"预导入模型库失败（将在首次使用时重试）：{exc}")

    # onnxruntime 与 separation 已在模块顶层（主线程）导入完成

    sidecar = Sidecar(models_dir)
    import atexit
    atexit.register(sidecar.sep_client.close)
    atexit.register(sidecar.asr_client.close)
    emit_event("ready", modelsDir=models_dir, catalog=sidecar.manager.catalog())

    debug = os.environ.get("ES_DEBUG") == "1"
    stop_event = threading.Event()

    def _read_loop() -> None:
        while not stop_event.is_set():
            try:
                raw = sys.stdin.readline()
            except Exception as exc:  # noqa: BLE001
                log_stderr(f"读取 stdin 失败：{exc}")
                stop_event.set()
                break

            if not raw:  # EOF：宿主已退出或关闭管道，必须联动退出并关闭所有推理子进程，不留孤儿进程
                log_stderr("stdin EOF（宿主管道关闭），取消全部任务并退出 sidecar")
                with sidecar._lock:
                    for rec in sidecar._active.values():
                        rec["token"].cancel()
                stop_event.set()
                break

            line = raw.strip()
            if not line:
                continue

            if debug:
                log_stderr(f"收到请求：{line[:160]}")

            try:
                req = json.loads(line)
            except json.JSONDecodeError as exc:
                emit_error("", f"无法解析请求：{exc}", code="bad_json")
                continue

            if req.get("method") == "shutdown":
                sidecar.handle(req)
                stop_event.set()
                return

            # 每个请求在独立线程处理，避免长任务阻塞 cancel 请求
            threading.Thread(
                target=sidecar.handle, args=(req,), name=f"req-{req.get('id', '?')}", daemon=True
            ).start()

    reader = threading.Thread(target=_read_loop, name="stdin-reader", daemon=True)
    reader.start()

    # 主线程只等待退出信号，不做任何阻塞 I/O
    try:
        while not stop_event.is_set():
            stop_event.wait(timeout=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            sidecar.asr_client.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            sidecar.sep_client.close()
        except Exception:  # noqa: BLE001
            pass

    return 0


if __name__ == "__main__":
    sys.exit(main())
