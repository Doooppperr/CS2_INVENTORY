"""库存通知测试使用本地 SQLite、实际扫描归档结构和模拟 QQ 发送。"""
import gzip
import json
import sys
import tempfile
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from flask import Flask

from cs2_inventory import qq_delivery as delivery
from cs2_inventory.api_inventory import SOURCE_POLICY
from cs2_inventory.database import db
from cs2_inventory.extra_scans import AdminScanRun
from cs2_inventory.models import QuotaUsage, SteamTarget, Subscription, User, utcnow
from cs2_inventory.qq_admin import handle_qq_event
from cs2_inventory.qq_models import (
    QQBaseline,
    QQBot,
    QQDelivery,
    QQGroup,
    QQSubscription,
)
from cs2_inventory.scheduling import as_utc
from cs2_inventory.services import store_snapshot
from cs2_inventory.unified import evidence_json, unify_inventory
from tests.test_api_inventory import scheduled_job

START = datetime(2026, 12, 1, 1, tzinfo=timezone.utc)


class MockQQError(Exception):
    def __init__(self, message, *, retryable=False, code=0):
        super().__init__(message)
        self.retryable = retryable
        self.code = code


def asset(key, amount=1, name="武器箱", protected=False):
    return dict(asset_key=str(key), amount=amount, name=name, is_trade_protected=protected,
                observation="live", api_contexts=["protected" if protected else "other"])


class QQDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Flask(__name__)
        path = Path(self.temp.name) / "queue.sqlite"
        self.app.config.update(TESTING=True, SECRET_KEY="fixture", SQLALCHEMY_DATABASE_URI=f"sqlite:///{path}")
        db.init_app(self.app)
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        self.bot = QQBot(app_id="fixture-app")
        self.bot.set_secret("fixture-secret")
        self.target = SteamTarget(steamid="76561198000000001", persona_name="玩家")
        self.group = QQGroup(openid="group-A", name="测试群")
        db.session.add_all([self.bot, self.target, self.group])
        db.session.commit()
        self.send = Mock(return_value="message-id")
        transport = SimpleNamespace(QQError=MockQQError, send_group_message=self.send)
        fake = patch.dict(sys.modules, {"cs2_inventory.qq_transport": transport})
        fake.start()
        self.addCleanup(fake.stop)

    def tearDown(self):
        db.session.remove()
        db.engine.dispose()
        self.context.pop()
        self.temp.cleanup()

    def subscribe(self, group=None, minute=0):
        group = group or self.group
        db.session.add(group)
        db.session.flush()
        sub = QQSubscription(group_id=group.id, target_id=self.target.id,
                             created_at=START + timedelta(minutes=minute))
        db.session.add(sub)
        db.session.commit()
        return sub

    def regular(self, minute, *items, scheduled=True, complete=True):
        quality = dict(source_policy=SOURCE_POLICY, comparable=complete, final=True,
                       scan_round=str(scheduled_job(self.target).id) if scheduled else "initial",
                       api_contexts={key: {"complete": complete} for key in ("protected", "other")})
        data = unify_inventory({"_api_assets": list(items), "quality": quality,
                                "coverage": {"status": "complete" if complete else "partial"}})
        with patch("cs2_inventory.services.utcnow", return_value=START + timedelta(minutes=minute)):
            row = store_snapshot(self.target, data)
            db.session.commit()
        return row

    def extra(self, minute, *items, status="success", coverage="complete"):
        stamp = START + timedelta(minutes=minute)
        payload = [dict(item, evidence_json=evidence_json(item)) for item in items]
        run = AdminScanRun(
            target_id=self.target.id, scheduled_at=stamp - timedelta(seconds=30), finished_at=stamp,
            status=status, coverage=coverage, total_items=sum(item["amount"] for item in items),
            item_types=len({item["name"] for item in items}),
            payload_gzip=gzip.compress(json.dumps(payload).encode()),
        )
        db.session.add(run)
        db.session.commit()
        return run

    def test_skip_unsubscribed_unconfigured_and_inactive_before_decoding(self):
        with patch.object(delivery, "_extra_snapshot", side_effect=AssertionError("无需解压")):
            delivery.observe_extra(self.extra(1, asset(1)))
            self.subscribe()
            self.group.enabled = False
            delivery.observe_extra(self.extra(2, asset(2)))
            self.group.enabled, self.group.can_send = True, False
            delivery.observe_extra(self.extra(3, asset(3)))
            self.group.can_send = None
            db.session.delete(self.bot)
            delivery.observe_extra(self.extra(4, asset(4)))
        self.assertEqual(QQBaseline.query.count(), 0)
        self.assertEqual(QQDelivery.query.count(), 0)

    def test_full_timeline_preserves_asset_replacements_amounts_and_privacy(self):
        user = User(username="private_account", password_hash="fixture", account_kind="internal")
        db.session.add(Subscription(user=user, target=self.target, remark="私人备注"))
        self.subscribe()
        first = self.regular(1, asset(1, 3), asset(2))
        delivery.observe_snapshot(first)
        self.assertEqual(QQDelivery.query.count(), 0)
        middle = self.extra(2, asset(1, 5, protected=True), asset(3, protected=True))
        delivery.observe_extra(middle)
        delivery.observe_extra(middle)
        delivery.observe_snapshot(first)
        row = QQDelivery.query.one()
        self.assertNotIn("新增 3 件", row.content)
        self.assertIn("新增黄锁 3 件", row.content)
        self.assertIn("移除 1 件", row.content)
        self.assertIn("玩家 (76561198000000001)", row.content)
        self.assertIn("12-01 09:02", row.content)
        for private in ("私人备注", "private_account", "group-A", "fixture-secret"):
            self.assertNotIn(private, row.content)
        delivery.observe_snapshot(self.regular(3, asset(1, 4, "新名称"), asset(3)))
        latest = QQDelivery.query.order_by(QQDelivery.id.desc()).first()
        self.assertIn("移除 1 件", latest.content)
        self.assertNotIn("新增", latest.content)
        delivery.observe_extra(self.extra(4, asset(1, 4, protected=True), asset(3)))
        self.assertEqual(QQDelivery.query.count(), 2)
        self.assertEqual(as_utc(QQBaseline.query.one().scanned_at), START + timedelta(minutes=4))
        self.assertEqual(QuotaUsage.query.count(), 0)
        self.send.assert_not_called()

    def test_first_subscription_uses_newest_complete_predecessor_without_backfill(self):
        self.regular(1, asset(1))
        previous = self.extra(2, asset(1), asset(2))
        self.regular(3, asset(10), scheduled=False)
        self.subscribe(minute=4)
        delivery.observe_extra(previous)
        self.assertEqual(QQBaseline.query.count(), 0)
        delivery.observe_snapshot(self.regular(5, asset(1), asset(2), asset(3)))
        row = QQDelivery.query.one()
        self.assertIn("新增 1 件", row.content)
        self.assertNotIn("移除", row.content)
        self.assertTrue(delivery.dispatch_once())
        self.send.assert_called_once_with("fixture-app", "fixture-secret", "group-A", row.content)
        self.assertEqual(row.status, "sent")
        self.assertIsNotNone(row.sent_at)
        self.assertFalse(delivery.dispatch_once())

    def _check_subscription_after_cached_scan(self, scan):
        scan(2, asset(1))
        scan(3, dict(asset(1), observation="cached"))
        self.subscribe(minute=4)
        delivery.observe_snapshot(self.regular(5, asset(1), asset(3)))
        self.assertEqual(QQDelivery.query.one().content.splitlines()[2:], ["新增 1 件　武器箱 ×1"])

    def test_subscription_skips_cached_scheduled_scan(self):
        self._check_subscription_after_cached_scan(self.regular)

    def test_subscription_skips_cached_extra_scan(self):
        self._check_subscription_after_cached_scan(self.extra)

    def test_subscription_stops_at_newer_valid_scan_before_older_extra(self):
        self.extra(1, asset(9999))
        with patch.object(delivery, "_extra_snapshot", side_effect=AssertionError("无需解压较早的加扫")):
            self._check_subscription_after_cached_scan(self.regular)

    def test_corrupt_scheduled_scans_do_not_block_the_next_change(self):
        self.subscribe()
        delivery.observe_extra(self.extra(1, asset(1)))
        truncated = self.regular(2, asset(2))
        truncated.payload_gzip = truncated.payload_gzip[:-4]
        damaged = self.regular(3, asset(3))
        damaged.payload_gzip = gzip.compress(b"{}")[:10] + b"\x07" + bytes(8)
        db.session.commit()
        delivery.observe_snapshot(truncated)
        delivery.observe_snapshot(damaged)
        self.assertEqual(as_utc(QQBaseline.query.one().scanned_at), START + timedelta(minutes=1))
        delivery.observe_snapshot(self.regular(4, asset(1), asset(4)))
        self.assertEqual(QQDelivery.query.one().content.splitlines()[2:], ["新增 1 件　武器箱 ×1"])

    def test_resubscribe_skips_changes_while_unsubscribed(self):
        first = self.subscribe()
        delivery.observe_extra(self.extra(1, asset(1)))
        db.session.delete(first)
        db.session.commit()
        delivery.observe_snapshot(self.regular(2, asset(2)))
        delivery.observe_snapshot(self.regular(3, dict(asset(3), observation="cached")))
        self.subscribe(minute=4)
        delivery.observe_extra(self.extra(5, asset(2)))
        self.assertEqual(QQDelivery.query.count(), 0)

    def test_private_failed_partial_cached_corrupt_and_initial_are_silent(self):
        self.subscribe()
        delivery.observe_snapshot(self.regular(1, asset(1)))
        delivery.observe_snapshot(None)
        delivery.observe_snapshot(self.regular(2, asset(2), scheduled=False))
        delivery.observe_snapshot(self.regular(3, asset(3), complete=False))
        delivery.observe_extra(self.extra(4, status="failed"))
        delivery.observe_extra(self.extra(5, coverage="partial"))
        delivery.observe_extra(self.extra(6, dict(asset(6), observation="cached")))
        delivery.observe_extra(self.extra(7, asset("synthetic:bad")))
        bad = self.extra(8, asset(8))
        bad.payload_gzip = b"invalid"
        db.session.commit()
        delivery.observe_extra(bad)
        delivery.observe_snapshot(self.regular(9, dict(asset(9), observation="cached")))
        self.assertEqual(as_utc(QQBaseline.query.one().scanned_at), START + timedelta(minutes=1))
        self.assertEqual(QQDelivery.query.count(), 0)
        delivery.observe_snapshot(self.regular(10))
        self.assertIn("移除 1 件", QQDelivery.query.one().content)

    def test_group_filters_and_protected_return(self):
        self.group.notify_added = self.group.notify_removed = False
        self.subscribe()
        other = QQGroup(openid="group-B", name="仅移除", notify_added=False, notify_protected=False)
        self.subscribe(other)
        delivery.observe_snapshot(self.regular(1, asset(1, protected=True), asset(2)))
        delivery.observe_extra(self.extra(2, asset(2, protected=True)))
        delivery.observe_snapshot(self.regular(3, asset(1, protected=True), asset(2), asset(3)))
        self.assertEqual(QQDelivery.query.one().group_id, other.id)
        delivery.observe_extra(self.extra(4, asset(1), asset(2), asset(3), asset(4, protected=True)))
        row = QQDelivery.query.filter_by(group_id=self.group.id).one()
        self.assertIn("新增黄锁 1 件", row.content)
        self.assertNotIn("移除", row.content)
        self.assertNotIn("其中", row.content)

    def test_added_and_newly_protected_are_mutually_exclusive(self):
        self.group.notify_protected = False
        self.subscribe()
        delivery.observe_snapshot(self.regular(1))
        delivery.observe_extra(self.extra(2, asset(1, 2, "黄锁物品", protected=True)))
        self.assertEqual(QQDelivery.query.count(), 0)
        delivery.observe_snapshot(self.regular(3, asset(1, 3, "黄锁物品", protected=True), asset(2, 4)))
        content = QQDelivery.query.one().content
        self.assertIn("新增 4 件", content)
        self.assertNotIn("黄锁物品", content)

    def test_all_item_names_and_counts_are_listed_within_each_category(self):
        self.subscribe()
        old = [asset(i, i, f"旧物品{i}") for i in range(1, 11)]
        delivery.observe_snapshot(self.regular(1, *old))
        new = [asset(10 + i, i, f"普通物品{i}") for i in range(1, 11)]
        locked = [asset(20 + i, i, f"黄锁物品{i}", protected=True) for i in range(1, 11)]
        delivery.observe_extra(self.extra(2, *new, *locked, asset(31, 2, "普通物品1")))
        content = QQDelivery.query.one().content
        self.assertEqual(content.splitlines()[2:], [
            "新增 57 件",
            *[f"普通物品{i} ×{i}" for i in range(10, 3, -1)],
            "普通物品1 ×3", "普通物品3 ×3", "普通物品2 ×2",
            "新增黄锁 55 件",
            *[f"黄锁物品{i} ×{i}" for i in range(10, 0, -1)],
            "移除 55 件",
            *[f"旧物品{i} ×{i}" for i in range(10, 0, -1)],
        ])

    def test_long_changes_queue_complete_ordered_pages_once_and_retry_in_order(self):
        self.subscribe()
        delivery.observe_extra(self.extra(1))
        names = [f"纪念品 | 测试物品 {i:03d} · {'星' * 23} ⭐（久经沙场）" for i in range(55)]
        scan = self.regular(2, *[asset(i + 1, 2, name) for i, name in enumerate(names)])
        delivery.observe_snapshot(scan)
        delivery.observe_snapshot(scan)
        rows = QQDelivery.query.order_by(QQDelivery.id).all()
        self.assertGreater(len(rows), 2)
        self.assertEqual(len({row.event_key for row in rows}), len(rows))
        details = []
        for i, row in enumerate(rows, 1):
            self.assertLessEqual(len(row.content.encode()), delivery._MESSAGE_BYTES)
            title, account, section, *items = row.content.splitlines()
            self.assertEqual(title, f"库存变动 · 12-01 09:02 ({i}/{len(rows)})")
            self.assertEqual(account, "玩家 (76561198000000001)")
            self.assertEqual(section, "新增 110 件" if i == 1 else "新增（续）")
            self.assertTrue(items)
            details.extend(items)
        self.assertEqual(details, [f"{name} ×2" for name in names])
        self.send.side_effect = [MockQQError("网络繁忙", retryable=True)] + ["ok"] * len(rows)
        now = utcnow() + timedelta(seconds=5)
        with patch.object(delivery, "utcnow", return_value=now):
            self.assertTrue(delivery.dispatch_once())
        with patch.object(delivery, "utcnow", return_value=now + timedelta(seconds=5)):
            self.assertFalse(delivery.dispatch_once())
        for index in range(len(rows)):
            with patch.object(delivery, "utcnow", return_value=now + timedelta(seconds=10 + index * 2)):
                self.assertTrue(delivery.dispatch_once())
        self.assertEqual([call.args[3] for call in self.send.call_args_list],
                         [rows[0].content] + [row.content for row in rows])
        self.assertTrue(all(row.status == "sent" for row in rows))

    def test_paginated_sections_respect_filters_and_preserve_multibyte_names(self):
        self.group.notify_added = False
        long_name = "🔒" * 512
        changes = (Counter({"忽略": 1}), Counter({"移出物品": 1}), Counter({long_name: 2}))
        pages = delivery._messages(self.group, self.target, START, changes)
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(len(page.encode()) <= delivery._MESSAGE_BYTES for page in pages))
        body = "".join(page.split("\n", 2)[2] for page in pages)
        self.assertNotIn("忽略", body)
        self.assertEqual(body.replace("新增黄锁（续）\n", ""),
                         f"新增黄锁 2 件　{long_name} ×2\n移除 1 件　移出物品 ×1")

    def test_subscription_removal_cancels_unsent_parts(self):
        sub = self.subscribe()
        delivery.observe_extra(self.extra(1))
        delivery.observe_extra(self.extra(2, *[asset(i, 1, f"{i:03d} 武器箱") for i in range(1, 201)]))
        self.assertGreater(QQDelivery.query.count(), 1)
        self.assertTrue(delivery.dispatch_once())
        db.session.delete(sub)
        db.session.commit()
        with patch.object(delivery, "utcnow", return_value=utcnow() + timedelta(seconds=3)):
            for _ in range(QQDelivery.query.count() - 1):
                self.assertTrue(delivery.dispatch_once())
        self.assertEqual(QQDelivery.query.filter_by(status="cancelled").count(), QQDelivery.query.count() - 1)
        self.send.assert_called_once()

    def test_a_failed_part_does_not_repeat_or_drop_the_rest(self):
        sub = self.subscribe()
        delivery.observe_snapshot(self.regular(1))
        scan = self.extra(2, *[asset(i, 1, f"{i:03d} 武器箱") for i in range(1, 201)])
        delivery.observe_extra(scan)
        rows = QQDelivery.query.order_by(QQDelivery.id).all()
        self.assertGreater(len(rows), 2)
        binding = delivery._binding(self.bot, self.group, sub)
        key = f"change:{self.group.id}:{self.target.id}:{as_utc(scan.finished_at).isoformat()}"
        self.assertEqual(rows[0].event_key, f"{key}:{binding}")
        self.send.side_effect = [MockQQError("未通过审核"), RuntimeError()] + ["ok"] * (len(rows) - 2)
        now = utcnow() + timedelta(seconds=3)
        for i in range(len(rows)):
            with patch.object(delivery, "utcnow", return_value=now + timedelta(seconds=2 * i)):
                self.assertTrue(delivery.dispatch_once())
        self.assertEqual([row.status for row in rows], ["failed", "failed"] + ["sent"] * (len(rows) - 2))
        self.assertEqual([call.args[3] for call in self.send.call_args_list], [row.content for row in rows])

    def test_queued_message_rechecks_subscription_and_settings(self):
        groups = [self.group] + [QQGroup(openid=f"group-{i}", name="测试") for i in range(6)]
        subscriptions = [self.subscribe(group) for group in groups]
        delivery.observe_snapshot(self.regular(1, asset(1)))
        delivery.observe_extra(self.extra(2, asset(2)))
        groups[0].enabled = False
        groups[1].can_send = False
        groups[2].openid = "changed"
        groups[3].notify_removed = False
        db.session.delete(subscriptions[4])
        db.session.delete(subscriptions[5])
        groups[6].name = "仅改名"
        db.session.commit()
        self.subscribe(groups[5], minute=3)
        for _ in groups:
            self.assertTrue(delivery.dispatch_once())
        self.assertEqual(QQDelivery.query.filter_by(status="cancelled", attempts=0).count(), 6)
        self.assertEqual(QQDelivery.query.filter_by(status="sent").one().group_id, groups[6].id)
        self.send.assert_called_once()

    def test_test_message_is_transactional_and_bot_change_cancels_old_tasks(self):
        delivery.enqueue_test(self.group)
        db.session.rollback()
        self.assertFalse(delivery.dispatch_once())
        row = delivery.enqueue_test(self.group)
        self.bot.app_id = "new-app"
        db.session.commit()
        self.assertTrue(delivery.dispatch_once())
        self.assertEqual(row.status, "cancelled")
        self.send.assert_not_called()
        self.group.enabled = False
        row = delivery.enqueue_test(self.group)
        db.session.commit()
        self.assertTrue(delivery.dispatch_once())
        self.assertEqual((row.status, row.kind, row.attempts), ("sent", "test", 1))
        self.assertIs(self.group.can_send, True)
        self.assertFalse(delivery.dispatch_once())
        self.send.assert_called_once()

    def test_success_does_not_override_a_concurrent_permission_event(self):
        def disable(*args):
            with self.app.app_context():
                QQGroup.query.filter_by(openid="group-A").update({"can_send": False})
                db.session.commit()
            return "message-id"

        self.send.side_effect = disable
        row = delivery.enqueue_test(self.group)
        db.session.commit()
        self.assertTrue(delivery.dispatch_once())
        self.assertEqual(row.status, "sent")
        self.assertIs(self.group.can_send, False)

    def test_permission_error_preserves_reason_and_allows_manual_retest(self):
        self.group.can_send = True
        self.send.side_effect = [MockQQError("本群未开启主动消息，请在群设置中开启", code=40034105), "ok"]
        row = delivery.enqueue_test(self.group)
        db.session.commit()
        self.assertTrue(delivery.dispatch_once())
        self.assertEqual((row.status, row.error), ("failed", "本群未开启主动消息，请在群设置中开启"))
        self.assertIsNone(self.group.can_send)
        retry = delivery.enqueue_test(self.group)
        db.session.commit()
        with patch.object(delivery, "utcnow", return_value=utcnow() + timedelta(seconds=2)):
            self.assertTrue(delivery.dispatch_once())
        self.assertEqual(retry.status, "sent")
        self.assertIs(self.group.can_send, True)

    def test_permission_denial_does_not_override_a_concurrent_permission_event(self):
        def reject(app_id, secret, openid, content):
            with self.app.app_context():
                handle_qq_event("GROUP_BOT_PROACTIVE_MSG_CHANGE", {
                    "group_openid": openid, "allow_proactive_msg": allowed,
                })
            raise MockQQError("本群未开启主动消息", code=40034105)

        self.send.side_effect = reject
        for allowed in (False, True):
            with self.subTest(allowed=allowed):
                group = QQGroup(openid=f"group-{allowed}", name="测试群", can_send=True)
                db.session.add(group)
                db.session.flush()
                row = delivery.enqueue_test(group)
                db.session.commit()
                with patch("cs2_inventory.qq_admin.utcnow", return_value=as_utc(group.updated_at)):
                    self.assertTrue(delivery.dispatch_once())
                self.assertEqual((row.status, row.error), ("failed", "本群未开启主动消息"))
                self.assertIs(group.can_send, allowed)

    def test_permission_denial_clears_stale_permission_despite_another_groups_message(self):
        def reject(*args):
            with self.app.app_context():
                handle_qq_event("GROUP_AT_MESSAGE_CREATE", {
                    "group_openid": "group-B", "content": "普通消息",
                })
            raise MockQQError("本群未开启主动消息", code=40034105)

        self.group.can_send = True
        self.send.side_effect = reject
        row = delivery.enqueue_test(self.group)
        db.session.commit()
        self.assertTrue(delivery.dispatch_once())
        self.assertEqual((row.status, row.error), ("failed", "本群未开启主动消息"))
        self.assertIsNone(self.group.can_send)

    def test_permission_denial_clears_stale_permission_during_group_rename(self):
        def reject(app_id, secret, openid, content):
            with self.app.app_context():
                QQGroup.query.filter_by(openid=openid).one().name = "新群名"
                db.session.commit()
            raise MockQQError("本群未开启主动消息", code=40034105)

        self.group.can_send = True
        self.send.side_effect = reject
        row = delivery.enqueue_test(self.group)
        db.session.commit()
        self.assertTrue(delivery.dispatch_once())
        self.assertEqual((row.status, self.group.name), ("failed", "新群名"))
        self.assertIsNone(self.group.can_send)

    def test_network_error_keeps_confirmed_permission(self):
        self.group.can_send = True
        self.send.side_effect = MockQQError("无法连接 QQ 服务", retryable=True)
        row = delivery.enqueue_test(self.group)
        db.session.commit()
        self.assertTrue(delivery.dispatch_once())
        self.assertEqual(row.status, "pending")
        self.assertIs(self.group.can_send, True)

    def test_blocked_or_unbound_group_cannot_receive_tests(self):
        row = delivery.enqueue_test(self.group)
        self.group.can_send = False
        db.session.commit()
        self.assertTrue(delivery.dispatch_once())
        self.assertEqual(row.status, "cancelled")
        delivery.enqueue_test(self.group)
        db.session.delete(self.group)
        db.session.commit()
        self.assertFalse(delivery.dispatch_once())
        self.send.assert_not_called()

    def test_retry_backoff_and_failure_are_bounded(self):
        row = delivery.enqueue_test(self.group)
        db.session.commit()
        self.send.side_effect = MockQQError("请求频繁", retryable=True)
        now = utcnow() + timedelta(seconds=2)
        for count, seconds in enumerate((10, 60, 300), 1):
            with patch.object(delivery, "utcnow", return_value=now):
                self.assertTrue(delivery.dispatch_once())
                self.assertEqual((row.status, row.attempts, row.error), ("pending", count, "请求频繁"))
                self.assertEqual(as_utc(row.next_attempt_at), now + timedelta(seconds=seconds))
                self.assertFalse(delivery.dispatch_once())
            now += timedelta(seconds=seconds)
        with patch.object(delivery, "utcnow", return_value=now):
            self.assertTrue(delivery.dispatch_once())
            self.assertFalse(delivery.dispatch_once())
        self.assertEqual((row.status, row.attempts, self.send.call_count), ("failed", 4, 4))

    def test_per_group_throttling_does_not_block_other_groups(self):
        other = QQGroup(openid="group-B", name="另一个群")
        db.session.add(other)
        db.session.flush()
        for group in (self.group, self.group, other):
            delivery.enqueue_test(group)
        db.session.commit()
        self.assertTrue(delivery.dispatch_once())
        self.assertTrue(delivery.dispatch_once())
        self.assertFalse(delivery.dispatch_once())
        with patch.object(delivery, "utcnow", return_value=utcnow() + timedelta(seconds=2)):
            self.assertTrue(delivery.dispatch_once())
        self.assertEqual([args.args[2] for args in self.send.call_args_list], ["group-A", "group-B", "group-A"])

    def sent(self, group, count, stamp):
        db.session.execute(db.insert(QQDelivery), [
            dict(group_id=group.id, kind="test", event_key=f"sent-{group.id}-{i}", content="测试",
                 status="sent", attempts=1, updated_at=stamp, sent_at=stamp)
            for i in range(count)
        ])

    def test_minute_limit_includes_all_groups_and_reopens_after_window(self):
        other = QQGroup(openid="group-B", name="另一个群")
        db.session.add(other)
        db.session.flush()
        now = utcnow() + timedelta(seconds=5)
        self.sent(self.group, 20, now - timedelta(seconds=30))
        self.sent(other, 9, now - timedelta(seconds=30))
        waiting = delivery.enqueue_test(self.group)
        delivery.enqueue_test(other)
        db.session.commit()
        with patch.object(delivery, "utcnow", return_value=now):
            self.assertTrue(delivery.dispatch_once())
            self.assertEqual(self.send.call_args.args[2], "group-B")
            self.assertEqual(waiting.status, "pending")
            third = QQGroup(openid="group-C", name="第三个群")
            db.session.add(third)
            db.session.flush()
            delivery.enqueue_test(third)
            db.session.commit()
            self.assertFalse(delivery.dispatch_once())
        with patch.object(delivery, "utcnow", return_value=now + timedelta(seconds=30)):
            self.assertTrue(delivery.dispatch_once())
        self.assertEqual(waiting.status, "sent")

    def test_daily_limit_resets_at_beijing_midnight(self):
        now = utcnow().replace(hour=15, minute=59, second=30, microsecond=0) + timedelta(days=1)
        self.sent(self.group, 999, now - timedelta(hours=2))
        first = delivery.enqueue_test(self.group)
        waiting = delivery.enqueue_test(self.group)
        db.session.commit()
        with patch.object(delivery, "utcnow", return_value=now):
            self.assertTrue(delivery.dispatch_once())
            self.assertEqual(first.status, "sent")
        with patch.object(delivery, "utcnow", return_value=now + timedelta(seconds=10)):
            self.assertFalse(delivery.dispatch_once())
            self.assertEqual(waiting.status, "pending")
        with patch.object(delivery, "utcnow", return_value=now + timedelta(seconds=30)):
            self.assertTrue(delivery.dispatch_once())
            self.assertEqual(waiting.status, "sent")

    def test_newer_changes_do_not_overtake_a_retry(self):
        self.subscribe()
        delivery.observe_extra(self.extra(1))
        delivery.observe_snapshot(self.regular(2, asset(2)))
        delivery.observe_extra(self.extra(3))
        self.send.side_effect = [MockQQError("请求频繁", retryable=True), "ok", "ok"]
        now = utcnow() + timedelta(seconds=5)
        for seconds, expected in ((0, True), (5, False), (10, True), (12, True)):
            with patch.object(delivery, "utcnow", return_value=now + timedelta(seconds=seconds)):
                self.assertEqual(delivery.dispatch_once(), expected)
        self.assertIn("新增 1 件", self.send.call_args_list[1].args[3])
        self.assertIn("移除 1 件", self.send.call_args_list[2].args[3])

    def test_ambiguous_and_permanent_errors_do_not_repeat_or_leak_credentials(self):
        for exc, expected in ((RuntimeError("fixture-secret"), "无法确认"),
                              (MockQQError("本群禁止发送"), "本群禁止发送")):
            row = delivery.enqueue_test(self.group)
            db.session.commit()
            with patch.object(delivery, "utcnow", return_value=utcnow() + timedelta(seconds=5)):
                self.send.side_effect = exc
                self.assertTrue(delivery.dispatch_once())
                self.assertFalse(delivery.dispatch_once())
                self.assertEqual(row.status, "failed")
                self.assertIn(expected, row.error)
                self.assertNotIn("fixture-secret", row.error)
        row = delivery.enqueue_test(self.group)
        row.status = "sending"
        row.updated_at = utcnow() - timedelta(minutes=6)
        db.session.commit()
        self.assertTrue(delivery.dispatch_once())
        self.assertEqual(row.status, "failed")
        self.assertEqual(self.send.call_count, 2)

    def test_second_dispatcher_cannot_claim_in_flight_message(self):
        started, release = Event(), Event()

        def hold(*args):
            started.set()
            release.wait(10)
            return "message-id"

        def dispatch():
            with self.app.app_context():
                return delivery.dispatch_once()

        self.send.side_effect = hold
        delivery.enqueue_test(self.group)
        db.session.commit()
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(dispatch)
            try:
                self.assertTrue(started.wait(5))
                self.assertFalse(delivery.dispatch_once())
            finally:
                release.set()
            self.assertTrue(task.result())
        self.send.assert_called_once()
        self.assertEqual(QQDelivery.query.one().status, "sent")
