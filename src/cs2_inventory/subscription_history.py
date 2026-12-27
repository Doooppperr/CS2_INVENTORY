"""用本人首扫中实际可见的资产身份识别隔轮回流。持仓数量仍以所选轮次为准。"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from hashlib import blake2s

from .analysis.archive import unpack, utc_time
from .auth import can_inventory_diagnostics
from .database import db
from .models import Subscription, SubscriptionScan
from .observation import (
    evidence_observation,
    new_protected_units,
    reliable_id,
    row_evidence,
)


def _identity(target_id, asset_key):
    """仅用于同一仓库内精确匹配。报告不保存原始资产编号或跨仓标识。"""
    return blake2s(f"{target_id}:{asset_key}".encode(), digest_size=16).hexdigest()


def observed_identities(snapshot, sections):
    """即使分区不全，也只记本人确实看到的实时物品，不从饰品名推断身份。"""
    identities = []
    for item in snapshot.items:
        if not reliable_id(item.asset_key):
            continue
        evidence = row_evidence(item)
        if evidence_observation(evidence) != "live":
            continue
        visible = sections.intersection(evidence.get("api_contexts", ()))
        if item.is_trade_protected:
            visible.discard("other")
        if visible:
            identities.append(_identity(snapshot.target_id, item.asset_key))
    return identities


@dataclass(frozen=True)
class InitialAssets:
    target_id: int
    at: datetime
    identities: frozenset[str]

    def seen_by(self, asset_key, baseline_at):
        # 查看早于本人添加的历史时，不把后来的首扫信息带回过去。
        return self.at <= utc_time(baseline_at) and _identity(self.target_id, asset_key) in self.identities


def initial_assets(user, target_ids):
    """一次读取当前页的订阅报告。管理员的完整时间线不叠加个人校正。"""
    if not user or can_inventory_diagnostics(user) or not target_ids:
        return {}
    from .subscription_scans import personal_reports
    return {
        tid: InitialAssets(tid, utc_time(report["at"]), frozenset(report["identities"]))
        for tid, report in personal_reports(user.id, target_ids).items() if report.get("identities")
    }


def protected_units(asset, amount, seen, previous, baseline_at, initial):
    count = new_protected_units(asset, amount, seen, previous, baseline_at)
    if count and previous is None and initial and initial.seen_by(asset, baseline_at):
        return 0
    return count


def matching_returns(target_id, baseline_at, arrivals):
    """仅在实际有订阅者见过本轮新到资产时，为定时摘要附上对应的扣减明细。"""
    reports = (db.session.query(SubscriptionScan.report)
               .join(Subscription, Subscription.id == SubscriptionScan.subscription_id)
               .filter(Subscription.target_id == target_id, SubscriptionScan.report.is_not(None)))
    cutoff = utc_time(baseline_at)
    known = set()
    for (blob,) in reports:
        report = unpack(blob)
        if utc_time(report["at"]) <= cutoff:
            known.update(report.get("identities", ()))
    if not known:
        return None
    matches = []
    for asset, market, count in arrivals:
        identity = _identity(target_id, asset)
        if identity in known:
            matches.append([identity, market, count])
    # 页面时刻按秒展示，判定先后仍保留数据库中的完整时刻。
    return {"at": cutoff.isoformat(), "assets": matches} if matches else None


def apply_returns(record, report):
    """按本人和同一对照轮修正汇总。数量增加和同名的其他资产仍按真实增量计入。"""
    if not record or not record.get("_returns") or not report.get("identities"):
        return
    evidence = record["_returns"]
    if not record.get("baseline_at") or utc_time(report["at"]) > utc_time(evidence["at"]):
        return
    mine = set(report["identities"])
    returned = Counter()
    for identity, market, count in evidence["assets"]:
        if identity in mine:
            returned[market] += count
    if returned:
        record["items"] = [dict(item, count=item["count"] - returned[item["key"]])
                           for item in record["items"] if item["count"] > returned[item["key"]]]
