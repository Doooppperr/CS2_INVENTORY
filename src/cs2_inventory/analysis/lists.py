"""加减仓日期矩阵、持仓排行和仓库列表。排序在分页前完成。"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict

from .access import number
from .read import Changes


def _terms(text):
    value = unicodedata.normalize("NFKC", text).casefold()
    value = re.sub(r"[-−‐‑‒–—]", "", value)
    return re.findall(r"[^\W_]+", value)


def matcher(query):
    if len(query) > 256:
        raise ValueError("搜索内容过长")
    terms = _terms(query)
    if not terms:
        return lambda *_: True

    def matches(*names):
        forms = ["".join(_terms(name)) for name in names if name]
        return all(any(term in form for form in forms) for term in terms)
    return matches


def _page(rows, args, fields, default, *, dates=None):
    field = args.get("sort") or default
    order = args.get("order", "desc")
    dates = dates or []
    if (field not in fields and field not in dates) or order not in {"asc", "desc"}:
        raise ValueError("排序参数无效")
    page = number(args, "page", 1, 1_000_000)
    size = number(args, "per_page", 50, 100)
    if field in dates:
        index = dates.index(field)

        def value(row):
            return row["cells"][index]["count"]
    else:
        def value(row):
            return row[field]

    rows.sort(key=lambda row: row.get("item_key", row.get("target_id")))
    # 未知数始终排在末尾，避免将无基线当作零。
    descending = order == "desc"
    rows.sort(key=lambda r: ((value(r) is not None) == descending, value(r)), reverse=descending)
    start = (page - 1) * size
    return {"rows": rows[start:start + size], "total": len(rows),
            "pages": (len(rows) + size - 1) // size, "per_page": size, "page": page}


def _filtered(data, args):
    matches = matcher(args.get("q", ""))
    locked = args.get("locked_only") == "1"
    for key, name in data.names.items():
        if not matches(key, name):
            continue
        item = data.item(key)
        if not locked or item["locked"]:
            yield key, item


def matrix(data, args):
    direction = args.get("direction", "add")
    if direction not in {"add", "remove"}:
        raise ValueError("请选择加仓或减仓")
    volumes = defaultdict(Counter)
    people = defaultdict(Counter)
    for _, date, key, changes in data.changes():
        amount = getattr(changes, direction)
        if amount:
            volumes[key][date] += amount
            people[key][date] += 1
    rows = []
    filtered = bool(args.get("q", "").strip()) or args.get("locked_only") == "1"
    today_known = not filtered and bool(data.compared[data.dates[0]])
    for key, item in _filtered(data, args):
        comparable = data.comparable_days(key)
        today_known |= data.dates[0] in comparable
        if key not in volumes:
            continue
        cells = [{"count": volumes[key][d] if d in comparable else None,
                  "people": people[key][d]} for d in data.dates]
        rows.append(dict(item, cells=cells, total=sum(volumes[key].values())))
    today = sum(row["cells"][0]["count"] or 0 for row in rows) if today_known else None
    return dict(_page(rows, args, {"total", "holding", "locked", "holders"}, "total", dates=data.dates),
                today_total=today)


def holdings(data, args):
    changes = defaultdict(Changes)
    for _, _, key, values in data.changes():
        changes[key].combine(values)
    rows = []
    for key, item in _filtered(data, args):
        # 单品搜索可以找到本周期已经清仓的饰品，普通持仓榜仅含仍在库的品种。
        if not item["holding"] and not args.get("q", "").strip():
            continue
        ratio = item["locked"] / item["holding"] if item["holding"] else None
        rows.append(dict(item, ratio=ratio, **changes[key].as_dict(bool(data.comparable_days(key)))))
    result = _page(rows, args, {"holding", "locked", "holders", "ratio", "net"}, "holding")
    for item in result["rows"]:
        top = data.top(item["item_key"], 5)
        item["top"] = top
        item["concentration"] = sum(t["holding"] for t in top) / item["holding"] if item["holding"] else None
    return result


def warehouses(data, args):
    matches = matcher(args.get("q", ""))
    changes = defaultdict(Changes)
    for tid, _, _, values in data.changes():
        changes[tid].combine(values)
    rows = [
        dict(target, **changes[tid].as_dict(bool(data.events.get(tid))))
        for tid, target in data.targets.items()
        if matches(target["label"], target["steamid"], *data.selection.aliases[tid])
    ]
    return _page(rows, args, {"holding", "locked", "types", "add", "remove", "net", "updated_at"}, "holding")
