"""分析表格横向滚动时，键盘焦点不能藏在固定首列下或被右边缘裁切。

PYTHONPATH=src python -m tests.browser_analysis_keyboard --channel chrome
"""
import argparse
from contextlib import ExitStack

from playwright.sync_api import expect, sync_playwright

from tests.test_analysis import AnalysisTests


def check_focus(page, control, key):
    page.keyboard.press(key)
    expect(control).to_be_focused()
    assert control.evaluate("""e => {
        const table = e.closest('.an-overflow');
        const pinned = table.querySelector('thead th').getBoundingClientRect();
        const rect = e.getBoundingClientRect();
        return rect.left >= pinned.right && rect.right <= table.getBoundingClientRect().left + table.clientWidth
            && e.contains(document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2));
    }"""), (key, control.inner_text(), control.bounding_box())


def run(channel):
    with ExitStack() as stack:
        case = AnalysisTests()
        case.setUp()
        stack.callback(case.tearDown)
        case.save([case.locked("1")], -48)
        case.save([case.locked("1"), case.locked("2")], -24)
        browser = stack.enter_context(sync_playwright()).chromium.launch(channel=channel)
        stack.callback(browser.close)
        origin = "http://analysis.test"

        def serve(route):
            if not route.request.url.startswith(origin + "/"):
                return route.abort()
            with case.client.get(route.request.url[len(origin):]) as response:
                route.fulfill(status=response.status_code, body=response.data, content_type=response.content_type)

        for width, height in [(640, 370), (390, 844)]:
            page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=2,
                                    locale="zh-CN", timezone_id="Asia/Shanghai")
            page.route("**/*", serve)
            page.set_default_timeout(6000)
            page.goto(origin + "/app/dashboard")
            for view in ["matrix", "holdings", "warehouses"]:
                page.locator(f'[data-analysis-view="{view}"]').click()
                table = page.locator(".an-overflow")
                expect(table).to_be_visible()
                page.evaluate("document.fonts.ready.then(() => true)")
                table.locator('[data-slide="1"]').focus()
                columns = table.locator(".an-sort").all()
                assert columns
                for column in columns:
                    check_focus(page, column, "Tab")
                for column in reversed(columns[:-1]):
                    check_focus(page, column, "Shift+Tab")
                first = table.locator("tbody tr").first
                first.locator("th a").focus()
                for control in first.locator("td button, td a").all():
                    check_focus(page, control, "Tab")
                print(f"PASS {width} {view} Tab / Shift+Tab")
            page.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="chrome")
    run(parser.parse_args().channel)
