"""QQ 机器人开放平台的 Webhook 与群主动消息接口。"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from http.client import HTTPException, HTTPSConnection
from urllib.parse import quote

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from flask import Blueprint, current_app, jsonify, request

from .database import db
from .qq_models import QQBot

qq_webhook_bp = Blueprint("qq_webhook", __name__)


@qq_webhook_bp.post("/api/qq/webhook")
def qq_webhook():
    request.max_content_length = 1024 * 1024
    body = request.get_data()
    payload = request.get_json(force=True, silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("d"), dict):
        return "", 400
    op, data = payload.get("op"), payload["d"]
    if type(op) is not int or op not in (0, 13):
        return "", 400

    bot = db.session.get(QQBot, 1)
    if not bot or request.headers.get("X-Bot-Appid", bot.app_id) != bot.app_id:
        return "", 401
    secret = bot.get_secret()
    if not secret:
        return "", 401
    seed = secret.encode()
    while len(seed) < 32:
        seed *= 2
    key = Ed25519PrivateKey.from_private_bytes(seed[:32])

    timestamp = request.headers.get("X-Signature-Timestamp", "")
    signature = request.headers.get("X-Signature-Ed25519", "")
    if op == 0 or "X-Signature-Timestamp" in request.headers or "X-Signature-Ed25519" in request.headers:
        if not re.fullmatch(r"[0-9]{1,12}", timestamp) or abs(time.time() - int(timestamp)) > 300:
            return "", 401
        if len(signature) != 128:
            return "", 401
        try:
            key.public_key().verify(bytes.fromhex(signature), timestamp.encode() + body)
        except (ValueError, InvalidSignature):
            return "", 401

    if op == 13:
        # 官方地址校验示例不带签名。只给挑战串签名，不能签出可用作普通事件的 JSON。
        token, timestamp = data.get("plain_token"), data.get("event_ts")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_+/=-]{1,256}", token):
            return "", 400
        if not isinstance(timestamp, str) or not re.fullmatch(r"[0-9]{1,12}", timestamp):
            return "", 400
        signature = key.sign((timestamp + token).encode())
        return jsonify(plain_token=token, signature=signature.hex())

    event_type = payload.get("t")
    if not isinstance(event_type, str) or not event_type:
        return "", 400
    from .qq_admin import handle_qq_event

    try:
        handle_qq_event(event_type, data)
    except Exception as exc:
        db.session.rollback()
        current_app.logger.error("处理 QQ 回调失败（%s）", type(exc).__name__)
        return jsonify(op=12, d=1)
    return jsonify(op=12, d=0)


class QQError(Exception):
    def __init__(self, message: str, *, retryable: bool = False, code: int = 0):
        super().__init__(message)
        self.retryable = retryable
        self.code = code


class _ExpiredToken(QQError):
    pass


# 仅展示本地文案，不能把 QQ 返回的 message 或网络异常里的凭据写入投递记录。
_ERRORS = {
    10004: "QQ 机器人不存在，请检查 AppID",
    100007: "QQ 机器人 AppID 无效或账号异常",
    100016: "QQ 机器人 AppID 或 AppSecret 不正确",
    40011028: "该 QQ 群已不存在",
    40012010: "QQ 机器人没有调用接口的权限",
    40023002: "服务器 IP 不在 QQ 机器人白名单内",
    40034105: "请群主或管理员在群机器人资料卡中开启「机器人主动在群聊内发言」",
    40034111: "QQ 暂不允许在此时段发送主动消息",
    40034120: "QQ 消息已提交审核",
    40034146: "该群今日的主动消息已达上限",
    40054002: "QQ 机器人已被禁言",
    40054008: "该 QQ 群已禁言",
    40054016: "QQ 机器人已下线",
}


def _api_error(status: int, code: int) -> QQError:
    if code == 40011027 or (status == 401 and not code):
        return _ExpiredToken("QQ 机器人访问凭证已失效", code=code)
    # 取凭证接口有独立的 code 约定。群消息的限流、拒收和每日上限不能自动重试。
    if code == 100001:
        return QQError("获取 QQ 访问凭证过于频繁，已被限流", code=code, retryable=True)
    if 50000000 <= code <= 59999999 or (not code and 500 <= status <= 599):
        return QQError("QQ 服务暂时不可用", code=code, retryable=True)
    if code in (40011026, 40034101, 40054003):
        message = "QQ 机器人不在该群，请重新加群"
    elif code in (40034006, 40054017):
        message = "消息内容未通过 QQ 审核"
    elif code in (40034028, 40034103, 40054010):
        message = "QQ 不允许发送消息中的链接"
    elif code in (40034116, 40054007, 40054018):
        message = "QQ 消息过长"
    elif code in (40034014, 40034136, 40054005):
        message = "QQ 已拦截重复消息"
    elif code in (40011003, 40023001, 40034100, 40034133) or (status == 429 and not code):
        message = "QQ 请求过于频繁，已被限流"
    else:
        message = _ERRORS.get(code, "QQ 接口请求失败")
    return QQError(f"{message}（{code}）" if code else message, code=code)


def _post(path: str, data: dict, token: str | None = None) -> dict:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"QQBot {token}"
    body = json.dumps(data, ensure_ascii=False).encode()
    connection = HTTPSConnection("api.bot.qq.com", timeout=10)
    connected = False
    try:
        connection.connect()
        connected = True
        connection.request("POST", path, body, headers)
        response = connection.getresponse()
        raw = response.read()
    except (OSError, HTTPException):
        if not connected:
            raise QQError("无法连接 QQ 服务", retryable=True) from None
        # 主动消息没有用于被动回复去重的 msg_id。发出后断线，不能确认结果时不重发。
        if token:
            raise QQError("QQ 连接中断，无法确认消息是否送达") from None
        raise QQError("获取 QQ 访问凭证失败", retryable=True) from None
    finally:
        connection.close()

    try:
        result = json.loads(raw)
    except ValueError:
        result = None
    if not isinstance(result, dict):
        if response.status != 200:
            raise _api_error(response.status, 0)
        raise QQError("QQ 接口返回了无效数据")
    code = result.get("err_code", result.get("code", 0))
    if isinstance(code, str) and re.fullmatch(r"[0-9]{1,9}", code):
        code = int(code)
    if type(code) is not int:
        raise QQError("QQ 接口返回了无效错误码")
    if code or response.status != 200:
        raise _api_error(response.status, code)
    return result


_token_lock = threading.Lock()
# 本站只配置一个机器人。AppID 或密钥变更后不能复用旧凭证。
_token_cache: dict[tuple[str, bytes], tuple[str, float]] = {}


def _access_token(app_id: str, secret: str, *, refresh: bool = False) -> str:
    if not app_id or not secret:
        raise QQError("请填写 QQ 机器人的 AppID 和 AppSecret")
    key = app_id, hashlib.sha256(secret.encode()).digest()
    with _token_lock:
        now = time.monotonic()
        cached = _token_cache.get(key)
        if not refresh and cached and now < cached[1]:
            return cached[0]
        _token_cache.clear()
        result = _post("/app/getAppAccessToken", {"appId": app_id, "clientSecret": secret})
        token, expires = result.get("access_token"), result.get("expires_in")
        if not isinstance(token, str) or not token or not token.isascii() or not token.isprintable():
            raise QQError("QQ 未返回有效的访问凭证")
        if not re.fullmatch(r"[0-9]{1,6}", str(expires)) or int(expires) <= 0:
            raise QQError("QQ 未返回有效的凭证期限")
        _token_cache[key] = token, now + int(expires) - 60
        return token


def check_credentials(app_id: str, secret: str) -> None:
    _access_token(app_id, secret, refresh=True)


def send_group_message(app_id: str, secret: str, openid: str, content: str) -> str:
    if not openid or not content.strip():
        raise QQError("缺少 QQ 群标识或消息内容")
    path = f"/v2/groups/{quote(openid, safe='')}/messages"
    data = {"msg_type": 0, "content": content}
    refreshed = False
    while True:
        token = _access_token(app_id, secret)
        try:
            result = _post(path, data, token)
            break
        except _ExpiredToken:
            with _token_lock:
                if any(value == token for value, _ in _token_cache.values()):
                    _token_cache.clear()
            if refreshed:
                raise
            refreshed = True
    message_id = result.get("id")
    if not isinstance(message_id, str) or not message_id.strip():
        raise QQError("QQ 未返回消息 ID，无法确认消息是否送达")
    return message_id
