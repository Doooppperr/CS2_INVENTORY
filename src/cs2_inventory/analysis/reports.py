"""单品与仓库档案、持有人排行和双向日期下钻。"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

from .access import number
from .lists import holdings, matrix, warehouses
from .read import Changes, ReportData

WEARS = ("崭新出厂", "略有磨损", "久经沙场", "破损不堪", "战痕累累")
ENGLISH_WEAR = dict(zip(
    ("factory new", "minimal wear", "field-tested", "well-worn", "battle-scarred"), WEARS,
))


def _variant(name):
    name = unicodedata.normalize("NFKC", name).strip()
    match = re.search(r"\(([^()]+)\)$", name)
    if match:
        suffix = match[1].casefold()
        wear = ENGLISH_WEAR.get(suffix, suffix)
        if wear in WEARS:
            return name[:match.start()].strip().casefold(), wear
    return name.casefold(), None


def _variants(data, key):
    root, wear = _variant(key)
    if not wear:
        root, wear = _variant(data.names[key])
    if not wear:
        return []
    options = []
    for other, name in data.names.items():
        stem, variant = _variant(other)
        if not variant:
            stem, variant = _variant(name)
        if stem == root and variant:
            options.append({"item_key": other, "name": name, "wear": variant})
    return sorted(options, key=lambda x: WEARS.index(x["wear"]))


def _item_key(data, args):
    key = args.get("item_key")
    if not key or key not in data.names:
        raise LookupError("此范围内没有该饰品")
    return key


def _active(data, by_item):
    rows = [dict(data.item(k), **v.as_dict()) for k, v in by_item.items()]
    return sorted(rows, key=lambda r: (-(r["add"] + r["remove"] + r["unlocked_add"] + r["released"]),
                                       r["item_key"]))


def warehouse(data, args):
    tid = number(args, "target_id")
    calendar = []
    active = defaultdict(Changes)
    summary = Changes()
    for date in data.dates:
        daily = Changes()
        changes = data.events.get(tid, {}).get(date, {})
        for key, counts in changes.items():
            daily.combine(counts)
            active[key].combine(counts)
        summary.combine(daily)
        calendar.append(dict(date=date, items=_active(data, changes),
                             **daily.as_dict((tid, date) in data.measured)))
    current = [data.item(k) for k in data.holdings.get(tid, {})]
    current.sort(key=lambda x: (-x["holding"], x["item_key"]))
    return {"warehouse": data.targets[tid], "holdings": current,
            "summary": summary.as_dict(bool(data.measured)), "active": _active(data, active)[:10],
            "calendar": calendar}


def item(data, args):
    key = _item_key(data, args)
    summary = Changes()
    participants = set()
    changes = defaultdict(Changes)
    counts = defaultdict(int)
    for tid, day, market, delta in data.changes():
        if key != market:
            continue
        changes[day].combine(delta)
        summary.combine(delta)
        participants.add(tid)
        counts[day] += 1
    comparable = data.comparable_days(key)
    calendar = [dict(date=day, people=counts[day], **changes[day].as_dict(day in comparable))
                for day in data.dates]
    return {"item": data.item(key), "variants": _variants(data, key), "top": data.top(key, 10),
            "summary": dict(summary.as_dict(bool(comparable)), participants=len(participants)),
            "calendar": calendar}


def detail(data, args):
    key = _item_key(data, args)
    mode, day = args.get("mode", "holding"), args.get("day")
    if mode not in {"day", "add", "remove", "holding"}:
        raise ValueError("明细类型无效")
    if mode == "day" and day not in data.dates:
        raise ValueError("日期不在所选窗口内")
    changes = defaultdict(Changes)
    for tid, date, market, values in data.changes():
        if market == key and (mode != "day" or date == day):
            changes[tid].combine(values)
    include = data.by_item.get(key, {}) if mode == "holding" else changes
    rows, summary = [], Changes()
    for tid in include:
        delta = changes[tid]
        if mode in {"add", "remove"} and not getattr(delta, mode):
            continue
        summary.combine(delta)
        rows.append(dict(data.holder(key, tid), **delta.as_dict(bool(data.events.get(tid)))))
    if mode == "day":
        rows.sort(key=lambda r: (-(r["add"] + r["remove"] + r["unlocked_add"] + r["released"]),
                                 r["target_id"]))
    else:
        rows.sort(key=lambda r: (-r[mode], r["target_id"]))
    comparable = data.comparable_days(key)
    known = day in comparable if mode == "day" else bool(comparable)
    if mode == "holding":
        known = any(data.events.get(tid) for tid in include)
    return {"item": data.item(key), "summary": dict(summary.as_dict(known), participants=len(rows)),
            "rows": rows}


REPORTS = {"matrix": matrix, "holdings": holdings, "warehouses": warehouses,
           "warehouse": warehouse, "item": item, "detail": detail}


def build_report(selection, view, args):
    data = ReportData(selection)
    return {**data.meta(), **REPORTS[view](data, args)}
