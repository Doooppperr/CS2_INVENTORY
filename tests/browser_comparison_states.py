"""账户库存历史区分缺少基准、没有变化与读取失败，并保留所选时间。"""
from urllib.parse import parse_qs, urlsplit

from browser_monitor_workbench import WorkbenchBrowserTests
from playwright.sync_api import expect


def run():
    cls = WorkbenchBrowserTests
    cls.setUpClass()
    try:
        check = cls()
        check.setUp()
        try:
            p = check.page
            url = "**/api/monitors/1/compare?*"
            pairs = []
            def compare(route):
                query = parse_qs(urlsplit(route.request.url).query)
                pair = (query["from"][0], query["to"][0])
                pairs.append(pair)
                if len(pairs) == 3:
                    route.fulfill(status=503, json={"error": "临时中断"})
                    return
                route.fulfill(json={"current": {"total_items": 5}, "baseline": {"total_items": 5},
                                    "diff": {}})
            p.route(url, compare)
            p.goto("/app/monitors/1")
            expect(p.locator("#detailData")).to_be_visible()
            p.locator("#detailChangesTab").click()
            expect(p.locator("#compareContent")).to_contain_text("库存数量没有变化")
            p.locator("#compareFrom").select_option(index=2)
            expect(p.locator("#compareContent")).to_contain_text("库存数量没有变化")
            p.locator('#compareSwitch [data-days="3"]').click()
            expect(p.locator("#comparisonRetry")).to_be_visible()
            p.locator("#comparisonRetry").click()
            expect(p.locator("#comparisonRetry")).to_be_hidden()
            expect(p.locator('#compareSwitch [data-days="3"]')).to_have_attribute("aria-pressed", "true")
            assert len(set(pairs)) == 3 and pairs[-1] == pairs[-2]
            print("custom_pair=PASS; no_change=PASS; retry_with_pair=PASS")
        finally:
            check.tearDown()
    finally:
        cls.tearDownClass()


if __name__ == "__main__":
    run()
