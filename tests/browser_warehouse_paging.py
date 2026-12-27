"""仓库列表翻页。python tests/browser_warehouse_paging.py --channel chrome"""

from browser_inventory_scroll import ORIGIN, PAGE_SIZE, WarehouseBrowserCase, run_case
from playwright.sync_api import expect


class WarehousePagingTests(WarehouseBrowserCase):
    def check_pages(self, *, touch=False):
        view = "admin&section=targets" if self.admin else "monitors"
        self.page.goto(f"{ORIGIN}/app?view={view}")
        first = self.page.locator(".target-open" if self.admin else ".card-open").first
        expect(first).to_have_attribute("data-id", "1")
        for page, button in [(2, "next"), (3, "next"), (2, "prev")]:
            control = self.page.locator("#target" + button.title() if self.admin else "#" + button)
            self.page.evaluate("scrollTo(0,document.documentElement.scrollHeight)")
            if touch:
                control.tap()
            else:
                control.press("Enter")
            expect(first).to_have_attribute("data-id", str((page - 1) * PAGE_SIZE + 1))
            expect(first).to_be_focused()
            expect(first).to_be_in_viewport(ratio=1)
            # 进入视口的链接仍可能被固定的导航或表头挡住。
            self.assertTrue(first.evaluate("""link => {
                const r = link.getBoundingClientRect();
                return link.contains(document.elementFromPoint(r.left+r.width/2, r.top+r.height/2));
            }"""))

    def test_phone_paging(self):
        context = self.browser.new_context(
            viewport={"width": 390, "height": 780}, is_mobile=True, has_touch=True,
        )
        self.addCleanup(context.close)
        context.route("**/*", self.route)
        self.page = context.new_page()
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.check_pages(touch=True)

    def test_keyboard_paging(self):
        self.check_pages()

    def test_admin_short_viewport(self):
        self.admin = True
        self.page.set_viewport_size({"width": 640, "height": 370})
        self.check_pages()


if __name__ == "__main__":
    run_case(WarehousePagingTests)
