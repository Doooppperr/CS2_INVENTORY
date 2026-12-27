"""独立 Chrome 回归。用本地模板、静态资源及合成 API 验证仓库翻页与返回。

python tests/browser_inventory_scroll.py --channel chrome [--screenshots DIR]
"""

import argparse
import json
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from flask import Flask, render_template
from playwright.sync_api import expect, sync_playwright

ORIGIN = "http://inventory.test"
SEARCH = "测试玩家"
PAGE_SIZE = 30
STAMP = "2026-10-23T13:44:11+08:00"


def run_case(case, *, allow_probe=False):
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[1]
    )
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--screenshots", type=Path)
    if allow_probe:
        parser.add_argument("--probe", choices=["original", "restored"])
    args, selection = parser.parse_known_args()
    case.root = args.root.resolve()
    case.channel = args.channel
    case.screenshots = args.screenshots
    if allow_probe and args.probe:
        case.probe = args.probe
        selection = [case.__name__ + ".probe_behavior"]
    unittest.main(argv=[__file__, *selection], verbosity=2)


def row(n):
    name = f"{SEARCH if n <= 90 else '其他仓库'} {n}"
    return {
        "id": n,
        "steamid": str(76561198000000000 + n),
        "label": name,
        "persona_name": name,
        "scan_status": "ready",
        "subscriber_count": 1,
        "inventory_sections": {
            "protected": {"total_items": 28, "updated_at": STAMP},
            "other": {"total_items": 122, "updated_at": STAMP},
        },
        "protected_additions": {"7": 12, "1": 3} if n == 1 else {"7": 0, "1": None},
        "total_items": 150,
        "item_types": 48,
        "last_complete_snapshot_at": STAMP,
        "sections_same_complete_round": True,
    }


class WarehouseBrowserCase(unittest.TestCase):
    """两个布局测试共用同一套真实模板、静态资源和分页数据。"""

    root = Path(__file__).resolve().parents[1]
    channel = "chrome"
    screenshots = None

    @classmethod
    def setUpClass(cls):
        src = cls.root / "src/cs2_inventory"
        app = Flask(
            __name__,
            template_folder=str(src / "templates"),
            static_folder=str(src / "static"),
        )
        for endpoint, path in [
            ("index", "/"),
            ("application", "/app"),
            ("dashboard_page", "/app/dashboard"),
        ]:
            app.add_url_rule(path, endpoint, lambda: "")
        app.config["INVENTORY_CREDITS_PER_REQUEST"] = 3
        with app.test_request_context("/app"):
            cls.html = render_template("index.html", credits_per_request=3)
        cls.client = app.test_client()
        cls.assets = {}
        if cls.screenshots:
            cls.screenshots.mkdir(parents=True, exist_ok=True)
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = cls.playwright.chromium.launch(channel=cls.channel)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context(
            viewport={"width": 1280, "height": 800},
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
        )
        self.addCleanup(self.context.close)
        self.context.route("**/*", self.route)
        self.page = self.context.new_page()
        self.page.set_default_timeout(6000)
        self.errors = []
        self.page.on(
            "pageerror", lambda error: self.errors.append(error.stack or str(error))
        )
        self.requests = []
        self.user_id = 7
        self.admin = False

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def route(self, route):
        url = urlsplit(route.request.url)
        path = url.path
        if url.hostname != "inventory.test" or route.request.method != "GET":
            self.errors.append(route.request.url)
            route.abort()
            return
        if path.startswith("/static/"):
            # Flask 负责子目录和 MIME 类型，保留 ui/reicon.svg、字体及 warehouse/*.js 等路径。
            if path not in self.assets:
                with self.client.get(path) as resource:
                    if resource.status_code != 200:
                        self.errors.append(path)
                        route.fulfill(status=resource.status_code)
                        return
                    self.assets[path] = resource.get_data(), resource.content_type
            body, mime = self.assets[path]
            route.fulfill(body=body, content_type=mime)
            return
        if not path.startswith("/api/"):
            route.fulfill(body=self.html, content_type="text/html")
            return
        query = parse_qs(url.query)
        self.requests.append((path, query))
        entitlement = {
            "status": "internal",
            "kind": "internal",
            "monitor_count": 120,
            "monitor_limit": None,
            "can_add_monitor": True,
        }
        account = {"id": self.user_id, "username": "测试账号"}
        if path == "/api/bootstrap":
            data = {
                "csrf_token": "test",
                "user": {
                    **account,
                    "role": "admin" if self.admin else "user",
                    "can_query_inventory": self.admin,
                    "can_view_inventory_diagnostics": False,
                    "entitlement": entitlement,
                },
            }
        elif path == "/api/auth/accounts":
            data = {"current_id": self.user_id, "accounts": [account]}
        elif path == "/api/warehouse/tags":
            data = {"tags": []}
        elif path in ("/api/monitors", "/api/admin/targets"):
            page = int(query.get("page", ["1"])[0])
            text = query.get("q", [""])[0]
            matches = [n for n in range(1, 121) if text in row(n)["label"]]
            total = len(matches)
            start = PAGE_SIZE * (page - 1)
            data = {
                "page": page,
                "pages": max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE),
                "total": total,
                "items": [row(n) for n in matches[start : start + PAGE_SIZE]],
                "entitlement": entitlement,
                "protected_summary": {
                    "accounts": total,
                    "observed": total,
                    "total": total,
                    "items": total * 28,
                },
            }
        elif path.startswith("/api/monitors/") and path.rsplit("/", 1)[-1].isdigit():
            monitor = row(int(path.rsplit("/", 1)[-1]))
            data = {**monitor, "monitor": monitor}
        else:
            data = {}
        route.fulfill(json=data)

    def check_width(self):
        self.assertTrue(
            self.page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        )

    def capture(self, name):
        self.check_width()
        if self.screenshots:
            self.page.screenshot(
                path=self.screenshots / f"{name}.png", animations="disabled"
            )


class InventoryScrollTests(WarehouseBrowserCase):
    def open_list(
        self, view="monitors", mobile=False, *, interact=False, protected=False
    ):
        if mobile:
            self.page.set_viewport_size({"width": 390, "height": 844})
        admin = view == "admin"
        self.admin = admin
        query = {"view": view}
        if protected:
            query["warehouse_filter"] = "protected"
        if admin:
            query["section"] = "targets"
        if not interact:
            query["target_page" if admin else "page"] = 2
            query["target_q" if admin else "q"] = SEARCH
        self.page.goto(f"{ORIGIN}/app?{urlencode(query)}")
        selector = ".target-open" if admin else ".card-open"
        links = self.page.locator(selector)
        expect(links).to_have_count(PAGE_SIZE)
        if interact:
            label = self.page.locator("#targetPageLabel" if admin else "#pageLabel")
            expect(label).to_have_text("1 / 4")
            search = self.page.locator(
                "#adminTargetSearch" if admin else "#monitorSearch"
            )
            search.fill(SEARCH)
            if admin:
                search.press("Enter")
            expect(label).to_have_text("1 / 3")
            self.page.locator("#targetNext" if admin else "#next").click()
            expect(label).to_have_text("2 / 3")
        expect(links.first).to_have_text("测试玩家 31")
        self.page.evaluate("document.fonts.ready")
        self.check_width()
        return selector

    def enter_detail(self, selector):
        button = self.page.locator(selector).nth(20)
        expect(button).to_have_text("测试玩家 51")
        button.evaluate("el => el.scrollIntoView({block:'center',behavior:'instant'})")
        expect(button).to_be_in_viewport()
        y = self.page.evaluate("scrollY")
        self.assertGreater(y, 400)
        button.click()
        expect(self.page.locator("#detailTitle")).to_have_text("测试玩家 51")
        self.assertEqual(urlsplit(self.page.url).path, "/app/monitors/51")
        return y

    def assert_restored(self, selector, y, view):
        links = self.page.locator(selector)
        expect(links).to_have_count(PAGE_SIZE)
        self.page.wait_for_function("y => Math.abs(scrollY-y)<=2", arg=y)
        expect(links.nth(20)).to_have_text("测试玩家 51")
        expect(links.nth(20)).to_be_in_viewport()
        expect(links.nth(20)).to_be_focused()
        admin = view == "admin"
        query = parse_qs(urlsplit(self.page.url).query)
        self.assertEqual(query["view"], [view])
        self.assertEqual(query["target_q" if admin else "q"], [SEARCH])
        self.assertEqual(query["target_page" if admin else "page"], ["2"])
        expect(
            self.page.locator("#adminTargetSearch" if admin else "#monitorSearch")
        ).to_have_value(SEARCH)
        expect(
            self.page.locator("#targetPageLabel" if admin else "#pageLabel")
        ).to_have_text("2 / 3")
        endpoint = "/api/admin/targets" if admin else "/api/monitors"
        self.assertTrue(
            any(
                path == endpoint
                and args.get("q") == [SEARCH]
                and args.get("page") == ["2"]
                for path, args in self.requests
            )
        )
        self.check_width()

    def roundtrip(
        self,
        view="monitors",
        mobile=False,
        native=False,
        reload_detail=False,
        interact=False,
    ):
        selector = self.open_list(view, mobile, interact=interact)
        y = self.enter_detail(selector)
        if reload_detail:
            self.page.reload()
            expect(self.page.locator("#detailTitle")).to_have_text("测试玩家 51")
        if native:
            self.page.go_back()
        else:
            self.page.locator("#backDetail").click()
        self.assert_restored(selector, y, view)
        if interact:
            self.capture(f"scroll-{view}-{'phone' if mobile else 'desktop'}")
        print(
            json.dumps(
                {
                    "view": view,
                    "mobile": mobile,
                    "native": native,
                    "search": interact,
                    "before": y,
                    "after": self.page.evaluate("scrollY"),
                },
                ensure_ascii=False,
            )
        )

    def test_monitor_button(self):
        self.roundtrip(interact=True)

    def test_monitor_native(self):
        self.roundtrip(native=True)

    def test_subscription_button(self):
        self.roundtrip(view="subscriptions")

    def test_admin_button(self):
        self.roundtrip(view="admin", interact=True)

    def test_admin_native(self):
        self.roundtrip(view="admin", native=True)

    def test_mobile_monitor(self):
        self.roundtrip(mobile=True, interact=True)

    def test_mobile_subscription(self):
        self.roundtrip(view="subscriptions", mobile=True)

    def test_mobile_admin(self):
        self.roundtrip(view="admin", mobile=True, interact=True)

    def test_detail_refresh(self):
        self.roundtrip(reload_detail=True)

    def test_repeated_back_forward(self):
        selector = self.open_list()
        y = self.enter_detail(selector)
        self.page.go_back()
        self.assert_restored(selector, y, "monitors")
        self.page.go_forward()
        expect(self.page.locator("#detailTitle")).to_have_text("测试玩家 51")
        self.page.go_back()
        self.assert_restored(selector, y, "monitors")

    def test_fresh_list_stays_at_top(self):
        selector = self.open_list()
        self.enter_detail(selector)
        self.page.goto(f"{ORIGIN}/app?view=monitors&page=1")
        expect(self.page.locator(selector).first).to_have_text("测试玩家 1")
        self.assertEqual(self.page.evaluate("scrollY"), 0)

    def test_storage_disabled_native_back(self):
        self.context.add_init_script(
            "Object.defineProperty(window,'sessionStorage',{get(){throw new Error('disabled')}})"
        )
        self.roundtrip(native=True)

    def test_storage_disabled_button_fallback(self):
        self.context.add_init_script(
            "Object.defineProperty(window,'sessionStorage',{get(){throw new Error('disabled')}})"
        )
        selector = self.open_list(protected=True)
        self.enter_detail(selector)
        self.page.locator("#backDetail").click()
        expect(self.page.locator(selector).first).to_have_text("测试玩家 31")
        expect(self.page.locator("#monitorSearch")).to_have_value(SEARCH)
        expect(self.page.locator("#pageLabel")).to_have_text("2 / 3")
        expect(self.page.locator("#monitorProtected")).to_have_attribute(
            "aria-pressed", "true"
        )

    def test_direct_detail_fallback(self):
        self.admin = True
        self.page.goto(
            f"{ORIGIN}/app/monitors/1?source=admin&section=targets&target_page=2&return=missing"
        )
        expect(self.page.locator("#detailTitle")).to_have_text("测试玩家 1")
        self.page.locator("#backDetail").click()
        expect(self.page.locator(".target-open").first).to_have_text("测试玩家 31")
        expect(self.page.locator("#targetPageLabel")).to_have_text("2 / 4")

    def test_return_records_are_account_scoped(self):
        selector = self.open_list()
        self.enter_detail(selector)
        self.user_id = 8
        self.page.reload()
        expect(self.page.locator("#detailTitle")).to_have_text("测试玩家 51")
        self.page.locator("#backDetail").click()
        expect(self.page.locator(selector)).to_have_count(PAGE_SIZE)
        self.assertNotIn("restore=", self.page.url)
        self.assertEqual(self.page.evaluate("scrollY"), 0)

    def delay_list(self):
        # 只在下一次导航阻塞列表请求。由测试显式释放，避免依赖固定睡眠时长。
        self.context.add_init_script("""const originalFetch=window.fetch;window.fetch=async(...args)=>{
          if(String(args[0]).includes('api/monitors?'))await new Promise(r=>window.resumeList=r);
          return originalFetch(...args);};""")
        self.page.locator("#backDetail").click()
        self.page.wait_for_function("typeof window.resumeList === 'function'")

    def test_slow_list_waits_for_render(self):
        selector = self.open_list()
        y = self.enter_detail(selector)
        self.delay_list()
        self.page.evaluate("window.resumeList()")
        self.assert_restored(selector, y, "monitors")

    def test_user_scroll_cancels_pending_restore(self):
        selector = self.open_list()
        self.enter_detail(selector)
        self.delay_list()
        self.page.evaluate(
            "window.addEventListener('wheel',()=>window.wheeled=true,{once:true})"
        )
        self.page.mouse.wheel(0, 10)
        self.page.wait_for_function("window.wheeled")
        self.page.evaluate("window.resumeList()")
        expect(self.page.locator(selector)).to_have_count(PAGE_SIZE)
        self.page.wait_for_function("history.scrollRestoration==='auto'")
        self.assertLess(self.page.evaluate("scrollY"), 400)

    def probe_behavior(self):
        selector = self.open_list()
        before = self.enter_detail(selector)
        self.page.locator("#backDetail").click()
        expect(self.page.locator(selector)).to_have_count(PAGE_SIZE)
        self.page.wait_for_function("history.scrollRestoration==='auto'")
        after = self.page.evaluate("scrollY")
        print(f"SCROLL before={before} after={after} expected={self.probe}")
        self.assertEqual(after, 0 if self.probe == "original" else before)


if __name__ == "__main__":
    run_case(InventoryScrollTests, allow_probe=True)
