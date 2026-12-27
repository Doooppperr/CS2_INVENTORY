"""本地真实看板：子区域失败后可就地重试，不改变其他区域的筛选。"""
from urllib.parse import parse_qs, urlsplit

from browser_monitor_workbench import WorkbenchBrowserTests
from playwright.sync_api import expect


def run():
    cls = WorkbenchBrowserTests
    cls.setUpClass()
    try:
        test = cls()
        test.setUp()
        try:
            test.open()
            page = test.page
            page.locator("#signalTarget").select_option(label="北岸收藏")
            expect(page.locator("#signalUnits")).to_have_text("8")
            root = page.locator("#dashboard")
            def unavailable(route):
                route.fulfill(status=503, json={"error": "测试网络中断"})
            feed = "**" + root.get_attribute("data-protected") + "?*"
            page.route(feed, unavailable)
            page.locator("#followLatest").click()
            expect(page.locator("#signalRetry")).to_be_visible()
            expect(page.locator("#signalNotice")).to_contain_text("测试网络中断")
            page.unroute(feed, unavailable)
            page.locator("#signalRetry").click()
            expect(page.locator("#signalUnits")).to_have_text("8")
            expect(page.locator("#signalTarget option:checked")).to_have_text("北岸收藏")

            with page.expect_response(lambda r: urlsplit(r.url).path == "/api/dashboard/overview") as response:
                test.open_daily()
            assert parse_qs(urlsplit(response.value.url).query)["scope"] == ["mine"]
            expect(page.locator("#scope")).to_have_value("mine")
            url = "**" + root.get_attribute("data-overview") + "?*"
            page.route(url, unavailable)
            page.locator("#overviewDays").select_option("3")
            expect(page.locator("#overviewRetry")).to_be_visible()
            expect(page.locator("#error")).to_contain_text("测试网络中断")
            page.unroute(url, unavailable)
            page.locator("#overviewRetry").click()
            expect(page.locator("#trendChart svg")).to_be_visible()
            expect(page.locator("#overviewDays")).to_have_value("3")
            url = "**" + root.get_attribute("data-api") + "?*"
            page.route(url, unavailable)
            page.locator("#dailyDetails > summary").click()
            expect(page.locator("#dailyRetry")).to_be_visible()
            expect(page.locator("#title")).to_contain_text("测试网络中断")
            expect(page.locator("#trendChart g.chart-day")).to_have_count(3)
            page.unroute(url, unavailable)
            page.locator("#dailyRetry").click()
            expect(page.locator("#dailyRetry")).to_be_hidden()
            expect(page.locator("#dailyDetails")).to_have_attribute("aria-busy", "false")
            expect(page.locator("#title")).to_contain_text("有效库存变动")
            expect(page.locator("#overviewDays")).to_have_value("3")
            expect(page.locator("#trendChart g.chart-day")).to_have_count(3)
            page.go_back()
            expect(page.locator("#signalTarget option:checked")).to_have_text("北岸收藏")
            expect(page.locator("#signalUnits")).to_have_text("8")
            print("SCOPE / FEED_RETRY / OVERVIEW_RETRY / DAILY_RETRY / FILTERS_PRESERVED = PASS")
        finally:
            test.tearDown()
    finally:
        cls.tearDownClass()


if __name__ == "__main__":
    run()
