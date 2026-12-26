#!/usr/bin/env python3
"""Windows 原生通用文件对话框（#32770）自动化：直接操作文件名内部 Edit 并物理回车确认/取消。"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_void_p]
user32.SendMessageW.restype = ctypes.c_ssize_t
WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B


def _enum_top_level_windows() -> list[int]:
    hwnds: list[int] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, lparam):
        hwnds.append(int(hwnd))
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return hwnds


def _all_descendants(hwnd: int) -> list[int]:
    out: list[int] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(h, lp):
        out.append(int(h))
        return True

    user32.EnumChildWindows(hwnd, WNDENUMPROC(cb), 0)
    return out


def _class_name(h: int) -> str:
    buf = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(h, buf, 64)
    return buf.value


def _pid_of(h: int) -> int:
    wpid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(h, ctypes.byref(wpid))
    return int(wpid.value)


def find_file_dialog(pid: int | None) -> int | None:
    dialogs = []
    for h in _enum_top_level_windows():
        if user32.IsWindowVisible(h) and _class_name(h) == '#32770':
            dialogs.append(h)
    if not dialogs:
        return None
    if pid is not None:
        for h in dialogs:
            if _pid_of(h) == int(pid):
                return h
    return dialogs[0]


def _filename_edit(hwnd: int) -> int | None:
    edits = []
    for h in _all_descendants(hwnd):
        if _class_name(h) == 'Edit' and user32.IsWindowVisible(h):
            r = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            edits.append((int(r.top), int(r.right - r.left), h))
    if not edits:
        return None
    # 取位置最靠下（文件名输入框在底部，地址栏在顶部）的可见 Edit
    edits.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return edits[0][2]


def set_filename(hwnd: int, file_path: str) -> bool:
    edit = _filename_edit(hwnd)
    if edit:
        user32.SendMessageW(edit, WM_SETTEXT, 0, ctypes.c_wchar_p(file_path))
        time.sleep(0.15)
        buf = ctypes.create_unicode_buffer(2048)
        user32.SendMessageW(edit, WM_GETTEXT, 2048, buf)
        got = buf.value
        if got == file_path:
            return True
        # 若未写入（ComboBox 特殊过滤），再尝试 SetDlgItemTextW 兜底
    ok = bool(user32.SetDlgItemTextW(hwnd, 1148, file_path))
    time.sleep(0.15)
    return ok


def press_enter_foreground(hwnd: int) -> None:
    user32.SetForegroundWindow(hwnd)
    user32.BringWindowToTop(hwnd)
    time.sleep(0.12)
    user32.keybd_event(VK_RETURN, 0x1C, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(VK_RETURN, 0x1C, 2, 0)
    time.sleep(0.2)


def click_dialog_id(hwnd: int, ctrl_id: int) -> bool:
    btn = user32.GetDlgItem(hwnd, ctrl_id)
    if not btn:
        return False
    user32.SendMessageW(btn, 0x00F5, 0, 0)
    user32.PostMessageW(hwnd, 0x0111, ctrl_id, btn)
    return True


def submit_file_dialog(pid: int, file_path: str | None, is_save: bool, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    dlg = None
    while time.time() < deadline:
        dlg = find_file_dialog(pid)
        if dlg:
            break
        time.sleep(0.15)
    if not dlg:
        return False

    if file_path is None:
        user32.SetForegroundWindow(dlg)
        time.sleep(0.1)
        user32.keybd_event(VK_ESCAPE, 0x01, 0, 0)
        user32.keybd_event(VK_ESCAPE, 0x01, 2, 0)
        t0 = time.time()
        while time.time() - t0 < 4:
            if not user32.IsWindow(dlg):
                return True
            time.sleep(0.1)
        click_dialog_id(dlg, 2)
        return not user32.IsWindow(dlg)

    ok_set = set_filename(dlg, file_path)
    if not ok_set:
        # 最后兜底取消，不悬挂模态框
        press_enter_foreground(dlg)
        return False

    # 先点 IDOK（或直发回车）
    press_enter_foreground(dlg)

    t0 = time.time()
    while time.time() - t0 < 8:
        if not user32.IsWindow(dlg):
            # 检查是否还有覆盖确认提示框，按回车确认覆盖（默认按钮为是）
            t_small = time.time()
            while time.time() - t_small < 1.2:
                other = None
                for h in _enum_top_level_windows():
                    if user32.IsWindowVisible(h) and _class_name(h) == '#32770' and _pid_of(h) == _pid_of(h):
                        if h != dlg and _pid_of(h) == int(pid):
                            other = h
                            break
                if other:
                    press_enter_foreground(other)
                time.sleep(0.15)
            return not user32.IsWindow(dlg)
        # 若原对话框仍开着，再补一次 IDOK 消息或回车
        if not click_dialog_id(dlg, 1):
            press_enter_foreground(dlg)
        time.sleep(0.5)
    return not user32.IsWindow(dlg)
