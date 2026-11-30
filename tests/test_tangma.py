"""tangma2088.com handler against a simulated (slow / flaky) server."""

import pytest

import sim

PAGE = "https://tangma2088.com/product_436258_0.html?path=0_1580_57358_428880_436258"


def img_path(i, name="Amiri S-3XL yktrK103"):
    return f"/upfile/product/202607/{name} ({i})_{5745000 + i}.jpg"


@pytest.fixture
def server(yr, env, monkeypatch):
    srv = sim.FakeTangmaServer()
    monkeypatch.setattr(yr, "_tangma_session", lambda: srv)
    clock = sim.FakeClock()
    monkeypatch.setattr(yr, "time", clock)
    srv.clock = clock
    return srv


def setup_page(srv, specs):
    """specs: list of (content, behaviour) in page order. Returns the image paths."""
    paths = [img_path(i + 1) for i in range(len(specs))]
    srv.page(PAGE, paths)
    for p, (content, behaviour) in zip(paths, specs):
        srv.image(p, content, behaviour)
    return paths


OK = ("ok",)


# ---------------------------------------------------------------- helpers
class TestHelpers:
    @pytest.mark.parametrize("url,expected", [
        ("https://tangma2088.com/product_1_0.html", True),
        ("https://www.tangma2088.com/product_1_0.html", True),
        ("http://TANGMA2088.COM/x", True),
        ("https://x.yupoo.com/albums/1", False),
        ("https://stockx.com/tangma2088", False),
        ("not a url", False),
        ("", False),
    ])
    def test_is_tangma_url(self, yr, url, expected):
        assert yr.is_tangma_url(url) is expected

    def test_quote_spaces_and_parentheses(self, yr):
        u = yr._tangma_quote_url("https://tangma2088.com/upfile/product/202607/Amiri S-3XL x (1)_5.jpg")
        assert u == "https://tangma2088.com/upfile/product/202607/Amiri%20S-3XL%20x%20%281%29_5.jpg"

    def test_quote_keeps_query_and_already_encoded(self, yr):
        u = yr._tangma_quote_url("https://tangma2088.com/a%20b/c d.jpg?x=1&y=2")
        assert u == "https://tangma2088.com/a%20b/c%20d.jpg?x=1&y=2"

    def test_quote_chinese_utf8_vs_gbk_differ(self, yr):
        raw = "https://tangma2088.com/upfile/product/短裤 (1).jpg"
        utf8, gbk = yr._tangma_quote_url(raw, "utf-8"), yr._tangma_quote_url(raw, "gb18030")
        assert utf8 != gbk and "%E7%9F%AD" in utf8 and "%B6%CC" in gbk


class TestTangmaGet:
    def test_success(self, yr, server):
        server.page(PAGE, [])
        r, status = yr._tangma_get(PAGE)
        assert status == "ok" and r.status_code == 200

    def test_retries_on_timeout_then_ok(self, yr, server):
        server.page(PAGE, [], behaviour=("timeout", "ok"))
        r, status = yr._tangma_get(PAGE, attempts=2)
        assert status == "ok" and server.count(PAGE) == 2
        assert server.clock.sleeps == [1.5]

    def test_gives_up_after_attempts(self, yr, server):
        server.page(PAGE, [], behaviour=("timeout",))
        r, status = yr._tangma_get(PAGE, attempts=3)
        assert r is None and status == "error" and server.count(PAGE) == 3

    def test_404_is_not_retried(self, yr, server):
        server.page(PAGE, [], behaviour=("404",))
        r, status = yr._tangma_get(PAGE, attempts=3)
        assert r is None and status == 404 and server.count(PAGE) == 1

    def test_500_is_retried(self, yr, server):
        server.page(PAGE, [], behaviour=("500", "ok"))
        r, status = yr._tangma_get(PAGE, attempts=2)
        assert status == "ok"

    def test_connection_reset(self, yr, server):
        server.page(PAGE, [], behaviour=("connect",))
        assert yr._tangma_get(PAGE, attempts=1) == (None, "error")


class TestCollectImageUrls:
    def test_parses_product_images_only_in_order(self, yr, server):
        paths = [img_path(i) for i in (1, 2, 3)]
        server.page(PAGE, paths, extra_html=(
            '<img src="/upfile/images/banner.jpg" />'
            '<img data-src="/upfile/product/202607/extra &amp; more.jpg" />'
            '<img src="/upfile/product/202607/plain-src.jpg" />'
            f'<img data-original="{paths[0]}" />'          # duplicate
        ))
        urls = yr._tangma_collect_image_urls(PAGE)
        assert urls[0].endswith("extra & more.jpg")        # html entity decoded
        assert urls[1].endswith("plain-src.jpg")
        assert [u.split("tangma2088.com")[1] for u in urls[2:]] == paths
        assert all("banner" not in u and "logo" not in u for u in urls)
        assert len(urls) == len(set(urls))

    def test_gb2312_page_with_chinese_names(self, yr, server):
        p = "/upfile/product/202607/阿米里 短裤 (1)_1.jpg"
        server.page(PAGE, [p])
        assert yr._tangma_collect_image_urls(PAGE) == ["https://tangma2088.com" + p]

    def test_caps_number_of_images(self, yr, server):
        server.page(PAGE, [img_path(i) for i in range(1, 45)])
        assert len(yr._tangma_collect_image_urls(PAGE)) == yr.TANGMA_MAX_IMAGES

    def test_page_down(self, yr, server):
        server.page(PAGE, [], behaviour=("timeout",))
        assert yr._tangma_collect_image_urls(PAGE) == []
        assert server.count(PAGE) == 3


class TestFetchImage:
    def test_ok(self, yr, server):
        content = sim.product(sim.BLACK)
        server.image(img_path(1), content)
        assert yr._tangma_fetch_image("https://tangma2088.com" + img_path(1), PAGE) == content

    def test_bad_bytes_rejected(self, yr, server):
        server.image(img_path(1), b"", ("bad",))
        assert yr._tangma_fetch_image("https://tangma2088.com" + img_path(1), PAGE) is None

    def test_gbk_fallback_only_after_404(self, yr, server):
        p = "/upfile/product/202607/短裤 (1)_1.jpg"
        content = sim.product(sim.BLACK)
        server.image(p, content, gbk_only=True)
        assert yr._tangma_fetch_image("https://tangma2088.com" + p, PAGE) == content
        assert [enc for path, enc in server.requests if path == p] == ["utf-8", "gb18030"]

    def test_no_gbk_retry_on_timeout(self, yr, server):
        p = "/upfile/product/202607/短裤 (2)_2.jpg"
        server.image(p, b"", ("timeout",))
        assert yr._tangma_fetch_image("https://tangma2088.com" + p, PAGE, attempts=2) is None
        assert [enc for path, enc in server.requests if path == p] == ["utf-8", "utf-8"]


# ---------------------------------------------------------------- full download flow
class TestDownloadTangmaProduct:
    def test_composite_first_stops_after_first_batch(self, yr, env, server):
        paths = setup_page(server, [
            (sim.composite(), OK), (sim.product(sim.YELLOW), OK), (sim.product(sim.BLACK), OK),
            (sim.product(sim.WHITE), OK), (sim.closeup_fabric(), OK), (sim.size_chart(), OK),
        ])
        ok, complete = yr.download_tangma_product(PAGE, "x.jpg")
        assert (ok, complete) == (True, True)
        assert sum(server.count(p) for p in paths) == 3
        assert env.uploads[0][0] == "x.jpg"

    def test_colour_grid_and_early_stop_at_closeups(self, yr, env, server):
        specs = [(sim.product(c), OK) for c in (sim.YELLOW, sim.YELLOW, sim.BLACK, sim.BLACK, sim.WHITE)]
        specs += [(sim.closeup_fabric(), OK), (sim.closeup_fabric(sim.NAVY), OK), (sim.size_chart(), OK),
                  (sim.hang_tag(), OK), (sim.closeup_fabric(), OK), (sim.size_chart(), OK)]
        paths = setup_page(server, specs)
        ok, complete = yr.download_tangma_product(PAGE, "x.jpg")
        assert (ok, complete) == (True, True)
        assert server.count(paths[9]) == 0 and server.count(paths[10]) == 0   # skipped close-ups

    def test_failed_product_photo_is_retried(self, yr, env, server):
        paths = setup_page(server, [
            (sim.product(sim.YELLOW), OK), (sim.product(sim.NAVY), ("timeout", "ok")),
            (sim.product(sim.BLACK), OK), (sim.closeup_fabric(), OK), (sim.size_chart(), OK),
            (sim.hang_tag(), OK),
        ])
        ok, complete = yr.download_tangma_product(PAGE, "x.jpg")
        assert (ok, complete) == (True, True)
        assert server.count(paths[1]) == 2

    def test_permanently_failed_product_photo_marks_incomplete(self, yr, env, server):
        setup_page(server, [
            (sim.product(sim.YELLOW), OK), (sim.product(sim.NAVY), ("timeout",)),
            (sim.product(sim.BLACK), OK), (sim.closeup_fabric(), OK), (sim.size_chart(), OK),
            (sim.hang_tag(), OK),
        ])
        ok, complete = yr.download_tangma_product(PAGE, "x.jpg")
        assert ok is True and complete is False          # partial grid now, rebuild next run

    def test_failure_among_closeups_is_ignored(self, yr, env, server):
        paths = setup_page(server, [
            (sim.product(sim.YELLOW), OK), (sim.product(sim.BLACK), OK), (sim.closeup_fabric(), OK),
            (sim.size_chart(), ("timeout",)), (sim.hang_tag(), OK), (sim.closeup_fabric(), OK),
        ])
        ok, complete = yr.download_tangma_product(PAGE, "x.jpg")
        assert (ok, complete) == (True, True)
        assert server.count(paths[3]) == 1               # not retried

    def test_composite_found_on_retry(self, yr, env, server):
        paths = setup_page(server, [
            (sim.composite(), ("connect", "ok")), (sim.product(sim.BLACK), OK), (sim.closeup_fabric(), OK),
            (sim.size_chart(), OK), (sim.hang_tag(), OK), (sim.closeup_fabric(), OK),
            (sim.product(sim.WHITE), ("timeout",)),
        ])
        ok, complete = yr.download_tangma_product(PAGE, "x.jpg")
        assert (ok, complete) == (True, True)
        from PIL import Image
        import io
        assert Image.open(io.BytesIO(env.uploads[0][1])).size == (800, 800)   # composite itself

    def test_page_unreachable(self, yr, env, server):
        server.page(PAGE, [img_path(1)], behaviour=("timeout",))
        assert yr.download_tangma_product(PAGE, "x.jpg") == (False, False)
        assert env.uploads == []

    def test_page_without_product_images(self, yr, env, server):
        server.page(PAGE, [])
        assert yr.download_tangma_product(PAGE, "x.jpg") == (False, False)

    def test_all_images_fail(self, yr, env, server):
        setup_page(server, [(sim.product(sim.BLACK), ("timeout",))] * 4)
        assert yr.download_tangma_product(PAGE, "x.jpg") == (False, False)

    def test_only_closeups_on_page(self, yr, env, server):
        specs = [(sim.closeup_fabric(), OK), (sim.size_chart(), OK), (sim.hang_tag(), OK)]
        setup_page(server, specs)
        for c, _ in specs:
            env.ai_scores[c] = 0.0
        ok, complete = yr.download_tangma_product(PAGE, "x.jpg")
        assert ok is False

    def test_time_budget_cut_marks_incomplete(self, yr, env, server, monkeypatch):
        # Server so slow that only 2 of 3 batches fit in the budget: the 3rd colour
        # was never downloaded, so the result must NOT be cached as final.
        monkeypatch.setattr(yr, "TANGMA_LINK_BUDGET_SEC", 150)
        server.on_request = lambda url: server.clock.tick(30)
        specs = []
        for c in (sim.YELLOW, sim.BLACK, sim.WHITE):
            specs += [(sim.product(c), OK)] * 3
        paths = setup_page(server, specs)
        ok, complete = yr.download_tangma_product(PAGE, "x.jpg")
        assert ok is True
        assert server.count(paths[8]) == 0               # 3rd colour never fetched
        assert complete is False

    def test_time_budget_stops_retries(self, yr, env, server, monkeypatch):
        monkeypatch.setattr(yr, "TANGMA_LINK_BUDGET_SEC", 100)
        server.on_request = lambda url: server.clock.tick(40)
        paths = setup_page(server, [
            (sim.product(sim.YELLOW), OK), (sim.product(sim.NAVY), ("timeout",)),
            (sim.product(sim.BLACK), ("timeout",)), (sim.closeup_fabric(), OK),
            (sim.size_chart(), OK), (sim.hang_tag(), OK),
        ])
        ok, complete = yr.download_tangma_product(PAGE, "x.jpg")
        assert ok is True and complete is False
        assert server.count(paths[1]) == 1 and server.count(paths[2]) == 1   # no retries past budget

    def test_ai_veto_inside_download(self, yr, env, server):
        logo = sim.logo_patch_on_white()
        env.ai_scores[logo] = 0.01
        setup_page(server, [
            (sim.product(sim.BLACK), OK), (sim.product(sim.BLACK), OK), (logo, OK),
            (sim.closeup_fabric(), OK), (sim.size_chart(), OK), (sim.hang_tag(), OK),
        ])
        ok, complete = yr.download_tangma_product(PAGE, "x.jpg")
        assert ok and complete
        from PIL import Image
        import io
        assert Image.open(io.BytesIO(env.uploads[0][1])).size == (800, 800)   # single, not grid
