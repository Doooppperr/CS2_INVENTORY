"""临时 SQLite 和真实 Chrome 验证同一目标两份首扫、管理员加扫、定时轮与对比。

PYTHONPATH=src python -m tests.browser_first_scan --channel chrome [--screenshots DIR]
"""
import argparse
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from werkzeug.security import generate_password_hash
from werkzeug.serving import WSGIRequestHandler, make_server

from cs2_inventory.database import db
from cs2_inventory.models import ScanBatch, ScanJob
from tests.test_inventory_timeline import asset
from tests.test_subscription_scans import NOW, SubscriptionScanTests


class QuietHandler(WSGIRequestHandler):
    def log(self, kind, message, *values):
        pass


def run(channel, screenshots):
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)

    def capture(page, name):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
        if screenshots:
            page.screenshot(path=screenshots / f"{name}.png", animations="disabled")

    with ExitStack() as stack:
        fixture = SubscriptionScanTests()
        stack.callback(fixture.doCleanups)
        fixture.setUp()
        stack.callback(fixture.tearDown)
        fixture.app.config.update(SESSION_COOKIE_SECURE=False, SESSION_COOKIE_PATH="/", TRUSTED_HOSTS=["127.0.0.1"])
        password = "browser-fixture"
        for user in (fixture.user, fixture.second, fixture.admin):
            user.password_hash = generate_password_hash(password)
        db.session.commit()
        server = make_server("127.0.0.1", 0, fixture.app, request_handler=QuietHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(server.server_close)
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        browser = stack.enter_context(sync_playwright()).chromium.launch(channel=channel)
        stack.callback(browser.close)
        errors = []

        def session(user, width):
            context = browser.new_context(
                base_url=f"http://127.0.0.1:{server.server_port}", locale="zh-CN",
                timezone_id="Asia/Shanghai", viewport={"width": width, "height": 840},
            )
            token = context.request.get("/api/bootstrap").json()["csrf_token"]
            login = context.request.post(
                "/api/auth/login", data={"username": user.username, "password": password},
                headers={"X-CSRF-Token": token},
            )
            assert login.ok, login.status
            page = context.new_page()
            page.set_default_timeout(8000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("response", lambda r: errors.append((r.status, r.url))
                    if r.status >= 400 and "/api/" in r.url else None)
            page.goto("/app", wait_until="networkidle")
            return page

        viewers = []
        # 只替换扫描上游，其余均走真实的订阅、任务执行、读写、鉴权和前端轮询。
        for user, width, hour, keys in (
            (fixture.user, 390, -12, ["100", "101"]),
            (fixture.second, 1280, -11, ["100"]),
        ):
            page = session(user, width)
            viewers.append((page, len(keys)))
            expect(page.locator("#steamid")).to_be_visible()
            expect(page.locator("#monitorSearch")).to_be_hidden()
            capture(page, f"new-{width}")
            page.locator("#steamid").fill(fixture.target.steamid)
            with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/monitors")) as req:
                page.locator("#addMonitor").click()
            assert req.value.status == 201
            job = db.session.get(ScanJob, req.value.json()["job_id"])
            assert job.requested_by == user.id
            expect(page.locator("#monitorList [data-initial-status]")).to_have_text("首扫排队中")
            capture(page, f"pending-{width}")
            if user.id == fixture.user.id:
                # 在首次任务未完成时另搜仓库，首扫完成仍应能从添加结果读到本仓件数。
                if not page.locator("#monitorSearch").is_visible():
                    page.locator("#monitorFiltersToggle").click()
                page.locator("#monitorSearch").fill("另一个监控")
                expect(page.locator("#firstScanUpdates a")).to_contain_text("首扫排队中")
                capture(page, "outside-list-pending")
            with patch("cs2_inventory.api_inventory.datetime") as clock:
                clock.now.return_value = NOW + timedelta(hours=hour)
                fixture.scan(job, hour, keys, progress=True)
            if user.id == fixture.user.id:
                expect(page.locator("#firstScanUpdates a")).to_contain_text("黄锁 2 件", timeout=11000)
                expect(page.locator("#monitorSearch")).to_have_value("另一个监控")
                capture(page, "outside-list-result")
                page.locator("#monitorSearch").fill("")
            expect(page.locator(".locked-open strong")).to_have_text(str(len(keys)), timeout=11000)
            expect(page.locator("#monitorSummary [data-total]")).to_have_text(str(len(keys)))
            capture(page, f"first-{width}")

        fixture.extra(NOW - timedelta(hours=10), asset("109", "额外观测", 5, True))
        db.session.commit()
        admin = session(fixture.admin, 1280)
        expect(admin.locator(".locked-open strong")).to_have_text("5")
        expect(admin.locator("#adminTargetSummary [data-total]")).to_have_text("5")
        capture(admin, "admin-extra")
        for page, count in viewers:
            page.reload(wait_until="networkidle")
            expect(page.locator(".locked-open strong")).to_have_text(str(count))
            expect(page.locator("#monitorSummary [data-total]")).to_have_text(str(count))
            page.locator(".locked-open").click()
            expect(page.locator("#protectedOnly")).to_be_checked()
            expect(page.locator("#inventoryRound option")).to_contain_text("首扫")
            expect(page.locator("#detailProtected")).to_have_text(str(count))
            expect(page.locator("#itemRows")).not_to_contain_text("额外观测")
            capture(page, f"private-{count}")

        with patch("cs2_inventory.api_inventory.datetime") as clock:
            clock.now.return_value = NOW - timedelta(hours=8)
            fixture.scheduled(-8, ["100", "101", "102"])
        for page, count in viewers:
            page.reload(wait_until="networkidle")
            expect(page.locator("#detailProtected")).to_have_text("3")
            expect(page.locator("#inventoryRound option")).to_have_count(2)
            expect(page.locator("#inventoryRound option").first).to_contain_text("定时")
            expect(page.locator("#inventoryRound option").last).to_contain_text("首扫")
            page.locator("#detailChangesTab").click()
            expect(page.locator("#compareContent")).to_contain_text(f"黄锁 {count} → 3 件")
            capture(page, f"compare-{count}")
            page.locator("#detailHistoryTab").click()
            expect(page.locator("#detailHistory .history-row")).to_have_count(2)
            expect(page.locator("#detailHistory .history-row").last).to_contain_text("首扫")
            capture(page, f"history-{count}")
            page.locator(".snapshot-open").last.click()
            expect(page.locator("#detailProtected")).to_have_text(str(count))
            page.locator("#backDetail").click()
            page.locator("#monitorProtected").click()
            page.wait_for_url("**/*warehouse_filter=protected*")
            expect(page.locator(".locked-open strong")).to_have_text("3")
            expect(page.locator("#monitorSummary [data-total]")).to_have_text("3")
            assert "include_protected_summary" not in page.url
        # 失败的定时轮保留上一轮三件，列表和详情都要经过真实用户的响应裁剪。
        batch = ScanBatch(kind="daily", slot_key="2026-12-26-R5", status="completed_with_errors",
                          total_jobs=1, failed_jobs=1)
        db.session.add(batch)
        db.session.flush()
        failed = ScanJob(target_id=fixture.target.id, steamid=fixture.target.steamid, kind="daily_light",
                         batch_id=batch.id, status="failed", finished_at=NOW - timedelta(hours=1))
        db.session.add(failed)
        for reason, label, kind in (
            ("IncompleteRead(33 bytes read)", "本轮扫描失败", "interrupted"),
            ('steamwebapi: HTTP 403: {"error":"PRIVATE"}', "库存未公开", "closed"),
        ):
            failed.error = reason
            db.session.commit()
            for page, count in viewers:
                page.reload(wait_until="networkidle")
                expect(page.locator("#monitorList")).to_contain_text(label)
                expect(page.locator("#monitorSummary")).to_contain_text("已有黄锁")
                expect(page.locator(".locked-open strong")).to_have_text("3")
                expect(page.locator("body")).not_to_contain_text(reason)
                capture(page, f"{kind}-card-{count}")
                page.locator(".locked-open").click()
                expect(page.locator("#detailProgress")).to_have_text(label)
                expect(page.locator("#detailProtected")).to_have_text("3")
                expect(page.locator("#inventoryRound option")).to_have_count(2)
                capture(page, f"{kind}-detail-{count}")
                page.locator("#backDetail").click()
                expect(page.locator(".locked-open strong")).to_have_text("3")
        assert not errors, errors
        print("PASS: first=2/1, admin=5, scheduled=3/3, compare=2→3/1→3")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--screenshots", type=Path)
    settings = parser.parse_args()
    run(settings.channel, settings.screenshots)
