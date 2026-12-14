"""Outbound notification transports. Never include destination secrets in a receipt."""

import http.client
import ipaddress
import json
import re
import socket
import ssl
from urllib.parse import urlencode, urlsplit

CHANNEL_NAMES = {"serverchan": "Server 酱", "pushplus": "PushPlus", "webhook": "Webhook"}
VARIABLE = re.compile(
    r"\{\{(title|content|html|account|task|status|run_id|report|started_at|finished_at|"
    r"elapsed_seconds|steps|balance|free_minutes|paid_minutes|membership_status|"
    r"membership_days|membership_expires_at)\}\}"
)
DEFAULT_BODY = {
    name: "{{" + name + "}}" for name in ("title", "content", "account", "task", "status", "run_id", "report")
}


def webhook_address(value):
    try:
        url = urlsplit(value)
        port = url.port
        if (
            url.scheme in {"http", "https"}
            and url.hostname
            and url.username is None
            and url.password is None
            and not url.fragment
            and port != 0
            and all(ord(c) > 32 and ord(c) != 127 for c in value)
        ):
            return url
    except ValueError:
        pass
    raise ValueError("Webhook 地址需要完整的 HTTP 或 HTTPS URL")


def webhook_headers(raw):
    try:
        headers = json.loads(raw or "{}")
        blocked = {
            "host",
            "content-length",
            "transfer-encoding",
            "connection",
            "upgrade",
            "expect",
            "trailer",
        }
        if not isinstance(headers, dict) or len(headers) > 24:
            raise ValueError
        for key, value in headers.items():
            if (
                not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key)
                or key.lower() in blocked
                or key.lower().startswith("proxy-")
                or not isinstance(value, str)
                or not value.isascii()
                or any(ord(c) < 32 or ord(c) == 127 for c in value)
            ):
                raise ValueError
        return headers
    except ValueError:
        raise ValueError("请求头应为 JSON 对象，每个值为单行文本") from None


def webhook_body(raw, fmt):
    if fmt == "text":
        return raw or "{{content}}"
    try:
        return json.loads(raw) if raw else DEFAULT_BODY
    except (ValueError, RecursionError):
        raise ValueError("Webhook 请求体需要有效的 JSON") from None


def render(value, fields, *, typed=True):
    if isinstance(value, str):
        if typed and (match := VARIABLE.fullmatch(value)):
            return fields.get(match[1])

        def substitute(match):
            item = fields.get(match[1])
            return item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)

        return VARIABLE.sub(substitute, value)
    if isinstance(value, list):
        return [render(item, fields) for item in value]
    if isinstance(value, dict):
        return {key: render(item, fields) for key, item in value.items()}
    return value


def public_socket(host, port, timeout):
    # Shared links may configure internet receivers. Connect to the already
    # checked numeric address so a second DNS lookup cannot change the target.
    for family, typ, proto, _, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(address[0])
        if not ip.is_global or ip.is_multicast:
            continue
        sock = socket.socket(family, typ, proto)
        try:
            sock.settimeout(timeout)
            sock.connect(address)
            return sock
        except OSError:
            sock.close()
    raise ValueError("此地址无法从账号分享入口访问")


def request(url, method, headers, body, *, public_only=False, read_json=False):
    dest = webhook_address(url)
    encrypted = dest.scheme == "https"
    port = dest.port or (443 if encrypted else 80)
    conn_type = http.client.HTTPSConnection if encrypted else http.client.HTTPConnection
    connection = conn_type(dest.hostname, port, timeout=5)
    try:
        if public_only:
            sock = public_socket(dest.hostname, port, 5)
            connection.sock = sock
            if encrypted:
                connection.sock = ssl.create_default_context().wrap_socket(
                    sock, server_hostname=dest.hostname
                )
        path = dest.path or "/"
        if dest.query:
            path += "?" + dest.query
        connection.request(method, path, body=body, headers=headers)
        reply = connection.getresponse()
        if not 200 <= reply.status < 300:
            return False, f"接收端返回 HTTP {reply.status}"
        if read_json:
            return True, json.loads(reply.read(16384))
        return True, None
    finally:
        connection.close()


def deliver(channel, config, fields):
    try:
        if channel == "serverchan":
            key = config["serverchan_key"]
            sc3 = re.fullmatch(r"sctp(\d+)t[A-Za-z0-9_-]+", key)
            host = f"https://{sc3[1]}.push.ft07.com/send/" if sc3 else "https://sctapi.ftqq.com/"
            data = urlencode({"title": fields["title"][:32], "desp": fields["content"]}).encode()
            ok, reply = request(
                host + key + ".send",
                "POST",
                {"Content-Type": "application/x-www-form-urlencoded"},
                data,
                read_json=True,
            )
            expected = 0
        elif channel == "pushplus":
            payload = {
                "token": config["pushplus_token"],
                "title": fields["title"],
                "content": fields.get("html") or fields["content"],
                "template": "html" if fields.get("html") else "txt",
            }
            ok, reply = request(
                "https://www.pushplus.plus/send",
                "POST",
                {"Content-Type": "application/json"},
                json.dumps(payload, ensure_ascii=False).encode(),
                read_json=True,
            )
            expected = 200
        else:
            fmt = config["webhook_format"]
            payload = render(webhook_body(config.get("webhook_body"), fmt), fields, typed=fmt == "json")
            data = payload if fmt == "text" else json.dumps(payload, ensure_ascii=False)
            headers = webhook_headers(config.get("webhook_headers"))
            if not any(k.lower() == "content-type" for k in headers):
                headers["Content-Type"] = (
                    "text/plain" if fmt == "text" else "application/json"
                ) + "; charset=utf-8"
            ok, reply = request(
                config["webhook_url"],
                config["webhook_method"],
                headers,
                data.encode(),
                public_only=config.get("public_webhook", True),
            )
            return ok, "接收端已受理" if ok else reply
        if not ok:
            return False, reply
        if isinstance(reply, dict) and type(reply.get("code")) is int and reply["code"] == expected:
            return True, "服务商已受理"
        return False, "服务商未确认受理，请核对令牌或额度"
    except (OSError, ValueError, TypeError, KeyError, RecursionError, http.client.HTTPException):
        return False, "发送失败，请核对接收端配置与网络"
