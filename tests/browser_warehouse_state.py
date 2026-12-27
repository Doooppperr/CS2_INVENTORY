"""仓库轮次、返回和筛选失败。python tests/browser_warehouse_state.py --channel chrome"""

from urllib.parse import parse_qs, unquote, urlsplit

from browser_inventory_scroll import ORIGIN, WarehouseBrowserCase, row, run_case
from playwright.sync_api import expect


def protected_only(params):
    return params.get("warehouse_filter") == ["protected"] or params.get("protected_only") == ["1"]


def snapshot(n):
    count = 6 if n == 1 else 15
    return {
        "id": n,
        "source": "regular",
        "scan_source": "initial" if n == 1 else "scheduled",
        "scanned_at": f"2026-12-{17+n:02}T21:02:00+08:00",
        "total_items": count,
        "item_types": 1,
        "sections_same_complete_round": True,
        "inventory_sections": {
            "protected": {
                "total_items": count,
                "items": [{"name": "M4A4 | 皇帝", "count": count, "is_trade_protected": True}],
            },
            "other": {"total_items": 0, "items": []},
        },
    }


class WarehouseInteractionTests(WarehouseBrowserCase):
    def phone(self):
        context = self.browser.new_context(
            viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True,
            locale="zh-CN", timezone_id="Asia/Shanghai",
        )
        self.addCleanup(context.close)
        context.route("**/*", self.route)
        self.page = context.new_page()
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.set_default_timeout(6000)

    def route(self, route):
        path = unquote(urlsplit(route.request.url).path)
        if getattr(self, "mixed", False) and path in ("/api/monitors", "/api/admin/targets"):
            fields = parse_qs(urlsplit(route.request.url).query)
            self.requests.append((path, fields))
            full, empty = row(3), row(4)
            empty["inventory_sections"]["protected"]["total_items"] = 0
            empty["inventory_sections"]["other"]["total_items"] = empty["total_items"]
            items = [full] if protected_only(fields) else [full, empty]
            route.fulfill(json={
                "page": 1, "pages": 1, "total": len(items), "items": items,
                "entitlement": {"status": "internal", "monitor_count": 2, "can_add_monitor": True},
                "protected_summary": {"accounts": 1, "total": len(items), "observed": len(items), "items": 28},
            })
        elif path == "/api/bootstrap" and self.admin:
            route.fulfill(json={"user": {
                "id": self.user_id, "role": "admin", "username": "cs2inventory_admin",
                "can_view_inventory_diagnostics": True, "can_query_inventory": True,
                "entitlement": {"status": "internal", "monitor_count": 0, "can_add_monitor": True},
            }, "csrf_token": "test"})
        elif path == "/api/admin/scan-plans":
            route.fulfill(json={"plans": []})
        elif path == "/app/dashboard":
            # 仅验证跨页的浏览记录。目标页不加载应用，不干预浏览器的后退和焦点。
            route.fulfill(body="<title>Dashboard</title>", content_type="text/html")
        elif path == "/api/monitors/1":
            history = [snapshot(10), snapshot(1)]
            timeline = [{**r, "ref": f"s:{r['id']}"} for r in history]
            route.fulfill(json={
                **history[0], "monitor": row(1), "history": history, "timeline": timeline,
            })
        elif path in ("/api/monitors/1/snapshots/1", "/api/monitors/1/snapshots/s:1"):
            self.requests.append((path, {}))
            route.fulfill(json={"snapshot": snapshot(1)})
        else:
            super().route(route)

    def test_touch_history_survives_tabs_and_reload(self):
        self.phone()
        p = self.page
        p.goto(f"{ORIGIN}/app/monitors/1?source=monitors&protected=1&item=皇帝")
        p.locator("#detailHistoryTab").tap()
        p.locator(".snapshot-open").last.tap()
        expect(p.locator("#detailProtected")).to_have_text("6")
        p.locator("#detailInventoryTab").tap()
        expect(p.locator("#inventoryRound")).to_have_value("s:1")
        p.locator("#detailHistoryTab").tap()
        p.locator("#detailInventoryTab").tap()
        expect(p.locator("#detailProtected")).to_have_text("6")
        p.reload()
        expect(p.locator("#historicalContext")).to_be_visible()
        expect(p.locator("#inventoryRound")).to_have_value("s:1")
        expect(p.locator("#itemSearch")).to_have_value("皇帝")
        expect(p.locator("#protectedOnly")).to_be_checked()
        expect(p.locator("#itemResultMeta")).to_have_text("1 款 · 6 件")
        self.capture("restored-390")
        p.locator("#currentInventory").tap()
        expect(p.locator("#detailProtected")).to_have_text("15")
        p.reload()
        expect(p.locator("#detailProtected")).to_have_text("15")
        expect(p.locator("#historicalContext")).to_be_hidden()

    def test_round_restore_respects_identity_and_missing_record(self):
        p = self.page
        p.goto(f"{ORIGIN}/app/monitors/1")
        p.locator("#inventoryRound").select_option("s:1")
        expect(p.locator("#detailProtected")).to_have_text("6")
        self.user_id += 1
        p.reload()
        expect(p.locator("#detailProtected")).to_have_text("15")
        self.assertEqual(sum("/snapshots/" in path for path, _ in self.requests), 1)
        p.locator("#inventoryRound").select_option("s:1")
        expect(p.locator("#historicalContext")).to_be_visible()
        p.route("**/snapshots/*", lambda r: r.fulfill(status=404, json={"error": "已移除"}))
        p.reload()
        expect(p.locator("#detailNotice")).to_contain_text("现显示当前库存")
        expect(p.locator("#detailProtected")).to_have_text("15")
        expect(p.locator("#inventoryRound")).to_have_value("")
        expect(p.locator("#historicalContext")).to_be_hidden()

    def test_slow_round_does_not_mix_items_and_dates(self):
        p = self.page
        p.goto(f"{ORIGIN}/app/monitors/1?protected=1")
        select = p.locator("#inventoryRound")
        pending = []
        p.route("**/snapshots/*", lambda r: pending.append(r))
        with p.expect_request("**/snapshots/*"):
            select.select_option("s:1")
        expect(p.locator("#detailTimeLabel")).to_contain_text("正在读取")
        expect(p.locator("#detailProtected")).to_have_text("—")
        expect(p.locator("#itemRows")).to_be_hidden()
        expect(p.locator("#itemResultMeta")).to_be_hidden()
        self.capture("loading-date")
        pending.pop().fulfill(status=503, json={"error": "暂时不可用"})
        expect(select).to_have_value("")
        expect(p.locator("#detailProtected")).to_have_text("15")
        expect(p.locator("#itemRows")).to_be_visible()
        expect(p.locator("#itemResultMeta")).to_have_text("1 款 · 15 件")
        with p.expect_request("**/snapshots/*"):
            select.select_option("s:1")
        expect(p.locator("#itemRows")).to_be_hidden()
        select.select_option("")
        with p.expect_response("**/snapshots/*"):
            pending.pop().fulfill(json={"snapshot": snapshot(1)})
        expect(p.locator("#detailProtected")).to_have_text("15")
        expect(p.locator("#itemRows")).to_be_visible()
        expect(select).to_have_value("")

    def return_from_feed(self, touch):
        p = self.page
        p.goto(f"{ORIGIN}/app?view=monitors&page=2&warehouse_filter=protected&order=recent_scan")
        if touch:
            p.locator("#monitorFiltersToggle").tap()
        link = p.locator('#monitorList [data-target="51"] .card-round')
        link.evaluate("el=>el.scrollIntoView({block:'center'})")
        before = link.bounding_box()["y"]
        if touch:
            link.tap()
        else:
            link.press("Enter")
        p.wait_for_url("**/app/dashboard?*")
        self.assertEqual(parse_qs(urlsplit(p.url).query)["focus_account"], ["51"])
        p.go_back()
        expect(link).to_be_focused()
        expect(p.locator("#monitorOrder")).to_have_value("recent_scan")
        self.assert_protected_scope(False)
        expect(p.locator("#pageLabel")).to_have_text("2 / 4")
        if touch:
            expect(p.locator("#monitorFilter")).to_be_visible()
        self.assertAlmostEqual(link.bounding_box()["y"], before, delta=2)
        self.capture("back-feed-phone" if touch else "back-feed-desktop")

    def test_keyboard_return_from_feed(self):
        self.return_from_feed(False)

    def test_touch_return_from_feed(self):
        self.phone()
        self.return_from_feed(True)

    def assert_protected_scope(self, admin):
        prefix = "#adminTarget" if admin else "#monitor"
        endpoint = "/api/admin/targets" if admin else "/api/monitors"
        expect(self.page.locator(prefix + "Protected")).to_have_attribute("aria-pressed", "true")
        query = parse_qs(urlsplit(self.page.url).query)
        last = [params for path, params in self.requests if path == endpoint][-1]
        self.assertTrue(protected_only(query), query)
        self.assertTrue(protected_only(last), last)

    def test_expanded_filters_survive_detail_return(self):
        self.phone()
        p = self.page
        for admin in (False, True):
            self.admin = admin
            view = "admin&section=targets" if admin else "monitors"
            prefix = "#adminTarget" if admin else "#monitor"
            p.goto(f"{ORIGIN}/app?view={view}")
            p.locator(prefix + "FiltersToggle").tap()
            link = p.locator('[data-target="6"] .locked-open')
            link.evaluate("el=>el.scrollIntoView({block:'center'})")
            before = link.bounding_box()["y"]
            link.tap()
            expect(p.locator("#protectedOnly")).to_be_checked()
            p.locator("#backDetail").tap()
            expect(link).to_be_focused()
            expect(p.locator(prefix + "Filter")).to_be_visible()
            self.assertAlmostEqual(link.bounding_box()["y"], before, delta=2)

    def failed_filter(self, admin):
        self.admin = admin
        self.mixed = True
        p = self.page
        view = "admin&section=targets" if admin else "monitors"
        prefix = "#adminTarget" if admin else "#monitor"
        root = "#adminTargets" if admin else "#monitorList"
        endpoint = "**/api/admin/targets?*" if admin else "**/api/monitors?*"
        p.goto(f"{ORIGIN}/app?view={view}")
        expect(p.locator(root + ' [data-target="4"] .locked-open strong')).to_have_text("0")
        p.locator(root + ' [data-pick="4"]').press("Space")
        expect(p.locator(prefix + "Bulk")).to_be_visible()
        p.route(endpoint, lambda r: r.fulfill(status=503, json={"error": "暂时不可用"}))
        p.locator(prefix + "Protected").press("Enter")
        retry = p.locator(prefix + "Retry")
        expect(retry).to_be_visible()
        expect(p.locator(prefix + "Bulk")).to_be_hidden()
        expect(p.locator(root + " article").first).to_be_hidden()
        expect(p.locator(prefix + "Summary [data-total]")).to_have_text("—")
        self.capture("failed-filter-admin" if admin else "failed-filter-user")
        p.unroute(endpoint)
        retry.press("Enter")
        expect(p.locator(root + " article").first).to_be_visible()
        expect(p.locator(prefix + "Summary [data-total]")).to_have_text("28")
        expect(p.locator(prefix + "Bulk")).to_be_hidden()
        expect(retry).to_be_hidden()
        self.assert_protected_scope(admin)
        expect(p.locator(root + " article")).to_have_count(1)
        expect(p.locator(root + ' [data-target="3"] .locked-open strong')).to_have_text("28")
        p.locator(root + ' [data-pick="3"]').press("Space")
        expect(p.locator(prefix + "Bulk")).to_be_visible()

    def test_user_failed_filter(self):
        self.failed_filter(False)

    def test_first_request_failure_keeps_the_known_subscription_count(self):
        p = self.page
        p.route("**/api/monitors?*", lambda r: r.fulfill(status=503, json={"error": "暂时不可用"}))
        p.goto(f"{ORIGIN}/app?view=monitors")
        retry = p.locator("#monitorRetry")
        expect(retry).to_be_visible()
        expect(p.locator("#myCount")).to_have_text("120")
        expect(p.locator("#monitorSummary [data-total]")).to_have_text("—")
        p.unroute("**/api/monitors?*")
        retry.press("Enter")
        expect(p.locator("#monitorList .card-open").first).to_be_focused()

    def test_admin_failed_filter(self):
        self.failed_filter(True)


if __name__ == "__main__":
    run_case(WarehouseInteractionTests)
