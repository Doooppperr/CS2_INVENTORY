"""批量读取日期范围内的事件与各仓最近持仓，不扫描原始资产表。"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from sqlalchemy import and_, func
from sqlalchemy.orm import selectinload

from ..database import db
from ..inventory_access import visible_snapshots
from ..models import Snapshot, beijing_iso
from ..observation import snapshot_quality
from ..subscription_scans import personal_reports
from .archive import _assets, _holdings, unpack, utc_time
from .models import AnalysisDay


@dataclass(slots=True)
class Changes:
    add: int = 0
    remove: int = 0
    unlocked_add: int = 0
    released: int = 0

    @property
    def net(self):
        return self.add + self.unlocked_add - self.remove

    def combine(self, other):
        self.add += other.add
        self.remove += other.remove
        self.unlocked_add += other.unlocked_add
        self.released += other.released

    def as_dict(self, known=True):
        return {k: getattr(self, k) if known else None for k in
                ("add", "remove", "unlocked_add", "released", "net")}


class ReportData:
    def __init__(self, selection):
        self.selection = selection
        self.dates = selection.dates
        self.names = {}
        self.holdings = defaultdict(dict)
        self.by_item = defaultdict(dict)
        self.observed = Counter()
        self.compared = Counter()
        self.measured = set()
        self.events = defaultdict(dict)
        self.changed_targets = defaultdict(set)
        self.updates = {}
        self._read()
        self.targets = {}
        for tid, target in selection.targets.items():
            rows = self.holdings.get(tid)
            self.targets[tid] = dict(target, updated_at=self.updates.get(tid),
                                     holding=sum(x[0] for x in rows.values()) if rows is not None else None,
                                     locked=sum(x[1] for x in rows.values()) if rows is not None else None,
                                     types=len(rows) if rows is not None else None)

    def _read(self):
        sel, day = self.selection, AnalysisDay
        if not sel.targets:
            return
        match = [day.target_id.in_(sel.targets), day.day <= self.dates[0]]
        if not sel.private:
            match.append(day.private.is_(False))
        events = db.session.query(day.target_id, day.day, day.events, day.private).filter(
            *match, day.day >= self.dates[-1])
        # 私有行包含当日固定轮和加扫的合并序列，不能再叠加固定轮。
        selected = {(tid, date): unpack(blob) for tid, date, blob, _ in events.order_by(day.private)}
        initial = {} if sel.private else personal_reports(sel.viewer_id, sel.targets)
        holdings = {}
        for tid, report in initial.items():
            at = utc_time(report["at"])
            date = beijing_iso(at)[:10]
            if "holdings" not in report or date > self.dates[0] or (sel.cutoff and at > sel.cutoff):
                continue
            holdings[tid] = (at, report["holdings"])
            if date >= self.dates[-1]:
                # 首扫只记录持仓。校正下一次定时轮时，不能把公共增量再累加一次。
                rows = selected.setdefault((tid, date), [])
                rows.append([report["at"], None])
                rows.sort(key=lambda row: row[0])
            if event := report.get("event"):
                event_day = beijing_iso(utc_time(event[0]))[:10]
                for row in selected.get((tid, event_day), ()):
                    if row[0] == event[0]:
                        row[1] = event[1]
                        break
        frozen = set()
        for (tid, date), entries in selected.items():
            observed = False
            for stamp, delta in entries:
                if sel.cutoff and utc_time(stamp) > sel.cutoff:
                    if observed:
                        frozen.add(tid)
                    break
                observed = True
                if delta is None:
                    continue
                self.measured.add((tid, date))
                bucket = self.events[tid].setdefault(date, {})
                for market, (name, *counts) in delta.items():
                    self.names[market] = name
                    self.changed_targets[market].add(tid)
                    bucket.setdefault(market, Changes()).combine(Changes(*counts))
            self.observed[date] += int(observed)
            self.compared[date] += int((tid, date) in self.measured)
        if sel.cutoff:
            cutoff_day = beijing_iso(sel.cutoff)[:10]
            if cutoff_day < self.dates[-1]:
                frozen.update(tid for (tid,) in db.session.query(day.target_id).filter(
                    *match, day.day == cutoff_day, day.scanned_at > sel.cutoff))
            match.append(day.scanned_at <= sel.cutoff)
        latest = db.session.query(day.target_id, func.max(day.scanned_at).label("stamp")).filter(
            *match).group_by(day.target_id).subquery()
        rows = db.session.query(day.target_id, day.scanned_at, day.holdings).join(
            latest, and_(day.target_id == latest.c.target_id, day.scanned_at == latest.c.stamp))
        # 即使时间戳碰巧相同，普通会话的查询也不能读取私有列。
        if not sel.private:
            rows = rows.filter(day.private.is_(False))
        if frozen:
            self._frozen_holdings(frozen, sel.cutoff)
        for tid, stamp, blob in rows.order_by(day.private.desc()):
            if tid in self.updates or (tid in holdings and holdings[tid][0] > utc_time(stamp)):
                continue
            self._set_holdings(tid, stamp, unpack(blob))
        for tid, (at, items) in holdings.items():
            if tid not in self.updates:
                self._set_holdings(tid, at, items)

    def _set_holdings(self, tid, stamp, stocks):
        self.updates[tid] = beijing_iso(stamp)
        self.holdings[tid] = {}
        for market, (name, count, locked) in stocks.items():
            self.names[market] = name
            self.holdings[tid][market] = count, locked
            self.by_item[market][tid] = count, locked

    def _frozen_holdings(self, targets, cutoff):
        # 只有宽限期恰好截断日内多轮时才取受保护的到期前快照。绝不读到期后的日末持仓。
        from ..models import User
        viewer = db.session.get(User, self.selection.viewer_id)
        visible = visible_snapshots(Snapshot.query, viewer, targets).filter(
            Snapshot.scanned_at <= cutoff, Snapshot.coverage.in_(("ok", "complete")),
        )
        latest = visible.with_entities(
            Snapshot.target_id, func.max(Snapshot.scanned_at).label("stamp")
        ).group_by(Snapshot.target_id).subquery()
        snapshots = visible.join(latest, and_(Snapshot.target_id == latest.c.target_id,
                                              Snapshot.scanned_at == latest.c.stamp))
        for snapshot in snapshots.options(selectinload(Snapshot.items)):
            if not snapshot_quality(snapshot).get("comparable"):
                continue
            assets = _assets(snapshot.items)
            if assets is not None and sum(a[2] for a in assets.values()) == snapshot.total_items:
                self._set_holdings(snapshot.target_id, snapshot.scanned_at, _holdings(assets))

    def meta(self):
        return {"scope": self.selection.scope, "user_id": self.selection.user_id, "dates": self.dates,
                "updated_at": max(self.updates.values(), default=None), "target_count": len(self.targets),
                "holding_warehouses": len(self.updates),
                "observed": [self.observed[d] for d in self.dates],
                "compared": [self.compared[d] for d in self.dates]}

    def item(self, market):
        holders = self.by_item.get(market, {})
        return {"item_key": market, "name": self.names[market],
                "holding": sum(p[0] for p in holders.values()),
                "locked": sum(p[1] for p in holders.values()), "holders": len(holders)}

    def comparable_days(self, market):
        # 只有持有或在所选窗口操作过该单品的仓库，才可为该单品提供零变动证据。
        # 空变化字典也代表完成了对比；没有日期键则只有基线或缺少完整数据。
        targets = self.by_item.get(market, {}).keys() | self.changed_targets.get(market, set())
        return {day for tid in targets for day in self.events.get(tid, {})}

    def holder(self, market, tid):
        holding, locked = self.holdings.get(tid, {}).get(market, (0, 0) if tid in self.updates else (None, None))
        return dict(self.targets[tid], holding=holding, locked=locked)

    def top(self, market, size):
        ordered = sorted(self.by_item.get(market, {}).items(), key=lambda p: (-p[1][0], p[0]))
        return [self.holder(market, tid) for tid, _ in ordered[:size]]

    def changes(self):
        for tid, days in self.events.items():
            for date, items in days.items():
                for market, changes in items.items():
                    yield tid, date, market, changes
