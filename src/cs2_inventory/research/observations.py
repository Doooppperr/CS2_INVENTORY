"""只检查访客实际收到的 CS2 公开物品。拒绝将缺失或不可交易换算成黄锁。

2026-12-28 核对 Steam 库存页面。描述、筛选标签和徽标分别见第 737–764、
1248–1266 行 https://community.fastly.steamstatic.com/public/javascript/economy_v2.js
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

State = Literal["protected", "unprotected", "listed", "unknown"]


class IncompletePages(ValueError):
    """未得到一组能连续读到末页的响应。"""


@dataclass(frozen=True, slots=True)
class PublicItem:
    """本地进程内的逐件结果，默认禁止在日志显示标识和名称。"""

    assetid: str = field(repr=False)
    market_name: str | None = field(repr=False)
    amount: int
    state: State
    reason: str


@dataclass(frozen=True)
class PublicView:
    items: tuple[PublicItem, ...] = field(repr=False)
    diagnostics: dict

    @property
    def protected(self) -> tuple[PublicItem, ...]:
        return tuple(x for x in self.items if x.state == "protected")

    def summary(self) -> dict:
        counts = Counter(item.state for item in self.items)
        return {
            "visible_assets": len(self.items),
            "visible_units": sum(item.amount for item in self.items),
            "visible_protected": counts["protected"],
            "visible_unprotected": counts["unprotected"],
            "visible_listed": counts["listed"],
            "visible_unknown": counts["unknown"],
            "evidence": dict(Counter(item.reason for item in self.items)),
            **self.diagnostics,
        }


def number(value, *, zero=False) -> str:
    if type(value) not in (str, int):
        raise ValueError("无效数值类型")
    value = str(value)
    if not (value.isascii() and value.isdigit() and len(value) <= 20):
        raise ValueError("无效数值格式")
    if (value.startswith("0") and not (zero and value == "0")) or int(value) >= 2**64:
        raise ValueError("无效数值范围")
    return value


def flag(value) -> bool:
    if type(value) not in (bool, int, str) or value not in (0, 1, "0", "1"):
        raise ValueError("无效标记")
    return value in (1, "1")


def _evidence(desc: dict) -> tuple[State, str]:
    try:
        sealed = flag(desc["sealed"]) if "sealed" in desc else None
        kind = number(desc.get("sealed_type", 0), zero=True)
        tradable = flag(desc.get("tradable", False))
        marketable = flag(desc.get("marketable", False))
    except ValueError:
        return "unknown", "invalid_flag"
    if kind not in {"0", "1"}:
        return "unknown", "unknown_sealed_type"
    if kind == "1":
        return (
            ("listed", "market_listing") if sealed else ("unknown", "conflicting_flags")
        )
    if sealed:
        if tradable or marketable:
            return "unknown", "conflicting_flags"
        return "protected", "steam_badge"
    if sealed is False:
        return "unprotected", "unsealed"
    if tradable:
        return "unprotected", "tradable"
    return "unknown", "no_badge_evidence"


def _key(row: dict) -> tuple[str, str] | None:
    try:
        return number(row.get("classid")), number(row.get("instanceid", 0), zero=True)
    except ValueError:
        return None


def next_cursor(page: dict) -> str | None:
    if (
        not isinstance(page, dict)
        or not flag(page.get("success"))
        or page.get("error")
        or "response" in page
    ):
        raise ValueError("公开库存未确认成功或结构错误")
    if flag(page.get("more_items", False)):
        return number(page.get("last_assetid"))
    return None


class PublicPages:
    """跨页保留物品键和描述证据，处理完一页即可释放原始响应。"""

    def __init__(self):
        self.assets, self.descriptions = {}, {}
        self.totals, self.cursors, self.missing_ids = set(), set(), set()
        self.cursor = None
        self.page_count = self.missing_totals = self.missing_rows = 0
        self.unusual_cursors = self.invalid_descriptions = 0

    def add(self, page: dict) -> None:
        if self.page_count and self.cursor is None:
            raise IncompletePages("末页之后仍有多余页面")
        self.page_count += 1
        self.cursor = next_cursor(page)
        if self.cursor in self.cursors:
            raise IncompletePages("分页游标重复")
        declared = page.get("total_inventory_count")
        if declared is None:
            self.missing_totals += 1
        else:
            declared = int(number(declared, zero=True))
            self.totals.add(declared)
        rows = page.get("assets", [] if declared == 0 else None)
        if not isinstance(rows, list) or (
            not rows
            and (self.page_count != 1 or declared != 0 or self.cursor is not None)
        ):
            raise ValueError("空页缺少明确零总数或结构无效")
        missing = page.get("missing_assets", [])
        descs = page.get("descriptions", [])
        if not isinstance(missing, list) or not isinstance(descs, list):
            raise ValueError("缺失行或描述结构无效")
        if declared == 0 and (rows or missing):
            raise ValueError("公开声明数为零却返回物品")
        self.missing_rows += len(missing)
        for entry in missing:
            if (
                not isinstance(entry, dict)
                or str(entry.get("appid", 730)) != "730"
                or str(entry.get("contextid", "2")) != "2"
            ):
                raise ValueError("缺失行范围无效")
            key = number(entry.get("assetid"))
            if key in self.assets:
                raise ValueError("已见与缺失资产冲突")
            self.missing_ids.add(key)
        for row in rows:
            if (
                not isinstance(row, dict)
                or str(row.get("appid")) != "730"
                or str(row.get("contextid")) != "2"
                or flag(row.get("missing", False))
            ):
                raise ValueError("非公开 CS2 范围的资产或缺失占位")
            aid = number(row.get("assetid"))
            if aid in self.assets or aid in self.missing_ids:
                raise ValueError("重复资产或与缺失记录冲突")
            self.assets[aid] = (_key(row), int(number(row.get("amount", 1))))
        if self.cursor is not None:
            self.cursors.add(self.cursor)
            self.unusual_cursors += int(self.cursor != str(rows[-1]["assetid"]))
        for desc in descs:
            if (
                not isinstance(desc, dict)
                or str(desc.get("appid")) != "730"
                or str(desc.get("contextid", "2")) != "2"
                or (key := _key(desc)) is None
            ):
                self.invalid_descriptions += 1
                continue
            name = desc.get("market_hash_name") or desc.get("name")
            evidence = (*_evidence(desc), name if isinstance(name, str) else None)
            if key in self.descriptions and self.descriptions[key] != evidence:
                evidence = ("unknown", "conflicting_descriptions", None)
            self.descriptions[key] = evidence

    def finish(self) -> PublicView:
        if not self.page_count or self.cursor is not None:
            raise IncompletePages("未获取末页")
        if self.totals and len(self.assets) > max(self.totals):
            raise ValueError("公开资产行数超过最大声明总数")
        items = []
        for aid, (key, amount) in self.assets.items():
            state, reason, name = self.descriptions.get(
                key, ("unknown", "missing_description", None)
            )
            items.append(PublicItem(aid, name, amount, state, reason))
        total = (
            next(iter(self.totals))
            if len(self.totals) == 1 and not self.missing_totals
            else None
        )
        return PublicView(
            tuple(items),
            {
                "pages": self.page_count,
                "declared_total": total,
                "declared_minus_assets": None if total is None else total - len(items),
                "declared_changed": len(self.totals) > 1,
                "pages_without_total": self.missing_totals,
                "missing_asset_rows": self.missing_rows,
                "cursor_not_page_tail": self.unusual_cursors,
                "invalid_descriptions": self.invalid_descriptions,
            },
        )


def parse_public_pages(pages: Iterable[dict]) -> PublicView:
    """边读取边校验，当前页通过后才继续。末页校验通过后统一匹配描述。"""
    result = PublicPages()
    for page in pages:
        result.add(page)
    return result.finish()
