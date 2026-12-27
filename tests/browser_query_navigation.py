"""Chrome 查询回归。只使用本地模板和拦截的合成接口，不启动查询任务。"""

from urllib.parse import urlsplit

from browser_inventory_scroll import ORIGIN, STAMP, WarehouseBrowserCase, run_case
from playwright.sync_api import expect


class QueryStateTests(WarehouseBrowserCase):
    def setUp(self):
        super().setUp()
        self.admin = True
        self.posts = []
        self.read_error = None
        self.counts = [8, 0, None, 2, 5]
        self.entries = [
            dict(steamid=str(76561198000000000 + i), alias=name, job_id=i, reused=False)
            for i, name in enumerate(["Cargo" * 10, "零件数", "缺少记录", "副仓", ""], 1)
        ]

    def route(self, route):
        request = route.request
        path = urlsplit(request.url).path
        if path == "/api/admin/queries" and request.method == "POST":
            self.posts.append(request.post_data_json)
            return route.fulfill(status=202, json=dict(items=self.entries, estimated_requests=10, credits_per_request=3))
        if request.method != "GET" or not path.startswith(("/api/jobs/", "/api/admin/queries/")):
            return super().route(route)
        job = int(path.rsplit("/", 1)[1])
        target = self.entries[job - 1]
        count = self.counts[job - 1]
        sections = {
            "protected": {
                "total_items": count,
                "updated_at": STAMP if count is not None else None,
                "items": [{"name": "M4A1 消音版 | 机械工业 (略有磨损)" * 3, "count": count}] if count else [],
            },
            "other": {"total_items": 9, "updated_at": STAMP, "items": [{"name": "其他饰品", "count": 9}]},
        }
        status = "running" if job == 1 else "completed"
        if path.startswith("/api/jobs/"):
            return route.fulfill(json=dict(status=status, result=dict(inventory_sections=sections)))
        if self.read_error:
            message = "这条查询结果已过期" if self.read_error == 410 else "读取中断"
            return route.fulfill(status=self.read_error, json={"error": message})
        route.fulfill(json=dict(**target, target_id=job, status=status, inventory_sections=sections, created_at=STAMP))

    def check_batch(self, mobile):
        page = self.page

        def choose(control):
            if mobile:
                control.tap()
            else:
                control.press("Enter")

        mode = "touch" if mobile else "keyboard"
        page.goto(f"{ORIGIN}/app?view=query")
        field = page.locator("#adminSteamid")
        draft = "\n".join(f"{x['steamid']} {x['alias']}".rstrip() for x in self.entries)
        field.fill(draft)
        choose(page.locator("#instantPreviewLabel"))
        clear = page.locator("#instantClear")
        self.assertGreaterEqual(clear.bounding_box()["width"], 44)
        choose(clear)
        expect(page.locator("#adminQuery")).to_be_disabled()
        expect(field).to_have_value("")
        self.capture(f"undo-{mode}")
        if mobile:
            page.get_by_role("button", name="撤销清空").tap()
        else:
            field.press("Control+z")
        expect(field).to_have_value(draft)
        expect(field).to_be_focused()
        expect(page.locator("#instantPreviewList")).to_be_visible()
        self.assertFalse(self.posts)
        if mobile:
            page.locator("#adminQuery").tap()
        else:
            field.press("Control+Enter")
        cards = page.locator("#adminQueryResult article")
        expect(page.locator("#instantResultsTitle")).to_have_text("黄锁 15 件 · 4/5 个账号有数据")
        expect(cards.nth(1).locator("[data-part=protected] b")).to_have_text("0 件")
        expect(cards.nth(2).locator("[data-part=protected] b")).to_have_text("—")
        self.capture(f"batch-{mode}")
        only = page.locator("#instantLocked")
        choose(only)
        expect(page.locator("#adminQueryResult article:visible")).to_have_count(3)
        protected = cards.first.locator("[data-part=protected]")
        other = cards.first.locator("[data-part=other]")
        choose(protected.locator("summary"))
        choose(other.locator("summary"))
        link = cards.last.get_by_role("link", name="查看本条历史记录")
        link.scroll_into_view_if_needed()
        before = link.bounding_box()["y"]
        choose(link)
        expect(page.locator("#queryRecordTitle")).to_have_text(self.entries[-1]["steamid"])
        expect(page.locator("#queryRecordMeta")).not_to_contain_text(self.entries[-1]["steamid"])
        page.go_back()
        expect(link).to_be_focused()
        expect(only).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#adminQueryResult article:visible")).to_have_count(3)
        expect(protected).to_have_js_property("open", False)
        expect(other).to_have_js_property("open", True)
        offset = link.bounding_box()["y"] - before
        self.assertLess(abs(offset), 2)
        self.capture(f"return-{mode}")
        self.assertEqual(len(self.posts), 1)
        self.assertNotIn("Cargo", page.evaluate("JSON.stringify(history.state)"))
        print(f"{mode} return offset={offset}px, simulated submissions={len(self.posts)}")

    def test_batch_keyboard(self):
        self.check_batch(False)

    def test_batch_touch(self):
        self.context = self.browser.new_context(
            viewport={"width": 320, "height": 740}, is_mobile=True, has_touch=True,
            locale="zh-CN", timezone_id="Asia/Shanghai", color_scheme="dark",
        )
        self.addCleanup(self.context.close)
        self.context.route("**/*", self.route)
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.check_batch(True)

    def test_slow_return_respects_new_input(self):
        page = self.page
        page.goto(f"{ORIGIN}/app?view=query")
        field = page.locator("#adminSteamid")
        field.fill("\n".join(row["steamid"] for row in self.entries))
        field.press("Control+Enter")
        expect(page.locator("#instantResultsTitle")).to_contain_text("黄锁 15 件")
        page.locator("#instantLocked").press("Enter")
        page.locator("#adminQueryResult article").last.locator("a").press("Enter")
        expect(page.locator("#queryRecordBody [data-part=protected]")).to_be_visible()
        held = []
        page.route("**/api/jobs/1", lambda route: held.append(route))
        page.go_back()
        expect(page.locator("#instantResultsTitle")).to_contain_text("黄锁 7 件")
        page.locator("#instantEdit").press("Enter")
        field.fill("76561198000000009 新输入")
        self.route(held.pop())
        expect(page.locator("#instantResultsTitle")).to_contain_text("黄锁 15 件")
        page.evaluate("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
        expect(field).to_be_focused()
        expect(field).to_have_value("76561198000000009 新输入")
        self.assertEqual(len(self.posts), 1)

    def test_poll_retry_and_expiry(self):
        page = self.page
        page.clock.install()
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{ORIGIN}/app?view=queryHistory&job=1")
        body = page.locator("#queryRecordBody")
        protected = body.locator("[data-part=protected]")
        other = body.locator("[data-part=other]")
        expect(page.locator("#queryRecordStatus")).to_have_text("扫描中")
        protected.locator("summary").press("Enter")
        other.locator("summary").press("Enter")
        self.counts[0] = 12
        page.clock.fast_forward(2600)
        expect(protected.locator("b")).to_have_text("12 件")
        expect(protected).to_have_js_property("open", False)
        expect(other.locator("summary")).to_be_focused()
        expect(other).to_have_js_property("open", True)
        self.capture("poll-updated")
        stock = body.get_by_role("link", name="查看当前库存", exact=False)
        stock.focus()
        self.counts[0] = 14
        page.clock.fast_forward(2600)
        expect(protected.locator("b")).to_have_text("14 件")
        expect(stock).to_be_focused()
        self.read_error = 503
        page.clock.fast_forward(2600)
        retry = page.locator("#queryRecordRetry")
        expect(retry).to_be_visible()
        self.read_error = None
        retry.press("Enter")
        expect(page.locator("#queryRecordTitle")).to_be_focused()
        expect(other).to_have_js_property("open", True)
        self.read_error = 410
        page.clock.fast_forward(2600)
        expect(page.locator("#queryRecordStatus")).to_contain_text("已过期")
        expect(retry).to_be_hidden()
        expect(body).to_be_empty()
        expect(page.locator("#queryRecordMeta")).to_be_empty()
        expect(page.locator("#queryRecordBack")).to_be_visible()
        self.capture("expired")
        self.assertFalse(self.posts)


if __name__ == "__main__":
    run_case(QueryStateTests)
