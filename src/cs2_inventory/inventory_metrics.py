"""列表和历史只取件数。在已授权的快照中批量计算，详情才加载逐件对象。"""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy import and_, case, func, or_

from .database import db
from .models import SnapshotItem
from .observation import new_protected_units, row_evidence


def _in_context(section):
    evidence = SnapshotItem.evidence_json
    valid = case((func.json_valid(evidence), evidence), else_="{}")
    contexts = func.json_each(valid, "$.api_contexts").table_valued("value")
    return db.select(contexts.c.value).where(contexts.c.value == section).correlate(SnapshotItem).exists()


def section_totals(ids, *, protected_only=False):
    """同轮跨区的黄锁物品只计入保护区。没有明细的有效空分区依旧返回零。"""
    if not ids:
        return {}
    item = SnapshotItem
    columns = {"protected": _in_context("protected")}
    if not protected_only:
        columns["other"] = and_(item.is_trade_protected.is_(False), _in_context("other"))
    sums = [func.sum(case((test, item.amount), else_=0)) for test in columns.values()]
    grouped = db.select(item.snapshot_id, *sums).where(item.snapshot_id.in_(ids)).group_by(item.snapshot_id)
    totals = {key: dict.fromkeys(columns, 0) for key in ids}
    for key, *counts in db.session.execute(grouped):
        totals[key] = dict(zip(columns, counts))
    return totals


def _growth(plans):
    """基线只需要资产编号和数量。仅黄锁候选需要首次出现时间，沿用逐件明细的增量算法。"""
    current, baselines = {}, {}
    for plan in plans.values():
        if plan.baselines:
            row = plan.sections["protected"]
            current[row.id] = row
            baselines.update((row.id, row) for row in plan.baselines.values())
    before, protected = defaultdict(dict), defaultdict(list)
    for key, row in (current | baselines).items():
        if isinstance(key, int):
            continue
        # 管理员加扫存在独立压缩档内，按同一规则参加比较。
        for item in row.items:
            if key in baselines:
                before[key][item.asset_key] = item.amount
            if key in current and item.is_trade_protected and "protected" in row_evidence(item).get("api_contexts", ()):
                protected[key].append((item.asset_key, item.amount, item.first_seen_at))
    this_ids = [key for key in current if isinstance(key, int)]
    last_ids = [key for key in baselines if isinstance(key, int)]
    if this_ids or last_ids:
        item = SnapshotItem
        now = and_(item.snapshot_id.in_(this_ids), item.is_trade_protected.is_(True), _in_context("protected"))
        stmt = db.select(item.snapshot_id, item.asset_key, item.amount,
                         case((item.snapshot_id.in_(this_ids), item.first_seen_at))).where(
            or_(item.snapshot_id.in_(last_ids), now))
        for key, asset, amount, seen in db.session.execute(stmt):
            if key in baselines:
                before[key][asset] = amount
            if key in current:
                protected[key].append((asset, amount, seen))

    result = {}
    for key, plan in plans.items():
        growth = {"7": None, "1": None}
        for period, baseline in plan.baselines.items():
            previous = before[baseline.id]
            growth[period] = sum(
                new_protected_units(asset, amount, seen, previous.get(asset), baseline.scanned_at)
                for asset, amount, seen in protected[plan.sections["protected"].id]
            )
        result[key] = growth
    return result


def card_metrics(plans, latest):
    ids = {row.id for plan in plans.values() for row in plan.sections.values() if isinstance(row.id, int)}
    ids.update(row.id for row in latest.values() if row and isinstance(row.id, int))
    return section_totals(ids), _growth(plans)
