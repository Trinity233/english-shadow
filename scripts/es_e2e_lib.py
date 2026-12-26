# -*- coding: utf-8 -*-
"""English Shadow 专项迭代真实桌面 E2E 驱动辅助库。
- 通过 WebView2 官方 CDP（--remote-debugging-port）读取真实 DOM / getComputedStyle / 媒体元素状态。
- 通过 Win32 user32 物理输入（SetCursorPos/mouse_event/keybd_event）执行真实鼠标点击、右键、滚轮、键盘快捷键。
- 通过 Win32 GetCursorInfo(CURSOR_SHOWING) 读取操作系统真实光标显隐标志（非应用内部变量）。
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import time
import urllib.request
from ctypes import wintypes

import websocket
from PIL import ImageGrab

user32 = ctypes.windll.user32
# 关键：测试进程必须感知 DPI，否则 SetCursorPos/ClientToScreen 会被系统按缩放比虚拟化导致点击偏移
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
kernel32 = ctypes.windll.kernel32

WM_INPUTLANGCHANGEREQUEST = 0x0050
KLF_ACTIVATE = 0x00000001
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
KEYEVENTF_KEYUP = 0x0002

VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_SHIFT = 0x10
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_DELETE = 0x2E
VK_F11 = 0x7A

CURSOR_SHOWING = 0x00000001


class POINT(ctypes.Structure):
    _fields_ = [('x', wintypes.LONG), ('y', wintypes.LONG)]


class CURSORINFO(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD),
        ('flags', wintypes.DWORD),
        ('hCursor', wintypes.HANDLE),
        ('ptScreenPos', POINT),
    ]


def get_cursor_state() -> tuple[bool, int | None]:
    ci = CURSORINFO()
    ci.cbSize = ctypes.sizeof(CURSORINFO)
    ok = user32.GetCursorInfo(ctypes.byref(ci))
    if not ok:
        raise RuntimeError('GetCursorInfo failed')
    return bool(ci.flags & CURSOR_SHOWING), ci.hCursor


def os_cursor_showing() -> bool:
    return get_cursor_state()[0]


def find_app_hwnd() -> int:
    hwnd = user32.FindWindowW(None, 'English Shadow')
    if hwnd:
        return hwnd
    # 遍历查找包含标题的顶层窗口
    result = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, l):
        if user32.IsWindowVisible(h):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(h, buf, 256)
            if buf.value == 'English Shadow':
                result.append(h)
        return True

    user32.EnumWindows(cb, 0)
    return result[0] if result else 0


def find_webview_child_hwnds(main_hwnd: int) -> list[int]:
    children = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, l):
        buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(h, buf, 128)
        if buf.value.startswith('Chrome_WidgetWin'):
            children.append(h)
        return True

    user32.EnumChildWindows(main_hwnd, cb, 0)
    return children


def force_us_layout():
    hkl = user32.LoadKeyboardLayoutW('00000409', KLF_ACTIVATE)
    hwnd = find_app_hwnd()
    if hwnd:
        user32.PostMessageW(hwnd, WM_INPUTLANGCHANGEREQUEST, 0, hkl)
        for c in find_webview_child_hwnds(hwnd):
            user32.PostMessageW(c, WM_INPUTLANGCHANGEREQUEST, 0, hkl)
    time.sleep(0.15)
    return hkl


def focus_app():
    hwnd = find_app_hwnd()
    if hwnd:
        user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE：最大化到工作区内，避免默认物理尺寸超出屏幕底部被任务栏遮挡
        user32.SetForegroundWindow(hwnd)
        user32.SetActiveWindow(hwnd)
        time.sleep(0.6)
    return hwnd


def webview_client_origin() -> tuple[int, int, float]:
    """返回 WebView 内容区左上角物理屏幕坐标与 devicePixelRatio（优先取 CDP screenX/DPR）。"""
    hwnd = find_app_hwnd()
    rect = wintypes.RECT()
    if hwnd:
        user32.GetClientRect(hwnd, ctypes.byref(rect))
        pt = POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        # WebView2 通常铺满整个主窗口客户区；检查 Chrome_WidgetWin 子窗口位置以更精确
        kids = find_webview_child_hwnds(hwnd)
        if kids:
            krect = wintypes.RECT()
            user32.GetClientRect(kids[0], ctypes.byref(krect))
            kpt = POINT(0, 0)
            user32.ClientToScreen(kids[0], ctypes.byref(kpt))
            return kpt.x, kpt.y, 1.5
        return pt.x, pt.y, 1.5
    return 0, 0, 1.5


def press_key(vk: int, ctrl: bool = False, alt: bool = False, shift: bool = False, hold_sec: float = 0.06):
    if ctrl:
        user32.keybd_event(VK_CONTROL, 0, 0, 0)
    if alt:
        user32.keybd_event(VK_MENU, 0, 0, 0)
    if shift:
        user32.keybd_event(VK_SHIFT, 0, 0, 0)
    time.sleep(0.03)
    scan = user32.MapVirtualKeyW(vk, 0)
    ext = 1 if vk in (0x2E, 0x2D, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2B, 0x6F) else 0
    user32.keybd_event(vk, scan, ext, 0)
    time.sleep(hold_sec)
    user32.keybd_event(vk, scan, 2 | ext, 0)
    if shift:
        user32.keybd_event(VK_SHIFT, 0, KEYEVENTF_KEYUP, 0)
    if alt:
        user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
    if ctrl:
        user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.08)


def type_ascii_keys(text: str):
    for ch in text:
        if ch == ' ':
            vk = VK_SPACE
        else:
            vk = ord(ch.upper())
        shift = ch.isupper()
        if shift:
            user32.keybd_event(VK_SHIFT, 0, 0, 0)
        user32.keybd_event(vk, 0, 0, 0)
        time.sleep(0.035)
        user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        if shift:
            user32.keybd_event(VK_SHIFT, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.04)


def physical_click(x: int, y: int, button: str = 'left', clicks: int = 1):
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.08)
    for _ in range(clicks):
        if button == 'left':
            user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
            time.sleep(0.05)
            user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        else:
            user32.mouse_event(MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
            time.sleep(0.05)
            user32.mouse_event(MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
        time.sleep(0.12)


def move_mouse_by(dx: int, dy: int):
    user32.mouse_event(MOUSEEVENTF_MOVE, dx, dy, 0, 0)


def wheel_mouse(delta: int):
    user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, int(delta), 0)


def drag_mouse(x1: int, y1: int, x2: int, y2: int, steps: int = 20):
    user32.SetCursorPos(int(x1), int(y1))
    time.sleep(0.15)
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.12)
    prev_x, prev_y = int(x1), int(y1)
    for i in range(1, steps + 1):
        xi = int(round(x1 + (x2 - x1) * i / steps))
        yi = int(round(y1 + (y2 - y1) * i / steps))
        dx, dy = xi - prev_x, yi - prev_y
        if dx != 0 or dy != 0:
            user32.mouse_event(MOUSEEVENTF_MOVE, dx, dy, 0, 0)
        prev_x, prev_y = xi, yi
        time.sleep(0.03)
    time.sleep(0.12)
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.2)


def screenshot(path: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img = ImageGrab.grab()
    img.save(path)


class CdpSession:
    def __init__(self, port: int = 9222, timeout: float = 25.0):
        self.port = port
        self.ws = None
        self._id = 0
        deadline = time.time() + timeout
        last_err = None
        while time.time() < deadline:
            try:
                self._connect_once(prefer_loaded=True)
                # 等待离开 about:blank 初始页
                self.wait_until(
                    "location.href !== 'about:blank' && document.readyState !== 'loading'",
                    timeout=timeout,
                )
                return
            except Exception as e:  # noqa: BLE001
                last_err = e
                self._close_ws()
            time.sleep(0.5)
        raise RuntimeError(f'Cannot connect to ready WebView2 CDP on port {port}: {last_err}')

    @staticmethod
    def _http_json(url: str):
        with urllib.request.urlopen(url, timeout=3) as resp:
            return json.loads(resp.read().decode('utf-8'))

    def _connect_once(self, prefer_loaded: bool = True):
        self._close_ws()
        targets = self._http_json(f'http://127.0.0.1:{self.port}/json/list')
        pages = [t for t in targets if t.get('type') == 'page' and 'devtools' not in t.get('url', '')]
        if prefer_loaded:
            non_blank = [t for t in pages if t.get('url') and t.get('url') != 'about:blank']
            if non_blank:
                pages = non_blank
        if not pages:
            raise RuntimeError('No CDP page targets yet')
        last_err = None
        for t in pages:
            try:
                self.ws = websocket.create_connection(
                    t['webSocketDebuggerUrl'],
                    timeout=15,
                    suppress_origin=True,
                    max_size=50 * 1024 * 1024,
                )
                self.ws.settimeout(20)
                return
            except Exception as e:  # noqa: BLE001
                last_err = e
        raise RuntimeError(f'All CDP page ws failed: {last_err}')

    def _close_ws(self):
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
            self.ws = None

    def send(self, method: str, params: dict | None = None, retries: int = 6) -> dict:
        last_err = None
        for attempt in range(retries + 1):
            try:
                if not self.ws:
                    self._connect_once(prefer_loaded=True)
                self._id += 1
                msg_id = self._id
                self.ws.send(json.dumps({'id': msg_id, 'method': method, 'params': params or {}}))
                while True:
                    raw = self.ws.recv()
                    data = json.loads(raw)
                    if data.get('id') == msg_id:
                        if 'error' in data:
                            err = data['error']
                            msg = str(err)
                            if ('Execution context was destroyed' in msg or 'Session closed' in msg or 'Target closed' in msg) and attempt < retries:
                                last_err = RuntimeError(msg)
                                self._close_ws()
                                time.sleep(0.5)
                                break
                            raise RuntimeError(f"CDP error {method}: {err}")
                        return data.get('result', {})
                continue
            except Exception as e:  # noqa: BLE001
                last_err = e
                self._close_ws()
                if attempt < retries:
                    time.sleep(0.6)
                    continue
                raise
        raise RuntimeError(f'CDP send failed after retries: {last_err}')

    def eval(self, expr: str, await_promise: bool = False):
        res = self.send(
            'Runtime.evaluate',
            {
                'expression': expr,
                'returnByValue': True,
                'awaitPromise': await_promise,
            },
        )
        if 'exceptionDetails' in res:
            raise RuntimeError(f"JS exception: {json.dumps(res['exceptionDetails'])[:500]} in {expr[:120]}")
        return res.get('result', {}).get('value')

    def wait_until(self, expr: str, timeout: float = 20.0, interval: float = 0.2) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self.eval(expr):
                    return True
            except Exception:
                pass
            time.sleep(interval)
        return False

    def rect(self, selector: str):
        """返回 selector 第一个元素中心点的屏幕物理像素坐标 (cx, cy) 及 CSS 矩形。"""
        info = self.eval(
            """(() => {
                const el = document.querySelector(%s);
                if (!el) return null;
                const r = el.getBoundingClientRect();
                return { left: r.left, top: r.top, width: r.width, height: r.height, dpr: window.devicePixelRatio || 1 };
            })()"""
            % json.dumps(selector)
        )
        if not info or info['width'] <= 0 or info['height'] <= 0:
            return None
        ox, oy, _ = webview_client_origin()
        dpr = info['dpr']
        cx = ox + (info['left'] + info['width'] / 2.0) * dpr
        cy = oy + (info['top'] + info['height'] / 2.0) * dpr
        return cx, cy, info

    def click(self, selector: str, button: str = 'left', timeout: float = 6.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = self.rect(selector)
            if r:
                in_view = self.eval(
                    f"(() => {{ const el = document.querySelector({json.dumps(selector)}); if(!el) return false; const b = el.getBoundingClientRect(); const cx = b.left + b.width/2, cy = b.top + b.height/2; return cx >= 2 && cx <= window.innerWidth - 2 && cy >= 2 && cy <= window.innerHeight - 2; }})()"
                )
                if in_view:
                    physical_click(r[0], r[1], button)
                    return True
                self.eval(f"document.querySelector({json.dumps(selector)})?.scrollIntoView({{block:'center'}})")
                time.sleep(0.2)
            # 虚拟列表项暂不在 DOM 时滚到列表顶部尝试挂载顶部项
            self.eval("document.querySelector('.es-subtitle-body') && (document.querySelector('.es-subtitle-body').scrollTop = 0)")
            time.sleep(0.2)
        raise RuntimeError(f'Cannot physically click selector (not visible): {selector}')

    def right_click(self, selector: str, offset_x: float = 0.0, timeout: float = 6.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = self.rect(selector)
            if r:
                physical_click(r[0] + offset_x, r[1], 'right')
                time.sleep(0.25)
                return True
            time.sleep(0.2)
        raise RuntimeError(f'Cannot physically right-click selector: {selector}')

    def shot(self, path: str):
        # 通过 CDP Page.captureScreenshot 截取 WebView 页面，不触发任何 DWM/显示模式副作用或合成鼠标事件
        os.makedirs(os.path.dirname(path), exist_ok=True)
        res = self.send('Page.captureScreenshot', {'format': 'png'})
        with open(path, 'wb') as f:
            f.write(base64.b64decode(res['data']))

    def close(self):
        self._close_ws()
