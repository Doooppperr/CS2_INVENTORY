"""Test actual mobile admin tasks on a synthetic, isolated SQLite database, never a live account."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from test_admin_workspace import ADMIN, PASSWORD, fixture
from werkzeug.serving import WSGIRequestHandler, make_server

from cs2_inventory.database import db


class Quiet(WSGIRequestHandler):
    def log(self, *args):
        pass


def open_menu(page, group, destination):
    trigger = page.locator("#systemMenu > a")
    menu = page.locator("#systemChoices")
    expect(trigger).to_have_attribute("aria-expanded", "false")
    trigger.tap()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    expect(menu).to_be_visible()
    parent = menu.get_by_role("link", name=group, exact=True)
    parent.tap()
    expect(parent).to_have_attribute("aria-expanded", "true")
    expect(menu.locator(".flyout-sub:visible")).to_have_count(1)
    link = menu.get_by_role("link", name=destination, exact=True)
    expect(link).to_be_in_viewport()
    link.tap()
    expect(menu).to_be_hidden()
    expect(trigger).to_have_attribute("aria-expanded", "false")


def check_layout(page, root, views):
    """Inspect visible elements as well as document and panel width on every viewport."""
    for width, height in ((320, 740), (1440, 960), (390, 844)):
        page.set_viewport_size({"width": width, "height": height})
        bounds = page.locator(root).evaluate("""el => {
          const outside = [...el.querySelectorAll('article, td, input, select, button, summary, a')]
            .filter(x => x.getClientRects().length)
            .some(x => {
              const rect = x.getBoundingClientRect();
              return rect.left < -1 || rect.right > innerWidth + 1;
            });
          return {section: el.id, viewport: innerWidth, room: el.clientWidth, w: el.scrollWidth,
                  page: document.documentElement.scrollWidth, outside};
        }""")
        views.append(bounds)
        assert bounds["viewport"] == width and bounds["page"] <= width, bounds
        assert bounds["w"] <= bounds["room"] + 1 and not bounds["outside"], bounds
        if root == "#adminTargets":
            item = page.locator("#adminTargets article")
            expect(item.locator("[data-metric=protected] strong")).to_be_visible()
            expect(item.locator("[data-metric=stock] strong")).to_be_visible()
        elif root == "#users":
            row = page.locator("#users tbody tr")
            expect(row.locator("strong")).to_have_text("mobile_customer")
            for field in (
                ".entitlement-tag",
                ".customer-monitors",
                ".limit-summary",
                ".limit-editor summary",
            ):
                expect(row.locator(field)).to_be_visible()
        elif root == "#activationCodes":
            label = page.locator("#activationCodes tbody .admin-field-label")
            if width < 720:
                expect(label).to_be_visible()
                expect(label).to_have_text("监控限额")
            else:
                expect(
                    page.get_by_role("columnheader", name="监控限额")
                ).to_be_visible()
        else:
            assert page.locator(root).evaluate("""el =>
              [...el.querySelectorAll('input, select')].every(x =>
                x.labels.length === 1 && x.labels[0].getClientRects().length &&
                x.getBoundingClientRect().height >= 40)
            """)


def run(channel, report):
    with TemporaryDirectory() as tmp:
        app = fixture(Path(tmp))
        srv = make_server("127.0.0.1", 0, app, threaded=True, request_handler=Quiet)
        thread = Thread(target=srv.serve_forever)
        thread.start()
        views = []
        try:
            origin = f"http://127.0.0.1:{srv.server_port}"
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel=channel)
                ctx = browser.new_context(
                    viewport={"width": 390, "height": 844},
                    locale="zh-CN",
                    is_mobile=True,
                    has_touch=True,
                    timezone_id="Asia/Shanghai",
                )
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on(
                    "response",
                    lambda r: (
                        errors.append((r.status, urlsplit(r.url).path))
                        if "/api/" in r.url and r.status >= 400
                        else None
                    ),
                )
                page.goto(origin + "/?auth=login")
                page.locator("#username").fill(ADMIN)
                page.locator("#password").fill(PASSWORD)
                page.locator("#authSubmit").click()
                expect(page.locator("#navUsername")).to_have_text(ADMIN)
                open_menu(page, "运行", "扫描概况")
                expect(page.locator("#overviewTargetCount")).to_have_text("45")
                page.locator("#overviewTargets").tap()
                expect(page.locator("#adminTargets article")).to_have_count(20)
                page.locator("#targetNext").tap()
                expect(page.locator("#targetPageLabel")).to_have_text("2 / 3")
                page.locator("#targetNext").tap()
                expect(page.locator("#targetPageLabel")).to_have_text("3 / 3")
                expect(page.locator("#adminTargets article")).to_have_count(5)
                search = page.locator("#adminTargetSearch")
                search.fill("neeDle")
                search.press("Enter")
                expect(page.locator("#adminTargets article")).to_have_count(1)
                expect(page.locator("#adminTargetStatus")).to_have_text("共 1 个目标")
                assert parse_qs(urlsplit(page.url).query)["target_page"] == ["1"]
                page.reload()
                expect(search).to_have_value("neeDle")
                expect(page.locator("#adminTargets article")).to_have_count(1)
                target = page.locator("#adminTargets article")
                locked = target.locator("[data-metric=protected]")
                expect(locked).to_contain_text("黄锁")
                locked.tap()
                expect(page.locator("#detailTitle")).to_have_text("Needle_5% Alpha")
                expect(page.locator("#protectedOnly")).to_be_checked()
                expect(page.locator("#deleteMonitor")).to_be_hidden()
                params = parse_qs(urlsplit(page.url).query)
                assert params["source"] == ["admin"] and params["protected"] == ["1"]
                page.locator("#backDetail").tap()
                expect(search).to_have_value("neeDle")
                expect(page.locator("#adminTargets article")).to_have_count(1)
                target.get_by_role(
                    "link", name="查看Needle_5% Alpha的库存", exact=True
                ).tap()
                expect(page.locator("#detailTitle")).to_have_text("Needle_5% Alpha")
                expect(page.locator("#protectedOnly")).not_to_be_checked()
                page.locator("#backDetail").tap()
                expect(search).to_have_value("neeDle")
                page.locator("#adminTargetClear").click()
                expect(page.locator("#adminTargetStatus")).to_have_text("共 45 个目标")
                search.fill("76561198000000001")
                search.press("Enter")
                expect(page.locator("#adminTargets article")).to_have_count(1)
                expect(page.locator("#adminTargets article")).to_contain_text(
                    "Needle_5% Alpha"
                )
                check_layout(page, "#adminTargets", views)
                open_menu(page, "客户", "客户与权益")
                expect(page.locator("#users tbody tr").first).to_be_visible()
                page.locator('[data-admin-user-task="create"]').tap()
                expect(page.locator("#createUserForm")).to_be_visible()
                check_layout(page, "#createUserForm", views)
                page.locator("#newUsername").fill("mobile_customer")
                page.locator("#newPassword").fill(PASSWORD)
                page.locator("#newPlan").select_option("annual")
                page.locator("#newLimit").fill("7")
                page.locator("#createUser").tap()
                row = page.locator("#users tbody tr")
                expect(row).to_have_count(1)
                expect(row).to_contain_text("年度")
                expect(row.locator(".limit-summary b")).to_have_text("7")
                check_layout(page, "#users", views)
                actions = row.locator(".customer-tools summary")
                pos = actions.bounding_box()
                actions.tap()
                expect(row.locator(".user-reset")).to_be_visible()
                expect(row.locator(".user-delete")).to_be_visible()
                assert actions.bounding_box()["x"] == pos["x"]
                actions.tap()
                row.locator(".limit-editor summary").tap()
                limit = row.locator(".user-limit")
                expect(limit).to_have_accessible_name("mobile_customer 的新限额")
                limit.fill("9")
                row.locator(".limit-save").tap()
                expect(row.locator(".limit-result")).to_have_text("限额已更新为 9")
                page.reload()
                expect(row.locator(".limit-summary b")).to_have_text("9")
                open_menu(page, "客户", "续期码")
                expect(page.locator("#createCodeForm")).to_be_visible()
                check_layout(page, "#createCodeForm", views)
                page.locator("#codePlan").select_option("monthly")
                page.locator("#codeLimit").fill("6")
                page.locator("#createCode").tap()
                code = page.locator("#createdCode")
                expect(code).to_be_visible()
                issued = code.inner_text()
                history = page.locator("#activationCodes tbody tr")
                expect(history).to_have_count(1)
                expect(history).to_contain_text("月度")
                expect(history).to_contain_text("6 个")
                expect(history.locator(".code-status")).to_have_text("待使用")
                check_layout(page, "#activationCodes", views)
                assert (
                    code.inner_text()
                    not in page.locator("#activationCodes").inner_text()
                )
                # A test clipboard in this isolated context; do not read/modify the operator's OS clipboard.
                page.evaluate(
                    """() => Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async v=>{window.__uxWritten=v}}})"""
                )
                page.locator("#copyCreatedCode").click()
                expect(page.locator("#copyCodeStatus")).to_have_text("已复制续期码")
                assert page.evaluate(
                    "window.__uxWritten===document.querySelector('#createdCode').textContent"
                )
                page.evaluate(
                    """() => Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async()=>{throw new DOMException('Denied','NotAllowedError')}}})"""
                )
                page.locator("#copyCreatedCode").click()
                expect(page.locator("#copyCodeStatus")).to_have_text(
                    "已选中续期码，请手动复制"
                )
                assert page.evaluate(
                    "getSelection().toString()===document.querySelector('#createdCode').textContent"
                )
                page.reload()
                expect(history).to_have_count(1)
                expect(page.locator("#issuedCodePanel")).to_be_hidden()
                assert issued not in page.locator("#activationCodes").inner_text()
                assert not errors, errors
                ctx.close()
                browser.close()
        finally:
            srv.shutdown()
            thread.join()
            srv.server_close()
            with app.app_context():
                db.session.remove()
                db.engine.dispose()
        result = {
            "server_pagination": True,
            "mobile_menu": ["扫描概况", "客户与权益", "续期码"],
            "target_detail": ["protected", "all"],
            "customer_limit": {"initial": 7, "persisted": 9},
            "search_modes": ["name", "steamid"],
            "reload_and_return": True,
            "clipboard_settled_feedback": True,
            "clipboard_failure_manual": True,
            "historical_plain_code": False,
            "page_errors": 0,
            "layouts": views,
        }
        if report:
            report.write_text(
                json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
            )
        print(
            "ADMIN: touch menus / 45-target search / both inventory links / customer limit / "
            "code history / clipboard granted and denied / 3 viewport widths = PASS"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    run(args.channel, args.report)
