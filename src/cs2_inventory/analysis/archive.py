"""按资产身份生成逐轮事件，按北京日汇总。固定轮与管理员全部扫描分别计算基线。"""
from __future__ import annotations

import json
import zlib
from datetime import date, datetime

from ..api_inventory import SOURCE_POLICY
from ..database import db
from ..entitlements import aware_utc
from ..models import beijing_iso
from ..observation import evidence_observation, reliable_id, snapshot_quality
from .models import AnalysisCursor, AnalysisDay

HISTORY_PRIVATE = "history_all"


def pack(value):
    return zlib.compress(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(), 3)


def unpack(blob):
    return json.loads(zlib.decompress(blob))


def utc_time(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return aware_utc(value).replace(tzinfo=None)


def _assets(items):
    """[市场名或原名, 本地化名, 数量, 黄锁]。身份仅进入短期对照，不进入分析接口。"""
    assets = {}
    for item in items:
        get = item.get if isinstance(item, dict) else lambda key, default=None: getattr(item, key, default)
        key = str(get("asset_key") or "")
        evidence = json.loads(get("evidence_json") or "{}")
        observation = get("observation") or evidence_observation(evidence)
        if (not reliable_id(key) or key in assets or observation == "cached"
                or evidence.get("observation") == "unknown"):
            return None
        name = get("name")
        market = get("market_name") or evidence.get("market_name") or get("raw_name") or name
        amount = int(get("amount", 1))
        if not name or not market or amount <= 0:
            return None
        locked = bool(get("is_trade_protected"))
        assets[key] = [market, name, amount, locked]
    return assets


def _holdings(assets):
    totals = {}
    for market, name, amount, locked in assets.values():
        entry = totals.setdefault(market, [name, 0, 0])
        entry[1] += amount
        entry[2] += amount if locked else 0
    return totals


def _changes(before, after):
    """[显示名, 新进黄锁, 减仓, 非锁新增, 解锁]。不同资产相向变动不互抵。"""
    changes = {}
    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        market, name, _, locked = new or old
        previously = old[2] if old else 0
        now = new[2] if new else 0
        delta = now - previously
        released = min(now, previously) if old and old[3] and not locked else 0
        if not delta and not released:
            continue
        entry = changes.setdefault(market, [name, 0, 0, 0, 0])
        if delta > 0:
            entry[1 if locked else 3] += delta
        elif delta < 0:
            entry[2] -= delta
        entry[4] += released
    return changes


def _write(target_id, stamp, policy, assets, stream, previous):
    day = beijing_iso(stamp)[:10]
    private = stream in {"private", HISTORY_PRIVATE}
    row = db.session.get(AnalysisDay, (target_id, day, private))
    if row and utc_time(row.scanned_at) >= stamp:
        return False
    # 当天第一条非固定轮接在固定轮后时，复制当天已归档的前半段。
    prior = row
    if private and not prior:
        prior = db.session.get(AnalysisDay, (target_id, day, False))
        if prior and utc_time(prior.scanned_at) >= stamp:
            return False  # 较早的备份不能覆盖本库已归档的后续固定轮。
    events = unpack(prior.events) if prior else []
    change = None
    if previous and previous.policy == policy:
        start = utc_time(previous.scanned_at)
        gap = date.fromisoformat(day) - date.fromisoformat(beijing_iso(start)[:10])
        if stamp > start and gap.days <= 1:
            change = _changes(unpack(previous.assets), assets)
    events.append([stamp.isoformat(), change])
    if row is None:
        row = AnalysisDay(target_id=target_id, day=day, private=private)
        db.session.add(row)
    row.scanned_at = stamp
    row.events = pack(events)
    row.holdings = pack(_holdings(assets))
    row.compared = bool(prior and prior.compared) or change is not None
    if previous is None or previous.stream != stream:
        previous = AnalysisCursor(target_id=target_id, stream=stream)
        db.session.add(previous)
    previous.scanned_at = stamp
    previous.policy = policy
    previous.assets = pack(assets)
    return True


def _prior_history(target_id, stream, stamp):
    """首个本库快照可沿用更早的备份基线，不能前移或修改备份游标。"""
    cursor = db.session.get(AnalysisCursor, (target_id, stream))
    return cursor if cursor and utc_time(cursor.scanned_at) < stamp else None


def _record(target_id, stamp, policy, assets, *, private=False, historical=False):
    if assets is None:
        return False
    stamp = utc_time(stamp)
    stream = "history" if historical else "public"
    private_stream = HISTORY_PRIVATE if historical else "private"
    normal = db.session.get(AnalysisCursor, (target_id, stream))
    if not historical and not normal:
        normal = _prior_history(target_id, "history", stamp)
    if normal and utc_time(normal.scanned_at) >= stamp:
        return False
    extra = db.session.get(AnalysisCursor, (target_id, private_stream))
    if not historical and not extra:
        last = _prior_history(target_id, HISTORY_PRIVATE, stamp)
        if last and (not normal or utc_time(last.scanned_at) >= utc_time(normal.scanned_at)):
            extra = last
    if private:
        if extra and utc_time(extra.scanned_at) >= stamp:
            return False
        return _write(target_id, stamp, policy, assets, private_stream, extra or normal)
    if extra and utc_time(extra.scanned_at) < stamp:
        # 两条时间线已在上一日的同一轮汇合，后续无需重复存储普通扫描。
        if (normal and utc_time(extra.scanned_at) == utc_time(normal.scanned_at)
                and beijing_iso(extra.scanned_at)[:10] != beijing_iso(stamp)[:10]):
            if extra.stream == private_stream:
                db.session.delete(extra)
        else:
            _write(target_id, stamp, policy, assets, private_stream, extra)
    return _write(target_id, stamp, policy, assets, stream, normal)


def archive_snapshot(snapshot, *, historical=False, scheduled_rounds=None):
    """仅有固定轮来源的完整快照进入公共流。旧备份可按所属任务还原来源。"""
    if snapshot is None or snapshot.coverage not in ("ok", "complete"):
        return False
    quality = snapshot_quality(snapshot)
    if not quality.get("comparable") or quality.get("final") is False:
        return False
    assets = _assets(snapshot.items)
    if assets is None or sum(a[2] for a in assets.values()) != snapshot.total_items:
        return False
    slot = getattr(snapshot, "scheduled_slot", None)
    if historical and not slot and scheduled_rounds and quality.get("final") is True:
        slot = scheduled_rounds.get(str(quality.get("scan_round")))
    return _record(snapshot.target_id, snapshot.scanned_at, quality.get("source_policy") or "legacy",
                   assets, private=not slot, historical=historical)


def archive_private_snapshot(target_id, scanned_at, items, *, complete=True, policy=SOURCE_POLICY):
    """仅接收管理员成功的同轮两分区资产。禁止再调用普通的 store_snapshot。"""
    if not complete:
        return False
    return _record(target_id, scanned_at, policy, _assets(items), private=True)
