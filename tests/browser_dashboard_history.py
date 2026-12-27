"""同一历史记录中往返库存，黄锁动态和分轮明细应留在原来的入口。"""

from browser_monitor_workbench import WorkbenchBrowserTests
from playwright.sync_api import expect


def revisit(page, link):
    link.evaluate("el => el.scrollIntoView({block:'center', behavior:'instant'})")
    offset = link.bounding_box()["y"]
    source = page.url
    link.press("Enter")
    back = page.locator("#backDetail")
    for index, go_back in enumerate((page.go_back, page.go_back, back.click)):
        if index:
            page.go_forward()
        expect(back).to_be_visible()
        go_back()
        expect(page).to_have_url(source)
        expect(link).to_be_focused()
        expect(link).to_be_in_viewport()
        assert abs(link.bounding_box()["y"] - offset) < 2


def run():
    suite = WorkbenchBrowserTests
    suite.setUpClass()
    try:
        case = suite()
        case.setUp()
        try:
            page, loc = case.page, case.find
            page.set_viewport_size({"width": 390, "height": 700})
            case.open()
            groups = loc("#signalList details")
            groups.first.locator("summary").click()
            groups.last.locator("summary").click()
            revisit(page, groups.last.locator("li a").last)
            expect(loc("#signalList details[open]")).to_have_count(2)
            loc("#signalSearch").fill("红线")
            page.reload()
            expect(loc("#signalSearch")).to_have_value("红线")
            expect(groups).to_have_count(1)
            expect(loc("#signalList details[open]")).to_have_count(0)

            page.set_viewport_size({"width": 1280, "height": 720})
            case.open_daily()
            revisit(page, loc(".rank-account a").last)
            loc("#dailyDetails > summary").click()
            change = loc("#rows .change-item").last
            change.locator("summary").click()
            revisit(page, change.locator(".account-detail a").last)
            print("黄锁动态、排行与每日变化明细连续往返、切换搜索通过")
        finally:
            case.tearDown()
    finally:
        suite.tearDownClass()


if __name__ == "__main__":
    run()
