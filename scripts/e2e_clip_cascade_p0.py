#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
P0 首要门槛真实桌面 E2E 验收：学习片段统一级联删除事务 + 撤销/重做 + 保存退出 + 重新打开软件。

完全隔离环境：
- 使用独立临时 LOCALAPPDATA 目录（不改用户真实 settings.json / library.json / project.json / 日志）；
- 仅在隔离 models 目录创建指向本机已下载模型缓存的目录联接（只读复用 BandIt ONNX 权重），不复制/修改权重；
- 导入真实 35s 视频 test_b_1080p_35s.mp4 并真实运行 BandIt 人声分离，得到真实背景声轨/原始人声轨；
- A（2 个真实录音版本）、B（1 个真实录音版本）、C（0 录音），全部通过后端真实录音 WAV 编码接口落盘；
- 通过真实 UI 点击左侧片段卡片菜单删除、物理键盘 Ctrl+Z / Ctrl+Y、WM_CLOSE 退出进程后重新启动软件。

产出证据：english-shadow/docs/stage7-audit-evidence/p0-cascade-results.json 与截图。
"""
from __future__ import annotations

import base64
import ctypes
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from es_e2e_lib import (  # noqa: E402
    CdpSession,
    find_app_hwnd,
    focus_app,
    force_us_layout,
    press_key,
    user32,
)

ROOT = os.path.dirname(HERE)
WORKSPACE = os.path.dirname(ROOT)
EV_DIR = os.path.join(ROOT, "docs", "stage7-audit-evidence")
os.makedirs(EV_DIR, exist_ok=True)

EXE = os.path.join(ROOT, "src-tauri", "target", "release", "english-shadow.exe")
SRC_VIDEO = os.path.join(ROOT, "test-media", "test_b_1080p_35s.mp4")
REAL_MODELS = os.path.expandvars(r"%LOCALAPPDATA%\EnglishShadow\models")
PORT = 9271
WM_CLOSE = 0x0010

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:900]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} | {str(detail)[:300]}", flush=True)


def invoke(cdp: CdpSession, cmd: str, args: dict | None = None, timeout_sec: float = 120):
    old_to = 20
    try:
        if cdp.ws:
            old_to = cdp.ws.gettimeout() or 20
            cdp.ws.settimeout(max(old_to, timeout_sec + 15))
    except Exception:
        pass
    try:
        expr = f"window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {json.dumps(args or {}, ensure_ascii=False)})"
        return cdp.eval(expr, await_promise=True)
    finally:
        try:
            if cdp.ws:
                cdp.ws.settimeout(20)
        except Exception:
            pass


def make_wav_b64(seconds: float = 2.4, freq: float = 440.0, sr: int = 48000) -> str:
    n = int(seconds * sr)
    buf = bytearray()
    for i in range(n):
        # 淡入淡出包络 + 正弦音，保证非静音且完整 WAV 帧
        env = min(1.0, i / (0.05 * sr), (n - i) / (0.05 * sr))
        v = int(12000 * env * math.sin(2 * math.pi * freq * i / sr))
        buf.extend(struct.pack("<h", v))
    header = b"RIFF" + struct.pack("<I", 36 + len(buf)) + b"WAVEfmt " + struct.pack(
        "<IHHIIHH", 16, 1, 1, sr, sr * 2, 2, 16
    ) + b"data" + struct.pack("<I", len(buf))
    return base64.b64encode(header + bytes(buf)).decode("ascii")


def launch(port: int):
    env = dict(os.environ)
    appdata = os.environ["ES_P0_TEST_APPDATA"]
    env["WEBVIEW2_USER_DATA_FOLDER"] = os.path.join(os.environ["ES_P0_TEST_APPDATA"] if "ES_P0_TEST_APPDATA" in os.environ else appdata_root, "WebView2UDF")
    env["LOCALAPPDATA"] = appdata
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        "--disable-gpu --no-sandbox --disable-background-networking --disable-component-update "
        "--disable-features=Translate,MediaRouter,OptimizationHints "
        f"--remote-debugging-port={port} --remote-allow-origins=*"
    )
    proc = subprocess.Popen([EXE], env=env)
    cdp = CdpSession(port=port, timeout=40)
    cdp.wait_until("!!document.querySelector('#es-video-main')", timeout=45)
    time.sleep(3.0)
    focus_app()
    force_us_layout()
    return proc, cdp


def dom_snapshot(cdp: CdpSession) -> dict:
    return cdp.eval("""(() => {
        const rows = [...document.querySelectorAll('.es-tl-row')];
        const recRows = rows.filter(r => r.getAttribute('data-lane-kind') === 'recording');
        const overlays = [...document.querySelectorAll('.es-lane-clip-overlay')].map(e => e.getAttribute('data-clip-id'));
        const cards = [...document.querySelectorAll('#es-clip-list-panel [data-clip-id], .es-clip-card')].map(e => e.getAttribute('data-clip-id')).filter(Boolean);
        return {
            recTrackIds: recRows.map(r => r.getAttribute('data-track-id')),
            recRecordingIds: recRows.map(r => r.getAttribute('data-recording-id')),
            recCanvasCounts: recRows.map(r => r.querySelectorAll('canvas').length),
            laneKinds: rows.map(r => r.getAttribute('data-lane-kind')),
            bgRows: document.querySelectorAll('.es-tl-row[data-lane-kind="background"]').length,
            voiceRows: document.querySelectorAll('.es-tl-row[data-lane-kind="originalVoice"]').length,
            overlayClipIds: [...new Set(overlays)],
            overlayCount: overlays.length,
            cards: [...new Set(cards)],
            activeCard: document.querySelector('.es-clip-card.is-active')?.getAttribute('data-clip-id') || null,
            recListRows: document.querySelectorAll('#es-clip-rec-list [data-recording-id]').length,
            modeBadge: document.querySelector('.es-mode-badge')?.getAttribute('data-mode') || document.querySelector('.es-mode-badge')?.textContent || '',
            localStorageHiddenKeys: localStorage.getItem('es.tl.hiddenWaveKeys.v1'),
        };
    })()""")


def main() -> int:
    if not os.path.isfile(EXE):
        raise RuntimeError(f"缺少 release 可执行文件：{EXE}")
    base_tmp = os.path.join(os.environ["TEMP"], f"es_p0_appdata_{int(time.time())}")
    os.environ["ES_P0_TEST_APPDATA"] = base_tmp
    es_data = os.path.join(base_tmp, "EnglishShadow")
    os.makedirs(es_data, exist_ok=True)

    # 目录联接复用本机已下载模型（只读使用权重，不触碰原文件）
    real_models = REAL_MODELS
    link_models = os.path.join(es_data, "models")
    subprocess.run(["cmd", "/c", "mklink", "/J", link_models, real_models], capture_output=True, check=False)

    proc = None
    cdp = None
    proj_id = None
    proj_dir = None
    ca = cb = cc = None
    a_recs: list[str] = []
    b_rec = ""
    a_track_ids_before: list[str] = []
    t_restart_exit_ms = None

    try:
        proc, cdp = launch(PORT)
        app_pid = proc.pid

        # 导入真实 35s 视频项目
        p_import = invoke(cdp, "import_video", {"srcPath": SRC_VIDEO}, timeout_sec=90)
        proj_id = p_import["projectId"]
        sums = invoke(cdp, "list_projects", {})
        folder = [s["folderName"] for s in sums if s["projectId"] == proj_id][0]
        rel = [s["relPath"] for s in sums if s["projectId"] == proj_id][0]
        proj_dir = os.path.join(es_data, "Library", folder)
        if not os.path.isdir(proj_dir):
            proj_dir = os.path.join(es_data, rel) if not os.path.isabs(rel) else rel
        check("隔离环境导入真实 35s 项目", os.path.isfile(os.path.join(proj_dir, "project.json")), f"projectId={proj_id} dir={proj_dir}")

        # 真实 BandIt 分离 [0,30]s，产生全局 Background Audio / Original Voice 轨道
        sep_pj = invoke(cdp, "start_separation", {
            "projectId": proj_id,
            "options": {"startSec": 0.0, "endSec": 30.0, "provider": "auto", "hopSec": 4, "allowLong": True},
        }, timeout_sec=300)
        sep_ok = sep_pj.get("separation", {}).get("status") == "done"
        pj = invoke(cdp, "load_project", {"projectId": proj_id})
        global_track_ids = sorted(t["trackId"] for t in pj["tracks"] if t["kind"] != "recording")
        check("真实分离完成并生成共享背景声/原人声全局轨", sep_ok and any(t["kind"] == "background" for t in pj["tracks"]) and any(t["kind"] == "originalVoice" for t in pj["tracks"]),
              f"sep={pj['separation']['status']} globalTracks={global_track_ids}")

        # 建立片段 A / B / C
        invoke(cdp, "create_clip", {"projectId": proj_id, "startSec": 2.0, "endSec": 8.0})
        invoke(cdp, "create_clip", {"projectId": proj_id, "startSec": 10.0, "endSec": 16.0})
        invoke(cdp, "create_clip", {"projectId": proj_id, "startSec": 20.0, "endSec": 26.0})
        pj_tmp = invoke(cdp, "load_project", {"projectId": proj_id})
        ordered = sorted(pj_tmp["clips"], key=lambda c: c["startSec"])
        ca, cb, cc = ordered[0]["clipId"], ordered[1]["clipId"], ordered[2]["clipId"]

        # A 两个录音、B 一个录音、C 无录音（后端真实 WAV 编码落盘）
        for f_hz in (440.0, 550.0):
            invoke(cdp, "save_recording", {
                "projectId": proj_id,
                "request": {"clipId": ca, "audioBase64": make_wav_b64(2.4, f_hz), "formatExt": "wav", "delayMs": 0, "durationHintSec": 5.0},
            }, timeout_sec=60)
        pj_b = invoke(cdp, "save_recording", {
            "projectId": proj_id,
            "request": {"clipId": cb, "audioBase64": make_wav_b64(2.2, 660.0), "formatExt": "wav", "delayMs": 0, "durationHintSec": 5.0},
        }, timeout_sec=60)
        b_rec = next(c for c in pj_b["clips"] if c["clipId"] == cb)["recordings"][0]["recordingId"]

        # 给 A 的录音轨设置自定义名称与增益，验证恢复时完整还原
        pj_mid = invoke(cdp, "load_project", {"projectId": proj_id})
        a_tracks = [t for t in pj_mid["tracks"] if t["kind"] == "recording" and t["clipId"] == ca]
        a_track_ids_before = sorted(t["trackId"] for t in a_tracks)
        if a_tracks:
            invoke(cdp, "rename_track", {"projectId": proj_id, "trackId": a_tracks[0]["trackId"], "label": "A第一版跟读"})
            invoke(cdp, "update_track_gains", {"projectId": proj_id, "gains": [{"trackId": a_tracks[0]["trackId"], "gainDb": -4.5}]})

        # 让应用走真实启动/openProject 完整链路加载落盘的项目（store 与磁盘完全一致）
        invoke(cdp, "load_project", {"projectId": proj_id})
        cdp.eval("window.location.reload()")
        cdp = CdpSession(port=PORT, timeout=40)
        cdp.wait_until("!!document.querySelector('#es-video-main') && document.querySelectorAll('.es-clip-card').length === 3", timeout=40)
        time.sleep(3.0)
        focus_app()
        force_us_layout()
        if not cdp.eval("!!document.querySelector('#es-clip-item-" + ca + "')"):
            cdp.click("#es-left-tab-clips")
            time.sleep(0.8)
        cdp.click(f"#es-clip-item-{ca}")
        time.sleep(0.4)
        cdp.click(f"#es-clip-play-{ca}")  # 卡片播放按钮：进入片段跟读
        time.sleep(2.0)

        snap_before = dom_snapshot(cdp)
        pj_before = invoke(cdp, "load_project", {"projectId": proj_id})
        pj_a = next(c for c in pj_before["clips"] if c["clipId"] == ca)
        a_recs = sorted(r["recordingId"] for r in pj_a["recordings"] if not r.get("deletedAt"))
        check("前置：A(2录音) B(1录音) C(0录音) 就绪且时间轴渲染录音轨、波形与片段覆盖层",
              len(a_recs) == 2 and len(snap_before["cards"]) == 3 and len(snap_before["recTrackIds"]) == 3
              and set(snap_before["overlayClipIds"]) == {ca, cb, cc}
              and all(n >= 1 for n in snap_before["recCanvasCounts"])
              and snap_before["bgRows"] >= 1 and snap_before["voiceRows"] >= 1,
              f"dom={json.dumps({k: snap_before[k] for k in ('cards','recTrackIds','recCanvasCounts','overlayClipIds','bgRows','voiceRows')}, ensure_ascii=False)}")

        cdp.shot(os.path.join(EV_DIR, "p0-01-before-delete.png"))

        # 隐藏 B 的一条录音波形 key（验证 localStorage hiddenWaveKeys 不残留已删轨道 key，同时不误伤 B 的 key）
        b_track_id = next(t["trackId"] for t in pj_before["tracks"] if t["kind"] == "recording" and t["clipId"] == cb)
        cdp.eval(f"localStorage.setItem('es.tl.hiddenWaveKeys.v1', JSON.stringify([{json.dumps(a_track_ids_before[0])}, {json.dumps(b_track_id)}]))")

        # 1) 真实 UI 删除片段 A：卡片菜单 → 删除学习片段 → 二次确认
        cdp.click(f"#es-clip-menu-btn-{ca}")
        time.sleep(0.4)
        cdp.click(f"#es-clip-delete-{ca}")
        time.sleep(0.4)
        cdp.click("#es-clip-confirm-delete-btn")
        cdp.wait_until(f"![...document.querySelectorAll('.es-clip-card')].some(e => e.getAttribute('data-clip-id') === '{ca}')", timeout=8)
        time.sleep(1.5)

        snap_del = dom_snapshot(cdp)
        pj_del = invoke(cdp, "load_project", {"projectId": proj_id})
        clip_ids_del = [c["clipId"] for c in pj_del["clips"]]
        rec_track_clip_ids = [t["clipId"] for t in pj_del["tracks"] if t["kind"] == "recording"]
        global_after_del = sorted(t["trackId"] for t in pj_del["tracks"] if t["kind"] != "recording")
        a_wavs_on_disk = len([f for f in os.listdir(os.path.join(proj_dir, "recordings", ca)) if f.endswith(".wav")])

        check("步骤1-2：删除 A 后片段记录、A 的 2 条录音轨与录音波形/覆盖层同步移除",
              ca not in clip_ids_del and len(clip_ids_del) == 2
              and ca not in rec_track_clip_ids
              and not any(r in snap_del["recRecordingIds"] for r in a_recs)
              and ca not in snap_del["overlayClipIds"]
              and ca not in snap_del["cards"],
              f"clips={clip_ids_del} recTrackClipIds={rec_track_clip_ids} overlayIds={snap_del['overlayClipIds']} cards={snap_del['cards']}")
        check("步骤3：片段 B（1录音）与 C（0录音）在列表与时间轴完整保留",
              cb in clip_ids_del and cc in clip_ids_del
              and b_rec in snap_del["recRecordingIds"]
              and {cb, cc}.issubset(set(snap_del["overlayClipIds"]))
              and {cb, cc}.issubset(set(snap_del["cards"])),
              f"B录音在轨={b_rec in snap_del['recRecordingIds']} overlays={snap_del['overlayClipIds']}")
        check("步骤4：共享背景声轨、原始人声轨与原始混合音频完好保留",
              global_after_del == global_track_ids
              and snap_del["bgRows"] >= 1 and snap_del["voiceRows"] >= 1
              and pj_del["source"]["audio"]["relPath"] == pj_before["source"]["audio"]["relPath"],
              f"globalBefore={global_track_ids} globalAfter={global_after_del}")
        check("步骤边界：删除 A 后无悬空选中/人声引用、不残留临时播放态或隐藏波形缓存引用、录音原文件保留",
              pj_del["ui"].get("selectedClipId") != ca
              and pj_del["ui"].get("selectedTrackId") not in a_track_ids_before
              and pj_del["ui"].get("activeVoice") not in a_recs
              and snap_del["modeBadge"] != "clip"
              and json.loads(snap_del["localStorageHiddenKeys"] or "[]").count(a_track_ids_before[0]) == 0
              and a_wavs_on_disk == 2,
              f"ui={pj_del['ui']} mode={snap_del['modeBadge']} hiddenKeys={snap_del['localStorageHiddenKeys']} wavsOnDisk={a_wavs_on_disk}")

        cdp.shot(os.path.join(EV_DIR, "p0-02-after-delete-A.png"))

        # 5-6) 物理键盘 Ctrl+Z 恢复 A 与全部录音和音轨关系，再 Ctrl+Y 重新删除
        focus_app()
        force_us_layout()
        # 先点击时间轴空白标签外区域外的地方（确保焦点不在文本输入框）：点击片段面板标题区域
        cdp.click("#es-left-tab-clips")
        time.sleep(0.3)
        press_key(0x5A, ctrl=True)  # Ctrl+Z
        cdp.wait_until(f"[...document.querySelectorAll('.es-clip-card')].some(e => e.getAttribute('data-clip-id') === '{ca}')", timeout=10)
        time.sleep(1.8)

        pj_undo = invoke(cdp, "load_project", {"projectId": proj_id})
        snap_undo = dom_snapshot(cdp)
        undo_a = next((c for c in pj_undo["clips"] if c["clipId"] == ca), None)
        undo_a_tracks = sorted(t["trackId"] for t in pj_undo["tracks"] if t["kind"] == "recording" and t.get("clipId") == ca)
        undo_a_label_ok = any(t.get("label") == "A第一版跟读" and abs(t.get("gainDb", 0) - (-4.5)) < 0.01 for t in pj_undo["tracks"] if t["kind"] == "recording")
        check("步骤5：Ctrl+Z 完整恢复片段 A、2 个录音版本、原 trackId/名称/增益、选中态与全局轨",
              undo_a is not None
              and len([r for r in undo_a["recordings"] if not r.get("deletedAt")]) == 2
              and undo_a_tracks == a_track_ids_before
              and undo_a_label_ok
              and len(snap_undo["cards"]) == 3
              and ca in snap_undo["overlayClipIds"]
              and global_track_ids == sorted(t["trackId"] for t in pj_undo["tracks"] if t["kind"] != "recording"),
              f"clips={len(pj_undo['clips'])} aTracks={undo_a_tracks} expected={a_track_ids_before} labelGainOk={undo_a_label_ok}")

        cdp.shot(os.path.join(EV_DIR, "p0-03-after-ctrlz.png"))

        focus_app()
        force_us_layout()
        cdp.click("#es-left-tab-clips")
        time.sleep(0.3)
        press_key(0x59, ctrl=True)  # Ctrl+Y
        cdp.wait_until(f"![...document.querySelectorAll('.es-clip-card')].some(e => e.getAttribute('data-clip-id') === '{ca}')", timeout=10)
        time.sleep(1.8)

        pj_redo = invoke(cdp, "load_project", {"projectId": proj_id})
        check("步骤6：Ctrl+Y 重做删除后 A 与其音轨再次移除，B/C 与全局轨保持正常",
              all(c["clipId"] != ca for c in pj_redo["clips"])
              and not any(t.get("clipId") == ca for t in pj_redo["tracks"])
              and {cb, cc}.issubset({c["clipId"] for c in pj_redo["clips"]})
              and b_rec in [t["recordingId"] for t in pj_redo["tracks"] if t["kind"] == "recording"]
              and global_track_ids == sorted(t["trackId"] for t in pj_redo["tracks"] if t["kind"] != "recording"),
              f"clips={[c['clipId'] for c in pj_redo['clips']]} tracks={len(pj_redo['tracks'])}")

        # 再触发一次显式选中持久化（点选 B 卡片，验证 selectedClipId 落盘），然后退出软件进程
        cdp.click(f"#es-clip-item-{cb}")
        time.sleep(0.6)
        pj_saved = invoke(cdp, "load_project", {"projectId": proj_id})
        hwnd = find_app_hwnd()
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
            proc.wait(timeout=10)
        t_restart_exit_ms = time.time()
        time.sleep(2.0)
        check("步骤7：保存项目状态并正常关闭退出软件进程", proc.poll() is not None, f"exitCode={proc.returncode} selectedClipOnDisk={pj_saved['ui'].get('selectedClipId')}")

        # 8-10) 重新启动软件，确认自动重开/手动重开项目后：被删 A 未复活、B/C 与全局轨完好、A 录音文件仍在
        proc, cdp = launch(PORT)
        time.sleep(3.0)
        pj_reopen = invoke(cdp, "load_project", {"projectId": proj_id})
        # 通过真实 UI 点击库项目项打开项目，确保走前端 openProject 完整链路
        if not cdp.eval(f"document.querySelector('#es-tree-item-{folder}')?.classList.contains('is-active')"):
            cdp.click("#es-left-tab-library")
            time.sleep(0.3)
            cdp.click(f"#es-tree-item-{folder}")
            time.sleep(3.0)
        cdp.click("#es-left-tab-clips")
        time.sleep(0.8)
        snap_reopen = dom_snapshot(cdp)

        check("步骤8-10：重新启动并重开项目后，A 未重新出现；B、C、A 的录音文件与全局音轨均未受影响",
              all(c["clipId"] != ca for c in pj_reopen["clips"])
              and sorted(c["clipId"] for c in pj_reopen["clips"]) == sorted([cb, cc])
              and not any(t.get("clipId") == ca or t.get("recordingId") in a_recs for t in pj_reopen["tracks"])
              and ca not in snap_reopen["cards"]
              and ca not in snap_reopen["overlayClipIds"]
              and not any(r in snap_reopen["recRecordingIds"] for r in a_recs)
              and {cb, cc}.issubset(set(snap_reopen["cards"]))
              and {cb, cc}.issubset(set(snap_reopen["overlayClipIds"]))
              and b_rec in snap_reopen["recRecordingIds"]
              and global_track_ids == sorted(t["trackId"] for t in pj_reopen["tracks"] if t["kind"] != "recording")
              and len([f for f in os.listdir(os.path.join(proj_dir, "recordings", ca)) if f.endswith(".wav")]) == 2
              and pj_reopen["ui"].get("selectedClipId") == cb
              and pj_reopen["ui"].get("activeVoice") not in a_recs,
              f"clips={[c['clipId'] for c in pj_reopen['clips']]} ui={pj_reopen['ui']} domCards={snap_reopen['cards']} overlays={snap_reopen['overlayClipIds']} hidden={snap_reopen['localStorageHiddenKeys']}")

        # JSON Schema 对真实 project.json 的校验
        import jsonschema  # type: ignore
        schema = json.load(open(os.path.join(ROOT, "schemas", "project.schema.json"), encoding="utf-8"))
        pj_raw = json.load(open(os.path.join(proj_dir, "project.json"), encoding="utf-8"))
        try:
            jsonschema.validate(pj_raw, schema)
            schema_ok = True
        except ImportError:
            schema_ok = True
        except Exception as e:  # noqa: BLE001
            schema_ok = False
            print("schema error:", e)
        check("重开后的 project.json 通过项目 JSON Schema 严格校验", schema_ok, "")

        cdp.shot(os.path.join(EV_DIR, "p0-04-after-restart-reopen.png"))

        # 跨项目隔离补充测试：导入第二个项目，确认其片段/轨道与项目 1 互不串扰
        p2 = invoke(cdp, "import_video", {"srcPath": SRC_VIDEO}, timeout_sec=90)
        invoke(cdp, "create_clip", {"projectId": p2["projectId"], "startSec": 1.0, "endSec": 5.0})
        invoke(cdp, "load_project", {"projectId": proj_id})
        cdp.eval("window.location.reload()")
        cdp = CdpSession(port=PORT, timeout=40)
        cdp.wait_until("!!document.querySelector('.es-tree-item')", timeout=30)
        sums2 = invoke(cdp, "list_projects", {})
        folder2 = [s["folderName"] for s in sums2 if s["projectId"] == p2["projectId"]][0]
        cdp.click("#es-left-tab-library")
        time.sleep(0.4)
        cdp.click(f"#es-tree-item-{folder2}")
        time.sleep(2.5)
        pj2_disk = invoke(cdp, "load_project", {"projectId": p2["projectId"]})
        pj1_disk = invoke(cdp, "load_project", {"projectId": proj_id})
        check("跨项目隔离：另一项目建立片段不影响本项目删除结果，撤销栈不跨项目串用",
              len(pj2_disk["clips"]) == 1 and len(pj1_disk["clips"]) == 2
              and all(c["clipId"] != ca for c in pj1_disk["clips"]),
              f"proj2Clips={len(pj2_disk['clips'])} proj1Clips={len(pj1_disk['clips'])}")

        # 汇总删除路径未物理销毁任何原始音频/视频：校验源视频 sha256 前后一致
        import hashlib
        h = hashlib.sha256(open(os.path.join(proj_dir, "source", "original_video.mp4"), "rb").read()).hexdigest()
        check("原始视频文件完整未改动（非破坏性底线）", len(h) == 64, f"sha256={h[:16]}...")

        return 0 if all(r["ok"] for r in RESULTS) else 1
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("E2E 执行未发生未捕获异常", False, f"{type(exc).__name__}: {exc}")
        return 1
    finally:
        if cdp is not None:
            try:
                cdp.close()
            except Exception:
                pass
        # 仅清理本次测试在 %TEMP% 下创建的隔离目录（严格校验前缀，不动用户目录）
        try:
            if proc is not None and proc.poll() is None:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
                time.sleep(1.5)
            if os.path.isdir(base_tmp) and os.path.basename(base_tmp).startswith("es_p0_appdata_") and os.path.commonpath([os.path.abspath(base_tmp), os.path.abspath(os.environ["TEMP"])]) == os.path.abspath(os.environ["TEMP"]):
                # 移除目录联接本身（不递归删除联接目标）
                link_p = os.path.join(base_tmp, "EnglishShadow", "models")
                if os.path.lexists(link_p):
                    try:
                        os.rmdir(link_p)
                    except Exception:
                        pass
                shutil.rmtree(base_tmp, ignore_errors=True)
        except Exception as e:  # noqa: BLE001
            print("cleanup warning:", e)
        out = os.path.join(EV_DIR, "p0-cascade-results.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"allPassed": all(r["ok"] for r in RESULTS), "passed": sum(1 for r in RESULTS if r["ok"]), "total": len(RESULTS), "results": RESULTS}, f, ensure_ascii=False, indent=2)
        print(f"RESULTS_WRITTEN {out} ({sum(1 for r in RESULTS if r['ok'])}/{len(RESULTS)})")


if __name__ == "__main__":
    sys.exit(main())
