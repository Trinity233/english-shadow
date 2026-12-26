"""针对真实 Video_001 项目的 MKV 入口与勾选/选中状态模拟测试（隔离用户数据）。

用法：python scripts/e2e_video001_ui_check.py
结果：docs/mkv-evidence/video001-ui-check.json
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import e2e_mkv_subtitles as e2e  # noqa: E402
import es_e2e_lib as lib  # noqa: E402

ES = Path(r"<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow")
ROOT = ES.parent
REAL_LIB = Path(os.environ["LOCALAPPDATA"]) / "EnglishShadow" / "Library"
REAL_PROJ = REAL_LIB / "Video_001"
NEW_EXE = ROOT / ".build-portable" / "staging" / "EnglishShadow" / "EnglishShadow.exe"
OLD_EXE = Path(r"D:\Program Files\EnglishShadow\EnglishShadow.exe")
OUT_JSON = ES / "docs" / "mkv-evidence" / "video001-ui-check.json"
PID = "prj_18f4b81b714bfea4"

RESULTS: list[dict] = []


def rec(name: str, expected: str, actual: str, ok: bool, extra: dict | None = None) -> None:
    RESULTS.append({
        "name": name,
        "expected": expected,
        "simulated": actual,
        "verdict": "PASS" if ok else "FAIL",
        "detail": extra or {},
    })
    print(("PASS " if ok else "FAIL ") + name + " | " + actual[:180], flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def setup_isolated_library(run_dir: Path) -> tuple[Path, Path, Path]:
    appdata = run_dir / "appdata"
    udf = run_dir / "udf"
    lib_dir = appdata / "EnglishShadow" / "Library"
    proj = lib_dir / "Video_001"
    (proj / "source").mkdir(parents=True, exist_ok=True)
    (proj / "subtitles").mkdir(parents=True, exist_ok=True)
    shutil.copy2(REAL_PROJ / "project.json", proj / "project.json")
    src_real = REAL_PROJ / "source" / "original_video.mkv"
    src_iso = proj / "source" / "original_video.mkv"
    if not src_iso.exists():
        os.link(src_real, src_iso)  # NTFS 硬链接：零拷贝、不修改原文件
    lj = json.loads((REAL_LIB / "library.json").read_text(encoding="utf-8"))
    lj["projects"] = [e for e in lj["projects"] if e["projectId"] == PID]
    (lib_dir / "library.json").write_text(json.dumps(lj, ensure_ascii=False, indent=2), encoding="utf-8")
    return appdata, udf, proj


def dom_state(cdp, selector: str) -> dict:
    return cdp.eval(
        f"""(() => {{
            const el = document.querySelector({json.dumps(selector)});
            if (!el) return {{ exists: false }};
            const r = el.getBoundingClientRect();
            const cs = getComputedStyle(el);
            return {{
                exists: true,
                visible: r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none',
                disabled: !!el.disabled,
                checked: el.type === 'checkbox' ? !!el.checked : null,
                text: (el.textContent || '').trim().slice(0, 120),
                rect: [Math.round(r.width), Math.round(r.height)],
            }};
        }})()"""
    ) or {}


def ensure_right_panel(cdp) -> bool:
    """右侧字幕面板默认可能折叠；展开后其工具栏才挂载到 DOM。返回是否执行了展开动作。"""
    if cdp.eval("!!document.getElementById('es-btn-mkv-subtitles') || !!document.getElementById('es-btn-import-subtitle')"):
        return False
    if cdp.eval("!!document.getElementById('es-toggle-right')"):
        e2e.js_click(cdp, "#es-toggle-right")
        time.sleep(0.6)
        return True
    return False


def wait_for(cdp, expr: str, timeout: float = 30.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if cdp.eval(expr):
                return True
        except Exception:
            pass
        time.sleep(0.3)
    return False


def main() -> None:
    run_dir = ES / "test-media" / "mkv-e2e-work" / ("video001-ui-check-" + time.strftime("%Y%m%d-%H%M%S"))
    run_dir.mkdir(parents=True, exist_ok=True)
    appdata, udf, iso_proj = setup_isolated_library(run_dir)
    port = free_port()
    proc = None
    cdp = None
    try:
        proc, _hwnd, cdp = e2e.start_app(NEW_EXE, appdata, udf, run_dir, port, packaged=True)
        app_pid = proc.pid
        assert wait_for(cdp, "!!document.getElementById('es-btn-import')", 45)
        e2e.open_project_ui(cdp, e2e.find_main_hwnd(app_pid), appdata, PID)
        time.sleep(0.8)
        expanded = ensure_right_panel(cdp)
        wait_for(cdp, "!!document.getElementById('es-btn-import-subtitle')", 10)

        # T01 入口图标
        icon = dom_state(cdp, "#es-btn-mkv-subtitles")
        rec(
            "T01 右侧字幕栏 MKV 入口图标存在、可见且可触发",
            "展开右侧字幕面板后存在可见未禁用的 #es-btn-mkv-subtitles（Layers 图标）",
            f"rightPanelAutoExpanded={expanded}, exists={icon.get('exists')}, visible={icon.get('visible')}, disabled={icon.get('disabled')}, rect={icon.get('rect')}",
            bool(icon.get("exists") and icon.get("visible") and not icon.get("disabled")),
            {**icon, "rightPanelExpandedByTest": expanded},
        )

        # T02 点击入口打开弹窗
        clicked = e2e.js_click(cdp, "#es-btn-mkv-subtitles")
        opened = wait_for(cdp, "!!document.getElementById('es-mkv-subtitle-modal')", 15)
        rec(
            "T02 入口可触发并打开内嵌/外挂字幕管理窗口",
            "点击后 #es-mkv-subtitle-modal 出现",
            f"clicked={clicked}, modalOpen={opened}",
            bool(clicked and opened),
        )

        # T03 扫描真实 Video_001 内嵌字幕轨
        found_row = wait_for(
            cdp,
            """!!Array.from(document.querySelectorAll('[data-testid="es-mkv-embedded-row"]'))
                 .find(r => r.getAttribute('data-stream-index') === '2')""",
            90,
        )
        row_info = cdp.eval(
            """(() => {
                const r = Array.from(document.querySelectorAll('[data-testid="es-mkv-embedded-row"]'))
                  .find(x => x.getAttribute('data-stream-index') === '2');
                if (!r) return null;
                return { codecId: r.getAttribute('data-codec-id'), kind: r.getAttribute('data-kind'),
                         text: (r.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 240) };
            })()"""
        ) or {}
        rec(
            "T03 扫描真实 Video_001 并列出 stream 2 的 English/S_TEXT/UTF8 内嵌轨",
            "列表含 data-stream-index=2、data-codec-id=S_TEXT/UTF8、data-kind=text",
            f"found={found_row}, row={row_info}",
            bool(found_row and row_info.get("codecId") == "S_TEXT/UTF8" and row_info.get("kind") == "text"),
            row_info,
        )

        # T04 勾选控件存在与初始状态
        cb_sel = '[data-testid="es-mkv-embedded-row"][data-stream-index="2"] [data-role="select-stream"]'
        cb0 = dom_state(cdp, cb_sel)
        rec(
            "T04 内嵌轨勾选控件存在且默认推荐轨初始为选中",
            "复选框存在、可见、未禁用，且默认推荐预选为 checked=true",
            f"exists={cb0.get('exists')}, checked={cb0.get('checked')}, disabled={cb0.get('disabled')}",
            bool(cb0.get("exists") and cb0.get("checked") is True and not cb0.get("disabled")),
            cb0,
        )

        # T05 取消选中 -> 状态反馈
        e2e.js_click(cdp, cb_sel)
        time.sleep(0.35)
        cb1 = dom_state(cdp, cb_sel)
        rec(
            "T05 取消勾选后状态正确更新为未选中",
            "checked 从 true 变为 false，无异常报错",
            f"checked={cb1.get('checked')}",
            cb1.get("checked") is False,
            cb1,
        )

        # T06 重新勾选
        e2e.js_click(cdp, cb_sel)
        time.sleep(0.35)
        cb2 = dom_state(cdp, cb_sel)
        rec(
            "T06 重新勾选后状态正确恢复为选中",
            "checked 从 false 变为 true",
            f"checked={cb2.get('checked')}",
            cb2.get("checked") is True,
            cb2,
        )

        # T07 快捷按钮对勾选状态的影响
        e2e.js_click(cdp, "#es-mkv-btn-select-none")
        time.sleep(0.25)
        cb_none = dom_state(cdp, cb_sel).get("checked")
        e2e.js_click(cdp, "#es-mkv-btn-select-default")
        time.sleep(0.25)
        cb_def = dom_state(cdp, cb_sel).get("checked")
        e2e.js_click(cdp, "#es-mkv-btn-select-all-text")
        time.sleep(0.25)
        cb_all = dom_state(cdp, cb_sel).get("checked")
        rec(
            "T07 清空选择 / 默认推荐轨 / 全选文本轨状态联动",
            "依次得到 false / true / true",
            f"清空={cb_none}, 默认推荐={cb_def}, 全选文本={cb_all}",
            (cb_none, cb_def, cb_all) == (False, True, True),
        )

        # T08 激活勾选框
        act = dom_state(cdp, "#es-mkv-auto-activate")
        e2e.js_click(cdp, "#es-mkv-auto-activate")
        time.sleep(0.25)
        act_off = dom_state(cdp, "#es-mkv-auto-activate").get("checked")
        e2e.js_click(cdp, "#es-mkv-auto-activate")
        time.sleep(0.25)
        act_on = dom_state(cdp, "#es-mkv-auto-activate").get("checked")
        rec(
            "T08 「导入后设为当前激活字幕」勾选框存在且可双向切换",
            "项目无激活轨时默认 true，取消→false，恢复→true",
            f"initial={act.get('checked')}, off={act_off}, on={act_on}",
            act.get("checked") is True and act_off is False and act_on is True,
        )

        # T09 真实导入所选文本轨
        t0 = time.time()
        e2e.js_click(cdp, "#es-mkv-btn-import-selected-text")
        imported = False
        while time.time() - t0 < 180:
            pj_now = json.loads((iso_proj / "project.json").read_text(encoding="utf-8"))
            trs = pj_now.get("subtitleTracks") or []
            if trs and trs[0].get("origin") == "mkv_embedded":
                imported = True
                break
            time.sleep(1.0)
        pj_after = json.loads((iso_proj / "project.json").read_text(encoding="utf-8"))
        trs_after = pj_after.get("subtitleTracks") or []
        notice = dom_state(cdp, "#es-mkv-notice").get("text", "")
        orig_content = ""
        if trs_after:
            op = iso_proj / trs_after[0]["originalRelPath"]
            if op.is_file():
                orig_content = op.read_text(encoding="utf-8", errors="replace").strip()
        rec(
            "T09 勾选后点击「导入所选文本字幕」能真实提取并注册独立轨道",
            "project.json 生成 1 条 origin=mkv_embedded 轨道、ffStreamIndex=2、original_1.srt 含首句字幕",
            f"imported={imported}, trackCount={len(trs_after)}, ffIndex={(trs_after[0].get('mkvMeta') or {}).get('ffStreamIndex') if trs_after else None}, notice={notice!r}",
            bool(imported and len(trs_after) == 1
                 and (trs_after[0].get("mkvMeta") or {}).get("ffStreamIndex") == 2
                 and "MRS HUGHES: Hurry up girls, come on." in orig_content),
            {"elapsedSec": round(time.time() - t0, 1), "originalSnippet": orig_content[:150]},
        )

        # T10 右侧字幕区显示与 20px 规范
        e2e.js_click(cdp, "#es-mkv-btn-skip")
        time.sleep(0.8)
        track_options = cdp.eval(
            """Array.from(document.querySelectorAll('#es-sub-track-select option')).map(o => o.textContent.trim())"""
        ) or []
        font_px = cdp.eval(
            """(() => { const e = document.querySelector('.es-sub-text'); return e ? e.getAttribute('data-font-px') : null; })()"""
        )
        doc = e2e.invoke(cdp, "load_subtitles", {"projectId": PID}).get("value") or {}
        cues = doc.get("cues") or []
        first_text = cues[0].get("text") if cues else None
        rec(
            "T10 导入轨道在右侧字幕区可选中并显示 20px 字幕内容",
            "轨道下拉含 MKV 内嵌轨、正文 data-font-px=20、首句为 MRS HUGHES...",
            f"options={track_options}, fontPx={font_px}, cueCount={len(cues)}, first={first_text!r}",
            bool(any("MKV" in str(o) for o in track_options) and font_px == "20"
                 and first_text and "MRS HUGHES" in first_text),
        )

        close_res = e2e.close_app(proc, app_pid)
        proc = None
        cdp = None

        # T11 对照：用户实际运行的旧安装版
        run_dir_old = run_dir.parent / (run_dir.name + "-old-installed")
        appdata_o, udf_o, _ = setup_isolated_library(run_dir_old)
        port_o = free_port()
        proc_o, _hwnd_o, cdp_o = e2e.start_app(OLD_EXE, appdata_o, udf_o, run_dir_old, port_o, packaged=False)
        try:
            assert wait_for(cdp_o, "!!document.getElementById('es-btn-import')", 45)
            e2e.open_project_ui(cdp_o, e2e.find_main_hwnd(proc_o.pid), appdata_o, PID)
            time.sleep(0.6)
            old_expanded = ensure_right_panel(cdp_o)
            time.sleep(0.4)
            old_icon = dom_state(cdp_o, "#es-btn-mkv-subtitles")
            old_modal = bool(cdp_o.eval("!!document.querySelector('.es-mkv-section, #es-mkv-subtitle-modal')"))
            rec(
                "T11 对照：D:\\Program Files\\EnglishShadow 1.1.0 旧安装版不含 MKV 入口",
                "#es-btn-mkv-subtitles 不存在（解释用户为何找不到图标/勾选控件）",
                f"exists={old_icon.get('exists')}, mkvSection={old_modal}",
                old_icon.get("exists") is False and not old_modal,
                {**old_icon, "rightPanelExpandedByTest": old_expanded},
            )
        finally:
            e2e.close_app(proc_o, proc_o.pid)
            proc_o = None
            cdp_o = None

        passed = sum(1 for r in RESULTS if r["verdict"] == "PASS")
        out = {
            "target": "Video_001 (真实项目只读复制 + 原 MKV NTFS 硬链接隔离测试)",
            "newExe": str(NEW_EXE),
            "oldExe": str(OLD_EXE),
            "runDir": str(run_dir),
            "summary": {"total": len(RESULTS), "passed": passed, "failed": len(RESULTS) - passed,
                        "allPassed": passed == len(RESULTS)},
            "results": RESULTS,
        }
        OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\nSUMMARY:", json.dumps(out["summary"], ensure_ascii=False), flush=True)
        print("EVIDENCE:", OUT_JSON, flush=True)
    finally:
        if proc is not None and proc.poll() is None:
            try:
                e2e.close_app(proc, proc.pid)
            except Exception:
                pass


if __name__ == "__main__":
    main()
