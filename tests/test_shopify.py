"""Shopify store product (dopekicksworld /products/): featured side-view photo, not sole/heel shots."""

import io
import time
from pathlib import Path

import pytest
from PIL import Image

import sim

_REAL_SLEEP = time.sleep
FIX = Path(__file__).resolve().parent / "fixtures" / "shopify"
CDN = "https://cdn.shopify.com/s/files/1/0768/6730/5660/files/"
LINK = "https://dopekicksworld.com/products/blcg-triple-s-clear-sole-neon-green-shoes-sneakers-bl0000040"
API = "https://dopekicksworld.com/products/blcg-triple-s-clear-sole-neon-green-shoes-sneakers-bl0000040.js"


def fx(name: str) -> bytes:
    return (FIX / f"{name}.jpg").read_bytes()


def photo(color, size=(600, 600)):
    return sim.to_jpeg(Image.new("RGB", size, color))


def product(names, featured=None, video_at=None):
    """Shopify /products/<handle>.js shape (protocol-relative URLs like the real store)."""
    media = []
    for i, n in enumerate(names, start=1):
        media.append({"media_type": "image", "position": i, "src": f"{CDN}{n}.webp?v=17"})
    if video_at is not None:
        media.insert(video_at, {"media_type": "video", "position": video_at + 1, "src": "https://cdn/video.mp4"})
    first = featured if featured is not None else (names[0] if names else None)
    return {
        "title": "BLCG Triple S Clear Sole Neon Green Shoes Sneakers - bl0000040",
        "featured_image": f"//cdn.shopify.com/s/files/1/0768/6730/5660/files/{first}.webp?v=17" if first else None,
        "images": [f"//cdn.shopify.com/s/files/1/0768/6730/5660/files/{n}.webp?v=17" for n in names],
        "media": media,
    }


class _R:
    def __init__(self, status=200, content=b"", data=None, headers=None, text=""):
        self.status_code = status
        self.content = content
        self._data = data
        self.headers = headers or {}
        self.text = text
        self.url = LINK

    def json(self):
        if isinstance(self._data, Exception):
            raise self._data
        return self._data


class FakeRequests:
    """Replaces the `requests` module inside yupoo_runner. route: url-prefix -> behaviours (last repeats)."""

    def __init__(self):
        self.routes = {}
        self.calls = []

    def on(self, prefix, *behaviours):
        self.routes[prefix] = list(behaviours)

    def image(self, name, content):
        self.on(CDN + name + ".webp", _R(200, content))

    def get(self, url, headers=None, timeout=None, **kw):
        self.calls.append(url)
        best = None
        for prefix in self.routes:
            if url.startswith(prefix) and (best is None or len(prefix) > len(best)):
                best = prefix
        if best is None:
            return _R(404)
        seq = self.routes[best]
        b = seq.pop(0) if len(seq) > 1 else seq[0]
        if isinstance(b, Exception):
            raise b
        return b

    def count(self, prefix):
        return sum(1 for c in self.calls if c.startswith(prefix))


@pytest.fixture
def shop(yr, env, monkeypatch):
    f = FakeRequests()
    monkeypatch.setattr(yr, "requests", f)
    clock = sim.FakeClock()
    monkeypatch.setattr(yr, "time", clock)
    monkeypatch.setattr(yr, "_shopify_last_request", {})
    monkeypatch.setattr(yr, "_shopify_blocked_until", {})
    f.clock = clock
    f.side = {}            # content -> p_side ; missing => 0.0
    f.ai_enabled = True
    f.ai_calls = []

    def fake_ai(content):
        f.ai_calls.append(content)
        if not f.ai_enabled:
            return None
        return {"p_side": f.side.get(content, 0.0), "top_prompt": "fake"}

    monkeypatch.setattr(yr, "_ai_shoe_view", fake_ai)

    # Chrome is never really opened in unit tests: scripted results per mode.
    monkeypatch.setattr(yr, "_shopify_browser_until", {})
    f.browser = {True: [(None, "http_429")], False: [(None, "timeout")]}   # headless -> results
    f.browser_calls = []

    def fake_browser(url, handle, headless):
        f.browser_calls.append("headless" if headless else "visible")
        seq = f.browser[headless]
        return seq.pop(0) if len(seq) > 1 else seq[0]

    monkeypatch.setattr(yr, "_shopify_browser_attempt", fake_browser)
    return f


@pytest.fixture
def drive(yr, env, monkeypatch):
    d = sim.FakeDrive()
    monkeypatch.setattr(yr, "get_drive", lambda: d)
    return d


# ---------------------------------------------------------------- link detection
class TestDetect:
    @pytest.mark.parametrize("url,handle", [
        (LINK, "blcg-triple-s-clear-sole-neon-green-shoes-sneakers-bl0000040"),
        ("https://dopekicksworld.com/products/aj-5-phoenix-suns-shoes-sneakers-nk0005235", "aj-5-phoenix-suns-shoes-sneakers-nk0005235"),
        ("https://dopekicksworld.com/products/ow-x-aj-4-pink-shoes-sneakers?variant=71210321313980", "ow-x-aj-4-pink-shoes-sneakers"),
        ("https://dopekicksworld.com/products/abc-1/", "abc-1"),
        ("https://www.dopekicksworld.com/products/abc-1", "abc-1"),
        ("http://dopekicksworld.com/products/abc-1#reviews", "abc-1"),
        ("https://dopekicksworld.com/collections/jordan/products/abc-1", "abc-1"),
        ("https://dopekicksworld.com/products/abc-1.json", "abc-1"),
        ("https://DopeKicksWorld.com/products/abc-1", "abc-1"),
    ])
    def test_shopify_links(self, yr, url, handle):
        assert yr.is_shopify_product_url(url)
        assert yr._shopify_handle(url) == handle

    @pytest.mark.parametrize("url", [
        "https://dopekicksworld.com/product/aj-11-cool-grey-flint-shoes-sneakers-nk0004374/",   # old WordPress link
        "https://dopekicksworld.com/",
        "https://dopekicksworld.com/collections/jordan",
        "https://dopekicksworld.com/wp-content/uploads/2024/01/img01_1_11zon-36-510x510.webp",
        "https://dopekicksworld.com.evil.com/products/abc",
        "https://notdopekicksworld.com/products/abc",
        "https://example-shop.com/products/abc",
        "https://x.com/houseofheat/status/2119224861419811189",
        "",
        None,
    ])
    def test_other_links(self, yr, url):
        assert not yr.is_shopify_product_url(url)


# ---------------------------------------------------------------- URL helpers
class TestUrls:
    def test_sized_adds_width_keeps_version(self, yr):
        assert yr._shopify_sized("//cdn.shopify.com/s/files/a.webp?v=17", 600) == \
            "https://cdn.shopify.com/s/files/a.webp?v=17&width=600"

    def test_sized_replaces_width(self, yr):
        assert yr._shopify_sized("https://cdn.shopify.com/a.webp?width=300&v=1", 1080) == \
            "https://cdn.shopify.com/a.webp?v=1&width=1080"
        assert yr._shopify_sized("https://cdn.shopify.com/a.webp?v=1&width=300", 1080) == \
            "https://cdn.shopify.com/a.webp?v=1&width=1080"

    def test_sized_no_query(self, yr):
        assert yr._shopify_sized("https://cdn.shopify.com/a.webp", 600) == "https://cdn.shopify.com/a.webp?width=600"

    def test_sized_store_cdn_path(self, yr):
        assert yr._shopify_sized("https://dopekicksworld.com/cdn/shop/files/a.webp?v=1", 600).endswith("&width=600")

    def test_sized_leaves_other_hosts(self, yr):
        assert yr._shopify_sized("https://other.com/a.jpg", 600) == "https://other.com/a.jpg"

    def test_image_order_featured_first_dedup(self, yr):
        p = product(["side", "sole", "heel"])
        urls = yr.shopify_image_urls(p)
        assert [u.split("/")[-1].split(".")[0] for u in urls] == ["side", "sole", "heel"]
        assert all(u.startswith("https://") for u in urls)

    def test_media_sorted_by_position(self, yr):
        p = product(["a", "b", "c"])
        p["media"] = list(reversed(p["media"]))
        assert [u.split("/")[-1][0] for u in yr.shopify_image_urls(p)] == ["a", "b", "c"]

    def test_featured_not_first_in_media_goes_first(self, yr):
        p = product(["a", "b", "c"], featured="c")
        assert [u.split("/")[-1][0] for u in yr.shopify_image_urls(p)] == ["c", "a", "b"]

    def test_video_media_skipped(self, yr):
        p = product(["a", "b"], video_at=1)
        assert not any("video" in u for u in yr.shopify_image_urls(p))
        assert len(yr.shopify_image_urls(p)) == 2

    def test_fallback_images_list_strings_and_dicts(self, yr):
        p = {"images": ["//cdn.shopify.com/x/a.webp", {"src": "https://cdn.shopify.com/x/b.webp"}]}
        assert yr.shopify_image_urls(p) == ["https://cdn.shopify.com/x/a.webp", "https://cdn.shopify.com/x/b.webp"]

    def test_empty_product(self, yr):
        assert yr.shopify_image_urls({}) == []
        assert yr.shopify_image_urls(None) == []


# ---------------------------------------------------------------- product JSON
class TestFetchProduct:
    def test_ok(self, yr, shop):
        shop.on(API, _R(200, data=product(["a"])))
        assert yr.fetch_shopify_product(LINK)["title"].startswith("BLCG")
        assert shop.calls == [API]

    def test_uses_handle_without_query(self, yr, shop):
        shop.on(API, _R(200, data=product(["a"])))
        assert yr.fetch_shopify_product(LINK + "?variant=1&utm=x")
        assert shop.calls == [API]

    def test_404_no_retry(self, yr, shop):
        shop.on(API, _R(404))
        assert yr.fetch_shopify_product(LINK) is None
        assert shop.count(API) == 1

    def test_network_error_then_ok(self, yr, shop):
        shop.on(API, ConnectionError("reset"), _R(200, data=product(["a"])))
        assert yr.fetch_shopify_product(LINK)

    def test_500_retried(self, yr, shop):
        shop.on(API, _R(500), _R(502), _R(200, data=product(["a"])))
        assert yr.fetch_shopify_product(LINK)
        assert shop.count(API) == 3

    def test_not_json(self, yr, shop):
        shop.on(API, _R(200, data=ValueError("html")))
        assert yr.fetch_shopify_product(LINK) is None

    def test_non_shopify_link_no_request(self, yr, shop):
        assert yr.fetch_shopify_product("https://example.com/products/a") is None
        assert shop.calls == []

    def test_requests_are_paced(self, yr, shop):
        shop.on(API, _R(200, data=product(["a"])))
        yr.fetch_shopify_product(LINK)
        yr.fetch_shopify_product(LINK)            # same instant on the fake clock
        assert yr.SHOPIFY_MIN_INTERVAL in shop.clock.sleeps

    # --- 429: no more waiting, switch to Chrome
    def test_429_goes_to_headless_chrome_without_waiting(self, yr, shop):
        shop.on(API, _R(429, headers={"Retry-After": "60"}))
        shop.browser[True] = [(product(["a"]), "ok")]
        assert yr.fetch_shopify_product(LINK)["title"].startswith("BLCG")
        assert shop.count(API) == 1                       # no retry of the blocked request
        assert 60 not in shop.clock.sleeps                # no 60 s wait
        assert shop.browser_calls == ["headless"]

    def test_headless_blocked_opens_verify_window(self, yr, shop):
        shop.on(API, _R(429))
        shop.browser[True] = [(None, "http_429")]
        shop.browser[False] = [(product(["a"]), "ok")]
        assert yr.fetch_shopify_product(LINK)
        assert shop.browser_calls == ["headless", "visible"]

    def test_verify_window_disabled(self, yr, shop, monkeypatch):
        monkeypatch.setattr(yr, "SHOPIFY_ALLOW_VISIBLE_VERIFY", False)
        shop.on(API, _R(429))
        assert yr.fetch_shopify_product(LINK) is None
        assert shop.browser_calls == ["headless"]

    def test_verify_timeout_pauses_shop(self, yr, shop):
        shop.on(API, _R(429))
        assert yr.fetch_shopify_product(LINK) is None
        assert shop.browser_calls == ["headless", "visible"]
        n = len(shop.calls)
        other = "https://dopekicksworld.com/products/aj-5-phoenix-suns-shoes-sneakers-nk0005235"
        assert yr.fetch_shopify_product(other) is None    # fail fast: no request, no new window
        assert len(shop.calls) == n and shop.browser_calls == ["headless", "visible"]
        assert yr.download_shopify_og_image(LINK, "f.jpg") is False
        assert len(shop.calls) == n

    def test_window_closed_by_user_pauses_shop(self, yr, shop):
        shop.on(API, _R(429))
        shop.browser[False] = [(None, "window_closed")]
        assert yr.fetch_shopify_product(LINK) is None
        assert yr._shopify_host_blocked("dopekicksworld.com")

    def test_pause_ends_after_cooldown(self, yr, shop):
        shop.on(API, _R(429))
        yr.fetch_shopify_product(LINK)
        shop.clock.tick(yr.SHOPIFY_BROWSER_MODE_SEC + 1)
        shop.on(API, _R(200, data=product(["a"])))
        assert yr.fetch_shopify_product(LINK)

    def test_after_429_next_rows_use_chrome_directly(self, yr, shop):
        shop.on(API, _R(429))
        shop.browser[True] = [(product(["a"]), "ok")]
        yr.fetch_shopify_product(LINK)
        n = shop.count(API)
        assert yr.fetch_shopify_product(LINK)
        assert shop.count(API) == n                       # request skipped
        assert shop.browser_calls == ["headless", "headless"]

    def test_browser_mode_ends_after_period(self, yr, shop):
        shop.on(API, _R(429), _R(200, data=product(["a"])))
        shop.browser[True] = [(product(["a"]), "ok")]
        yr.fetch_shopify_product(LINK)
        shop.clock.tick(yr.SHOPIFY_BROWSER_MODE_SEC + 1)
        assert yr.fetch_shopify_product(LINK)
        assert shop.browser_calls == ["headless"]         # second row went back to fast requests

    def test_chrome_says_not_found_no_window(self, yr, shop):
        shop.on(API, _R(429))
        shop.browser[True] = [(None, "not_found")]
        assert yr.fetch_shopify_product(LINK) is None
        assert shop.browser_calls == ["headless"]
        assert not yr._shopify_host_blocked("dopekicksworld.com")

    def test_verify_window_says_not_found(self, yr, shop):
        shop.on(API, _R(429))
        shop.browser[False] = [(None, "not_found")]
        assert yr.fetch_shopify_product(LINK) is None
        assert not yr._shopify_host_blocked("dopekicksworld.com")

    def test_pause_only_for_that_shop(self, yr, shop, monkeypatch):
        monkeypatch.setattr(yr, "SHOPIFY_HOST_TERMS", ("dopekicksworld.com", "othershop.com"))
        shop.on(API, _R(429))
        yr.fetch_shopify_product(LINK)
        shop.on("https://othershop.com/products/a.js", _R(200, data=product(["a"])))
        assert yr.fetch_shopify_product("https://othershop.com/products/a")

    # --- other failures: no Chrome, no window, no pause
    def test_server_errors_retried_then_give_up_without_chrome(self, yr, shop):
        shop.on(API, _R(500))
        assert yr.fetch_shopify_product(LINK) is None
        assert shop.count(API) == 1 + yr.SHOPIFY_RETRIES
        assert shop.browser_calls == []
        shop.on(API, _R(200, data=product(["a"])))
        assert yr.fetch_shopify_product(LINK)             # not paused

    def test_404_no_chrome_no_pause(self, yr, shop):
        shop.on(API, _R(404))
        yr.fetch_shopify_product(LINK)
        assert shop.browser_calls == []
        shop.on(API, _R(200, data=product(["a"])))
        assert yr.fetch_shopify_product(LINK)

    def test_500_then_429_goes_to_chrome(self, yr, shop):
        shop.on(API, _R(500), _R(429))
        shop.browser[True] = [(product(["a"]), "ok")]
        assert yr.fetch_shopify_product(LINK)
        assert shop.count(API) == 2

    def test_no_pacing_after_interval(self, yr, shop):
        shop.on(API, _R(200, data=product(["a"])))
        yr.fetch_shopify_product(LINK)
        shop.clock.tick(10)
        yr.fetch_shopify_product(LINK)
        assert shop.clock.sleeps == []


# ---------------------------------------------------------------- Chrome flow (fake browser)
import json as _json  # noqa: E402
import yupoo_runner as _yr_mod  # noqa: E402

_REAL_BROWSER_ATTEMPT = _yr_mod._shopify_browser_attempt
HANDLE = "blcg-triple-s-clear-sole-neon-green-shoes-sneakers-bl0000040"


class FakePage:
    def __init__(self, clock, goto_status=200, evals=None, closed_after=None):
        self.clock = clock
        self.goto_status = goto_status
        self.evals = list(evals or [])
        self.closed_after = closed_after     # close after N evaluate calls
        self.eval_calls = []
        self.reloads = 0

    def goto(self, url, wait_until=None, timeout=None):
        if isinstance(self.goto_status, Exception):
            raise self.goto_status
        return type("Resp", (), {"status": self.goto_status})()

    def evaluate(self, js, arg=None):
        self.eval_calls.append(arg)
        b = self.evals.pop(0) if len(self.evals) > 1 else self.evals[0]
        if isinstance(b, Exception):
            raise b
        return b

    def is_closed(self):
        return self.closed_after is not None and len(self.eval_calls) >= self.closed_after

    def wait_for_timeout(self, ms):
        self.clock.tick(ms / 1000.0)

    def reload(self, wait_until=None, timeout=None):
        self.reloads += 1


class FakeBrowser:
    def __init__(self, page):
        self.page = page
        self.pages = [page]
        self.opened = []
        self.closed = False
        self.stopped = False

    def close(self):
        self.closed = True

    def stop(self):
        self.stopped = True


def ok_json(names=("a",)):
    return {"status": 200, "text": _json.dumps(product(list(names)))}


@pytest.fixture
def chrome(yr, shop, monkeypatch):
    """Real _shopify_browser_attempt with a fake Playwright browser."""
    monkeypatch.setattr(yr, "_shopify_browser_attempt", _REAL_BROWSER_ATTEMPT)
    holder = {}

    def make(**kw):
        page = FakePage(shop.clock, **kw)
        b = FakeBrowser(page)

        def open_browser(headless):
            b.opened.append(headless)
            return b, b               # (playwright, context): both just need close/stop
        monkeypatch.setattr(yr, "_shopify_open_browser", open_browser)
        holder["b"] = b
        return b
    return make


class TestChrome:
    def test_headless_reads_product_json_in_page(self, yr, chrome):
        b = chrome(evals=[ok_json()])
        prod, why = yr._shopify_browser_attempt(LINK, HANDLE, headless=True)
        assert why == "ok" and prod["title"].startswith("BLCG")
        assert b.page.eval_calls == [f"/products/{HANDLE}.js"]
        assert b.opened == [True] and b.closed and b.stopped

    def test_headless_blocked(self, yr, chrome):
        b = chrome(goto_status=429, evals=[{"status": 429, "text": "local_rate_limited"}])
        assert yr._shopify_browser_attempt(LINK, HANDLE, headless=True) == (None, "http_429")
        assert b.closed and b.stopped

    def test_page_404(self, yr, chrome):
        chrome(goto_status=404, evals=[ok_json()])
        assert yr._shopify_browser_attempt(LINK, HANDLE, headless=True) == (None, "not_found")

    def test_json_404(self, yr, chrome):
        chrome(evals=[{"status": 404, "text": ""}])
        assert yr._shopify_browser_attempt(LINK, HANDLE, headless=True) == (None, "not_found")

    def test_goto_timeout_still_tries_json(self, yr, chrome):
        chrome(goto_status=TimeoutError("slow"), evals=[ok_json()])
        assert yr._shopify_browser_attempt(LINK, HANDLE, headless=True)[1] == "ok"

    def test_bad_json(self, yr, chrome):
        chrome(evals=[{"status": 200, "text": "<html>"}])
        assert yr._shopify_browser_attempt(LINK, HANDLE, headless=True) == (None, "bad_json")

    def test_evaluate_error(self, yr, chrome):
        chrome(evals=[RuntimeError("context destroyed")])
        assert yr._shopify_browser_attempt(LINK, HANDLE, headless=True)[1].startswith("eval_error")

    def test_chrome_cannot_start(self, yr, shop, monkeypatch):
        monkeypatch.setattr(yr, "_shopify_browser_attempt", _REAL_BROWSER_ATTEMPT)

        def boom(headless):
            raise RuntimeError("no chrome")
        monkeypatch.setattr(yr, "_shopify_open_browser", boom)
        assert yr._shopify_browser_attempt(LINK, HANDLE, headless=True) == (None, "browser_error")

    def test_visible_waits_for_user_then_continues(self, yr, chrome, capsys):
        blocked = {"status": 429, "text": "local_rate_limited"}
        b = chrome(evals=[blocked, blocked, RuntimeError("navigating"), ok_json()])
        prod, why = yr._shopify_browser_attempt(LINK, HANDLE, headless=False)
        assert why == "ok" and prod
        assert b.opened == [False] and b.closed and b.stopped
        assert capsys.readouterr().out.count("Chrome window is open") == 1     # told once

    def test_visible_reloads_rate_limit_page(self, yr, chrome):
        blocked = {"status": 429, "text": "local_rate_limited"}
        b = chrome(evals=[blocked] * 8 + [ok_json()])
        assert yr._shopify_browser_attempt(LINK, HANDLE, headless=False)[1] == "ok"
        assert b.page.reloads >= 1

    def test_visible_does_not_reload_a_challenge(self, yr, chrome):
        challenge = {"status": 403, "text": "Just a moment..."}
        b = chrome(evals=[challenge] * 8 + [ok_json()])
        assert yr._shopify_browser_attempt(LINK, HANDLE, headless=False)[1] == "ok"
        assert b.page.reloads == 0          # never reload while the user is solving a check

    def test_visible_timeout(self, yr, chrome):
        b = chrome(evals=[{"status": 429, "text": ""}])
        assert yr._shopify_browser_attempt(LINK, HANDLE, headless=False) == (None, "timeout")
        assert len(b.page.eval_calls) <= yr.SHOPIFY_MANUAL_WAIT_SEC / 5 + 1
        assert b.closed and b.stopped

    def test_visible_window_closed(self, yr, chrome):
        chrome(evals=[{"status": 429, "text": ""}], closed_after=2)
        assert yr._shopify_browser_attempt(LINK, HANDLE, headless=False) == (None, "window_closed")

    def test_visible_product_gone(self, yr, chrome):
        chrome(evals=[{"status": 429, "text": ""}, {"status": 404, "text": ""}])
        assert yr._shopify_browser_attempt(LINK, HANDLE, headless=False) == (None, "not_found")

    def test_full_flow_429_headless_blocked_user_verifies(self, yr, env, chrome, shop):
        """requests 429 -> headless blocked -> window -> user verifies -> photo saved."""
        side = photo(sim.GREEN)
        shop.on(API, _R(429))
        shop.image("side", side)
        shop.side = {side: 0.99}
        blocked = {"status": 403, "text": "challenge"}
        b = chrome(evals=[blocked, blocked, blocked, ok_json(["side"])])
        assert yr.download_shopify_product(LINK, "f.jpg") is True
        assert b.opened == [True, False]                  # headless first, then the window
        assert env.uploads[0][0] == "f.jpg"


# ---------------------------------------------------------------- photo selection
class TestSelect:
    def urls(self, yr, names):
        return yr.shopify_image_urls(product(names))

    def test_featured_side_view_only_one_ai_check(self, yr, shop):
        side, sole = photo(sim.GREEN), photo(sim.GREY)
        shop.image("side", side); shop.image("sole", sole)
        shop.side = {side: 0.99, sole: 0.02}
        idx, reason = yr.select_shopify_image(self.urls(yr, ["side", "sole"]))
        assert idx == 0 and reason.startswith("featured_side_view")
        assert shop.ai_calls == [side]

    def test_thumbnail_is_small(self, yr, shop):
        shop.image("side", photo(sim.GREEN))
        shop.side = {}
        shop.side[photo(sim.GREEN)] = 0.9
        yr.select_shopify_image(self.urls(yr, ["side"]))
        assert shop.calls[0].endswith(f"width={yr.SHOPIFY_THUMB_WIDTH}")

    def test_featured_sole_picks_later_side_view(self, yr, shop):
        sole, heel, side = photo(sim.GREY), photo(sim.BLACK), photo(sim.GREEN)
        for n, c in (("sole", sole), ("heel", heel), ("side", side)):
            shop.image(n, c)
        shop.side = {sole: 0.05, heel: 0.2, side: 0.95}
        idx, reason = yr.select_shopify_image(self.urls(yr, ["sole", "heel", "side"]))
        assert idx == 2 and reason.startswith("best_side_view(#3")

    def test_borderline_featured_below_threshold(self, yr, shop):
        a, b = photo(sim.GREY), photo(sim.GREEN)
        shop.image("a", a); shop.image("b", b)
        shop.side = {a: yr.SHOPIFY_SIDE_MIN - 0.01, b: 0.97}
        assert yr.select_shopify_image(self.urls(yr, ["a", "b"]))[0] == 1

    def test_featured_exactly_threshold_accepted(self, yr, shop):
        a = photo(sim.GREY)
        shop.image("a", a)
        shop.side = {a: yr.SHOPIFY_SIDE_MIN}
        assert yr.select_shopify_image(self.urls(yr, ["a", "b"]))[0] == 0

    def test_near_tie_prefers_earlier(self, yr, shop):
        a, b, c = photo(sim.GREY), photo(sim.GREEN), photo(sim.BLACK)
        for n, cc in (("a", a), ("b", b), ("c", c)):
            shop.image(n, cc)
        shop.side = {a: 0.1, b: 0.55, c: 0.58}
        assert yr.select_shopify_image(self.urls(yr, ["a", "b", "c"]))[0] == 1

    def test_nothing_looks_like_side_view_returns_best(self, yr, shop):
        a, b = photo(sim.GREY), photo(sim.GREEN)
        shop.image("a", a); shop.image("b", b)
        shop.side = {a: 0.10, b: 0.30}
        assert yr.select_shopify_image(self.urls(yr, ["a", "b"]))[0] == 1

    def test_only_first_n_photos_checked(self, yr, shop):
        names = [f"p{i}" for i in range(12)]
        for i, n in enumerate(names):
            shop.image(n, photo((i * 20, 10, 10)))
        idx, _ = yr.select_shopify_image(self.urls(yr, names))
        assert len(shop.ai_calls) == yr.SHOPIFY_MAX_CHECK
        assert idx == 0     # all 0.0 -> earliest

    def test_ai_unavailable_uses_featured(self, yr, shop, monkeypatch):
        monkeypatch.setattr(yr, "_ai_shoe_view", None)
        shop.image("a", photo(sim.GREY))
        assert yr.select_shopify_image(self.urls(yr, ["a", "b"])) == (0, "ai_unavailable_first_photo")

    def test_ai_returns_none_uses_featured(self, yr, shop):
        shop.ai_enabled = False
        shop.image("a", photo(sim.GREY))
        assert yr.select_shopify_image(self.urls(yr, ["a", "b"]))[0] == 0

    def test_ai_raises_uses_featured(self, yr, shop, monkeypatch):
        def boom(c):
            raise RuntimeError("cuda")
        monkeypatch.setattr(yr, "_ai_shoe_view", boom)
        shop.image("a", photo(sim.GREY))
        assert yr.select_shopify_image(self.urls(yr, ["a"]))[0] == 0

    def test_featured_download_fails_uses_next(self, yr, shop):
        side = photo(sim.GREEN)
        shop.on(CDN + "a.webp", _R(500))
        shop.image("b", side)
        shop.side = {side: 0.9}
        assert yr.select_shopify_image(self.urls(yr, ["a", "b"]))[0] == 1

    def test_corrupt_thumbnail_skipped(self, yr, shop):
        side = photo(sim.GREEN)
        shop.image("a", b"not an image")
        shop.image("b", side)
        shop.side = {side: 0.9}
        assert yr.select_shopify_image(self.urls(yr, ["a", "b"]))[0] == 1

    def test_all_unreachable(self, yr, shop):
        shop.on(CDN, _R(500))
        assert yr.select_shopify_image(self.urls(yr, ["a", "b"])) == (None, "images_unreachable")

    def test_no_images(self, yr, shop):
        assert yr.select_shopify_image([]) == (None, "no_images")


# ---------------------------------------------------------------- full download
class TestDownload:
    def test_saves_featured_full_size(self, yr, env, shop):
        side, sole = photo(sim.GREEN, (1080, 1080)), photo(sim.GREY, (1080, 1080))
        shop.on(API, _R(200, data=product(["side", "sole"])))
        shop.image("side", side); shop.image("sole", sole)
        shop.side = {side: 0.99}
        assert yr.download_shopify_product(LINK, "f.jpg") is True
        assert shop.calls[-1].endswith(f"width={yr.SHOPIFY_IMAGE_WIDTH}") and "/side.webp" in shop.calls[-1]
        assert [u[0] for u in env.uploads] == ["f.jpg"]
        img = Image.open(io.BytesIO(env.uploads[0][1]))
        r, g, b = img.getpixel((450, 450))
        assert g > r + 60 and g > b + 40                  # green side view, not the grey sole

    def test_saves_side_view_when_featured_is_sole(self, yr, env, shop):
        side, sole = photo(sim.GREEN), photo(sim.GREY)
        shop.on(API, _R(200, data=product(["sole", "side"])))
        shop.image("sole", sole); shop.image("side", side)
        shop.side = {sole: 0.02, side: 0.97}
        assert yr.download_shopify_product(LINK, "f.jpg") is True
        assert "/side.webp" in shop.calls[-1]

    def test_product_unavailable(self, yr, env, shop):
        shop.on(API, _R(404))
        assert yr.download_shopify_product(LINK, "f.jpg") is False
        assert env.uploads == []

    def test_product_without_photos(self, yr, env, shop):
        shop.on(API, _R(200, data={"title": "x", "media": [], "images": []}))
        assert yr.download_shopify_product(LINK, "f.jpg") is False
        assert env.uploads == []

    def test_full_size_download_fails(self, yr, env, shop):
        side = photo(sim.GREEN)
        shop.on(API, _R(200, data=product(["side"])))
        shop.on(CDN + "side.webp", _R(200, side), _R(500))
        shop.side = {side: 0.99}
        assert yr.download_shopify_product(LINK, "f.jpg") is False
        assert env.uploads == []

    def test_uses_fresh_upload(self, yr, env, shop, monkeypatch):
        used = []
        monkeypatch.setattr(yr, "upload_drive", lambda p, f: used.append("in-place") or True)
        monkeypatch.setattr(yr, "upload_drive_fresh", lambda p, f: used.append("fresh") or True)
        side = photo(sim.GREEN)
        shop.on(API, _R(200, data=product(["side"])))
        shop.image("side", side)
        shop.side = {side: 0.99}
        assert yr.download_shopify_product(LINK, "f.jpg")
        assert used == ["fresh"]


class TestOgFallback:
    HTML = ('<html><head><meta property="og:image" content="http://dopekicksworld.com/cdn/shop/files/'
            '17354021-bl0000040-1_9_11zon.webp?v=17"></head></html>')

    def test_og_image_saved(self, yr, env, shop):
        shop.on(LINK, _R(200, text=self.HTML))
        shop.on("http://dopekicksworld.com/cdn/shop/files/", _R(200, photo(sim.GREEN)))
        assert yr.download_shopify_og_image(LINK, "f.jpg") is True
        assert shop.calls[-1].endswith(f"width={yr.SHOPIFY_IMAGE_WIDTH}")
        assert env.uploads[0][0] == "f.jpg"

    def test_page_rate_limited(self, yr, env, shop):
        shop.on(LINK, _R(429))
        assert yr.download_shopify_og_image(LINK, "f.jpg") is False
        assert env.uploads == []

    def test_no_og_image(self, yr, env, shop):
        shop.on(LINK, _R(200, text="<html><img src='https://cdn.shopify.com/a/sole.webp'></html>"))
        assert yr.download_shopify_og_image(LINK, "f.jpg") is False

    def test_og_download_fails(self, yr, env, shop):
        shop.on(LINK, _R(200, text=self.HTML))
        shop.on("http://dopekicksworld.com/cdn/shop/files/", _R(403))
        assert yr.download_shopify_og_image(LINK, "f.jpg") is False

    def test_exception(self, yr, env, shop):
        shop.on(LINK, RuntimeError("boom"))
        assert yr.download_shopify_og_image(LINK, "f.jpg") is False


# ---------------------------------------------------------------- process routing + cache
class TestProcess:
    @pytest.fixture
    def old(self, yr, monkeypatch):
        calls = []
        monkeypatch.setattr(yr, "_process_before_shopify_v72", lambda u, p="": calls.append(u) or "old")
        return calls

    def test_success_marks_policy_and_skips_old_flow(self, yr, env, drive, old, monkeypatch):
        got = []

        def fake(u, f):
            got.append(f)
            drive.by_name[f] = "id"
            return True
        monkeypatch.setattr(yr, "download_shopify_product", fake)
        assert yr.process(LINK) is True
        assert got == [f"{yr.md5_text(LINK)}.jpg"] and old == []
        assert yr._policy_done(LINK, yr.SHOPIFY_POLICY_TAG)

    def test_second_run_uses_cache(self, yr, env, drive, old, monkeypatch):
        got = []

        def fake(u, f):
            got.append(f)
            drive.by_name[f] = "id"
            return True
        monkeypatch.setattr(yr, "download_shopify_product", fake)
        yr.process(LINK)
        yr.process(LINK)
        assert len(got) == 1

    def test_wrong_photo_from_old_flow_is_rebuilt_once(self, yr, env, drive, old, monkeypatch):
        fname = f"{yr.md5_text(LINK)}.jpg"
        drive.by_name[fname] = "sole-photo-id"
        yr.remember_image_cache(LINK, fname)            # left by the old browser flow
        got = []
        monkeypatch.setattr(yr, "download_shopify_product", lambda u, f: got.append(f) or True)
        yr.process(LINK)
        yr.process(LINK)
        assert got == [fname]

    def test_cached_policy_but_file_gone_from_drive(self, yr, env, drive, old, monkeypatch):
        fname = f"{yr.md5_text(LINK)}.jpg"
        yr.remember_image_cache(LINK, fname)
        yr._mark_policy_done(LINK, yr.SHOPIFY_POLICY_TAG)
        got = []
        monkeypatch.setattr(yr, "download_shopify_product", lambda u, f: got.append(f) or True)
        yr.process(LINK)
        assert got == [fname]

    def test_json_fails_og_fallback(self, yr, env, drive, old, monkeypatch):
        monkeypatch.setattr(yr, "download_shopify_product", lambda u, f: False)
        monkeypatch.setattr(yr, "download_shopify_og_image", lambda u, f: True)
        assert yr.process(LINK) is True
        assert old == []
        assert yr._policy_done(LINK, yr.SHOPIFY_POLICY_TAG)

    def test_everything_fails_no_browser_fallback(self, yr, env, drive, old, monkeypatch):
        monkeypatch.setattr(yr, "download_shopify_product", lambda u, f: False)
        monkeypatch.setattr(yr, "download_shopify_og_image", lambda u, f: False)
        assert yr.process(LINK) is False
        assert old == []                                 # never the "biggest photo" browser flow
        assert not yr._policy_done(LINK, yr.SHOPIFY_POLICY_TAG)

    def test_exception_is_contained(self, yr, env, drive, old, monkeypatch):
        def boom(u, f):
            raise RuntimeError("x")
        monkeypatch.setattr(yr, "download_shopify_product", boom)
        assert yr.process(LINK) is False

    @pytest.mark.parametrize("url", [
        "https://dopekicksworld.com/product/aj-11-cool-grey-flint-shoes-sneakers-nk0004374/",
        "https://x.com/houseofheat/status/2119224861419811189",
        "https://acc.tangma2088.com/product/1.html",
        "https://example.yupoo.com/albums/1",
    ])
    def test_other_links_go_to_previous_chain(self, yr, env, old, url):
        assert yr.process(url) == "old"
        assert old == [url]

    def test_policy_tag_independent_from_group_tag(self, yr, env, drive, old, monkeypatch):
        fname = f"{yr.md5_text(LINK)}.jpg"
        drive.by_name[fname] = "id"
        yr.remember_image_cache(LINK, fname)
        yr._mark_group_policy_done(LINK)                # group tag must not count as Shopify done
        got = []
        monkeypatch.setattr(yr, "download_shopify_product", lambda u, f: got.append(f) or True)
        yr.process(LINK)
        assert got == [fname]


# ---------------------------------------------------------------- real photos + real AI
def _ai_ready(yr):
    try:
        return yr._ai_shoe_view is not None and yr._ai_shoe_view(fx("green_featured_side")) is not None
    except Exception:
        return False


@pytest.mark.ai
class TestRealAI:
    @pytest.fixture(autouse=True)
    def _need_ai(self, yr):
        if not _ai_ready(yr):
            pytest.skip("OpenCLIP not available")

    @pytest.mark.parametrize("name", ["aj5_featured_side", "green_featured_side", "black_featured_side",
                                      "aj5_side_lifestyle"])
    def test_side_views_accepted(self, yr, name):
        assert yr._ai_shoe_view(fx(name))["p_side"] >= yr.SHOPIFY_SIDE_MIN

    @pytest.mark.parametrize("name", ["green_sole", "black_sole", "green_hand_held", "black_back_heels"])
    def test_sole_heel_hand_rejected(self, yr, name):
        assert yr._ai_shoe_view(fx(name))["p_side"] < 0.3

    @pytest.mark.parametrize("name", ["aj5_sole_lifestyle", "aj5_back_heels"])
    def test_weak_views_lose_to_featured(self, yr, name):
        assert yr._ai_shoe_view(fx(name))["p_side"] < yr._ai_shoe_view(fx("aj5_featured_side"))["p_side"]

    @pytest.mark.parametrize("order,expected", [
        (["green_featured_side", "green_sole", "green_hand_held"], "green_featured_side"),
        (["green_sole", "green_hand_held", "green_featured_side"], "green_featured_side"),
        (["black_sole", "black_back_heels", "black_featured_side"], "black_featured_side"),
        (["aj5_sole_lifestyle", "aj5_featured_side"], "aj5_featured_side"),
    ])
    def test_end_to_end_real_photos(self, yr, env, shop, monkeypatch, order, expected):
        import ai_selector
        monkeypatch.setattr(yr, "_ai_shoe_view", ai_selector.classify_shoe_view)
        shop.on(API, _R(200, data=product(order)))
        for n in order:
            shop.image(n, fx(n))
        assert yr.download_shopify_product(LINK, "f.jpg") is True
        assert f"/{expected}.webp" in shop.calls[-1]


# ---------------------------------------------------------------- live (optional)
@pytest.mark.network
@pytest.mark.parametrize("handle", [
    "blcg-triple-s-clear-sole-neon-green-shoes-sneakers-bl0000040",
    "aj-5-phoenix-suns-shoes-sneakers-nk0005235",
])
def test_live_featured_photo(yr, env, handle, monkeypatch):
    """Real store + real CDN + real AI. Run with: python -m pytest -m network"""
    monkeypatch.setattr(yr.time, "sleep", _REAL_SLEEP)
    monkeypatch.setattr(yr, "SHOPIFY_ALLOW_VISIBLE_VERIFY", False)   # never pop a window during tests
    monkeypatch.setattr(yr, "_shopify_browser_until", {})
    monkeypatch.setattr(yr, "_shopify_blocked_until", {})
    url = f"https://dopekicksworld.com/products/{handle}"
    assert yr.download_shopify_product(url, "live.jpg") is True
    assert env.uploads and env.uploads[0][0] == "live.jpg"


@pytest.mark.network
def test_live_headless_chrome_reads_product_json(yr):
    """Real headless Chrome on the real store (the path used when the shop answers 429 to requests)."""
    handle = "aj-5-phoenix-suns-shoes-sneakers-nk0005235"
    prod, why = yr._shopify_browser_attempt(f"https://dopekicksworld.com/products/{handle}", handle, headless=True)
    assert why == "ok", why
    assert yr.shopify_image_urls(prod)[0].startswith("https://cdn.shopify.com/")
