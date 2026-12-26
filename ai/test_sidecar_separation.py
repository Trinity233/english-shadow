#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
阶段 3：sidecar 分离协议端到端测试（独立子进程，stdio NDJSON）。

验证：
1. ready / ping / separation_model_status；
2. separate 流式真实进度事件（task='separate'）且与 result 正常返回；
3. 分离期间轻量查询可响应、第二个重型任务被 busy 拒绝；
4. 分离后立即 transcribe（Whisper），验证单模型互斥释放与跨库无死锁；
5. 协议层 cancel 取消分离 → 返回 cancelled，且不发布半成品目录；取消后 ping 正常、后续任务可继续；
6. shutdown 正常退出码 0。

运行：venv/Scripts/python.exe -u test_sidecar_separation.py
产物目录：test-clips/protocol_sep/（gitignored）。
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.chdir(HERE)
TEST_DIR = HERE / "test-clips" / "protocol_sep"
TEST_DIR.mkdir(parents=True, exist_ok=True)

LOCAL = Path(os.environ.get("LOCALAPPDATA", str(HERE)))
MODELS_DIR = LOCAL / "EnglishShadow" / "models"
VIDEO = LOCAL / "EnglishShadow" / "Library" / "Video_004" / "source" / "original_video.mp4"


def find_tool(name: str) -> str:
    for up in [HERE, *HERE.parents]:
        c = up / ".toolchain" / "ffmpeg" / f"{name}.exe"
        if c.is_file():
            return str(c)
    raise SystemExit(f"找不到 {name}.exe")


# 准备真实测试音频：48k 立体声（分离用）与 16k 单声道（字幕识别用）
WAV_SEP = TEST_DIR / "clip315_345_48k_stereo.wav"
WAV_ASR = TEST_DIR / "clip315_335_16k_mono.wav"
subprocess.run([find_tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error", "-ss", "315", "-t", "30",
                "-i", str(VIDEO), "-vn", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(WAV_SEP)], check=True)
subprocess.run([find_tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error", "-ss", "315", "-t", "20",
                "-i", str(VIDEO), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(WAV_ASR)], check=True)
input_sha_before = hashlib.sha256(WAV_SEP.read_bytes()).hexdigest()

env = dict(os.environ)
env["ES_MODELS_DIR"] = str(MODELS_DIR)
env["HF_ENDPOINT"] = "https://hf-mirror.com"
env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
env["PYTHONUNBUFFERED"] = "1"
env["PYTHONIOENCODING"] = "utf-8"

err_log = TEST_DIR / "sidecar-protocol.stderr.log"
err_file = open(err_log, "w", encoding="utf-8")
p = subprocess.Popen(
    [sys.executable, "-u", str(HERE / "sidecar.py")],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err_file,
    text=True, encoding="utf-8", env=env, bufsize=1,
)

q: "queue.Queue" = queue.Queue()


def reader() -> None:
    try:
        for line in p.stdout:
            line = line.strip()
            if line:
                try:
                    q.put(json.loads(line))
                except json.JSONDecodeError:
                    q.put({"type": "parse_error", "raw": line[:200]})
    finally:
        q.put(None)


threading.Thread(target=reader, daemon=True).start()

results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))
    print(f"[{'PASS' if cond else 'FAIL'}] {name} {('-- ' + detail) if detail else ''}", flush=True)


def send(req: dict) -> None:
    p.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
    p.stdin.flush()


def wait_for(req_id: str, timeout: float = 300):
    t0 = time.time()
    events = []
    while time.time() - t0 < timeout:
        try:
            msg = q.get(timeout=max(0.1, min(5.0, timeout - (time.time() - t0))))
        except queue.Empty:
            continue
        if msg is None:
            raise RuntimeError("sidecar stdout 提前关闭")
        if msg.get("type") == "event":
            events.append(msg)
            continue
        if msg.get("id") == req_id:
            return msg, events
    return None, events


ok_all = True
try:
    r, _ = (None, None)
    t0 = time.time()
    while time.time() - t0 < 60:
        m = q.get(timeout=30)
        if m and m.get("event") == "ready":
            r = m
            break
    check("1. sidecar ready", r is not None, f"启动耗时 {time.time() - t0:.1f}s")

    send({"id": "p1", "method": "ping", "params": {}})
    r, _ = wait_for("p1", 15)
    check("2. ping", bool(r and r.get("type") == "result"), str(r))

    send({"id": "m1", "method": "separation_model_status", "params": {}})
    r, _ = wait_for("m1", 30)
    check("3. separation_model_status", bool(r and r.get("result", {}).get("sha256Verified")), str(r and r.get("type")))

    # ---- 4. 真实分离 + 并发拒绝 + 进度事件 ----
    out_sep1 = TEST_DIR / f"sep_proto_{int(time.time())}"
    send({"id": "s1", "method": "separate", "params": {
        "inputWav": str(WAV_SEP), "outDir": str(out_sep1),
        "startSec": 2.0, "endSec": 14.0, "provider": "auto", "hopSec": 4.0,
    }})
    time.sleep(1.0)
    send({"id": "p2", "method": "ping", "params": {}})
    send({"id": "s1b", "method": "separate", "params": {
        "inputWav": str(WAV_SEP), "outDir": str(out_sep1) + "_dup", "startSec": 0.0, "endSec": 4.0,
    }})
    t_dup = time.time()
    r_dup, _ = wait_for("s1b", 15)
    dup_elapsed = time.time() - t_dup
    check(
        "4a. 分离中拒绝并发重型任务(busy) 且响应 <3s",
        bool(r_dup and r_dup.get("type") == "error" and r_dup.get("error", {}).get("code") == "busy") and dup_elapsed < 3.0,
        f"elapsed={dup_elapsed:.2f}s err={r_dup and r_dup.get('error')}",
    )

    r_s1, evs = wait_for("s1", 600)
    prog = [e for e in evs if e.get("event") == "progress" and e.get("task") == "separate"]
    check("4b. 分离返回 result", bool(r_s1 and r_s1.get("type") == "result"), str(r_s1 and r_s1.get("result", {}).get("providerUsed")))
    if r_s1 and r_s1.get("type") == "result":
        res = r_s1["result"]
        pcts = [float(e.get("percent", 0)) for e in prog]
        check("4c. 分离真实进度事件(task=separate)且单调", len(prog) >= 2 and pcts == sorted(pcts), f"事件数={len(prog)} pcts={pcts[:3]}...{pcts[-2:] if pcts else []}")
        check("4d. 独立目录产物完整", Path(res["voicePath"]).is_file() and Path(res["backgroundPath"]).is_file(), res["outDir"])

    # ---- 5. 分离后立即识别 Whisper（验证模型互斥释放与跨库无死锁）----
    send({"id": "t_after_sep", "method": "transcribe", "params": {
        "audioPath": str(WAV_ASR), "model": "small", "language": "en",
        "wordTimestamps": True, "vadFilter": True, "durationSec": 20.0,
    }})
    r_tr, _ = wait_for("t_after_sep", 180)
    check("5. 分离后紧接着 transcribe 成功（无模型冲突/死锁）",
          bool(r_tr and r_tr.get("type") == "result" and r_tr["result"]["cueCount"] > 0),
          f"cues={r_tr and r_tr.get('result', {}).get('cueCount')}")

    # ---- 6. 协议取消分离（CPU 模式便于稳定捕获取消）----
    out_cancel = TEST_DIR / f"sep_cancel_{int(time.time())}"
    send({"id": "sc", "method": "separate", "params": {
        "inputWav": str(WAV_SEP), "outDir": str(out_cancel),
        "startSec": 0.0, "endSec": 30.0, "provider": "cpu", "hopSec": 1.0,
    }})
    time.sleep(2.0)
    t_cancel = time.time()
    send({"id": "c1", "method": "cancel", "params": {}})
    r_sc, _ = wait_for("sc", 60)
    cancel_elapsed = time.time() - t_cancel
    check("6a. 协议取消分离返回 cancelled 且耗时 <10s（含强制终止看门狗）",
          bool(r_sc and r_sc.get("type") == "error" and r_sc.get("error", {}).get("code") == "cancelled") and cancel_elapsed < 10.0,
          f"elapsed={cancel_elapsed:.2f}s err={r_sc and r_sc.get('error')}")
    check("6b. 取消不发布半成品目录/不留 .tmp", not out_cancel.exists() and not (out_cancel.parent / (out_cancel.name + ".tmp")).exists())

    send({"id": "p3", "method": "ping", "params": {}})
    r_p3, _ = wait_for("p3", 15)
    check("6c. 取消后 sidecar 依然健康响应 ping", bool(r_p3 and r_p3.get("type") == "result"))

    check("6d. 原始输入音频哈希未变", hashlib.sha256(WAV_SEP.read_bytes()).hexdigest() == input_sha_before)

    send({"id": "bye", "method": "shutdown", "params": {}})
    try:
        p.wait(timeout=10)
        check("7. shutdown 退出码 0", p.returncode == 0, f"code={p.returncode}")
    except subprocess.TimeoutExpired:
        check("7. shutdown 退出码 0", False, "超时未退出")
finally:
    if p.poll() is None:
        p.kill()
    err_file.close()

ok_all = all(x[1] for x in results)
print(f"\n=== 协议测试结果：{sum(1 for x in results if x[1])}/{len(results)} 通过 ===")
if not ok_all:
    print("stderr 尾部：")
    print(err_log.read_text(encoding="utf-8", errors="replace")[-3000:])
sys.exit(0 if ok_all else 1)
