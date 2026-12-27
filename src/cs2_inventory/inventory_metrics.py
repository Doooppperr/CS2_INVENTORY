"""列表和历史只取件数。在已授权的快照中批量计算，详情才加载逐件对象。"""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy import and_, case, func
from sqlalchemy.orm import aliased

from .database import db
from .models import SnapshotItem
from .observation import row_evidence, snapshot_metadata
from .subscription_history import protected_units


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


def stored_totals(rows):
    """分区件数和明细同时写入。旧快照没有分区统计时，按相同规则从明细汇总。"""
    totals, missing = {}, set()
    for row in rows:
        if not row or not isinstance(row.id, int) or row.id in totals:
            continue
        quality, sections = snapshot_metadata(row)
        contexts = quality.get("api_contexts", {})
        numbers = {}
        for section in ("protected", "other"):
            context = contexts.get(section, {})
            if context.get("displayable", context.get("complete", False)):
                value = sections.get(section, {}).get("total_items")
                if type(value) is not int or value < 0:
                    missing.add(row.id)
                    break
                numbers[section] = value
        else:
            totals[row.id] = numbers
    totals.update(section_totals(missing))
    return totals


def _regular_growth_inputs(plans, before, protected):
    """按当前黄锁的资产编号直接查前一天和七天前的数量，避免读取两份完整库存。"""
    pairs = {plan.sections["protected"].id: plan.baselines for plan in plans.values() if plan.baselines}
    current = [key for key in pairs if isinstance(key, int)]
    item = SnapshotItem
    if current:
        stmt = db.select(item.snapshot_id, item.asset_key, item.amount, item.first_seen_at).where(
            item.snapshot_id.in_(current), item.is_trade_protected.is_(True), _in_context("protected"))
        mappings = []
        for period in ("1", "7"):
            mapping = {key: pairs[key][period].id for key in current
                       if period in pairs[key] and isinstance(pairs[key][period].id, int)}
            if not mapping:
                continue
            mappings.append(mapping)
            prior = aliased(SnapshotItem)
            stmt = stmt.add_columns(prior.amount).outerjoin(prior, and_(
                prior.snapshot_id == case(mapping, value=item.snapshot_id), prior.asset_key == item.asset_key))
        for key, asset, amount, seen, *previous in db.session.execute(stmt):
            protected[key].append((asset, amount, seen))
            for mapping, quantity in zip(mappings, previous):
                if quantity is not None:
                    before[mapping[key]][asset] = quantity

    # 当前轮为加扫时，资产已在内存中，仅读取其常规对照轮的编号和数量。
    prior_ids = {row.id for key, days in pairs.items() if not isinstance(key, int)
                 for row in days.values() if isinstance(row.id, int)}
    if prior_ids:
        stmt = db.select(item.snapshot_id, item.asset_key, item.amount).where(item.snapshot_id.in_(prior_ids))
        for key, asset, amount in db.session.execute(stmt):
            before[key][asset] = amount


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
    _regular_growth_inputs(plans, before, protected)
    result = {}
    for key, plan in plans.items():
        growth = {"7": None, "1": None}
        for period, baseline in plan.baselines.items():
            previous = before[baseline.id]
            growth[period] = sum(
                protected_units(asset, amount, seen, previous.get(asset), baseline.scanned_at, plan.initial)
                for asset, amount, seen in protected[plan.sections["protected"].id]
            )
        result[key] = growth
    return result


def card_metrics(plans, latest):
    current = [row for plan in plans.values() for row in plan.sections.values()]
    return stored_totals([*current, *latest.values()]), _growth(plans)
