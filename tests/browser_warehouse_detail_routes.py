"""库存明细的来源、筛选和返回。运行 python tests/browser_warehouse_detail_routes.py --channel chrome。"""

from urllib.parse import parse_qs, urlencode, urlsplit

from browser_inventory_scroll import ORIGIN, SEARCH, WarehouseBrowserCase, row, run_case
from playwright.sync_api import expect


class DetailRouteTests(WarehouseBrowserCase):
    def route(self, route):
        if urlsplit(route.request.url).path != "/api/monitors/51":
            return super().route(route)
        monitor = row(51)
        sections = monitor["inventory_sections"]
        sections["protected"]["items"] = [
            {"name": f"藏品 {i:02}", "count": i + 1, "is_trade_protected": True}
            for i in range(45)
        ]
        sections["other"]["items"] = [
            {"name": "藏品 44", "count": 9, "is_trade_protected": False}
        ]
        sections["protected"]["total_items"] = sum(range(1, 46))
        sections["other"]["total_items"] = 9
        monitor.update(total_items=sum(range(1, 46)) + 9, item_types=45)
        route.fulfill(json={**monitor, "monitor": monitor})

    def test_filtered_link_without_session_storage(self):
        self.context.add_init_script(
            "Object.defineProperty(window,'sessionStorage',{get(){throw Error('disabled')}})"
        )
        query = dict(page="2", q=SEARCH, warehouse_filter="protected", tag="长期", order="recent_scan")
        page = self.page
        page.goto(f"{ORIGIN}/app?view=monitors&{urlencode(query)}")
        article = page.locator('#monitorList article[data-target="51"]')
        for selector in (".card-open", ".locked-open", ".stock-open"):
            url = article.locator(selector).get_attribute("href")
            params = parse_qs(urlsplit(url).query)
            self.assertNotIn("view", params)
            for key, value in query.items():
                self.assertEqual(params[key], [value])
        article.locator(".locked-open").click()
        expect(page.locator("#protectedOnly")).to_be_checked()
        page.locator("#backDetail").click()
        expect(page.locator("#pageLabel")).to_have_text("2 / 3")
        expect(page.locator("#monitorSearch")).to_have_value(SEARCH)
        expect(page.locator("#monitorProtected")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#monitorTag")).to_have_value("长期")
        expect(page.locator("#monitorOrder")).to_have_value("recent_scan")

    def test_locked_filter_combines_with_favorites_and_survives_detail_return(self):
        page = self.page
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{ORIGIN}/app?view=monitors&page=2&warehouse_filter=favorite&protected_only=1")
        locked = page.locator("#monitorProtected")
        category = page.locator("#monitorFilter")
        expect(locked).to_have_attribute("aria-pressed", "true")
        expect(category).to_have_value("favorite")
        button = page.locator('#monitorList [data-target="51"] .locked-open')
        path = urlsplit(button.get_attribute("href"))
        query = parse_qs(path.query)
        self.assertEqual(query["warehouse_filter"], ["favorite"])
        self.assertEqual(query["protected_only"], ["1"])
        button.click()
        expect(page.locator("#protectedOnly")).to_be_checked()
        page.locator("#backDetail").click()
        expect(page.locator("#pageLabel")).to_have_text("2 / 4")
        expect(category).to_have_value("favorite")
        expect(locked).to_have_attribute("aria-pressed", "true")
        with page.expect_response(lambda r: urlsplit(r.url).path == "/api/monitors") as request:
            locked.click()
        query = parse_qs(urlsplit(request.value.url).query)
        self.assertEqual(query["warehouse_filter"], ["favorite"])
        self.assertNotIn("protected_only", query)
        expect(page.locator("#pageLabel")).to_have_text("1 / 4")
        with page.expect_response(lambda r: urlsplit(r.url).path == "/api/monitors"):
            locked.click()
        expect(locked).to_have_attribute("aria-pressed", "true")
        toggle = page.locator("#monitorFiltersToggle")
        if toggle.get_attribute("aria-expanded") != "true":
            toggle.click()
        with page.expect_response(lambda r: urlsplit(r.url).path == "/api/monitors") as request:
            category.select_option("pinned")
        query = parse_qs(urlsplit(request.value.url).query)
        self.assertEqual(query["warehouse_filter"], ["pinned"])
        self.assertEqual(query["protected_only"], ["1"])
        with page.expect_response(lambda r: urlsplit(r.url).path == "/api/monitors") as request:
            category.select_option("")
        query = parse_qs(urlsplit(request.value.url).query)
        self.assertEqual(query["warehouse_filter"], ["protected"])
        self.assertNotIn("protected_only", query)
        self.check_width()

    def test_locked_return_focus_and_browser_history(self):
        page = self.page
        page.goto(f"{ORIGIN}/app?view=monitors&page=1")
        expect(page.locator("#pageLabel")).to_have_text("1 / 4")
        page.goto(f"{ORIGIN}/app?view=monitors&page=2")
        link = page.locator('#monitorList [data-target="51"] .locked-open')
        link.evaluate("el=>el.scrollIntoView({block:'center'})")
        before = link.bounding_box()["y"]
        link.click()
        expect(page.locator("#detailProtected")).to_have_text("1035")
        page.locator("#backDetail").click()
        expect(link).to_be_focused()
        self.assertAlmostEqual(link.bounding_box()["y"], before, delta=2)
        page.go_back()
        expect(page.locator("#pageLabel")).to_have_text("1 / 4")

    def test_search_does_not_change_the_inventory_scope(self):
        page = self.page
        page.set_viewport_size({"width": 360, "height": 740})
        back = "/app/dashboard?scope=mine&a_view=protected"
        query = urlencode(dict(source="dashboard", return_to=back, protected=1, item="藏品 44"))
        page.goto(f"{ORIGIN}/app/monitors/51?{query}")
        expect(page.locator("#backDetail")).to_have_text("返回黄锁动态")
        expect(page.locator("#itemResultMeta")).to_have_text("1 款 · 45 件")
        expect(page.locator("#itemSort")).to_have_value("name")
        page.locator("#clearItemFilters").click()
        expect(page.locator("#protectedOnly")).to_be_checked()
        expect(page.locator("#itemResultMeta")).to_have_text("45 款 · 1,035 件 · 已显示 40 项")
        page.locator("#itemSort").select_option("count")
        first = page.locator("#itemRows .item-row").first
        expect(first).to_contain_text("45 件")
        page.locator("#protectedOnly").uncheck()
        expect(first).to_contain_text("54 件")
        self.check_width()

    def test_detail_uses_the_actual_return_destination(self):
        for source, label in [
            (dict(source="dashboard", return_to="/app/dashboard?a_view=stock"), "返回饰品分析"),
            (dict(source="admin", subscriber_id=2), "返回仓库列表"),
            (dict(source="admin"), "返回全部监控"),
        ]:
            self.page.goto(f"{ORIGIN}/app/monitors/51?{urlencode(source)}")
            expect(self.page.locator("#backDetail")).to_have_text(label)


if __name__ == "__main__":
    run_case(DetailRouteTests)
