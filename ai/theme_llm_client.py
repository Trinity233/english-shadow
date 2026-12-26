#!/usr/bin/env python3
"""English Shadow AI Theme Studio —— OpenAI 兼容 chat/completions 最小客户端。

只使用 Python 标准库。
通信协议：
  stdin  -> 单行/多行 JSON 请求对象
  stdout -> 单行 JSON 响应对象（绝不输出调试文本）
  stderr -> 不输出任何可能包含密钥的信息

安全约束：
  - 仅允许 https:// 公网/自定义域名；http:// 仅允许本机回环地址 (127.0.0.1 / localhost / [::1])；
  - 拒绝所有 HTTP 重定向（301/302/303/307/308），防止 Authorization 或 POST body 被带向其它站点；
  - 所有错误文本与响应预览均对 apiKey（含 URL 编码形式）脱敏。
"""

import json
import socket
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_ERROR_BODY_BYTES = 8 * 1024
REDACTED = "***REDACTED***"
LOCAL_HTTP_HOSTS = {"127.0.0.1", "localhost", "::1"}
REDIRECT_STATUSES = {301, 302, 303, 307, 308}


def redact(text: object, api_key: str) -> str:
    """移除文本中可能出现的明文密钥及其 URL 编码形式。"""
    result = "" if text is None else str(text)
    if api_key:
        result = result.replace(api_key, REDACTED)
        quoted = urllib.parse.quote(api_key, safe="")
        if quoted and quoted != api_key:
            result = result.replace(quoted, REDACTED)
    return result


def build_chat_url(endpoint: str) -> tuple[str | None, str | None, str | None]:
    """规范化 chat/completions URL；返回 (url, error_kind, error_message)。"""
    raw = (endpoint or "").strip()
    if not raw:
        return None, "invalid_request", "API Endpoint 不能为空"
    if any(ch in raw for ch in ("\r", "\n", "\t", " ")):
        return None, "invalid_request", "API Endpoint 不能包含空白字符"
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return None, "invalid_request", "API Endpoint URL 格式非法"
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    if not host:
        return None, "invalid_request", "API Endpoint 缺少主机地址"
    if scheme == "http":
        if host not in LOCAL_HTTP_HOSTS:
            return None, "insecure_url", (
                "安全限制：非本机地址必须使用 HTTPS，禁止通过明文 HTTP 发送 API Key"
            )
    elif scheme != "https":
        return None, "insecure_url", "API Endpoint 仅支持 https://（本机回环服务可用 http://）"
    if parts.username is not None or parts.password is not None:
        return None, "invalid_request", "API Endpoint 不允许内嵌用户名或密码"

    base_path = (parts.path or "").rstrip("/")
    if base_path.lower().endswith("/chat/completions"):
        final_path = base_path
    elif not base_path:
        final_path = "/v1/chat/completions"
    else:
        final_path = base_path + "/chat/completions"

    url = urllib.parse.urlunsplit((scheme, parts.netloc, final_path, parts.query, ""))
    return url, None, None


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁止一切自动重定向，避免 POST body 或 Authorization 随 302 泄漏。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: N802
        return None


def _is_timeout(exc: BaseException) -> bool:
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return True
    reason = getattr(exc, "reason", None)
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return True
    text = f"{exc} {reason or ''}".lower()
    return "timed out" in text or "timeout" in text and "ssl" not in text


def _extract_content(data: dict) -> str | None:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    message = first.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for seg in content:
            if isinstance(seg, dict) and seg.get("type") == "text" and isinstance(seg.get("text"), str):
                parts.append(seg["text"])
        return "".join(parts) if parts else None
    return None


def handle_request(req: dict) -> dict:
    api_key = str(req.get("apiKey") or "")
    endpoint = str(req.get("endpoint") or "")
    model = str(req.get("model") or "").strip()
    messages = req.get("messages")
    timeout_sec = req.get("timeoutSec", 60)
    max_tokens = req.get("maxTokens", 2000)
    temperature = req.get("temperature", 0.3)

    try:
        timeout_sec = float(timeout_sec)
        if timeout_sec <= 0 or timeout_sec > 600:
            timeout_sec = 60.0
    except (TypeError, ValueError):
        timeout_sec = 60.0
    try:
        max_tokens = int(max_tokens)
        if max_tokens < 1:
            max_tokens = 2000
        max_tokens = min(max_tokens, 32000)
    except (TypeError, ValueError):
        max_tokens = 2000
    try:
        temperature = float(temperature)
    except (TypeError, ValueError):
        temperature = 0.3

    url, url_kind, url_err = build_chat_url(endpoint)
    if url_err:
        return {"ok": False, "kind": url_kind or "invalid_request", "message": url_err}

    if not model:
        return {"ok": False, "kind": "invalid_request", "message": "模型名称不能为空"}
    if not isinstance(messages, list) or not messages:
        return {"ok": False, "kind": "invalid_request", "message": "messages 必须是非空数组"}

    body_obj = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    body_bytes = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    opener = urllib.request.build_opener(_NoRedirectHandler())
    request = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")

    try:
        with opener.open(request, timeout=timeout_sec) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        try:
            err_raw = exc.read(MAX_ERROR_BODY_BYTES)
        except Exception:
            err_raw = b""
        finally:
            try:
                exc.close()
            except Exception:
                pass
        err_text = err_raw.decode("utf-8", errors="replace")
        # 兼容部分网关把密钥放进 message 字段的情况：提取 message 再脱敏，也可直接附截断文本
        detail = redact(err_text[:600], api_key)
        try:
            parsed_err = json.loads(err_text)
            if isinstance(parsed_err, dict) and isinstance(parsed_err.get("error"), dict):
                inner_msg = parsed_err["error"].get("message")
                if inner_msg:
                    detail = redact(inner_msg, api_key)[:400]
        except Exception:
            pass
        if status in REDIRECT_STATUSES:
            return {
                "ok": False,
                "kind": "redirect_blocked",
                "status": status,
                "message": f"目标服务返回 HTTP {status} 重定向。为防止 API Key 随跳转泄露，已拒绝跟随重定向。",
            }
        kind = "auth_error" if status in (401, 403) else "http_error"
        return {
            "ok": False,
            "kind": kind,
            "status": status,
            "message": f"HTTP {status}: {detail}" if detail else f"HTTP {status} 请求失败",
        }
    except Exception as exc:  # noqa: BLE001 - 统一收敛为结构化错误，绝不打印 traceback
        if _is_timeout(exc):
            return {
                "ok": False,
                "kind": "timeout",
                "message": f"请求超时：服务在 {timeout_sec:g} 秒内未响应，请检查网络或调大超时时间",
            }
        reason = getattr(exc, "reason", None)
        reason_text = redact(str(reason or exc), api_key)
        is_ssl = isinstance(exc, ssl.SSLError) or isinstance(reason, ssl.SSLError) or "certificate" in reason_text.lower()
        msg = f"网络连接失败：{reason_text}"
        if is_ssl:
            msg = f"TLS/证书校验失败：{reason_text}"
        return {"ok": False, "kind": "network_error", "message": redact(msg, api_key)}

    if len(raw) > MAX_RESPONSE_BYTES:
        return {
            "ok": False,
            "kind": "response_too_large",
            "message": "服务响应超过 4MB 大小上限，已拒绝处理",
        }

    text = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
    except Exception:
        preview = redact(text[:400], api_key)
        return {
            "ok": False,
            "kind": "invalid_response",
            "message": f"服务返回的内容不是合法 JSON：{preview}",
        }

    if not isinstance(data, dict):
        return {"ok": False, "kind": "invalid_response", "message": "服务返回的 JSON 不是对象"}

    content = _extract_content(data)
    if content is None:
        preview = redact(text[:400], api_key)
        return {
            "ok": False,
            "kind": "invalid_response",
            "message": f"服务响应缺少 choices[0].message.content：{preview}",
        }

    usage = data.get("usage")
    return {
        "ok": True,
        "content": content,
        "model": data.get("model") if isinstance(data.get("model"), str) and data.get("model") else model,
        "responseId": data.get("id") if isinstance(data.get("id"), str) else "",
        "usage": usage if isinstance(usage, dict) else {},
    }


def main() -> None:
    # Windows 下 stdin/stdout 默认编码可能是 GBK，强制 UTF-8 与 Rust 端一致
    try:
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    api_key = ""
    result: dict
    try:
        raw_input = sys.stdin.read(8 * 1024 * 1024 + 1)
        if len(raw_input.encode("utf-8", errors="replace")) > 8 * 1024 * 1024:
            result = {"ok": False, "kind": "invalid_request", "message": "请求载荷超过 8MB 限制"}
        else:
            payload = json.loads(raw_input)
            if not isinstance(payload, dict):
                result = {"ok": False, "kind": "invalid_request", "message": "请求必须是 JSON 对象"}
            else:
                api_key = str(payload.get("apiKey") or "")
                result = handle_request(payload)
    except json.JSONDecodeError:
        result = {"ok": False, "kind": "invalid_request", "message": "stdin 不是合法 JSON"}
    except Exception as exc:  # noqa: BLE001
        result = {
            "ok": False,
            "kind": "client_error",
            "message": redact(f"客户端处理失败：{type(exc).__name__}: {exc}", api_key),
        }

    out = json.dumps(result, ensure_ascii=False)
    # 最后一道防线：序列化后的 JSON 字符串中若意外出现密钥原文也统一替换
    if api_key and api_key in out:
        out = out.replace(api_key, REDACTED)
    sys.stdout.write(out + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
