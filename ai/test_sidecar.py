"""sidecar 协议自测。stderr 重定向到文件，避免管道缓冲死锁。"""
import json
import os
import queue
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)

env = dict(os.environ)
env["ES_MODELS_DIR"] = os.path.abspath("models")
env["HF_ENDPOINT"] = "https://hf-mirror.com"
env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
env["PYTHONUNBUFFERED"] = "1"

err_file = open("sidecar-test.stderr.log", "w", encoding="utf-8")

p = subprocess.Popen(
    [sys.executable, "-u", "sidecar.py"],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=err_file,
    text=True,
    encoding="utf-8",
    env=env,
    bufsize=1,
)

# 读线程：把 stdout 的每一行放进队列，主线程带超时取
msg_queue: "queue.Queue" = queue.Queue()


def _reader():
    try:
        for line in p.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg_queue.put(json.loads(line))
            except json.JSONDecodeError:
                msg_queue.put({"type": "parse_error", "raw": line[:200]})
    except Exception as exc:  # noqa: BLE001
        msg_queue.put({"type": "reader_error", "raw": str(exc)})
    finally:
        msg_queue.put(None)  # 哨兵：stdout 关闭


threading.Thread(target=_reader, daemon=True).start()


def say(msg):
    print(msg, flush=True)


def send(req):
    p.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
    p.stdin.flush()


_SENTINEL = object()


def read_msg(timeout=30):
    """带超时的读：Windows 上 selectors 不支持管道，改用读线程 + 队列。

    返回值：
    - dict      正常消息
    - _SENTINEL stdout 已关闭
    - None      超时（队列空但进程仍在）
    """
    try:
        item = msg_queue.get(timeout=timeout)
    except queue.Empty:
        return None
    return _SENTINEL if item is None else item


def wait_for(req_id, timeout=300):
    t0 = time.time()
    events = []
    while time.time() - t0 < timeout:
        remain = timeout - (time.time() - t0)
        msg = read_msg(timeout=min(10, max(1, remain)))
        if msg is None:
            continue  # 超时但进程仍在，继续等
        if msg is _SENTINEL:
            return None, events, f"stdout 关闭（sidecar 退出码 {p.poll()}）"
        if msg.get("type") in ("parse_error", "reader_error"):
            events.append(msg)
            continue
        if msg.get("type") == "event":
            events.append(msg)
            if msg.get("event") == "progress":
                say(f"   进度 {msg.get('percent')}% eta={msg.get('etaSec')} cues={msg.get('cueCount')}")
            elif msg.get("event") == "model":
                say(f"   模型 {msg.get('phase')} {msg.get('message')}")
            continue
        if msg.get("id") == req_id:
            return msg, events, None
    return None, events, "超时"


ok = True
try:
    say("=== 1. ready 事件 ===")
    ready = read_msg(timeout=60)
    if ready is None or ready is _SENTINEL or ready.get("event") != "ready":
        say(f"  失败: {ready}")
        ok = False
    else:
        say(f"  ready | 模型数 {len(ready.get('catalog', []))}")
        for m in ready.get("catalog", []):
            say(f"    {m['id']:10s} 已下载={m['downloaded']} 推荐={m['recommended']}")

    say("=== 2. ping ===")
    send({"id": "1", "method": "ping", "params": {}})
    r, _, err = wait_for("1", 20)
    say(f"  {r.get('result') if r else '失败 ' + str(err)}")
    ok = ok and bool(r)

    say("=== 3. list_models ===")
    send({"id": "2", "method": "list_models", "params": {}})
    r, _, err = wait_for("2", 20)
    if r:
        say(f"  {[(m['id'], m['downloaded']) for m in r['result']['models']]}")
    else:
        say(f"  失败 {err}")
        ok = False

    say("=== 4. transcribe（真实 60s 美剧对白）===")
    send({
        "id": "3",
        "method": "transcribe",
        "params": {
            "audioPath": os.path.abspath("test-clips/clip_300s_60s_16k.wav"),
            "model": "small",
            "language": "en",
            "wordTimestamps": True,
            "vadFilter": True,
            "durationSec": 60.0,
        },
    })
    r, evs, err = wait_for("3", 300)
    if r and r.get("type") == "result":
        res = r["result"]
        say(f"  成功: {res['cueCount']} 条 | 语言 {res['language']} | 逐词={res['wordTimestamps']} | 耗时 {res['elapsedSec']}s")
        say(f"  事件数 {len(evs)} | 首条: {res['cues'][0]['text'][:60]}")
        if res["cues"][0].get("words"):
            w = res["cues"][0]["words"][:3]
            say(f"  逐词样例: {[(x['text'], x['startSec'], x['probability']) for x in w]}")
        json.dumps(res)
        say("  JSON 序列化校验: OK")
    else:
        say(f"  失败: {r.get('error') if r else err}")
        ok = False

    say("=== 5. 忙碌时拒绝并发重型请求 ===")
    # 说明：ping / list_models / cancel 属于轻量查询，设计上随时可响应（与 Rust 侧一致）。
    # 只有重型任务（transcribe / ensure_model）才受单槽限制。
    send({
        "id": "4",
        "method": "transcribe",
        "params": {"audioPath": os.path.abspath("test-clips/clip_300s_60s_16k.wav"), "model": "small", "durationSec": 60.0},
    })
    time.sleep(0.4)
    send({"id": "5", "method": "list_models", "params": {}})
    r5, _, err5 = wait_for("5", 15)
    if r5 and r5.get("type") == "result":
        say("  轻量查询在任务进行中仍可响应（符合设计）")
    else:
        say(f"  轻量查询异常: {r5 or err5}")
        ok = False
    send({"id": "5b", "method": "transcribe", "params": {
        "audioPath": os.path.abspath("test-clips/clip_300s_60s_16k.wav"), "model": "small", "durationSec": 60.0}})
    r5b, _, err5b = wait_for("5b", 15)
    if r5b and r5b.get("type") == "error" and "busy" in json.dumps(r5b.get("error", {})):
        say(f"  重型并发被正确拒绝: {r5b['error']}")
    else:
        say(f"  重型并发未被拒绝: {r5b or err5b}")
        ok = False
    r4, _, err4 = wait_for("4", 300)
    say(f"  首个任务完成: {r4.get('type') if r4 else err4}")
    if not (r4 and r4.get("type") == "result"):
        ok = False

    say("=== 6. 取消 ===")
    send({
        "id": "6",
        "method": "transcribe",
        "params": {"audioPath": os.path.abspath("test-clips/clip_300s_60s_16k.wav"), "model": "small", "durationSec": 60.0},
    })
    time.sleep(1.0)
    send({"id": "7", "method": "cancel", "params": {}})
    r6, _, err6 = wait_for("6", 60)
    if r6 and r6.get("type") == "error" and "cancelled" in json.dumps(r6.get("error", {})):
        say(f"  取消成功: {r6['error']}")
    else:
        say(f"  取消未生效: {r6 or err6}")
        ok = False

    say("=== 7. shutdown ===")
    send({"id": "9", "method": "shutdown", "params": {}})
    try:
        p.wait(timeout=8)
        say(f"  退出码 {p.returncode}")
    except subprocess.TimeoutExpired:
        p.kill()
        say("  未正常退出，已强制结束")
        ok = False
finally:
    if p.poll() is None:
        p.kill()
    err_file.close()

say("")
say("=== stderr 日志 ===")
with open("sidecar-test.stderr.log", encoding="utf-8", errors="replace") as f:
    content = f.read().strip()
say(content[:1500] if content else "(空)")
say("")
say("总体: " + ("通过" if ok else "存在失败项"))
sys.exit(0 if ok else 1)
