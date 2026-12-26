#!/usr/bin/env python3
"""
本机 OpenAI 兼容 HTTP 协议测试服务器（仅供自动化验收使用，明确不是云端大模型）。

用途：测试生产链路 Rust -> Python stdlib 客户端的真实 HTTPS/HTTP 行为：
- 请求鉴权头是否携带、密钥泄露防护（401 回显脱敏、跨站重定向拦截）；
- 超时处理、非 JSON 响应处理、本地 Schema/危险字段拒绝与一次纠错重试；
- 隐私边界断言（请求体中不得出现视频文件名、字幕正文或项目路径）。

所有请求只记录在内存供测试断言，不落盘完整 API Key。
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class MockOpenAIServer:
    def __init__(self, test_key: str):
        self.test_key = test_key
        self.state: dict[str, Any] = {'mode': 'valid_theme'}
        self.requests: list[dict[str, Any]] = []
        self.redirect_hits: list[dict[str, Any]] = []
        self._lock = threading.Lock()

        outer = self

        class MainHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return  # 不往测试控制台打可能含敏感内容的访问日志

            def _send_json(self, code: int, obj: Any, extra_headers: dict[str, str] | None = None) -> None:
                body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith('/steal'):
                    with outer._lock:
                        outer.redirect_hits.append({
                            'path': self.path,
                            'hasAuth': bool(self.headers.get('Authorization')),
                        })
                self._send_json(404, {'error': 'not found'})

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(min(length, 8 * 1024 * 1024))
                auth = self.headers.get('Authorization') or ''
                try:
                    payload = json.loads(raw.decode('utf-8'))
                except Exception:
                    payload = {'_parseError': True}

                with outer._lock:
                    req_index = len(outer.requests)
                    outer.requests.append({
                        'index': req_index,
                        'path': self.path,
                        'authEqualsExpected': auth == f'Bearer {outer.test_key}',
                        'authPresent': bool(auth),
                        'payload': payload,
                        'time': time.time(),
                    })
                    mode = outer.state['mode']
                    n_valid = int(outer.state.get('nValidResponses', 1))
                    override_theme = outer.state.get('overrideTheme')

                if self.path.startswith('/steal'):
                    with outer._lock:
                        outer.redirect_hits.append({
                            'path': self.path,
                            'hasAuth': bool(auth),
                        })
                    self._send_json(200, {'ok': True})
                    return

                if mode == 'wrong_key':
                    # 故意在错误体里回显收到的密钥，验证客户端脱敏
                    leak_body = {'error': {'message': f'Invalid token provided: {auth}', 'type': 'invalid_request_error'}}
                    self._send_json(401, leak_body)
                    return

                if mode == 'slow_timeout':
                    time.sleep(float(outer.state.get('sleepSec', 8)))
                    self._send_json(200, outer._completion('OK'))
                    return

                if mode == 'redirect':
                    self.send_response(302)
                    self.send_header('Location', outer.state['redirectTo'])
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return

                if mode == 'non_json_http':
                    body = b'<html><body>Bad Gateway</body></html>'
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                # 主题生成相关模式：根据请求 messages 中是否含纠错指令决定第几次尝试
                user_text = '\n'.join(
                    str(m.get('content', '')) for m in payload.get('messages', []) if isinstance(m, dict)
                )
                is_retry = ('修正' in user_text and '校验' in user_text) or ('validation' in user_text.lower()) or req_index > 0 and mode == 'invalid_json'
                if 'attempt' not in outer.state:
                    outer.state['attempt'] = 0
                outer.state['attempt'] += 1
                attempt_no = outer.state['attempt']

                if mode == 'valid_theme':
                    theme = override_theme or outer._derive_valid_theme(user_text, 'Mock 深色蓝灰极简')
                    content = '```json\n' + json.dumps(theme, ensure_ascii=False) + '\n```'
                    self._send_json(200, outer._completion(content))
                    return

                if mode == 'invalid_json':
                    self._send_json(200, outer._completion('抱歉，我不能输出 JSON，这是纯文字说明。'))
                    return

                if mode == 'bad_schema_once':
                    if attempt_no == 1:
                        bad = outer._derive_valid_theme(user_text, 'Bad Schema 第一次')
                        bad['schemaVersion'] = 99
                        bad['unknownEvilField'] = '<script>alert(1)</script>'
                        self._send_json(200, outer._completion(json.dumps(bad, ensure_ascii=False)))
                        return
                    good = outer._derive_valid_theme(user_text, '纠错后蓝灰主题')
                    self._send_json(200, outer._completion('```json\n' + json.dumps(good, ensure_ascii=False) + '\n```'))
                    return

                if mode == 'bad_schema_twice':
                    bad = outer._derive_valid_theme(user_text, '永远非法主题')
                    bad['designTokens']['colors']['accentColor'] = 'url(javascript:alert(1))'
                    bad['unsupportedCustomField'] = 123
                    self._send_json(200, outer._completion(json.dumps(bad, ensure_ascii=False)))
                    return

                if mode == 'script_theme':
                    bad = outer._derive_valid_theme(user_text, '恶意脚本主题')
                    bad['onclick'] = 'alert(1)'
                    self._send_json(200, outer._completion(json.dumps(bad, ensure_ascii=False)))
                    return

                self._send_json(200, outer._completion('OK'))

        class RedirectHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                with outer._lock:
                    outer.redirect_hits.append({'path': self.path, 'hasAuth': bool(self.headers.get('Authorization'))})
                self.send_response(200)
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'{}')

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get('Content-Length') or 0)
                if length:
                    self.rfile.read(min(length, 1_000_000))
                with outer._lock:
                    outer.redirect_hits.append({'path': self.path, 'hasAuth': bool(self.headers.get('Authorization'))})
                self.send_response(200)
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'{}')

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), MainHandler)
        self.redirect_server = ThreadingHTTPServer(('127.0.0.1', 0), RedirectHandler)
        self.port = int(self.server.server_address[1])
        self.redirect_port = int(self.redirect_server.server_address[1])
        self.base_url = f'http://127.0.0.1:{self.port}/v1'
        self.state['redirectTo'] = f'http://127.0.0.1:{self.redirect_port}/steal'
        self._threads: list[threading.Thread] = []

    def _completion(self, content: str) -> dict[str, Any]:
        return {
            'id': 'chatcmpl-mock-local',
            'object': 'chat.completion',
            'created': int(time.time()),
            'model': 'mock-local-model',
            'choices': [
                {
                    'index': 0,
                    'message': {'role': 'assistant', 'content': content},
                    'finish_reason': 'stop',
                }
            ],
            'usage': {'prompt_tokens': 120, 'completion_tokens': 80, 'total_tokens': 200},
        }

    def _derive_valid_theme(self, user_text: str, name: str) -> dict[str, Any]:
        # 模拟“大模型只返回结构化主题 JSON 数据”，使用内置完整合法令牌集合并按描述改色
        theme = {
            'format': 'english-shadow-theme',
            'schemaVersion': 1,
            'themeId': 'mock-obsidian-bluegray',
            'name': name,
            'description': '本地协议测试服务生成的结构化主题响应',
            'appearance': {'mode': 'dark'},
            'designTokens': {
                'colors': {
                    'appBackground': '#171A21',
                    'panelBackground': '#20242E',
                    'secondaryBackground': '#282D3A',
                    'primaryText': '#E6E9F0',
                    'secondaryText': '#A3AAB8',
                    'borderColor': '#303645',
                    'accentColor': '#7E97D6',
                    'successColor': '#4FB286',
                    'warningColor': '#D6A84B',
                    'errorColor': '#D65F5F',
                    'waveformColors': {
                        'background': '#4C607A',
                        'backgroundTrack': '#2D3645',
                        'originalVoice': '#7E97D6',
                        'recording': '#4FB286',
                        'playhead': '#E6E9F0',
                        'clipHighlight': '#33405A',
                        'gridLine': '#2B3140',
                        'selectedTrack': '#3B4760',
                    },
                },
                'typography': {
                    'fontSize': 'medium',
                    'lineHeight': 1.5,
                },
                'components': {
                    'borderRadius': 'small',
                    'buttonStyle': 'minimal',
                    'panelStyle': 'bordered',
                },
            },
            'optionalLayoutPreset': {'preset': 'wide-subtitle'},
        }
        # 若请求中带有当前主题 JSON，把其 designTokens 补进来模拟模型基于当前主题修改（并保留测试改色）
        return theme

    def start(self) -> None:
        for srv in (self.server, self.redirect_server):
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            self._threads.append(t)

    def set_mode(self, mode: str, **extra: Any) -> None:
        with self._lock:
            self.state = {'mode': mode, **extra}
            self.requests.clear()
            self.redirect_hits.clear()

    def stop(self) -> None:
        self.server.shutdown()
        self.redirect_server.shutdown()
        self.server.server_close()
        self.redirect_server.server_close()
