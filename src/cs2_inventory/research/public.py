"""对一个 SteamID64 作一次普通访客查询，限获准的研究环境。

只使用官方社区页面公开请求的 730/2。没有登录、交易、第三方、缓存回填或重试。
2026-12-28 核对 https://community.fastly.steamstatic.com/public/javascript/economy_v2.js
第 688–691、1033–1055 行。页面协议不代表自动化采集授权。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, build_opener

from .observations import IncompletePages, PublicView, next_cursor, parse_public_pages

_LIMIT = 32 * 1024 * 1024
_MAX_PAGES = 5
_ACCOUNT_BASE = 76561197960265728


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class _TooLarge(ValueError):
    pass


@dataclass(frozen=True)
class Result:
    status: str
    attempts: int
    elapsed_ms: float
    view: PublicView | None = field(repr=False)
    http_status: int | None = None

    def summary(self) -> dict:
        return {
            "source": "steam_public_730_2",
            "status": self.status,
            "attempts": self.attempts,
            "elapsed_ms": self.elapsed_ms,
            "http_status": self.http_status,
            "provider_credits": 0,
            "observed": self.view.summary() if self.view is not None else None,
            # 公开库存无法证明整库黄锁总数，即使声明数恰好相等。
            "account_protected_total": None,
        }


def _unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("JSON 重复字段")
        obj[key] = value
    return obj


def _read_public_page(steamid: str, cursor: str | None, remaining: int) -> bytes:
    params = {
        "l": "english",
        "count": 2000,
        "preserve_bbcode": 1,
        "raw_asset_properties": 1,
    }
    if cursor:
        params["start_assetid"] = cursor
    url = f"https://steamcommunity.com/inventory/{steamid}/730/2?{urlencode(params)}"
    with build_opener(_NoRedirect()).open(url, timeout=20) as response:
        if response.status != 200:
            raise ValueError("未取得正常响应")
        return response.read(remaining + 1)


def query_public(steamid: str) -> Result:
    """只取本次访客视角，任何失败都不回报零黄锁。调用方不得自动重试。"""
    started = time.perf_counter()
    attempts = 0

    def finish(status, view=None, http=None):
        return Result(
            status,
            attempts,
            round((time.perf_counter() - started) * 1000, 3),
            view,
            http,
        )

    if not (
        isinstance(steamid, str)
        and len(steamid) == 17
        and steamid.isascii()
        and steamid.isdigit()
        and _ACCOUNT_BASE < int(steamid) < _ACCOUNT_BASE + 2**32
    ):
        return finish("invalid_steamid")

    def pages():
        nonlocal attempts
        cursor, remaining = None, _LIMIT
        while attempts < _MAX_PAGES:
            attempts += 1
            raw = _read_public_page(steamid, cursor, remaining)
            remaining -= len(raw)
            if remaining < 0:
                raise _TooLarge
            page = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
            yield page
            cursor = next_cursor(page)
            if cursor is None:
                return

    try:
        view = parse_public_pages(pages())
        return finish(
            "badge_observed" if view.protected else "no_badge_observed", view, 200
        )
    except _TooLarge:
        return finish("response_too_large")
    except IncompletePages:
        return finish("incomplete_pages")
    except HTTPError as exc:
        exc.close()
        status = {403: "access_denied", 404: "not_found", 429: "rate_limited"}.get(
            exc.code, "http_error"
        )
        return finish(status, http=exc.code)
    except (OSError, HTTPException):
        return finish("transport_error")
    except (ValueError, TypeError, RecursionError, OverflowError):
        return finish("invalid_response")
