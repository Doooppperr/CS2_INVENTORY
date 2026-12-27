"""介绍页：实际访客按钮和返访原生链接共用看板主题；窄屏、系统主题及键盘回访。"""
from browser_monitor_workbench import WorkbenchBrowserTests
from playwright.sync_api import expect

PAINT = """el=>{
 const s=getComputedStyle(el), ctx=document.createElement('canvas').getContext('2d');
 function lum(css){
  ctx.fillStyle=css;ctx.fillRect(0,0,1,1);
  const rgb=ctx.getImageData(0,0,1,1).data;
  return [.2126,.7152,.0722].reduce((sum,m,i)=>{
   const v=rgb[i]/255;return sum+m*(v<=.04045?v/12.92:((v+.055)/1.055)**2.4);},0);
 }
 const a=lum(s.color),b=lum(s.backgroundColor);
 return [s.color,s.backgroundColor, (Math.max(a,b)+.05)/(Math.min(a,b)+.05)];
}"""


def run():
    suite = WorkbenchBrowserTests
    suite.setUpClass()
    try:
        member = suite()
        member.setUp()
        guest = suite.browser.new_context(base_url=suite.base, locale="zh-CN")
        try:
            pages = (member.page, guest.new_page())
            for theme, width in (("dark", 1468), ("light", 320)):
                for page in pages:
                    page.set_viewport_size({"width": width, "height": 840})
                    page.emulate_media(color_scheme=theme, reduced_motion="reduce")
                    page.goto("/")
                    expect(page.locator("html")).to_have_attribute("data-theme", theme)
                    assert page.locator("h1").evaluate("e=>getComputedStyle(e).textShadow") == "none"
                    assert page.locator("body").evaluate("e=>getComputedStyle(e).backgroundImage") == "none"
                    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
                    expect(page.locator(".preview-items li")).to_have_count(0)
                    expect(page.locator("#plans summary")).to_be_visible()
                    page.locator("#plans summary").click()
                    expect(page.locator("#plans dt")).to_have_count(3)
                    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
                for area in (".landing-entry",):
                    signed_in = pages[0].locator(f"{area} a[data-dashboard-entry]")
                    signed_out = pages[1].locator(f"{area} button[data-auth]")
                    for page in pages:
                        page.mouse.move(0, 0)
                    signed_paint = signed_in.evaluate(PAINT)
                    assert signed_paint == signed_out.evaluate(PAINT)
                    assert signed_paint[2] >= 4.5
                    signed_in.hover()
                    assert signed_in.evaluate(PAINT)[2] >= 4.5
                    pages[0].keyboard.press("Tab")
                    signed_in.focus()
                    assert signed_in.evaluate("e=>getComputedStyle(e).outlineStyle") != "none"
            # 访客深链和登录状态读取失败时，不抢跑私有分析与标签请求。
            visitor = pages[1]
            private_requests = []
            visitor.on("request", lambda r: private_requests.append(r.url)
                       if "/api/analysis/" in r.url or "/api/warehouse/tags" in r.url else None)
            visitor.route("**/api/bootstrap", lambda route: route.fulfill(status=503, json={}), times=1)
            visitor.goto("/app/dashboard")
            expect(visitor.locator("#entryError")).to_be_visible()
            expect(visitor.locator("#analysisContent")).to_have_attribute("aria-busy", "false")
            visitor.locator("#entryError").click()
            expect(visitor.locator("#username")).to_be_focused()
            assert "next=%2Fapp%2Fdashboard" in visitor.url
            assert not private_requests, private_requests
            pages[1].goto("/?auth=login")
            # 直接在页面上登录，控件必须有可辨识的底色。
            assert pages[1].locator("#username").evaluate("e=>getComputedStyle(e).backgroundColor") not in (
                "rgba(0, 0, 0, 0)", "rgb(255, 255, 255)")
            expect(pages[1].locator("#username")).to_be_focused()
            assert pages[1].locator("#authSubmit").evaluate(PAINT)[2] >= 4.5
            pages[1].keyboard.press("Escape")
            chooser = pages[0].locator("[data-theme-selector]")
            chooser.select_option("dark")
            expect(pages[0].locator("html")).to_have_attribute("data-theme", "dark")
            chooser.select_option("system")
            expect(pages[0].locator("html")).to_have_attribute("data-theme", "light")
            pages[0].emulate_media(color_scheme="dark")
            expect(pages[0].locator("html")).to_have_attribute("data-theme", "dark")
            entry = pages[0].locator(".landing-entry a[data-dashboard-entry]")
            entry.focus()
            entry.press("Enter")
            expect(pages[0].locator("#monitorList")).to_be_visible()
            print("shared_guest_and_signed_in_palette=PASS; theme_and_geometry=PASS; keyboard_link=PASS")
        finally:
            guest.close()
            member.tearDown()
    finally:
        suite.tearDownClass()


if __name__ == "__main__":
    run()
