"""QQ 群通知 UI 验收。使用本地登录和临时数据库，浏览器拦截全部 QQ 接口。"""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from browser_admin_workspace import Quiet
from playwright.sync_api import expect, sync_playwright
from test_admin_workspace import ADMIN, MEMBER, PASSWORD, fixture
from werkzeug.serving import make_server

from cs2_inventory.database import db
from cs2_inventory.models import User

SUPER = "cs2inventory_admin"
URL = "/app?view=admin&section=qq"
CALLBACK = "https://inventory.example.test/api/qq/webhook"


def timestamp(seconds=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def make_group(group_id, name, enabled=True, can_send=None):
    return dict(id=group_id, name=name, enabled=enabled, can_send=can_send, notify_added=True,
                notify_removed=True, notify_protected=True, target_ids=[])


class MockQQ:
    def __init__(self):
        self.bot = dict(configured=False, app_id="", callback_url=CALLBACK, callback_at=None)
        self.binding = dict(binding_id=None, pending_name=None, expires_at=None)
        self.groups = []
        self.targets = [
            {"id": i, "name": name, "steamid": str(76561198000000000 + i)}
            for i, name in enumerate(["北岸收藏", "北岸二号仓", "海盐俱乐部", "枫叶仓", "测试 <b>长昵称</b> " + "Alex" * 14,
                                      "云间小铺", "星河收藏室", "晚风", "橘子汽水", "南风仓库"], 1)
        ]
        self.events = []
        self.log = []
        self.expire = False
        self.fail = False

    def handle(self, route):
        req = route.request
        url = urlsplit(req.url)
        if url.hostname != "127.0.0.1":
            return route.abort()
        if not url.path.startswith("/api/admin/qq"):
            return route.continue_()
        path = url.path.removeprefix("/api/admin/qq")
        method = req.method
        self.log.append((method, path))
        body = req.post_data_json
        if method != "GET":
            assert req.headers["x-csrf-token"] == self.csrf
        if self.fail:
            self.fail = False
            return route.fulfill(status=503, json={"error": "暂时无法读取"})
        if not path and method == "GET":
            return route.fulfill(json=dict(bot=self.bot, binding=self.binding, groups=self.groups, targets=self.targets))
        if path == "/bot" and method == "POST":
            assert set(body) == {"app_id", "secret"}
            if body["secret"] == "wrong":
                return route.fulfill(status=400, json={"error": "机器人凭据无效"})
            assert body["secret"] == "fixture" or (self.bot["configured"] and body["secret"] == "")
            self.bot.update(configured=True, app_id=body["app_id"])
        elif path == "/binding" and method == "POST":
            assert body == {}
            self.binding = dict(binding_id=str(len(self.log)), expires_at=timestamp(1 if self.expire else 300),
                                pending_name=None)
            return route.fulfill(json={"code": "012345", **self.binding})
        elif path == "/groups" and method == "POST":
            assert self.binding["pending_name"] and set(body) == {"name", "binding_id"}
            if body["binding_id"] != self.binding["binding_id"]:
                return route.fulfill(status=409, json={"error": "本次绑定已失效"})
            self.groups.append(make_group(1, body["name"]))
            self.binding.update(binding_id=None, expires_at=None, pending_name=None)
            return route.fulfill(json={"id": 1})
        elif path == "/groups/1" and method == "PUT":
            assert set(body) in ({"enabled"}, {"name", "targets", "notify_added", "notify_removed", "notify_protected"})
            if "targets" in body:
                targets = body.pop("targets")
                current = {item["id"]: item["steamid"] for item in self.targets}
                if any(current.get(item["id"]) != item["steamid"] for item in targets):
                    return route.fulfill(status=409, json={"error": "所选仓库已删除或变更，请重新选择"})
                body["target_ids"] = [item["id"] for item in targets]
            self.groups[0].update(body)
        elif path == "/groups/1" and method == "DELETE":
            del self.groups[0]
        elif path == "/groups/1/test" and method == "POST":
            assert body == {}
            self.events.insert(0, dict(id=99, group_id=1, group_name=self.groups[0]["name"], kind="test",
                                       status="pending", content="QQ 群通知测试", error=None, created_at=timestamp(), sent_at=None))
            return route.fulfill(json={"id": 99})
        elif path == "/deliveries" and method == "GET":
            query = parse_qs(url.query)
            page = int(query["page"][0])
            events = [e for e in self.events if "group_id" not in query or e["group_id"] == int(query["group_id"][0])]
            return route.fulfill(json=dict(items=events[3 * (page - 1):3 * page], total=len(events), page=page, page_size=3))
        else:
            raise AssertionError((method, path))
        return route.fulfill(json={"ok": True})


def login(ctx, name):
    token = ctx.request.get("/api/bootstrap").json()["csrf_token"]
    response = ctx.request.post("/api/auth/login", data={"username": name, "password": PASSWORD},
                                headers={"X-CSRF-Token": token})
    assert response.ok
    return ctx.request.get("/api/bootstrap").json()["csrf_token"]


def check_access(browser, origin):
    for name in [MEMBER, ADMIN]:
        with browser.new_context(base_url=origin) as ctx:
            login(ctx, name)
            qq = MockQQ()
            ctx.route("**/*", qq.handle)
            page = ctx.new_page()
            page.goto(URL)
            expect(page.locator("#navUsername")).to_have_text(name)
            expect(page.locator("#adminQqPage")).to_be_hidden()
            expect(page.locator("#adminQqTab")).to_be_hidden()
            expect(page.locator("#qqMenuLink")).to_have_attribute("hidden", "")
            assert not qq.log
            assert "section=qq" not in page.url


def check_flow(browser, origin, width, output):
    touch = width < 720
    size = {"width": width, "height": 960 if not touch else 844}
    with browser.new_context(base_url=origin, viewport=size, timezone_id="Asia/Shanghai", locale="zh-CN",
                             is_mobile=touch, has_touch=touch, permissions=["clipboard-read", "clipboard-write"]) as ctx:
        qq = MockQQ()
        qq.csrf = login(ctx, SUPER)
        ctx.route("**/*", qq.handle)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        loc = page.locator

        def click(selector):
            if touch:
                loc(selector).tap()
            else:
                loc(selector).click()

        def capture(name):
            page.evaluate("document.fonts.ready")
            overflow = page.evaluate("""() => {
              const wide = [...document.querySelectorAll('#adminQqPage, #adminQqPage :is(input,button,label,select,dialog,article,span)')]
                .filter(el=>el.getClientRects().length && (el.getBoundingClientRect().left < -1 ||
                  el.getBoundingClientRect().right > innerWidth+1 || el.scrollWidth > el.clientWidth+2 && el.clientWidth))
                .map(el=>[el.id || el.className,el.scrollWidth,el.clientWidth]);
              if (document.documentElement.scrollWidth>innerWidth) wide.push('page');
              return wide;
            }""")
            if output:
                page.screenshot(path=output / f"{width}-{name}.png", full_page=True)
            assert not overflow, (width, name, overflow)

        page.goto("/app?view=admin&section=overview")
        expect(loc("#adminQqTab")).to_be_visible()
        click("#systemMenu > a")
        expect(loc("#qqMenuLink")).to_be_visible()
        click("#qqMenuLink")
        expect(page).to_have_url(origin + URL)
        expect(loc("#qqUrl")).to_have_text(CALLBACK)
        expect(loc("#qqBot a")).to_have_attribute("href", "https://q.qq.com/")
        capture("bot")
        click("[data-copy=qqUrl]")
        assert page.evaluate("navigator.clipboard.readText()") == CALLBACK
        loc("#qqAppId").fill("123456789")
        loc("#qqSecret").fill("wrong")
        click("#qqBot button[type=submit]")
        expect(loc("#toast")).to_have_text("机器人凭据无效")
        loc("#qqSecret").fill("fixture")
        click("#qqBot button[type=submit]")
        expect(loc("#qqGroupList")).to_have_text("尚未绑定 QQ 群")
        click("#qqSettings")
        expect(loc("#qqSecret")).to_have_value("")
        loc("#qqAppId").fill("99999")
        assert loc("#qqSecret").evaluate("e=>e.required")
        loc("#qqAppId").fill("123456789")
        click("#qqBot button[type=submit]")
        qq.expire = True
        click("#qqBind")
        expect(loc("#qqNewCode")).to_be_visible()
        qq.expire = False
        click("#qqNewCode")
        expect(loc("#qqCommand")).to_have_text("绑定 012345")
        expect(loc("#qqMention")).to_contain_text("@ 选中机器人")
        expect(loc("#toast")).to_be_hidden()
        capture("binding")
        click("[data-copy=qqCommand]")
        assert page.evaluate("navigator.clipboard.readText()") == "绑定 012345"
        qq.bot["callback_at"] = timestamp()
        if width == 390:
            # 新码到期时间相同，且新群在下一次轮询前已经认领。
            qq.binding.update(binding_id="other", pending_name="另一标签的群")
            expect(loc("#qqExpires")).to_have_text("本次绑定已失效")
            expect(loc("#qqPendingName")).to_be_hidden()
            expect(loc("#qqPendingName")).to_have_value("")
            click("#qqBinding [data-close]")
            click("#qqBind")
            expect(loc("#qqPendingName")).to_have_value("另一标签的群")
            click("#qqRebind")
            expect(loc("#qqCommand")).to_have_text("绑定 012345")
            qq.binding["pending_name"] = "第一个群"
            loc("#qqPendingName").fill("旧标签输入的名称")
            qq.binding.update(binding_id="new", pending_name="周末开箱群")
            click("#qqConfirm button[type=submit]")
            expect(loc("#qqExpires")).to_have_text("本次绑定已失效")
            expect(loc("#qqConfirm button[type=submit]")).to_be_hidden()
            assert not qq.groups and qq.binding["binding_id"] == "new"
            page.reload()
            click("#qqBind")
        qq.binding["pending_name"] = "周末开箱群"
        expect(loc("#qqPendingName")).to_have_value("周末开箱群")
        capture("pending")
        page.reload()
        expect(loc("#qqBind")).to_have_text("确认绑定")
        click("#qqBind")
        loc("#qqPendingName").fill("周末开箱")
        click("#qqConfirm button[type=submit]")
        expect(loc("#qqEditor")).to_be_visible()
        loc("#qqGroupName").fill("周末开箱群")
        click("#qqEditor [name=notify_removed]")
        loc("#qqSearch").fill("北岸")
        expect(loc("#qqTargets label")).to_have_count(2)
        click("#qqSelectAll")
        loc("#qqSearch").fill(qq.targets[2]["steamid"])
        click("#qqTargets label")
        loc("#qqSearch").fill("")
        expect(loc("#qqSelected")).to_have_text("已选 3")
        click("#qqSelected")
        expect(loc("#qqTargets label")).to_have_count(3)
        click("#qqSelected")
        expect(loc("#qqTargets b")).to_have_count(0)
        page.evaluate("window.scrollTo(0,0)")
        capture("edit")
        assert loc("#qqTargets .qq-muted").evaluate_all("els=>els.every(el=>el.clientHeight<=24)")
        if touch:
            assert loc("#qqTargets label").first.evaluate("""el =>
                el.lastElementChild.getBoundingClientRect().top >= el.querySelector('span').getBoundingClientRect().bottom""")
            page.evaluate("window.scrollTo(0,document.body.scrollHeight)")
            assert loc("#qqEditor [type=submit]").evaluate("""el => {
                const b=el.getBoundingClientRect();
                return document.elementFromPoint(b.x+b.width/2,b.y+b.height/2)===el;
            }""")
        click("#qqEditor button[type=submit]")
        expect(loc("#qqGroupList .qq-count")).to_have_text("3 个仓库")
        expect(loc("#toast")).to_be_hidden()
        assert set(qq.groups[0]["target_ids"]) == {1, 2, 3} and not qq.groups[0]["notify_removed"]
        assert qq.groups[0]["name"] == "周末开箱群"
        if width == 390:
            click("#qqBind")
            expect(loc("#qqCommand")).to_have_text("绑定 012345")
            qq.binding.update(already_bound=True)
            expect(loc("#qqExpires")).to_have_text("该 QQ 群已绑定")
            expect(loc("#qqConfirm button[type=submit]")).to_be_hidden()
            expect(loc("#qqNewCode")).to_have_text("换一个群")
            click("#qqNewCode")
            expect(loc("#qqCommand")).to_have_text("绑定 012345")
            click("#qqBinding [data-close]")
        qq.groups.extend([make_group(2, "收藏交流", can_send=False),
                          make_group(3, "海盐俱乐部", enabled=False), make_group(4, "南岸仓库", can_send=True)])
        for i, state in enumerate(["failed", "sent", "cancelled"], 1):
            qq.events.append(dict(id=i, group_id=i, group_name=qq.groups[i-1]["name"], kind="change", status=state,
                                  content="北岸收藏\n新增 AWP | 二西莫夫（久经沙场）× 2\n新增黄锁 × 1",
                                  created_at=timestamp(-i * 300), sent_at=timestamp(-180) if state == "sent" else None,
                                  error="机器人没有群消息发送权限" if state == "failed" else None))
        qq.fail = True
        page.reload()
        expect(loc("#qqMessage")).to_have_text("暂时无法读取")
        click("#qqRetry")
        expect(loc(".qq-row")).to_have_count(4)
        page.mouse.move(0, 0)
        capture("groups")
        first = ".qq-row:first-child "
        click(first + "[data-action=toggle]")
        expect(loc(first + ".qq-state")).to_have_text("已暂停")
        click(first + "[data-action=test]")
        assert not qq.groups[0]["enabled"]
        expect(loc("#qqGroupFilter")).to_have_value("1")
        expect(loc("#qqMessages")).to_contain_text("待发送")
        qq.events[0].update(status="sent", sent_at=timestamp())
        expect(loc("#qqMessages")).to_contain_text("已发送", timeout=7000)
        loc("#qqGroupFilter").select_option("")
        expect(loc("#qqPager")).to_be_visible()
        capture("history")
        click("#qqNext")
        expect(loc("#qqMessages")).to_contain_text("已取消")
        click("#qqPrev")
        expect(loc("#qqMessages")).to_contain_text("机器人没有群消息发送权限")
        click("#qqRecords [data-back]")
        click(first + "[data-action=toggle]")
        expect(loc(first + ".qq-state")).to_have_text("发送权限未知")
        if width == 390:
            qq.targets.extend({"id": i, "name": f"仓库 {i}", "steamid": str(76561198000000000+i)}
                              for i in range(11, 137))
            page.reload()
        click(first + ".qq-edit")
        expect(loc("#qqSelected")).to_have_text("已选 3")
        if width == 390:
            loc("#qqSearch").fill("仓库 136")
            click("#qqTargets label")
            loc("#qqSearch").fill("")
            expect(loc("#qqTargets label")).to_have_count(136)
            loc("#qqSearch").evaluate("e=>e.scrollIntoView({block:'start'})")
            if output:
                page.screenshot(path=output / "390-search.png")
            page.set_viewport_size({"width": 1440, "height": 936})
            expect(loc("#qqSelected")).to_have_text("已选 4")
            for selector in ["#qqEditor h2", "#qqEditor [data-back]", "#qqEditor [type=submit]", "#qqSearch"]:
                assert loc(selector).evaluate("""e => {
                  const r=e.getBoundingClientRect();
                  return r.top>=document.getElementById('workspaceNavigation').getBoundingClientRect().bottom &&
                         e.contains(document.elementFromPoint(r.x+r.width/2,r.y+1));
                }"""), selector
            if output:
                page.screenshot(path=output / "1440-after-resize.png")
            loc("#qqTargets label").last.scroll_into_view_if_needed()
            expect(loc("#qqTargets label").last).to_be_in_viewport(ratio=1)
            assert loc("#qqTargets").evaluate("el => el.clientHeight === el.scrollHeight")
            if output:
                page.screenshot(path=output / "1440-last-row.png")
            page.set_viewport_size(size)
            page.evaluate("window.scrollTo(0,0)")
            loc("#qqGroupName").fill("保留未保存的群名")
            click("#qqEditor [name=notify_added]")
            qq.targets[-1].update(name="新仓库", steamid="76561199999999999")
            click("#qqEditor button[type=submit]")
            expect(loc("#toast")).to_be_hidden()
            expect(loc("#qqTargetError")).to_contain_text("重新选择")
            expect(loc("#qqTargetError")).to_be_in_viewport(ratio=1)
            assert loc("#qqTargetError").evaluate("""el => {
                const r = el.getBoundingClientRect();
                return document.elementFromPoint(r.x+4, r.y+r.height/2) === el &&
                       r.bottom <= document.querySelector('#qqSearch').getBoundingClientRect().top;
            }""")
            expect(loc("#qqGroupName")).to_have_value("保留未保存的群名")
            expect(loc("#qqEditor [name=notify_added]")).not_to_be_checked()
            expect(loc("#qqSelected")).to_have_text("已选 3")
            assert qq.groups[0]["name"] == "周末开箱群"
            loc("#qqSearch").fill("76561199999999999")
            expect(loc("#qqTargetError")).to_be_hidden()
            expect(loc("#qqTargets label")).to_have_count(1)
            expect(loc("#qqTargets input")).not_to_be_checked()
            click("#qqTargets label")
            click("#qqEditor button[type=submit]")
            expect(loc(first + ".qq-count")).to_have_text("4 个仓库")
            assert set(qq.groups[0]["target_ids"]) == {1, 2, 3, 136}
            click(first + ".qq-edit")
        click("#qqUnbind")
        click("#qqRemove [data-close]")
        assert len(qq.groups) == 4
        click("#qqUnbind")
        click("#qqRemove button[type=submit]")
        expect(loc(".qq-row")).to_have_count(3)
        assert len(qq.groups) == 3 and not errors, errors
        print(f"{width}px QQ UI passed ({len(qq.log)} requests intercepted)")


def run(channel, output):
    if output:
        output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp:
        app = fixture(Path(tmp))
        with app.app_context():
            User.query.filter_by(username=SUPER).one().password_hash = User.query.filter_by(username=ADMIN).one().password_hash
            db.session.commit()
        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=Quiet)
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            origin = f"http://127.0.0.1:{server.server_port}"
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel=channel)
                check_access(browser, origin)
                for width in (1440, 390, 320):
                    check_flow(browser, origin, width, output)
                browser.close()
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
            with app.app_context():
                db.session.remove()
                db.engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    run(args.channel, args.output)
