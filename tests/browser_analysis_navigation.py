"""Chrome 验收历史日期、单品与仓库下钻、无扫描和键盘横滚。只读临时合成数据。

PYTHONPATH=src python tests/browser_analysis_navigation.py --channel chrome [--screenshots DIR]
"""
import argparse
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from werkzeug.security import generate_password_hash
from werkzeug.serving import WSGIRequestHandler, make_server

from cs2_inventory.database import db
from cs2_inventory.models import Subscription
from tests.test_analysis import AnalysisTests


class QuietHandler(WSGIRequestHandler):
    def log(self, kind, message, *values):
        pass


def seed(case):
    password = generate_password_hash("browser-fixture")
    case.user.password_hash = case.admin.password_hash = password
    names = ["主仓", "蓝宝石", "极地白", "交易备选", "北极星", "M4A1 消音版和自动步枪交易观察重点仓库（长期关注）"]
    items = ["M4A1 消音版 | 机械工业 (崭新出厂)", "M4A1 消音版 | 机械工业 (略有磨损)",
             "M4A4 | 皇帝", "AK-47 | 红线", "格洛克 | 水灵", "手套武器箱", "USP 消音版 | 次时代"]
    for i, name in enumerate(names):
        target = case.target if not i else case.add_target(str(76561198000000001 + i))
        target.persona_name = name
        sub = Subscription.query.filter_by(target_id=target.id, user_id=case.user.id).one()
        sub.remark = name
        for age in (3, 2, 1):
            # 前三天只有基准。前天每仓每款新增 1 件，昨天仍有库存但新增为 0。今天尚未扫描。
            rows = [case.locked(str(100 + n * 10 + j), name=item, market_name=item, raw_name=item)
                    for n, item in enumerate(items) for j in range(1 if age == 3 else 2)]
            case.save(rows, -24 * age, target=target)
    db.session.commit()


def run(channel, screenshots):
    if screenshots:
        screenshots.mkdir(exist_ok=True, parents=True)
    with ExitStack() as stack:
        case = AnalysisTests()
        case.setUp()
        stack.callback(case.tearDown)
        case.app.config.update(SESSION_COOKIE_SECURE=False, SESSION_COOKIE_PATH="/", TRUSTED_HOSTS=["127.0.0.1"])
        seed(case)
        today, yesterday, changed, first = [(case.today.date() - timedelta(days=n)).isoformat() for n in range(4)]
        server = make_server("127.0.0.1", 0, case.app, request_handler=QuietHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(server.server_close)
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        browser = stack.enter_context(sync_playwright()).chromium.launch(channel=channel)
        stack.callback(browser.close)
        origin = f"http://127.0.0.1:{server.server_port}"
        errors = []

        def session(user, width):
            touch = width < 700
            context = browser.new_context(base_url=origin, locale="zh-CN", timezone_id="Asia/Shanghai",
                                          color_scheme="dark" if width == 320 else "light",
                                          is_mobile=touch, has_touch=touch, viewport={"width": width, "height": 840})
            token = context.request.get("/api/bootstrap").json()["csrf_token"]
            login = context.request.post("/api/auth/login", headers={"X-CSRF-Token": token},
                                         data={"username": user.username, "password": "browser-fixture"})
            assert login.ok, login.status
            page = context.new_page()
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("response", lambda r: errors.append((r.status, r.url)) if r.status >= 400 else None)
            page.goto("/app/dashboard")
            expect(page.locator(".an-matrix")).to_be_visible()
            return page

        def capture(page, label):
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if screenshots:
                page.screenshot(path=screenshots / f"{label}.png", animations="disabled")

        for width in (320, 390):
            page = session(case.user, width)
            loc = page.locator
            expect(loc("[name=date]")).to_have_value(today)
            expect(loc(".an-last-scan")).to_have_text("查看昨日")
            loc("[name=days]").select_option("1")
            expect(loc(".an-state")).to_have_text("今日暂无扫描记录")
            expect(loc(".an-metrics dd")).to_have_count(2)
            expect(loc(".an-metrics dd").first).to_contain_text("—")
            capture(page, f"no-scan-{width}")
            loc(".an-last-scan").tap()
            expect(loc("[name=date]")).to_have_value(yesterday)
            expect(loc(".an-last-scan")).to_have_count(0)
            expect(loc(".an-metrics dd").first).to_have_text("0件")
            expect(loc(".an-metrics dd").last).to_have_text("0款")
            expect(loc(".an-state")).to_contain_text("没有黄锁加仓")
            capture(page, f"zero-{width}")
            loc("[name=date]").fill(first)
            expect(loc(".an-state")).to_contain_text("暂无可对比记录")
            expect(loc(".an-metrics dd").first).to_have_text("—")
            capture(page, f"baseline-{width}")
            loc(".an-state a").tap()
            expect(loc(".an-positions tbody tr")).to_have_count(7)
            expect(loc("[name=date]")).to_have_value(first)
            expect(loc(".an-top-five").first.locator("a")).to_have_count(5)
            if width == 390:
                assert loc(".an-positions tbody tr").first.bounding_box()["height"] < 120
                loc(".an-positions").evaluate("e => e.scrollLeft = e.scrollWidth")
                leaders = loc(".an-top-five").first
                assert leaders.evaluate("""e => [...e.querySelectorAll('a')].every(a => {
                    const r = a.getBoundingClientRect();
                    return a.contains(document.elementFromPoint(r.x+r.width/2, r.y+r.height/2));
                })""")
                capture(page, "top-five-390")
                repeated = loc(".an-top-five").last.locator("a").first
                repeated.scroll_into_view_if_needed()
                before = repeated.bounding_box()["y"]
                repeated.tap()
                expect(loc(".an-profile-head h2")).to_have_text("主仓")
                loc("[data-reading-back]").tap()
                expect(repeated).to_be_focused()
                assert abs(repeated.bounding_box()["y"] - before) < 2
            print(f"PASS {width} touch, missing / zero / baseline / holdings")
            if width == 320:
                page.context.close()
                continue

            before_first = (case.today.date() - timedelta(days=4)).isoformat()
            for view in ("holdings", "item"):
                loc(f"[data-analysis-view={view}]").tap()
                loc("[name=date]").fill(before_first)
                expect(loc(".an-state")).to_have_text("截至所选日期暂无扫描记录")
            loc("[data-analysis-view=warehouses]").tap()
            loc("[name=q]").fill("长期")
            expect(loc(".an-accounts tbody tr")).to_have_count(1)
            loc(".an-name a").tap()
            expect(loc(".an-profile-head h2")).to_contain_text("（长期关注）")
            loc("[data-all-holdings]").tap()
            loc("#analysisDialog input").fill("机械")
            stock = loc("#analysisDialog tbody a").nth(1)
            stock.tap()
            expect(loc(".an-profile-head h2")).to_contain_text("略有磨损")
            loc("[name=days]").select_option("14")
            page.go_back()
            expect(loc("[name=days]")).to_have_value("90")
            page.go_forward()
            expect(loc("[name=days]")).to_have_value("14")
            loc("[data-reading-back]").tap()
            expect(loc("#analysisDialog input")).to_have_value("机械")
            expect(stock).to_be_focused()
            capture(page, "stock-return-390")
            loc("[data-dismiss]").tap()
            expect(loc("[data-all-holdings]")).to_be_focused()
            if changed[:7] != today[:7]:
                loc('.an-month-nav [aria-label="上月"]').tap()
            active_day = loc(f'.an-month [data-calendar-day="{changed}"]')
            active_day.tap()
            day_item = loc("#analysisDialog tbody a").first
            day_item.tap()
            expect(loc(".an-item-split")).to_be_visible()
            expect(loc("[name=date]")).to_have_value(changed)
            loc("[data-reading-back]").tap()
            expect(day_item).to_be_focused()
            loc("[data-dismiss]").tap()
            expect(active_day).to_be_focused()
            loc("[name=days]").select_option("7")
            loc("[data-reading-back]").tap()
            expect(loc(".an-accounts tbody tr")).to_have_count(1)
            expect(loc("[name=q]")).to_have_value("长期")
            print("PASS long warehouse, holdings filter, profile date changes and return")
            page.context.close()

        page = session(case.admin, 1024)
        loc = page.locator
        loc("#scopeSwitch [data-range=mine]").press("Enter")
        expect(loc(".an-state")).to_contain_text("还没有监控对象")
        expect(loc(".an-last-scan")).to_have_count(0)
        expect(loc(".an-metrics")).to_have_count(0)
        loc(".an-state a").press("Enter")
        expect(loc("#steamid")).to_be_visible()
        page.go_back()
        expect(loc(".an-state a")).to_be_visible()
        loc("#customerScope summary").press("Enter")
        loc("#scopeFilter").fill(case.user.username)
        expect(loc("#scopeChoices a:visible")).to_have_count(1)
        loc("#scopeFilter").press("Enter")
        expect(loc(".an-matrix")).to_be_visible()
        expect(page).to_have_title("加减仓分析 · 0CD")
        page.set_viewport_size({"width": 768, "height": 840})
        matrix = loc(".an-matrix")
        matrix.hover()
        matrix.locator('[data-slide="1"]').click()
        page.wait_for_function("document.querySelector('.an-matrix').scrollLeft > 20")
        matrix.locator('[data-slide="-1"]').click()
        expect(matrix.locator('[data-slide="-1"]')).to_be_disabled()
        page.set_viewport_size({"width": 1024, "height": 840})
        loc("[name=q]").fill("机械")
        expect(loc(".an-matrix tbody tr")).to_have_count(2)
        loc("[name=lock]").check()
        loc(".an-last-scan").press("Enter")
        expect(loc("[name=date]")).to_have_value(yesterday)
        expect(loc("[name=q]")).to_have_value("机械")
        expect(loc("[name=lock]")).to_be_checked()
        trigger = loc(f'[data-detail=day][data-day="{changed}"]').first
        trigger.press("Enter")
        expect(loc("#analysisDialog h2")).to_contain_text(changed)
        link = loc("#analysisDialog tbody a").nth(1)
        link.press("Enter")
        expect(loc(".an-profile-head h2")).to_have_text("蓝宝石")
        expect(loc("[name=date]")).to_have_value(changed)
        assert parse_qs(urlsplit(page.url).query)["user_id"] == [str(case.user.id)]
        loc("[name=days]").select_option("3")
        loc("[data-reading-back]").press("Enter")
        expect(link).to_be_focused()
        expect(loc("[name=date]")).to_have_value(yesterday)
        expect(loc("[name=lock]")).to_be_checked()
        expect(loc("[name=q]")).to_have_value("机械")
        capture(page, "detail-return-1024")
        page.keyboard.press("Escape")
        expect(trigger).to_be_focused()
        print("PASS admin empty / selected user, historical day, link focus and Escape")

        loc("[data-analysis-view=holdings]").press("Enter")
        loc(".an-positions").evaluate("e => e.scrollLeft = e.scrollWidth")
        previous_columns = loc('.an-positions [data-slide="-1"]')
        expect(previous_columns).to_be_enabled()
        expect(loc('.an-positions [data-slide="1"]')).to_be_disabled()
        loc(".an-positions").focus()
        page.keyboard.press("Tab")
        expect(previous_columns).to_be_focused()
        assert loc(".an-positions").evaluate("e => e.scrollLeft > 1")
        previous_columns.press("Enter")
        next_columns = loc('.an-positions [data-slide="1"]')
        expect(next_columns).to_be_focused()
        next_columns.press("Enter")
        expect(previous_columns).to_be_focused()
        page.keyboard.press("Tab")
        sort = loc("[data-sort=holders]")
        expect(sort).to_be_focused()
        assert sort.evaluate("""e => {
            const r=e.getBoundingClientRect();
            return e.contains(document.elementFromPoint(r.left+r.width/2, r.top+r.height/2));
        }""")
        capture(page, "visible-focus-1024")
        loc("[data-analysis-view=item]").press("Enter")
        query = loc("[name=q]")
        query.fill("机械")
        expect(loc("#analysisOptions a")).to_have_count(2)
        query.press("ArrowDown")
        query.press("ArrowDown")
        chosen = loc("#analysisOptions [aria-selected=true]").get_attribute("href")
        query.press("Enter")
        expect(loc(".an-profile-head h2")).to_be_visible()
        bar = loc(f'.an-bar[data-calendar-day="{changed}"]')
        bar.press("Enter")
        link.press("Enter")
        expect(loc(".an-profile-head h2")).to_have_text("蓝宝石")
        expect(loc("[name=date]")).to_have_value(changed)
        loc("[data-reading-back]").press("Enter")
        expect(link).to_be_focused()
        page.keyboard.press("Escape")
        expect(bar).to_be_focused()
        loc("[data-reading-back]").press("Enter")
        expect(query).to_have_value("机械")
        expect(query).to_be_focused()
        expect(loc("#analysisOptions [aria-selected=true]")).to_have_attribute("href", chosen)
        capture(page, "search-return-1024")
        query.press("Escape")
        expect(loc("#analysisOptions")).to_be_hidden()
        print("PASS visible keyboard focus, single item suggestions and restored selection")
        assert not errors, errors


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--channel", default="chrome")
    cli.add_argument("--screenshots", type=Path)
    args = cli.parse_args()
    run(args.channel, args.screenshots)
