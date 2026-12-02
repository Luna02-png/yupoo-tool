"""X / Twitter post handler: photos of the post instead of the account avatar (og:image)."""

import io
import json
from pathlib import Path

import pytest
from PIL import Image

import sim

FIX = Path(__file__).resolve().parent / "fixtures" / "x"
USER_LINK = "https://x.com/houseofheat/status/2119224861419811189?a=5X1BprJIfCiSDgoiWww&s=20"
TWEET = json.loads((FIX / "tweet_2119224861419811189.json").read_text(encoding="utf-8"))


def tall_photo(color):
    """1280x1600 like the real post photos."""
    return sim.to_jpeg(Image.new("RGB", (1280, 1600), color))


class _R:
    def __init__(self, status=200, content=b"", data=None):
        self.status_code = status
        self.content = content
        self._data = data

    def json(self):
        return self._data


class FakeX:
    """Replaces yupoo_runner._x_http_get. routes: url-prefix -> list of behaviours."""

    def __init__(self):
        self.routes = {}
        self.calls = []

    def on(self, prefix, *behaviours):
        self.routes[prefix] = list(behaviours)

    def __call__(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        for prefix, seq in self.routes.items():
            if url.startswith(prefix):
                b = seq.pop(0) if len(seq) > 1 else seq[0]
                if isinstance(b, Exception):
                    raise b
                return b
        return _R(404)


@pytest.fixture
def x(yr, env, monkeypatch):
    f = FakeX()
    monkeypatch.setattr(yr, "_x_http_get", f)
    monkeypatch.setattr(yr, "time", sim.FakeClock())
    return f


def api_ok(data):
    return _R(200, data=data)


def tweet_with(*media_urls, kind="photo"):
    return {"id_str": "1", "mediaDetails": [{"type": kind, "media_url_https": u} for u in media_urls]}


# ---------------------------------------------------------------- URL parsing
class TestStatusId:
    @pytest.mark.parametrize("url,tid", [
        (USER_LINK, "2119224861419811189"),
        ("https://twitter.com/houseofheat/status/2119224861419811189", "2119224861419811189"),
        ("https://mobile.twitter.com/a/status/1585341984679469056/photo/1", "1585341984679469056"),
        ("https://www.x.com/a/status/1585341984679469056?s=20", "1585341984679469056"),
        ("https://x.com/i/web/status/1585341984679469056", "1585341984679469056"),
        ("https://twitter.com/a/statuses/1585341984679469056", "1585341984679469056"),
        ("http://X.COM/a/status/1585341984679469056", "1585341984679469056"),
    ])
    def test_status_links(self, yr, url, tid):
        assert yr._x_status_id(url) == tid and yr.is_x_status_url(url)

    @pytest.mark.parametrize("url", [
        "https://x.com/houseofheat",                         # profile, no post
        "https://x.com/search?q=jordan",
        "https://max.com/a/status/1585341984679469056",      # host merely ends with 'x.com'
        "https://xtwitter.com/a/status/1585341984679469056",
        "https://houseofheat.co/news/jordan-11",
        "https://x.com/a/status/abc",
        "", "not a url",
    ])
    def test_not_status_links(self, yr, url):
        assert yr.is_x_status_url(url) is False


class TestToken:
    def test_matches_javascript_for_407_ids(self, yr):
        # reference generated with node: ((id/1e15)*Math.PI).toString(36).replace(/(0+|\.)/g,'')
        rows = [(l.split() + [""])[:2] for l in (FIX / "js_tokens.txt").read_text(encoding="utf-8").splitlines() if l.strip()]
        assert len(rows) == 407
        bad = [(i, js) for i, js in rows if yr._x_syndication_token(i) != js]
        assert bad == []

    def test_user_link_token(self, yr):
        assert yr._x_syndication_token("2119224861419811189") == "54xqoo1c7j7"


# ---------------------------------------------------------------- media extraction
class TestMediaUrls:
    def test_real_post_has_two_photos(self, yr):
        assert yr._x_media_urls_from_tweet(TWEET) == [
            "https://pbs.twimg.com/media/HWj_wWEWAAAc8ds.jpg",
            "https://pbs.twimg.com/media/HWj_xVuXwAAzO2u.jpg",
        ]

    def test_video_uses_poster(self, yr):
        assert yr._x_media_urls_from_tweet(tweet_with("https://pbs.twimg.com/ext_tw_video_thumb/1/pu/img/a.jpg",
                                                      kind="video")) == ["https://pbs.twimg.com/ext_tw_video_thumb/1/pu/img/a.jpg"]

    def test_gif_uses_poster(self, yr):
        assert len(yr._x_media_urls_from_tweet(tweet_with("https://pbs.twimg.com/tweet_video_thumb/a.jpg",
                                                          kind="animated_gif"))) == 1

    def test_photos_field_fallback(self, yr):
        assert yr._x_media_urls_from_tweet({"photos": [{"url": "https://pbs.twimg.com/media/A.jpg"}]}) == \
            ["https://pbs.twimg.com/media/A.jpg"]

    def test_video_field_poster_fallback(self, yr):
        assert yr._x_media_urls_from_tweet({"video": {"poster": "https://pbs.twimg.com/p.jpg"}}) == ["https://pbs.twimg.com/p.jpg"]

    def test_quoted_post_fallback(self, yr):
        data = {"text": "look", "quoted_tweet": tweet_with("https://pbs.twimg.com/media/Q.jpg")}
        assert yr._x_media_urls_from_tweet(data) == ["https://pbs.twimg.com/media/Q.jpg"]

    def test_own_photos_win_over_quoted(self, yr):
        data = tweet_with("https://pbs.twimg.com/media/OWN.jpg")
        data["quoted_tweet"] = tweet_with("https://pbs.twimg.com/media/Q.jpg")
        assert yr._x_media_urls_from_tweet(data) == ["https://pbs.twimg.com/media/OWN.jpg"]

    def test_link_card_fallback(self, yr):
        data = {"card": {"binding_values": {"thumbnail_image_large": {"image_value": {"url": "https://pbs.twimg.com/card_img/1/a"}}}}}
        assert yr._x_media_urls_from_tweet(data) == ["https://pbs.twimg.com/card_img/1/a"]

    def test_avatar_never_returned(self, yr):
        data = tweet_with("https://pbs.twimg.com/profile_images/1/logo_400x400.jpg")
        assert yr._x_media_urls_from_tweet(data) == []

    def test_text_only_post(self, yr):
        assert yr._x_media_urls_from_tweet({"text": "hi", "user": {"profile_image_url_https": "x"}}) == []

    def test_dedupe_and_cap(self, yr):
        urls = [f"https://pbs.twimg.com/media/{i}.jpg" for i in range(12)] + ["https://pbs.twimg.com/media/0.jpg"]
        assert len(yr._x_media_urls_from_tweet(tweet_with(*urls))) == yr.X_MAX_PHOTOS

    def test_ignores_unknown_media_types(self, yr):
        assert yr._x_media_urls_from_tweet(tweet_with("https://pbs.twimg.com/media/A.jpg", kind="audio")) == []

    @pytest.mark.parametrize("u,expected", [
        ("https://pbs.twimg.com/media/A.jpg", "https://pbs.twimg.com/media/A.jpg?name=large"),
        ("https://pbs.twimg.com/media/A?format=jpg", "https://pbs.twimg.com/media/A?format=jpg&name=large"),
        ("https://pbs.twimg.com/media/A.jpg?name=small", "https://pbs.twimg.com/media/A.jpg?name=small"),
        ("https://pbs.twimg.com/card_img/1/a", "https://pbs.twimg.com/card_img/1/a"),
    ])
    def test_large_variant(self, yr, u, expected):
        assert yr._x_large(u) == expected


# ---------------------------------------------------------------- fetching
class TestFetchPhotos:
    def test_ok(self, yr, x):
        x.on(yr.X_SYNDICATION_URL, api_ok(TWEET))
        x.on("https://pbs.twimg.com/media/", _R(200, tall_photo(sim.BLACK)))
        contents, total = yr.fetch_x_post_photos(USER_LINK)
        assert total == 2 and len(contents) == 2
        api = [p for u, p in x.calls if u == yr.X_SYNDICATION_URL][0]
        assert api == {"id": "2119224861419811189", "token": "54xqoo1c7j7", "lang": "en"}
        assert all("name=large" in u for u, _ in x.calls if "pbs.twimg.com" in u)

    def test_api_retried_on_error(self, yr, x):
        x.on(yr.X_SYNDICATION_URL, _R(503), RuntimeError("reset"), api_ok(TWEET))
        x.on("https://pbs.twimg.com/media/", _R(200, tall_photo(sim.BLACK)))
        contents, total = yr.fetch_x_post_photos(USER_LINK)
        assert len(contents) == 2
        assert sum(1 for u, _ in x.calls if u == yr.X_SYNDICATION_URL) == 3

    def test_api_404_deleted_post_not_retried(self, yr, x):
        x.on(yr.X_SYNDICATION_URL, _R(404))
        assert yr.fetch_x_post_photos(USER_LINK) == ([], 0)
        assert sum(1 for u, _ in x.calls if u == yr.X_SYNDICATION_URL) == 1

    def test_api_down(self, yr, x):
        x.on(yr.X_SYNDICATION_URL, RuntimeError("timeout"))
        assert yr.fetch_x_post_photos(USER_LINK) == ([], 0)
        assert sum(1 for u, _ in x.calls if u == yr.X_SYNDICATION_URL) == 3

    def test_large_missing_falls_back_to_original(self, yr, x):
        x.on(yr.X_SYNDICATION_URL, api_ok(tweet_with("https://pbs.twimg.com/media/A.jpg")))
        x.on("https://pbs.twimg.com/media/A.jpg?name=large", _R(404))
        x.on("https://pbs.twimg.com/media/A.jpg", _R(200, tall_photo(sim.RED)))
        contents, total = yr.fetch_x_post_photos(USER_LINK)
        assert (len(contents), total) == (1, 1)

    def test_broken_photo_skipped(self, yr, x):
        x.on(yr.X_SYNDICATION_URL, api_ok(tweet_with("https://pbs.twimg.com/media/A.jpg", "https://pbs.twimg.com/media/B.jpg")))
        x.on("https://pbs.twimg.com/media/A", _R(200, b"<html>"))
        x.on("https://pbs.twimg.com/media/B", _R(200, tall_photo(sim.RED)))
        contents, total = yr.fetch_x_post_photos(USER_LINK)
        assert (len(contents), total) == (1, 2)

    def test_not_a_status_link(self, yr, x):
        assert yr.fetch_x_post_photos("https://x.com/houseofheat") == ([], 0)
        assert x.calls == []


# ---------------------------------------------------------------- layout
def _layout(yr, env, sizes):
    contents = [sim.to_jpeg(Image.new("RGB", s, c)) for s, c in zip(sizes, [sim.RED, sim.GREEN, sim.BLUE, sim.BLACK,
                                                                           sim.YELLOW, sim.PINK, sim.BROWN, sim.ORANGE, sim.PURPLE])]
    out = env.tmp / "layout.jpg"
    ok = yr.compose_photo_layout(contents, out)
    return ok, (Image.open(out) if ok else None)


class TestPhotoLayout:
    def test_single_photo_kept_as_is(self, yr, env):
        ok, img = _layout(yr, env, [(1280, 1600)])
        assert ok and abs(img.width / img.height - 0.8) < 0.01

    def test_two_tall_photos_side_by_side_like_x(self, yr, env):
        ok, img = _layout(yr, env, [(1280, 1600), (1280, 1600)])
        assert ok and abs(img.width / img.height - 1.6) < 0.03
        r, g, b = img.getpixel((img.width // 4, img.height // 2))
        assert r > 150 and r > 3 * g                                             # red left
        r, g, b = img.getpixel((3 * img.width // 4, img.height // 2))
        assert g > 100 and g > 2 * r                                             # green right

    def test_three_in_one_row(self, yr, env):
        ok, img = _layout(yr, env, [(1000, 1000)] * 3)
        assert ok and abs(img.width / img.height - 3.0) < 0.06

    def test_four_as_2x2(self, yr, env):
        ok, img = _layout(yr, env, [(1000, 1000)] * 4)
        assert ok and abs(img.width / img.height - 1.0) < 0.03
        assert img.getpixel((3 * img.width // 4, 3 * img.height // 4))[0] < 60  # 4th = black, bottom right

    def test_mixed_aspect_rows_aligned(self, yr, env):
        ok, img = _layout(yr, env, [(1600, 900), (900, 1600), (1000, 1000), (1000, 1000)])
        assert ok and max(img.size) <= yr.MAX_EDGE

    def test_nine_and_more(self, yr, env):
        ok, img = _layout(yr, env, [(1000, 1000)] * 9)
        assert ok and abs(img.width / img.height - 1.0) < 0.03

    def test_sheets_limits(self, yr, env):
        ok, img = _layout(yr, env, [(4000, 3000)] * 4)
        assert ok and max(img.size) <= yr.MAX_EDGE and img.width * img.height <= yr.BLOB_MAX_PIXELS

    def test_empty_and_junk(self, yr, env):
        assert yr.compose_photo_layout([], env.tmp / "a.jpg") is False
        assert yr.compose_photo_layout([b"junk"], env.tmp / "b.jpg") is False


# ---------------------------------------------------------------- end to end + routing
class TestDownloadAndProcess:
    @pytest.fixture
    def drive(self, yr, env, monkeypatch):
        d = sim.FakeDrive()
        monkeypatch.setattr(yr, "get_drive", lambda: d)
        return d

    def test_user_link_gives_post_photos_not_logo(self, yr, env, x):
        x.on(yr.X_SYNDICATION_URL, api_ok(TWEET))
        x.on("https://pbs.twimg.com/media/HWj_wWEW", _R(200, tall_photo(sim.BLACK)))
        x.on("https://pbs.twimg.com/media/HWj_xVuX", _R(200, tall_photo(sim.GREY)))
        assert yr.download_x_post(USER_LINK, "x.jpg") == (True, True)
        img = Image.open(io.BytesIO(env.uploads[0][1]))
        assert abs(img.width / img.height - 1.6) < 0.03

    def test_partial_photos_marked_incomplete(self, yr, env, x):
        x.on(yr.X_SYNDICATION_URL, api_ok(TWEET))
        x.on("https://pbs.twimg.com/media/HWj_wWEW", _R(200, tall_photo(sim.BLACK)))
        x.on("https://pbs.twimg.com/media/HWj_xVuX", RuntimeError("timeout"))
        assert yr.download_x_post(USER_LINK, "x.jpg") == (True, False)

    def test_no_photos(self, yr, env, x):
        x.on(yr.X_SYNDICATION_URL, api_ok({"text": "text only"}))
        assert yr.download_x_post(USER_LINK, "x.jpg") == (False, False)
        assert env.uploads == []

    def test_process_routes_x_and_never_uses_old_flow(self, yr, env, x, drive, monkeypatch):
        old = []
        monkeypatch.setattr(yr, "_process_before_group_v70", lambda u, p="": old.append(u) or True)
        x.on(yr.X_SYNDICATION_URL, _R(404))
        assert yr.process(USER_LINK) is False          # fail loudly instead of saving the logo
        assert old == []

    def test_process_success_and_cache(self, yr, env, x, drive, monkeypatch):
        calls = []
        monkeypatch.setattr(yr, "download_x_post",
                            lambda u, f: (calls.append(f), drive.by_name.__setitem__(f, "id"), (True, True))[2])
        assert yr.process(USER_LINK) is True
        assert calls == [f"{yr.md5_text(USER_LINK)}.jpg"]
        assert yr.process(USER_LINK) is True and len(calls) == 1          # cached

    def test_old_logo_in_cache_is_rebuilt(self, yr, env, x, drive, monkeypatch):
        fname = f"{yr.md5_text(USER_LINK)}.jpg"
        drive.by_name[fname] = "logo-id"
        yr.remember_image_cache(USER_LINK, fname)       # left by the old og:image flow
        calls = []
        monkeypatch.setattr(yr, "download_x_post", lambda u, f: (calls.append(f), (True, True))[1])
        yr.process(USER_LINK)
        assert calls == [fname]

    def test_incomplete_is_retried_next_run(self, yr, env, x, drive, monkeypatch):
        results = [(True, False), (True, True)]
        calls = []

        def fake(u, f):
            calls.append(f)
            drive.by_name[f] = "id"
            return results.pop(0)
        monkeypatch.setattr(yr, "download_x_post", fake)
        yr.process(USER_LINK)
        yr.process(USER_LINK)
        yr.process(USER_LINK)
        assert len(calls) == 2

    def test_non_x_links_untouched(self, yr, env, monkeypatch):
        seen = []
        monkeypatch.setattr(yr, "_process_before_group_v70", lambda u, p="": seen.append(u) or "old")
        assert yr.process("https://houseofheat.co/news/x") == "old"
        assert yr.process("https://max.com/a/status/1585341984679469056") == "old"


# ---------------------------------------------------------------- live (optional)
@pytest.mark.network
def test_live_user_link(yr, env):
    """Real X embed API + real photos. Run with: python -m pytest -m network"""
    ok, complete = yr.download_x_post(USER_LINK, "live.jpg")
    assert ok and complete
    img = Image.open(io.BytesIO(env.uploads[0][1]))
    assert abs(img.width / img.height - 1.6) < 0.05
