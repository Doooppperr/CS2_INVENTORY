"""python tests/browser_warehouse_list_layout.py --channel chrome"""
from urllib.parse import parse_qs, urlsplit

from browser_inventory_scroll import ORIGIN, SEARCH, WarehouseBrowserCase, row, run_case
from playwright.sync_api import expect


class WarehouseListLayoutTests(WarehouseBrowserCase):
    def test_one_subscription_with_previous_inventory(self):
        page = self.page
        page.set_viewport_size({"width": 390, "height": 844})
        pending = True

        def monitors(route):
            card = row(1)
            if pending:
                card.update(initial_scan_status="queued", updating=True)
                card["inventory_sections"]["protected"]["total_items"] = 6
                card["total_items"] = 128
            route.fulfill(json={
                "page": 1, "pages": 1, "total": 1, "items": [card],
                "entitlement": {"status": "internal", "monitor_count": 1, "can_add_monitor": True},
                "protected_summary": {"accounts": 1, "observed": 1, "total": 1,
                                      "items": card["inventory_sections"]["protected"]["total_items"]},
            })

        page.route("**/api/monitors?*", monitors)
        page.goto(f"{ORIGIN}/app?view=monitors")
        expect(page.locator("[data-initial-status]")).to_have_text("首扫排队中")
        expect(page.locator("#monitorSummary")).to_contain_text("已有黄锁")
        expect(page.locator("#monitorList .locked-open strong")).to_have_text("6")
        expect(page.locator("#monitorList time")).to_be_visible()
        expect(page.locator("#monitorSearch")).to_be_hidden()
        expect(page.locator("#monitorProtected")).to_be_visible()
        expect(page.locator("#monitorList [data-pick=page]")).to_be_hidden()
        self.capture("single-pending")
        for width in (892, 1024, 1280):
            page.set_viewport_size({"width": width, "height": 840})
            heading = page.locator("#monitorList .warehouse-head .warehouse-locked")
            expect(heading).to_be_visible()
            count = page.locator("#monitorList .locked-open")
            self.assertAlmostEqual(heading.bounding_box()["x"], count.bounding_box()["x"], delta=1)
        page.set_viewport_size({"width": 390, "height": 844})
        pending = False
        page.reload()
        link = page.locator("#monitorLockedLink")
        expect(link.locator("[data-total]")).to_have_text("28")
        expect(link).not_to_contain_text("已有黄锁")
        expect(page.locator("[data-initial-status]")).to_have_count(0)
        self.capture("single-result")
        page.locator("#monitorFiltersToggle").click()
        expect(page.locator("#monitorSearch")).to_be_visible()
        expect(page.locator("#monitorTag")).to_be_visible()
        link.click()
        expect(page.locator("#protectedOnly")).to_be_checked()
        self.assertEqual(urlsplit(page.url).path, "/app/monitors/1")

    def test_failed_initial_keeps_previous_counts_and_no_private_diagnostics(self):
        page = self.page
        page.set_viewport_size({"width": 320, "height": 844})
        card = row(1)
        card.pop("scan_status", None)
        card.update(initial_scan_status="failed", inventory_notice="private", last_error="provider failure detail")
        page.route("**/api/monitors?*", lambda route: route.fulfill(json={
            "page": 1, "pages": 1, "total": 1, "items": [card],
            "entitlement": {"status": "internal", "monitor_count": 1, "can_add_monitor": True},
            "protected_summary": {"accounts": 1, "observed": 1, "total": 1, "items": 28},
        }))
        page.goto(f"{ORIGIN}/app?view=monitors")
        expect(page.locator("#monitorSummary")).to_contain_text("已有黄锁")
        expect(page.locator("#monitorList .locked-open strong")).to_have_text("28")
        expect(page.locator("#monitorList [data-initial-status]")).to_have_text("库存未公开")
        expect(page.locator("#monitorList")).not_to_contain_text("provider failure detail")
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth === innerWidth"))
        self.capture("private-preserved")

    def test_one_match_does_not_hide_search_or_bulk_tools(self):
        page = self.page
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{ORIGIN}/app?view=monitors&q={SEARCH}%2090")
        expect(page.locator("#monitorList article")).to_have_count(1)
        expect(page.locator("#monitorSearch")).to_be_visible()
        expect(page.locator("#monitorList [data-pick=page]")).to_be_visible()
        link = page.locator("#monitorList .card-round")
        expect(link).to_be_in_viewport()
        self.assertGreaterEqual(link.bounding_box()["height"], 40)
        y = link.bounding_box()["y"]
        page.locator("#monitorList [data-growth-days='1']").focus()
        self.assertEqual(link.bounding_box()["y"], y)
        query = parse_qs(urlsplit(link.get_attribute("href")).query)
        self.assertEqual(query["focus_account"], ["90"])
        self.assertEqual(query["a_view"], ["protected"])
        self.capture("one-match")

    def test_long_list_header_clears_navigation(self):
        page = self.page
        page.goto(f"{ORIGIN}/app?view=monitors")
        page.locator("#monitorList .locked-open").nth(12).scroll_into_view_if_needed()
        nav = page.locator("#workspaceNavigation").bounding_box()
        head = page.locator("#monitorList .warehouse-head").bounding_box()
        self.assertAlmostEqual(head["y"], nav["y"] + nav["height"], delta=1)
        page.mouse.click(head["x"] + 12, head["y"] + head["height"] / 2)
        expect(page.locator("#monitorBulk [data-action=manage]")).to_be_in_viewport()
        self.capture("warehouse-sticky")
        page.locator("#monitorBulk [data-action=clear]").click()
        expect(page.locator("#monitorBulk")).to_be_hidden()
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.locator("#monitorList .warehouse-head")).not_to_be_in_viewport()


if __name__ == "__main__":
    run_case(WarehouseListLayoutTests)
