"""Chrome 实测 1 日、7 日黄锁新增的布局、范围与零值语义。

python tests/browser_protected_growth.py --channel chrome [--screenshots DIR]
"""

from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect

if __package__:
    from .browser_inventory_scroll import (
        ORIGIN,
        PAGE_SIZE,
        STAMP,
        WarehouseBrowserCase,
        row,
        run_case,
    )
else:
    from browser_inventory_scroll import (
        ORIGIN,
        PAGE_SIZE,
        STAMP,
        WarehouseBrowserCase,
        row,
        run_case,
    )


class ProtectedGrowthBrowserTests(WarehouseBrowserCase):
    def route(self, route):
        url = urlsplit(route.request.url)
        if not url.path.endswith("/protected-additions"):
            return super().route(route)
        target = int(url.path.split("/")[-2])
        days = parse_qs(url.query)["days"][0]
        count = row(target)["protected_additions"][days]
        route.fulfill(
            json={
                "state": "no_baseline" if count is None else "ready",
                "total": count,
                "items": [{"name": "测试饰品", "count": count}] if count else [],
                "baseline_at": None
                if count is None
                else f"2026-10-{23 - int(days)}T13:44:11+08:00",
                "observed_at": STAMP,
            }
        )

    def open_warehouse(self, width, theme):
        self.page.set_viewport_size({"width": width, "height": 960})
        self.page.goto(f"{ORIGIN}/app?view=monitors")
        rows = self.page.locator("#monitorList article.warehouse-row")
        expect(rows).to_have_count(PAGE_SIZE)
        menu = self.page.locator("#accountMenu")
        menu.locator("summary").click()
        menu.locator("[data-theme-selector]").select_option(theme)
        expect(self.page.locator("html")).to_have_attribute("data-theme", theme)
        if menu.get_attribute("open") is not None:
            menu.locator("summary").click()
        self.page.evaluate("document.fonts.ready")
        return rows

    def check_row(self, warehouse, values, phone):
        expect(warehouse.locator(".locked-open strong")).to_have_text("28")
        expect(warehouse.locator(".stock-open strong")).to_have_text("150")
        for days, shown in zip((1, 7), values, strict=True):
            button = warehouse.locator(f'[data-growth-days="{days}"]')
            expect(button).to_be_visible()
            expect(button.locator("b")).to_have_text(shown)
            expect(button).to_have_accessible_name(
                f"{days}日内新增 {shown.removeprefix('+')}"
            )
            if phone:
                expect(button.locator("span")).to_be_visible()
                expect(button.locator("span")).to_have_text(f"{days} 日新增")
        # 用实际渲染矩形逐列检查。桌面端列名在表头，手机端每行自带列名。
        bounds = warehouse.evaluate("""el => {
            const row = el.getBoundingClientRect();
            const columns = [...el.querySelectorAll('.warehouse-count, [data-growth-days]')];
            return columns.map(column => {
                const r = column.getBoundingClientRect();
                const value = column.querySelector('strong,b').getBoundingClientRect();
                return {left:r.left, right:r.right, top:value.top,
                        overflow:column.scrollWidth > column.clientWidth + 1,
                        inside:r.left >= row.left-1 && r.right <= row.right+1 &&
                            value.left >= r.left-1 && value.right <= r.right+1 &&
                            value.top >= row.top-1 && value.bottom <= row.bottom+1};
            });
        }""")
        self.assertEqual(len(bounds), 4)
        for i, cell in enumerate(bounds):
            self.assertFalse(cell["overflow"], bounds)
            self.assertTrue(cell["inside"], bounds)
            self.assertAlmostEqual(cell["top"], bounds[0]["top"], delta=2, msg=bounds)
            if i:
                self.assertLessEqual(bounds[i - 1]["right"], cell["left"] + 1, bounds)

    def test_growth_layout(self):
        for width, theme in (
            (1440, "dark"),
            (1440, "light"),
            (390, "dark"),
            (320, "light"),
        ):
            with self.subTest(width=width, theme=theme):
                rows = self.open_warehouse(width, theme)
                phone = width < 800
                if not phone:
                    head = self.page.locator("#monitorList .warehouse-head")
                    for days in (1, 7):
                        expect(
                            head.get_by_text(f"{days} 日黄锁新增", exact=True)
                        ).to_be_visible()
                self.check_row(rows.first, ("+3", "+12"), phone)
                self.check_row(rows.nth(1), ("—", "0"), phone)
                self.capture(f"growth-{width}-{theme}")

    def test_expand_positive_zero_and_unknown(self):
        rows = self.open_warehouse(390, "light")
        for index, days, expected in (
            (0, 1, "新增 3 件"),
            (0, 7, "新增 12 件"),
            (1, 1, "没有可对比的库存记录"),
            (1, 7, "本时段没有新增"),
        ):
            warehouse = rows.nth(index)
            button = warehouse.locator(f'[data-growth-days="{days}"]')
            button.click()
            expect(button).to_have_attribute("aria-expanded", "true")
            panel = warehouse.locator(".target-growth-detail")
            expect(panel).to_contain_text(expected)
            expect(panel.locator("[data-growth-item]")).to_have_count(0 if index else 1)
            self.check_width()


if __name__ == "__main__":
    run_case(ProtectedGrowthBrowserTests)
