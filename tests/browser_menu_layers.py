"""真实像素点击、账号菜单滚动、桌面子菜单延时与安全三角、键盘和触屏回归。"""
import argparse
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from browser_monitor_workbench import TOTAL, WorkbenchBrowserTests
from playwright.sync_api import expect

from cs2_inventory.database import db
from cs2_inventory.models import User

CONTROLS = ["#navSwitch", "#accountMenu select", "#navPassword", "#homeLink", "#navLogout"]
MEASURE = """e => {
  const r=e.getBoundingClientRect(), x=(r.left+r.right)/2, y=(r.top+r.bottom)/2;
  const hit=document.elementFromPoint(x,y);
  const main=document.elementsFromPoint(x,y).some(el=>!el.closest('#workspaceNavigation')&&el.closest('main, section'));
  return {label:e.id||e.tagName,x,y,ours:e.contains(hit),overContent:main,
          withinScreen:r.left>=0&&r.right<=innerWidth&&r.top>=0&&r.bottom<=innerHeight,
          hit:hit?.closest('a,button,select,nav')?.id||hit?.tagName};
}"""


def auth(context, username):
    token = context.request.get("/api/bootstrap").json()["csrf_token"]
    result = context.request.post("/api/auth/login", data={"username": username, "password": "browser-fixture"},
                                  headers={"X-CSRF-Token": token})
    assert result.ok


def open_menu(page):
    page.goto("/app/dashboard?a_view=protected")
    expect(page.locator("#signalUnits")).to_have_text(TOTAL)
    page.locator("#accountMenu>summary").click()
    expect(page.locator("#savedAccounts")).to_have_attribute("aria-busy", "false")


def raw_click(page, metric, touch):
    device = page.touchscreen if touch else page.mouse
    (device.tap if touch else device.click)(metric["x"], metric["y"])


def check_size(cls, width, height, out):
    touch = width < 500
    theme = "light" if width == 390 else "dark"
    with cls.browser.new_context(base_url=cls.base, viewport={"width": width, "height": height},
                                 device_scale_factor=1.5 if width == 1468 else 1, has_touch=touch,
                                 locale="zh-CN", timezone_id="Asia/Shanghai", color_scheme=theme) as ctx:
        auth(ctx, "演示账号")
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_menu(page)
        hits = [page.locator(s).evaluate(MEASURE) for s in CONTROLS]
        if out:
            page.screenshot(path=str(out / f"account-{width}-{theme}.png"))
        assert all(m["ours"] and m["withinScreen"] for m in hits), hits
        raw_click(page, hits[3], touch)
        expect(page).to_have_url(cls.base + "/")
        open_menu(page)
        page.locator("#navPassword").click()
        expect(page.locator("#selfPasswordDialog")).to_be_visible()
        page.keyboard.press("Escape")
        trigger = page.locator("#accountMenu>summary")
        expect(trigger).to_be_focused()
        trigger.press("Enter")
        for _ in range(4):
            page.keyboard.press("Tab")
        expect(page.locator("#homeLink")).to_be_focused()
        page.keyboard.press("Escape")
        expect(trigger).to_be_focused()
        expect(page.locator("#accountMenu")).not_to_have_attribute("open", "")
        trigger.press("Enter")
        page.mouse.click(2, 2)
        expect(page.locator("#accountMenu")).not_to_have_attribute("open", "")

        # 展开库存项目使页面确实有足够滚动空间，再检验置顶导航下的命中位置。
        page.locator("#signalList details").evaluate_all("rows=>rows.forEach(d=>d.open=true)")
        page.evaluate("window.scrollTo({top:280,behavior:'instant'})")
        assert page.evaluate("scrollY") > 0
        assert abs(page.locator("#workspaceNavigation").bounding_box()["y"]) <= 1
        trigger.click()
        scrolled = page.locator("#homeLink").evaluate(MEASURE)
        assert scrolled["withinScreen"] and scrolled["ours"], scrolled
        raw_click(page, scrolled, touch)
        expect(page).to_have_url(cls.base + "/")
        assert not errors, errors
        return {"width": width, "elements": hits, "scrolled_home": scrolled}


def check_long_menu(cls):
    names = [f"menu_layer_fixture_{n}" for n in range(9)]
    with cls.app.app_context():
        source = User.query.filter_by(username="演示账号").one()
        db.session.add_all(User(username=n, account_kind="internal", password_hash=source.password_hash) for n in names)
        db.session.commit()
    with cls.browser.new_context(base_url=cls.base, viewport={"width": 320, "height": 568}, has_touch=True,
                                 locale="zh-CN", color_scheme="dark") as ctx:
        for name in [*names, "演示账号"]:
            auth(ctx, name)
        page = ctx.new_page()
        open_menu(page)
        expect(page.locator("[data-switch-user]")).to_have_count(len(names))
        panel = page.locator(".account-menu-body")
        panel.hover()
        page.mouse.wheel(0, 1300)
        page.wait_for_function("()=>{const p=document.querySelector('.account-menu-body');"
                               "return p.scrollTop>0&&p.scrollHeight-p.scrollTop-p.clientHeight<2}")
        page.mouse.wheel(0, 540)
        page.wait_for_timeout(250)
        assert page.evaluate("scrollY") == 0, "滚动账号菜单时下层页面跟着移动了。"
        for key in CONTROLS:
            m = page.locator(key).evaluate(MEASURE)
            assert m["ours"] and m["withinScreen"], m
        raw_click(page, page.locator("#navLogout").evaluate(MEASURE), True)
        expect(page.locator("#authForm")).to_be_visible()
        return {"saved_accounts": len(names), "page_scroll_at_menu_boundary": 0, "logout_tap": True}


def check_flyout(cls, width, out):
    touch = width < 720
    with cls.browser.new_context(base_url=cls.base, viewport={"width": width, "height": 844}, has_touch=touch,
                                 locale="zh-CN", timezone_id="Asia/Shanghai") as ctx:
        auth(ctx, "cs2inventory_admin")
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("/app")
        manage = page.locator("#systemMenu > a")
        menu = page.locator("#systemChoices")
        parents = page.locator(".flyout-row > a")
        child = page.locator(".flyout-sub")
        expect(manage).to_be_visible()
        timing = {}
        if touch:
            manage.tap()
            parents.nth(1).tap()
            expect(child.nth(1)).to_be_visible()
        else:
            page.evaluate("""() => {
              const root=document.querySelector('#systemMenu'), list=document.querySelector('#systemChoices');
              const events=window.timing={};
              root.addEventListener('pointerenter',()=>events.enter=performance.now());
              root.addEventListener('pointerleave',()=>events.exit=performance.now());
              new MutationObserver(()=>{
                if(list.hidden) events.close=performance.now()-events.exit;
                else events.open=performance.now()-events.enter;
              }).observe(list,{attributes:true,attributeFilter:['hidden']});
            }""")
            manage.hover()
            expect(menu).to_be_visible()
            first, second = parents.first.bounding_box(), parents.nth(1).bounding_box()
            x = first["x"] + first["width"] / 2
            y = first["y"] + first["height"] / 2
            page.mouse.move(x, y)
            expect(child.first).to_be_visible()
            sub = child.first.bounding_box()
            edge = sub["x"] if sub["x"] > x else sub["x"] + sub["width"]
            # 斜向穿过下一父项，到当前子菜单下角；期间停留时间超过普通切换延时。
            cross_x = x + (edge - x) * .70
            cross_y = second["y"] + 8
            assert page.evaluate("p=>document.elementFromPoint(...p)?.closest('.flyout-row') === "
                                 "document.querySelectorAll('.flyout-row')[1]", [cross_x, cross_y])
            page.mouse.move(cross_x, cross_y)
            page.wait_for_timeout(190)
            expect(child.first).to_be_visible(timeout=250)
            page.mouse.move(sub["x"] + sub["width"] / 2, sub["y"] + sub["height"] - 24, steps=6)
            expect(child.first).to_be_visible()
            page.mouse.move(x, second["y"] + 16)
            expect(child.nth(1)).to_be_visible()
            page.mouse.move(4, 4)
            expect(menu).to_be_hidden()
            timing = page.evaluate("({open:timing.open,close:timing.close})")
            assert timing["open"] >= 110 and timing["close"] >= 210, timing
            manage.focus()
            manage.press("ArrowDown")
            expect(parents.first).to_be_focused()
            page.keyboard.press("ArrowDown")
            page.keyboard.press("ArrowRight")
            first_link = child.nth(1).locator("a").first
            expect(first_link).to_be_focused()
            page.keyboard.press("ArrowLeft")
            expect(parents.nth(1)).to_be_focused()
            page.keyboard.press("Escape")
            expect(menu).to_be_hidden()
            expect(manage).to_be_focused()
            manage.press("ArrowUp")
            expect(page.locator("#qqMenuLink")).to_be_focused()
            page.keyboard.press("ArrowUp")
            expect(parents.nth(1)).to_be_focused()
            page.keyboard.press("ArrowRight")
            expect(first_link).to_be_focused()
        links = child.nth(1).locator("a").evaluate_all("els=>els.map(" + MEASURE + ")")
        assert all(m["ours"] and m["withinScreen"] for m in links), links
        if out:
            page.screenshot(path=str(out / f"manage-{width}.png"))
        raw_click(page, links[-1], touch)
        expect(page).to_have_url(cls.base + "/app?view=admin&section=users&user_task=codes")
        assert not errors, errors
        return {"width": width, "timing": timing, "links": links}


def check_scope(cls, out):
    with cls.browser.new_context(base_url=cls.base, viewport={"width": 1161, "height": 830},
                                 locale="zh-CN", timezone_id="Asia/Shanghai") as ctx:
        auth(ctx, "cs2inventory_admin")
        page = ctx.new_page()
        page.goto("/app")
        trigger, entry = page.locator("#customerScope > summary"), page.locator("#scopeFilter")
        visible = page.locator("#scopeChoices a:visible")
        trigger.click()
        expect(entry).to_be_focused()
        expect(page.locator("#scopeChoices a", has_text="menu_layer_fixture")).to_have_count(9)
        total = visible.count()
        entry.fill("missing")
        expect(page.locator("#scopeNoMatches")).to_be_visible()
        entry.press("Escape")
        trigger.click()
        expect(entry).to_have_value("")
        expect(visible).to_have_count(total)
        entry.fill("menu_layer_fixture")
        expect(visible).to_have_count(9)
        before = page.url
        entry.press("Enter")
        expect(visible.first).to_be_focused()
        expect(page).to_have_url(before)
        page.keyboard.press("ArrowDown")
        expect(visible.nth(1)).to_be_focused()
        visible.last.focus()
        page.keyboard.press("Tab")
        expect(page.locator("#accountMenu > summary")).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.locator("#customerScope")).not_to_have_attribute("open", "")
        expect(page.locator("#accountMenu")).to_have_attribute("open", "")
        page.keyboard.press("Escape")
        trigger.click()
        entry.fill("menu_layer_fixture_3")
        expect(visible).to_have_count(1)
        entry.evaluate("e=>e.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,isComposing:true}))")
        expect(entry).to_be_focused()
        entry.press("Enter")
        expect(page.locator("#scopeName")).to_have_text("menu_layer_fixture_3")
        for width in (1024, 1041, 1161, 1440):
            page.set_viewport_size({"width": width, "height": 832})
            page.evaluate("document.fonts.ready")
            for selector in ("#navUsername", "#scopeName"):
                assert page.locator(selector).evaluate("e => e.scrollWidth <= e.clientWidth + 1"), (width, selector)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        # 先载入客户，再改变分类与黄锁开关。跨范围链接要跟随这次操作。
        page.locator("#adminTargetFilter").select_option("favorite")
        page.wait_for_url("**/*warehouse_filter=favorite*")
        page.locator("#adminTargetProtected").click()
        page.wait_for_url("**/*protected_only=1*")
        for selector in ("#scopeSwitch a[data-range=mine]", "#scopeChoices a"):
            here = parse_qs(urlsplit(page.locator(selector).first.get_attribute("href")).query)
            assert here["warehouse_filter"] == ["favorite"] and here["protected_only"] == ["1"], here
        page.set_viewport_size({"width": 320, "height": 640})
        trigger.click()
        chosen = page.locator("#scopeChoices a[aria-current=true]")
        expect(chosen).to_have_text("menu_layer_fixture_3")
        expect(chosen.locator("svg")).to_be_visible()
        if out:
            page.screenshot(path=str(out / "scope-320.png"))
        page.keyboard.press("Escape")
        page.locator("#scopeSwitch a[data-range=mine]").click()
        expect(page.locator("#monitorProtected")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#monitorFilter")).to_have_value("favorite")
        return {"rows": total, "composition": True, "filtered": True, "keyboard": True, "scope_filters": True}


def check_short_landscape(cls, out):
    with cls.browser.new_context(base_url=cls.base, viewport={"width": 568, "height": 320},
                                 locale="zh-CN", timezone_id="Asia/Shanghai", has_touch=True, is_mobile=True) as ctx:
        page = ctx.new_page()

        def check(name, controls):
            for selector in controls:
                hit = page.locator(selector).evaluate(MEASURE)
                assert hit["ours"] and hit["withinScreen"], (name, hit)
            if out:
                page.screenshot(path=str(out / f"landscape-{name}.png"))

        page.goto("/")
        check("login", ["#username", "#password", "#authSubmit"])
        auth(ctx, "cs2inventory_admin")
        page.goto("/app")
        page.locator("#systemMenu > a").tap()
        page.locator(".flyout-row > a").nth(1).tap()
        check("menu", ["#systemChoices a[href$='user_task=codes']"])
        for n, link in enumerate(("/app", "/app/dashboard?a_view=protected")):
            page.goto(link)
            expect(page.locator("#navUsername")).to_have_text("cs2inventory_admin")
            page.locator("#accountMenu>summary").tap()
            page.locator("#navSwitch").tap()
            check("switch" + str(n), ["#switchUsername", "#switchPassword", "#switchAccountSubmit"])
            page.locator("#switchAccountCancel").tap()
            page.locator("#accountMenu>summary").tap()
            page.locator("#navPassword").tap()
            check("password" + str(n), ["#selfOldPassword", "#selfNewPassword", "#selfConfirmPassword", "#selfPasswordSave"])
            page.locator("#selfPasswordCancel").tap()
        return {"width": 568, "height": 320, "controls": True}


def run(output=None):
    if output:
        output.mkdir(parents=True, exist_ok=True)
    cls = WorkbenchBrowserTests
    cls.setUpClass()
    try:
        with cls.app.app_context():
            source = User.query.filter_by(username="演示账号").one()
            admin = User.query.filter_by(username="cs2inventory_admin").one()
            admin.password_hash = source.password_hash
            db.session.commit()
        report = {"cases": [check_size(cls, w, h, output) for w, h in [(1468, 864), (390, 844), (320, 740)]],
                  "long_menu": check_long_menu(cls),
                  "scope": check_scope(cls, output),
                  "landscape": check_short_landscape(cls, output),
                  "flyout": [check_flyout(cls, w, output) for w in (1468, 1024, 768, 390, 320)]}
    finally:
        cls.tearDownClass()
    if output:
        (output / "menu.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("账号菜单、触屏与键盘、滚动、延时、三角区及子菜单点击通过")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--channel", default="chrome")
    cli.add_argument("--output", type=Path)
    run(cli.parse_args().output)
