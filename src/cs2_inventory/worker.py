from __future__ import annotations

import collections
import gzip
import json
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import timedelta, timezone
from typing import Any

from flask import current_app

from . import inventory_engine, qq_delivery
from .api_inventory import run_api_inventory_query
from .app import create_app
from .dashboard import record_daily_job
from .database import db
from .entitlements import scan_job_eligible
from .extra_scans import AdminScanRun, claim_extra_scan, skip_reason
from .localization import process_localization_job
from .models import (
    LocalizationJob,
    QuotaUsage,
    ScanBatch,
    ScanJob,
    SteamTarget,
    beijing_iso,
    utcnow,
)
from .network import steam_urlopen
from .protected_feed import scan_signal
from .services import prune_expired, state_set, store_snapshot
from .unified import evidence_json, public_payload, unify_inventory

_claim_lock = threading.Lock()


class SlidingWindowLimiter:
    def __init__(self, limit: int = 18, seconds: int = 60):
        self.limit = limit
        self.seconds = seconds
        self.lock = threading.Lock()
        self.events: collections.deque[float] = collections.deque()

    def acquire(self) -> None:
        while True:
            with self.lock:
                now = time.monotonic()
                while self.events and self.events[0] <= now - self.seconds:
                    self.events.popleft()
                if len(self.events) < self.limit:
                    self.events.append(now)
                    return
                sleep_for = max(0.05, self.events[0] + self.seconds - now)
            time.sleep(sleep_for)


RATE_LIMITER = SlidingWindowLimiter()
_extra_request = ContextVar("extra_request", default=None)


def _inventory_throttle():
    # The engine hook is global. Keep the per-attempt ledger local to this worker thread.
    RATE_LIMITER.acquire()
    record = _extra_request.get()
    if record is not None:
        record()


def profile_refresh_due(updated_at, *, days: int) -> bool:
    """Handle SQLite datetimes, which are returned without tzinfo."""
    if updated_at is None:
        return True
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    return updated_at < utcnow() - timedelta(days=days)


def _publishes_to_target(job: ScanJob) -> bool:
    # Old manual jobs can carry a target_id. Their result belongs only to the requester.
    return job.target_id is not None and job.kind not in {"manual", "instant"}


def recover_interrupted_jobs() -> int:
    # Never automatically repeat an interrupted paid extra scan.
    interrupted = AdminScanRun.query.filter_by(status="running").update(
        {"status": "failed", "finished_at": utcnow(), "error": "加扫中断，等待下一个计划时刻"})
    jobs = ScanJob.query.filter_by(status="running").all()
    for job in jobs:
        job.status = "queued"
        job.started_at = None
        if _publishes_to_target(job):
            target = db.session.get(SteamTarget, job.target_id)
            if target:
                target.scan_status = "queued"
    localization_jobs = LocalizationJob.query.filter_by(status="running").all()
    for job in localization_jobs:
        job.status = "queued"
    db.session.commit()
    return len(jobs) + len(localization_jobs) + interrupted


def fetch_persona_name(steamid: str) -> str | None:
    key = current_app.config["STEAMWEBAPI_KEY"]
    if not key:
        return None
    url = "https://www.steamwebapi.com/steam/api/profile?" + urllib.parse.urlencode({"key": key, "steam_id": steamid})
    try:
        with steam_urlopen(url, timeout=20) as response:
            payload = json.loads(response.read())
        candidates = [payload]
        if isinstance(payload, list):
            candidates = payload
        elif isinstance(payload, dict):
            for key_name in ("profile", "data", "player", "response"):
                value = payload.get(key_name)
                if isinstance(value, dict):
                    candidates.append(value)
        for row in candidates:
            if not isinstance(row, dict):
                continue
            for field in ("personaname", "persona_name", "name", "steam_name"):
                if row.get(field):
                    return str(row[field])[:255]
    except Exception:
        return None
    return None


def refresh_official_usage() -> dict:
    key = current_app.config["STEAMWEBAPI_KEY"]
    if current_app.config.get("TESTING"):
        result = {"available": False, "error": "testing"}
    elif not key:
        result = {"available": False, "error": "API Key 未配置"}
    else:
        url = "https://www.steamwebapi.com/account/me?" + urllib.parse.urlencode({"key": key})
        try:
            with steam_urlopen(url, timeout=20) as response:
                payload = json.loads(response.read())
            result = {"available": True, "payload": payload, "checked_at": beijing_iso(utcnow())}
        except Exception as exc:
            result = {"available": False, "error": str(exc)[:500], "checked_at": beijing_iso(utcnow())}
    state_set("official_quota_json", json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    db.session.commit()
    return result


def estimate_inventory_credits(result: dict) -> int:
    requests = 0
    has_attempt_counts = False
    for value in (result.get("sources") or {}).values():
        if isinstance(value, dict) and "provider_requests" in value:
            has_attempt_counts = True
            requests += int(value.get("provider_requests", 0) or 0)
    if has_attempt_counts:
        return requests * current_app.config["INVENTORY_CREDITS_PER_REQUEST"]
    return (
        current_app.config["REQUESTS_PER_SCAN"]
        * current_app.config["INVENTORY_CREDITS_PER_REQUEST"]
    )


def claim_next_job() -> int | None:
    with _claim_lock:
        # 晚间任务按组领取，实际查询与其他任务采用相同引擎。
        job = (
            ScanJob.query.filter(ScanJob.status == "queued", ScanJob.kind != "daily_light")
            .order_by(ScanJob.created_at.asc(), ScanJob.id.asc())
            .first()
        )
        if not job:
            return None
        job.status = "running"
        job.started_at = utcnow()
        if _publishes_to_target(job):
            target = db.session.get(SteamTarget, job.target_id)
            if target:
                target.scan_status = "scanning"
        db.session.commit()
        return job.id


def claim_next_localization_job() -> int | None:
    with _claim_lock:
        job = (
            LocalizationJob.query.filter(
                LocalizationJob.status == "queued",
                LocalizationJob.next_attempt_at <= utcnow(),
            )
            .order_by(LocalizationJob.next_attempt_at.asc(), LocalizationJob.id.asc())
            .first()
        )
        if not job:
            return None
        job.status = "running"
        db.session.commit()
        return job.id


def claim_batch_group(max_ids: int = 20) -> list[int] | None:
    """Claim up to max_ids queued daily_light jobs for one batched run."""
    with _claim_lock:
        jobs = (
            ScanJob.query.filter_by(status="queued", kind="daily_light")
            .order_by(ScanJob.created_at.asc(), ScanJob.id.asc())
            .limit(max_ids)
            .all()
        )
        if not jobs:
            return None
        job_ids = []
        for job in jobs:
            job.status = "running"
            job.started_at = utcnow()
            job_ids.append(job.id)
            if job.target_id:
                target = db.session.get(SteamTarget, job.target_id)
                if target:
                    target.scan_status = "scanning"
        db.session.commit()
        return job_ids


def claim_next_work() -> tuple[str, Any] | None:
    scan_id = claim_next_job()
    if scan_id is not None:
        return ("scan", scan_id)
    group_ids = claim_batch_group()
    if group_ids is not None:
        return ("scan_group", group_ids)
    localization_id = claim_next_localization_job()
    if localization_id is not None:
        return ("localization", localization_id)
    extra_id = claim_extra_scan()
    if extra_id is not None:
        return ("extra_scan", extra_id)
    return None


def finish_batch(batch_id: int | None) -> None:
    if not batch_id:
        return
    batch = db.session.get(ScanBatch, batch_id)
    if not batch:
        return
    jobs = ScanJob.query.filter_by(batch_id=batch.id).all()
    batch.completed_jobs = sum(job.status == "completed" for job in jobs)
    batch.failed_jobs = sum(job.status == "failed" for job in jobs)
    if jobs and all(job.status in {"completed", "failed", "cancelled"} for job in jobs):
        batch.status = "completed" if batch.failed_jobs == 0 else "completed_with_errors"
        batch.finished_at = utcnow()
        other_active = ScanBatch.query.filter(
            ScanBatch.id != batch.id,
            ScanBatch.kind == "daily",
            ScanBatch.status.in_(["queued", "running"]),
        ).first()
        if other_active is None:
            state_set("maintenance", "0")
            state_set("maintenance_message", "")
        prune_expired()
    db.session.commit()


def process_job(job_id: int) -> None:
    job = db.session.get(ScanJob, job_id)
    if job and job.kind == "daily_light":
        process_batch_group([job.id])
        return
    _run_inventory_job(job_id)


def instant_view(job, unified, alias):
    """一小时有效期内保留即时查询的成功分区，不合并资产或改写旧采集时间。"""
    data = public_payload(unified, scanned_at=beijing_iso(utcnow()))
    data["query_alias"] = alias
    previous = [job] + ScanJob.query.filter(
        ScanJob.steamid == job.steamid, ScanJob.kind == "instant", ScanJob.id < job.id,
        ScanJob.expires_at > utcnow(), ScanJob.result_json.is_not(None)
    ).order_by(ScanJob.id.desc()).all()
    for section in ("protected", "other"):
        current = data.get("inventory_sections", {}).get(section, {})
        if current.get("updated_at"):
            continue
        for row in previous:
            old = json.loads(row.result_json or "{}").get("inventory_sections", {}).get(section, {})
            if old.get("updated_at"):
                data.setdefault("inventory_sections", {})[section] = old
                data["sections_same_complete_round"] = False
                break
    return data


def _queue_qq_changes(observe, result) -> None:
    """库存已提交。通知失败不能把成功的库存扫描改成失败。"""
    try:
        observe(result)
    except Exception as exc:
        db.session.rollback()
        current_app.logger.warning("QQ inventory notification failed (%s)", type(exc).__name__)


def _run_inventory_job(job_id: int) -> None:
    job = db.session.get(ScanJob, job_id)
    if not job:
        return
    kind, batch_id = job.kind, job.batch_id
    if kind == "initial" and job.status == "cancelled":
        return
    first = (dict(id=job_id, kind=kind, steamid=job.steamid, target_id=job.target_id,
                  requested_by=job.requested_by, created_at=job.created_at) if kind == "initial" else None)

    def same_initial(*, lock=True):
        # 最后一个订阅被删后，SQLite 可复用目标和任务编号。请求在途期间发生的
        # 删除重建不得让旧响应写到新任务。仅在即将落库时持有写锁，不跨网络请求。
        if not first:
            return True
        source = ScanJob.query.filter_by(**first)
        if not lock:
            return source.with_entities(ScanJob.id).first() is not None
        if source.update({ScanJob.status: ScanJob.status}, synchronize_session=False):
            return True
        db.session.rollback()
        return False

    if not scan_job_eligible(job):
        if same_initial():
            _finish_job(job_id, status="cancelled", error="监控账号权益已到期")
            finish_batch(batch_id)
        return
    charged = 0
    snapshot = None
    query_alias = json.loads(job.result_json or "{}").get("query_alias", "")
    if job.kind == "manual" and job.expires_at is None:
        job.expires_at = utcnow() + timedelta(hours=1)

    def charge(result):
        nonlocal charged
        total = estimate_inventory_credits(result)
        if total > charged:
            db.session.add(QuotaUsage(endpoint="inventory", credits=total - charged, source=kind))
            db.session.commit()  # 请求已发生；存储或后续分区失败不撤销已发生账目。
            charged = total

    def progress(result):
        charge(result)
        if not same_initial():
            raise LookupError("首扫订阅已删除")
        unified = unify_inventory(result)
        if _publishes_to_target(job):
            target = db.session.get(SteamTarget, job.target_id)
            if target and scan_job_eligible(job):
                store_snapshot(target, unified)
                target.scan_status = "scanning"
        else:
            job.result_json = json.dumps(instant_view(job, unified, query_alias), ensure_ascii=False)
        db.session.commit()  # 保护物品即时可读，不等普通分区结束。

    try:
        inventory_engine.REQUEST_THROTTLE = _inventory_throttle
        result = run_api_inventory_query(job.steamid, key=current_app.config["STEAMWEBAPI_KEY"],
            language=current_app.config["ITEM_LANGUAGE"], timeout=120, round_id=job.id, on_progress=progress)
        charge(result)
        if not same_initial(lock=False):
            return
        unified = unify_inventory(result)
        if _publishes_to_target(job):
            target = db.session.get(SteamTarget, job.target_id)
            if not target:
                raise RuntimeError("监控目标已删除")
            refresh = not target.persona_name or profile_refresh_due(
                target.profile_updated_at, days=current_app.config["PROFILE_REFRESH_DAYS"])
            name = fetch_persona_name(target.steamid) if refresh and scan_job_eligible(job) else None
            if not same_initial():
                return
            if not scan_job_eligible(job):
                _finish_job(job_id, status="cancelled", error="监控账号权益已到期")
                return
            if refresh:
                target.persona_name = name or target.persona_name
                target.profile_updated_at = utcnow()
            snapshot = store_snapshot(target, unified)
            record_daily_job(job, target, snapshot)
            job.result_json = json.dumps({"target_id": target.id, "query_alias": query_alias,
                "protected_signal": scan_signal(snapshot, unified["_quality"]), "diagnostics": {
                **unified.get("_quality", {}), "elapsed_ms": unified["elapsed_ms"], "credits": charged,
                "errors": unified["errors"]}}, ensure_ascii=False)
        else:
            job.result_json = json.dumps(instant_view(job, unified, query_alias), ensure_ascii=False)
        job.status = "failed" if unified.get("_scan_status") in {"private", "failed"} else "completed"
        job.error = "; ".join(unified["errors"])[:2000] if job.status == "failed" else None
        job.finished_at = utcnow()
        notify = (snapshot is not None and snapshot.scheduled_slot is not None
                  and unified.get("_scan_status") == "ready")
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        if same_initial():
            _finish_job(job_id, status="failed", error=str(exc))
    else:
        if notify:
            _queue_qq_changes(qq_delivery.observe_snapshot, snapshot)
    finally:
        finish_batch(batch_id)


def process_extra_scan(run_id: int) -> None:
    """加扫不改变普通用户的库存。完整结果可触发超管已订阅的群通知。"""
    run = db.session.get(AdminScanRun, run_id)
    if not run or run.status != "running":
        return
    charged = run.credits

    def charge(total):
        nonlocal charged
        if total > charged:
            db.session.add(QuotaUsage(endpoint="inventory", credits=total - charged, source="admin_extra"))
            AdminScanRun.query.filter_by(id=run_id).update({"credits": total})
            db.session.commit()  # Independent of snapshot processing and analysis.
            charged = total

    def progress(result):
        charge(estimate_inventory_credits(result))

    def attempt():
        charge(charged + current_app.config["INVENTORY_CREDITS_PER_REQUEST"])

    try:
        target = db.session.get(SteamTarget, run.target_id)
        reason = skip_reason(run, target, utcnow())
        if reason:
            run.status, run.error, run.finished_at = "skipped", reason, utcnow()
            db.session.commit()
            return
        inventory_engine.REQUEST_THROTTLE = _inventory_throttle
        token = _extra_request.set(attempt)
        try:
            result = run_api_inventory_query(
                target.steamid, key=current_app.config["STEAMWEBAPI_KEY"],
                language=current_app.config["ITEM_LANGUAGE"], timeout=120,
                round_id=f"admin-extra-{run_id}", on_progress=progress)
        finally:
            _extra_request.reset(token)
        progress(result)
        unified = unify_inventory(result)
        run.finished_at = utcnow()
        run.coverage = unified["coverage"]
        quality = unified["_scan_status"]
        if quality == "ready":
            from .analysis import archive_private_snapshot

            run.status = "success"
            run.total_items, run.item_types = unified["total_items"], unified["item_types"]
            items = [dict(asset, evidence_json=evidence_json(asset)) for asset in unified["_assets"]]
            run.payload_gzip = gzip.compress(json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode())
            archive_private_snapshot(run.target_id, run.finished_at, items, complete=True)
        else:
            run.status = "failed"
            run.error = {"private": "库存已私密", "partial": "库存数据不完整"}.get(quality, "库存请求失败")
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        # Provider exceptions can include authenticated request URLs.
        current_app.logger.warning("Extra scan %d failed (%s)", run_id, type(exc).__name__)
        AdminScanRun.query.filter_by(id=run_id, status="running").update(
            {"status": "failed", "error": "加扫执行失败", "finished_at": utcnow()})
        db.session.commit()
    else:
        if quality == "ready":
            _queue_qq_changes(qq_delivery.observe_extra, run)


def _finish_job(job_id: int, *, status: str, error: str | None = None) -> None:
    """Mark a claimed job as failed without losing the target state update."""
    job = db.session.get(ScanJob, job_id)
    if not job:
        return
    job.status = status
    if error:
        job.error = error[:2000]
    job.finished_at = utcnow()
    if _publishes_to_target(job):
        target = db.session.get(SteamTarget, job.target_id)
        if target and status == "cancelled" and job.kind == "initial":
            # 退订后仍有其他人监控同仓，取消首扫不能把共享仓库永久留在扫描中。
            from .services import restore_target_after_unsubscribe
            restore_target_after_unsubscribe(target)
        elif target:
            target.last_scan_at = utcnow()
            if status == "failed":
                target.scan_status = "failed"
                target.last_error = job.error
                record_daily_job(job, target)
    db.session.commit()


def process_batch_group(job_ids: list[int]) -> None:
    """午间、晚间任务与其他任务共用 API 单源引擎；各目标故障隔离。"""
    for job_id in job_ids:
        job = db.session.get(ScanJob, job_id)
        if job and job.status == "running":
            _run_inventory_job(job_id)


def _deliver_qq(app) -> None:
    """独立发送，等待腾讯响应时不占用两个库存扫描槽。"""
    while True:
        try:
            with app.app_context():
                if qq_delivery.dispatch_once():
                    continue
        except Exception as exc:
            app.logger.warning("QQ delivery worker failed (%s)", type(exc).__name__)
        time.sleep(2)


def worker_loop(*, once: bool = False) -> None:
    app = create_app()
    with app.app_context():
        recover_interrupted_jobs()
        if once:
            while True:
                work = claim_next_work()
                if work is None:
                    while qq_delivery.dispatch_once():
                        pass
                    return
                _process_work(*work)
        threading.Thread(target=_deliver_qq, args=(app,), name="qq-delivery", daemon=True).start()
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = set()
            while True:
                futures = {future for future in futures if not future.done()}
                while len(futures) < 2:
                    work = claim_next_work()
                    if work is None:
                        break
                    futures.add(executor.submit(_process_with_context, app, *work))
                time.sleep(1 if futures else 3)


def _process_work(kind: str, job_id: Any) -> None:
    if kind == "scan":
        process_job(job_id)
    elif kind == "extra_scan":
        process_extra_scan(job_id)
    elif kind == "scan_group":
        process_batch_group(job_id)
    else:
        process_localization_job(job_id)


def _process_with_context(app, kind: str, job_id: Any) -> None:
    with app.app_context():
        _process_work(kind, job_id)


if __name__ == "__main__":
    worker_loop()
