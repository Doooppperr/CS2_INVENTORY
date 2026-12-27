"""Chrome + 临时 SQLite。跨日黄锁、指定用户和分轮明细下钻返回。"""
import gzip
import json
from datetime import timedelta, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from browser_monitor_workbench import (
    NAMES,
    ScanBatch,
    ScanJob,
    Subscription,
    User,
    WorkbenchBrowserTests,
    clock,
    db,
)
from playwright.sync_api import expect

from cs2_inventory.extra_scans import AdminScanRun
from cs2_inventory.unified import evidence_json

LONG_NAME = "M4A1 消音版和自动步枪交易观察重点仓库（长期关注）"


def setup_customer(suite, night):
    with suite.app.app_context():
        admin = User.query.filter_by(role="admin").one()
        user = User.query.filter_by(username="演示账号").one()
        admin.password_hash = user.password_hash
        for sub in Subscription.query.filter_by(user_id=user.id):
            sub.remark = LONG_NAME if sub.target_id == 2 else f"客户仓库{sub.target_id}"
        # 第二仓保持六件新增，第三仓有对比但为零。过零点后只给第一仓加扫。
        morning = ScanBatch.query.filter_by(slot_key=f"{suite.today}-R2").one()
        job = ScanJob.query.filter_by(target_id=3, batch_id=morning.id).one()
        report = json.loads(job.result_json)
        report["protected_signal"]["items"] = []
        job.result_json = json.dumps(report)
        stamp = (night - timedelta(minutes=5)).astimezone(timezone.utc)
        asset = dict(asset_key="818181", name=NAMES[0], raw_name=NAMES[0], amount=1,
                     name_localized=True, is_trade_protected=True, observation="live", api_contexts=["protected"])
        asset["evidence_json"] = evidence_json(asset)
        db.session.add(AdminScanRun(target_id=1, status="success", coverage="complete", total_items=1, item_types=1,
                                    scheduled_at=stamp - timedelta(seconds=2), finished_at=stamp,
                                    payload_gzip=gzip.compress(json.dumps([asset]).encode())))
        db.session.commit()
        empty = User(username="空账户", account_kind="internal", role="user", plan="permanent",
                     password_hash=user.password_hash)
        db.session.add(empty)
        db.session.commit()
        return admin.username, str(user.id), str(empty.id)


def check_night(page, suite, customer, empty, mobile):
    loc = page.locator
    route = f"/app/dashboard?a_view=protected&group=accounts&scope=all&user_id={customer}"
    calls = []
    page.on("request", lambda req: calls.append(parse_qs(urlsplit(req.url).query))
            if "/protected-additions?" in req.url else None)
    page.goto(route)
    day = str(suite.today)
    tomorrow = str(suite.today + timedelta(days=1))
    expect(loc("#date")).to_have_value(tomorrow)
    expect(loc("#signalUnits")).to_have_text("1")
    assert len(calls) == 1
    target = loc("#signalTarget")
    if mobile:
        target.select_option("2")
    else:
        target.focus()
        target.press("End")  # 拼音排序下最后一仓的长备注在末尾
        expect(target).to_have_value("2")
    expect(loc("#date")).to_have_value(day)
    expect(loc("#signalUnits")).to_have_text("6")
    expect(loc("#signalChosen")).to_have_text(LONG_NAME)
    expect(loc("#signalViews")).to_be_hidden()
    expect(loc("#signalList .signal-direct")).to_have_count(3)
    expect(loc("#signalList")).not_to_contain_text(LONG_NAME)
    assert loc("#signalChosen").evaluate("el=>el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1")
    assert page.evaluate("document.documentElement.scrollWidth===innerWidth")
    assert len(calls) == 2 and all(q["user_id"] == [customer] for q in calls)
    loc("#signalSearch").fill("红线")
    expect(loc("#signalUnits")).to_have_text("3")
    quick = loc(".signal-direct")
    quick.tap() if mobile else quick.press("Enter")
    expect(loc("#itemSearch")).to_have_value(NAMES[0])
    expect(loc("#protectedOnly")).to_be_checked()
    expect(loc("#detailTitle")).to_contain_text(LONG_NAME)
    loc("#backDetail").click()
    expect(quick).to_be_focused()
    expect(loc("#date")).to_have_value(day)
    expect(loc("#signalSearch")).to_have_value("红线")
    count = len(calls)
    loc("#signalTarget").select_option("3")
    expect(loc("#signalUnits")).to_have_text("0")
    expect(loc("#signalNotice")).to_contain_text("没有新增")
    loc("#signalClear").click()
    expect(loc("#date")).to_have_value(tomorrow)
    expect(loc("#signalUnits")).to_have_text("1")
    expect(loc("[data-feed-view=accounts]")).to_be_visible()
    expect(loc("[data-feed-view=accounts]")).to_have_attribute("aria-pressed", "true")
    assert len(calls) == count
    # 当天汇总已读成功，个别账号补读失败后仍能立即回到当天。
    pattern = "**/api/dashboard/protected-additions?*"
    def fail_account(req):
        if "date" in parse_qs(urlsplit(req.request.url).query):
            return req.continue_()
        req.fulfill(status=503, json={"error":"临时读取失败"})
    page.route(pattern, fail_account)
    page.goto(route)
    expect(loc("#signalUnits")).to_have_text("1")
    target.select_option("2")
    expect(loc("#signalRetry")).to_be_visible()
    expect(loc("#signalNotice")).to_contain_text("临时读取失败")
    loc("#signalClear").click()
    expect(loc("#signalRetry")).to_be_hidden()
    expect(loc("#signalUnits")).to_have_text("1")
    page.unroute(pattern, fail_account)
    # 单仓补读晚到后不能覆盖手动选择的日期。
    page.goto(route)
    expect(loc("#signalUnits")).to_have_text("1")
    page.evaluate("""() => {
        const read=window.fetch;
        window.fetch=async (url,options)=>{
            if(String(url).includes('protected-additions') && !new URL(url,location.href).searchParams.has('date')){
                const r=await read(url,{...options,signal:undefined});
                await new Promise(done=>window.releaseAccount=done);
                return r;
            }
            return read(url,options);
        };
    }""")
    target.select_option("2")
    page.wait_for_function("typeof window.releaseAccount === 'function'")
    loc("[data-slot-choice='21']").click()
    expect(loc("#signalNotice")).to_contain_text("暂无可用")
    page.evaluate("async()=>{releaseAccount();await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))}")
    expect(loc("#signalUnits")).to_have_text("—")
    expect(loc("#date")).to_have_value(tomorrow)
    expect(loc("#signalSlot")).to_have_value("21")
    # 手选日期或轮次固定在当天，不能偷换成昨日或把无数据当成零。
    page.goto(route + f"&focus_account=2&date={tomorrow}")
    expect(loc("#signalNotice")).to_contain_text("暂无可用")
    expect(loc("#signalUnits")).to_have_text("—")
    expect(loc("#date")).to_have_value(tomorrow)
    loc("[data-slot-choice='07']").click()
    expect(loc("#signalNotice")).to_contain_text("暂无可用")
    expect(loc("#date")).to_have_value(tomorrow)
    loc("#followLatest").click()
    expect(loc("#date")).to_have_value(day)
    expect(loc("#signalUnits")).to_have_text("6")
    expect(loc("#signalSlot")).to_have_value("latest")
    assert "date=" not in page.url
    page.goto(route + "&slot=latest&focus_account=2")
    expect(loc("#signalUnits")).to_have_text("6")
    expect(loc("#date")).to_have_value(day)
    assert "date=" not in page.url
    page.goto(f"/app/dashboard?a_view=protected&scope=all&user_id={empty}")
    expect(loc("#signalNotice")).to_contain_text("该用户还没有监控对象")
    expect(loc("#signalManage")).to_be_hidden()
    expect(loc(".signal-summary")).to_be_hidden()
    print("night", page.viewport_size, "customer / add / zero / pinned / direct / return = PASS")


def check_daily(page, suite, customer, mobile):
    loc = page.locator
    page.goto(f"/app/dashboard?scope=all&user_id={customer}&date={suite.today}&details=1&a_view=daily")
    case = loc(".change-item").filter(has_text="红线").first
    case.locator("summary").click()
    loc(".quality-panel > summary").click()
    loc("#accountQuality > summary").click()
    name = loc(".rank-account a span").filter(has_text=LONG_NAME).first
    expect(name).to_be_visible()
    assert name.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    assert case.locator(".account-detail a").first.bounding_box()["height"] >= 44
    for selector in (".account-quality a", ".account-detail a", ".rank-account a"):
        action = (case if selector == ".account-detail a" else page).locator(selector).first
        query = parse_qs(urlsplit(action.get_attribute("href")).query)
        assert query["subscriber_id"] == [customer] and query["source"] == ["dashboard"]
        if selector == ".account-detail a":
            assert query["item"] == [NAMES[0]]
        action.evaluate("el=>el.scrollIntoView({block:'center',behavior:'instant'})")
        top = action.bounding_box()["y"]
        action.tap() if mobile else action.press("Enter")
        expect(loc("#detailTitle")).to_contain_text("客户仓库")
        if "item" in query:
            expect(loc("#itemSearch")).to_have_value(query["item"][0])
        loc("#backDetail").click()
        expect(action).to_be_focused()
        assert abs(action.bounding_box()["y"] - top) < 2
        if selector != ".rank-account a":
            assert case.evaluate("el=>el.open") and loc("#accountQuality").evaluate("el=>el.open")
        assert page.evaluate("document.documentElement.scrollWidth===innerWidth")
        print("daily", page.viewport_size, selector, "customer / focus / offset = PASS")


def run():
    suite = WorkbenchBrowserTests
    suite.setUpClass()
    try:
        night = clock(suite.today + timedelta(days=1), 0) + timedelta(minutes=15)
        username, customer, empty = setup_customer(suite, night)
        for width in (320, 1440):
            mobile = width < 600
            ctx = suite.browser.new_context(base_url=suite.base, locale="zh-CN", timezone_id="America/Los_Angeles",
                                            viewport={"width":width, "height":820}, is_mobile=mobile, has_touch=mobile)
            try:
                csrf = ctx.request.get("/api/bootstrap").json()["csrf_token"]
                assert ctx.request.post("/api/auth/login", data={"username":username, "password":"browser-fixture"},
                                        headers={"X-CSRF-Token":csrf}).ok
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.clock.set_fixed_time(night)
                with patch("cs2_inventory.protected_feed.utcnow", return_value=night.astimezone(timezone.utc)):
                    check_night(page, suite, customer, empty, mobile)
                check_daily(page, suite, customer, mobile)
                assert not errors, errors
            finally:
                ctx.close()
    finally:
        suite.tearDownClass()


if __name__ == "__main__":
    run()
