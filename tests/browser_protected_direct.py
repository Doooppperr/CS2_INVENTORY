"""Chrome 验收黄锁动态的单条直达、历史返回和无基准仓库入口。"""
from urllib.parse import parse_qs, urlsplit

from browser_monitor_workbench import NAMES, OWNERS, WorkbenchBrowserTests
from playwright.sync_api import expect


def run():
    suite = WorkbenchBrowserTests
    suite.setUpClass()
    try:
        case = suite()
        case.setUp()
        try:
            page, loc = case.page, case.find
            page.set_viewport_size({"width": 390, "height": 600})
            case.open()
            multi = loc("#signalList details").first
            expect(multi.locator(".signal-direct")).to_have_count(0)
            multi.locator("summary").click()
            expect(multi.locator("li a")).to_have_count(2)
            single = loc("#signalList details").filter(has_text=NAMES[3])
            quick = single.locator(".signal-direct")
            quick.evaluate("el => el.scrollIntoView({block:'center'})")
            box = quick.bounding_box()
            assert box["height"] >= 44 and box["width"] >= 44
            quick.click()
            expect(loc("#itemSearch")).to_have_value(NAMES[3])
            expect(loc("#protectedOnly")).to_be_checked()
            expect(loc("#detailTitle")).to_have_text(OWNERS[2])
            loc("#backDetail").click()
            expect(quick).to_be_focused()
            assert abs(quick.bounding_box()["y"] - box["y"]) < 2
            assert multi.evaluate("el => el.open") and not single.evaluate("el => el.open")
            single.locator("summary").click()
            expect(single.locator("li")).to_contain_text("→")
            expect(single.locator("li a")).to_be_visible()
            loc('[data-feed-view="accounts"]').click()
            loc("#signalSearch").fill("红线")
            loc("#signalTarget").select_option(label=OWNERS[0])
            quick = loc("#signalList .signal-direct")
            quick.focus()
            page.evaluate("() => ProtectedFeed.refresh({recent:true, background:true})")
            expect(quick).to_be_focused()
            quick.press("Enter")
            expect(loc("#itemSearch")).to_have_value(NAMES[0])
            expect(loc("#protectedOnly")).to_be_checked()
            page.go_back()
            expect(quick).to_be_focused()
            expect(loc("#signalSearch")).to_have_value("红线")
            expect(loc("#signalTarget option:checked")).to_have_text(OWNERS[0])
            expect(loc('[data-feed-view="accounts"]')).to_have_attribute("aria-pressed", "true")
            current = loc("#signalCurrent")
            loc("#date").fill(case.yesterday)
            case.select_slot("14")
            expect(current).to_be_visible()
            expect(loc("#signalUnits")).to_have_text("—")
            expect(loc("#signalList details")).to_have_count(0)
            current.click()
            expect(loc("#protectedOnly")).to_be_checked()
            expect(loc("#itemSearch")).to_have_value("")
            assert "item" not in parse_qs(urlsplit(page.url).query)
            loc("#backDetail").click()
            expect(current).to_be_focused()
            expect(loc("#date")).to_have_value(case.yesterday)
            expect(loc("#signalSlot")).to_have_value("14")
            loc("#signalClear").click()
            expect(current).to_be_hidden()
            expect(loc("#signalNotice")).to_contain_text("暂无可对比记录")
            loc("#signalTarget").select_option(label=OWNERS[0])
            case.select_slot("07")
            expect(loc("#signalUnits")).to_have_text("0")
            expect(current).to_be_hidden()
            case.select_slot("14")
            expect(current).to_be_visible()
            loc("#date").fill(case.today.isoformat())
            expect(loc("#signalNotice")).to_contain_text("扫描结果")
            expect(current).to_be_hidden()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            print("PROTECTED_DIRECT single / multi / back / focus / baseline / zero / missing = PASS")
        finally:
            case.tearDown()
    finally:
        suite.tearDownClass()


if __name__ == "__main__":
    run()
