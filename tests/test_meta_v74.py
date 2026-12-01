"""Article meta images (hypebeast): HTML-encoded og:image decoded, brand logos never saved."""

from pathlib import Path

import pytest
from PIL import Image

import conftest
import sim

FIX = Path(__file__).resolve().parent / "fixtures" / "meta"
PAGE = "https://hypebeast.com/2026/11/nike-caitlin-1-christmas-ja4289-300-official-look-release-info"
PAGE2 = "https://hypebeast.com/2026/11/social-status-air-jordan-1-low-og-sashiko-iu4982-600-first-look-release-info"
HEAD = (FIX / "hypebeast_head.html").read_text(encoding="utf-8")
OG = ("https://image-cdn.hypb.st/https%3A%2F%2Fhypebeast.com%2Fimage%2F2026%2F11%2F30%2F"
      "nike-caitlin-1-christmas-JA4289-300-official-look-release-info-tw.jpg?cbr=1&q=90&w=1200&h=630&fit=crop")
LOGO_URL = "https://i0.wp.com/s3.store.hypebeast.com/media/wiki/fixtures/brand/Nike.jpeg"


def fx(name):
    return (FIX / name).read_bytes()


class _R:
    def __init__(self, status=200, content=b"", ctype="image/jpeg", text="", url=PAGE):
        self.status_code, self.content, self.text, self.url = status, content, text, url
        self.headers = {"Content-Type": ctype}


class FakeWeb:
    def __init__(self):
        self.routes, self.calls = {}, []

    def on(self, prefix, resp):
        self.routes[prefix] = resp

    def get(self, url, headers=None, timeout=None, **kw):
        self.calls.append(url)
        best = max((p for p in self.routes if url.startswith(p)), key=len, default=None)
        if best is None:
            return _R(404, ctype="text/html")
        r = self.routes[best]
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def web(yr, env, monkeypatch):
    w = FakeWeb()
    monkeypatch.setattr(yr, "requests", w)
    w.on(PAGE, _R(200, ctype="text/html; charset=utf-8", text=HEAD))
    return w


def shoe():
    return fx("hypebeast_shoe.jpg")


def logo():
    return fx("brand_logo_nike.jpg")


# ---------------------------------------------------------------- URL decoding
class TestClean:
    @pytest.mark.parametrize("raw,clean", [
        ("https&#x3A;&#x2F;&#x2F;a.com&#x2F;x.jpg", "https://a.com/x.jpg"),
        ("https://a.com/x.jpg?a=1&amp;b=2", "https://a.com/x.jpg?a=1&b=2"),
        ("https&#x3A;&#x2F;&#x2F;cdn.com&#x2F;https&#x25;3A&#x25;2F&#x25;2Fh.com&#x2F;i.jpg",
         "https://cdn.com/https%3A%2F%2Fh.com/i.jpg"),
        ('"https:\\/\\/a.com\\/x.jpg"', "https://a.com/x.jpg"),
        ("  'https://a.com/x.jpg'  ", "https://a.com/x.jpg"),
        ("https://a.com/x.jpg?q=1&#38;w=2", "https://a.com/x.jpg?q=1&w=2"),
        ("", ""),
        (None, ""),
    ])
    def test_decode(self, yr, raw, clean):
        assert yr._clean_meta_image_url(raw) == clean

    def test_real_hypebeast_og_image_decoded_first(self, yr):
        cands = yr.extract_metadata_image_urls_from_html(HEAD, PAGE)
        assert cands[0]["src"] == OG
        assert cands[0]["source"] == "og:image"
        assert not any("&#x" in c["src"] for c in cands)

    def test_brand_logo_demoted_below_article_images(self, yr):
        cands = yr.extract_metadata_image_urls_from_html(HEAD, PAGE)
        order = [c["src"] for c in cands]
        logo_i = next(i for i, u in enumerate(order) if "fixtures/brand" in u)
        assert logo_i == len(order) - 1
        assert any("-001.jpg" in u for u in order[:logo_i])

    @pytest.mark.parametrize("path", ["/fixtures/brand/Adidas.jpeg", "/brand-logo/nb.png", "/logos/x.png",
                                      "/brand/nike-logo.png"])
    def test_logo_paths_penalised(self, yr, path):
        html = f'<img src="https://x.com/product-shoe.jpg"><img src="https://x.com{path}">'
        assert yr.extract_metadata_image_urls_from_html(html, "https://x.com/a")[0]["src"] == "https://x.com/product-shoe.jpg"

    def test_plain_pages_unchanged(self, yr):
        html = '<meta property="og:image" content="https://cdn.x.com/a.jpg">'
        assert yr.extract_metadata_image_urls_from_html(html, "https://x.com/a")[0]["src"] == "https://cdn.x.com/a.jpg"


# ---------------------------------------------------------------- download with AI veto
class TestDownload:
    def test_hypebeast_saves_og_product_photo(self, yr, env, web):
        web.on(OG, _R(200, shoe()))
        web.on(LOGO_URL, _R(200, logo(), "image/webp"))
        assert yr.download_metadata_image_from_html(PAGE, "a.jpg") is True
        assert web.calls[1] == OG                         # decoded og:image tried first
        assert [u[0] for u in env.uploads] == ["a.jpg"]

    def test_logo_rejected_by_ai_next_candidate_used(self, yr, env, web):
        web.on(OG, _R(200, logo()))                         # pretend og:image is a logo
        web.on("https://image-cdn.hypb.st/", _R(200, shoe()))
        env.ai_scores[logo()] = 0.01
        assert yr.download_metadata_image_from_html(PAGE, "a.jpg") is True
        assert env.uploads[0][1] != logo()
        assert any("-001.jpg" in c for c in web.calls)

    def test_only_logos_fails_instead_of_saving_logo(self, yr, env, web):
        web.on("https://", _R(200, logo()))
        web.on(PAGE, _R(200, ctype="text/html", text=HEAD))
        env.ai_scores[logo()] = 0.01
        assert yr.download_metadata_image_from_html(PAGE, "a.jpg") is False
        assert env.uploads == []

    def test_ai_unavailable_takes_first_good_image(self, yr, env, web):
        env.ai_enabled = False
        web.on(OG, _R(200, shoe()))
        assert yr.download_metadata_image_from_html(PAGE, "a.jpg") is True

    def test_broken_og_falls_through(self, yr, env, web):
        web.on(OG, _R(403, b"", "text/html"))
        web.on("https://image-cdn.hypb.st/https%3A%2F%2Fhypebeast.com%2Fimage%2F2026%2F11%2F30%2Fnike-caitlin-1-christmas-JA4289-300-official-look-release-info-001",
               _R(200, shoe()))
        web.on(LOGO_URL, _R(200, logo()))
        env.ai_scores[logo()] = 0.01
        assert yr.download_metadata_image_from_html(PAGE, "a.jpg") is True
        assert env.uploads[0][1] != logo()

    def test_html_instead_of_image_skipped(self, yr, env, web):
        web.on(OG, _R(200, b"<html>", "text/html"))
        web.on("https://image-cdn.hypb.st/", _R(200, shoe()))
        assert yr.download_metadata_image_from_html(PAGE, "a.jpg") is True

    def test_corrupt_bytes_skipped(self, yr, env, web):
        web.on(OG, _R(200, b"not an image"))
        web.on("https://image-cdn.hypb.st/", _R(200, shoe()))
        assert yr.download_metadata_image_from_html(PAGE, "a.jpg") is True

    def test_network_error_on_candidate_skipped(self, yr, env, web):
        web.on(OG, ConnectionError("reset"))
        web.on("https://image-cdn.hypb.st/", _R(200, shoe()))
        assert yr.download_metadata_image_from_html(PAGE, "a.jpg") is True

    def test_avif_image_accepted(self, yr, env, web):
        from PIL import features
        if not features.check("avif"):
            pytest.skip("Pillow without AVIF")
        import io
        buf = io.BytesIO()
        Image.open(io.BytesIO(shoe())).save(buf, "AVIF")
        web.on(OG, _R(200, buf.getvalue(), "image/avif"))
        assert yr.download_metadata_image_from_html(PAGE, "a.jpg") is True
        assert Image.open(io.BytesIO(env.uploads[0][1])).format == "JPEG"

    @pytest.mark.parametrize("resp", [_R(404, ctype="text/html"), _R(200, ctype="application/json", text="{}")])
    def test_page_not_html(self, yr, env, web, resp):
        web.on(PAGE, resp)
        assert yr.download_metadata_image_from_html(PAGE, "a.jpg") is False

    def test_page_request_error(self, yr, env, web):
        web.on(PAGE, ConnectionError("x"))
        assert yr.download_metadata_image_from_html(PAGE, "a.jpg") is False

    def test_upload_failure(self, yr, env, web, monkeypatch):
        web.on(OG, _R(200, shoe()))
        monkeypatch.setattr(yr, "upload_drive", lambda p, f: False)
        assert yr.download_metadata_image_from_html(PAGE, "a.jpg") is False


# ---------------------------------------------------------------- process: rebuild cached logos once
class TestProcess:
    @pytest.fixture
    def drive(self, yr, monkeypatch):
        d = sim.FakeDrive()
        monkeypatch.setattr(yr, "get_drive", lambda: d)
        return d

    @pytest.fixture
    def old(self, yr, monkeypatch):
        calls = []
        monkeypatch.setattr(yr, "_process_before_meta_v74", lambda u, p="": calls.append(u) or "old")
        return calls

    def test_cached_logo_rebuilt_once(self, yr, env, drive, old, monkeypatch):
        fname = f"{yr.md5_text(PAGE)}.jpg"
        drive.by_name[fname] = "logo"
        yr.remember_image_cache(PAGE, fname)                      # left by the old flow
        got = []
        monkeypatch.setattr(yr, "download_metadata_image_from_html", lambda u, f: got.append(f) or True)
        assert yr.process(PAGE) is True
        assert got == [fname] and old == []
        assert yr._policy_done(PAGE, yr.META_POLICY_TAG)
        assert yr.process(PAGE) == "old"                          # next runs: normal (cached) flow
        assert got == [fname]

    def test_rebuild_failure_falls_back_to_old_flow(self, yr, env, drive, old, monkeypatch):
        monkeypatch.setattr(yr, "download_metadata_image_from_html", lambda u, f: False)
        assert yr.process(PAGE) == "old"
        assert not yr._policy_done(PAGE, yr.META_POLICY_TAG)

    @pytest.mark.parametrize("url", [PAGE2, "https://www.hypebeast.com/2026/11/x", "https://hypebeast.com/kr/x"])
    def test_hypebeast_hosts(self, yr, url):
        assert yr._meta_rebuild_host(url)

    @pytest.mark.parametrize("url", ["https://sneakernews.com/a", "https://nothypebeast.com/a",
                                     "https://hypebeast.com.evil.io/a", "", None])
    def test_other_hosts_untouched(self, yr, env, old, url, monkeypatch):
        monkeypatch.setattr(yr, "download_metadata_image_from_html",
                            lambda u, f: pytest.fail("must not rebuild"))
        assert not yr._meta_rebuild_host(url)
        if url:
            assert yr.process(url) == "old"

    def test_exception_contained(self, yr, env, drive, old, monkeypatch):
        def boom(u, f):
            raise RuntimeError("x")
        monkeypatch.setattr(yr, "download_metadata_image_from_html", boom)
        assert yr.process(PAGE) is False


# ---------------------------------------------------------------- real AI on the real images
@pytest.mark.ai
class TestRealAI:
    @pytest.fixture(autouse=True)
    def _need(self, yr, env, monkeypatch):
        if conftest.REAL_GROUP_AI(shoe()) is None:
            pytest.skip("OpenCLIP not available")
        monkeypatch.setattr(yr, "_group_ai", conftest.REAL_GROUP_AI)

    def test_brand_logo_rejected(self, yr):
        r = yr._meta_ai_rejects(logo())
        assert r is not None and "logo" in r["top_prompt"]

    def test_shoe_accepted(self, yr):
        assert yr._meta_ai_rejects(shoe()) is None

    def test_end_to_end_logo_first(self, yr, env, web):
        web.on(OG, _R(200, logo()))
        web.on("https://image-cdn.hypb.st/", _R(200, shoe()))
        assert yr.download_metadata_image_from_html(PAGE, "a.jpg") is True
        assert any("-001.jpg" in c for c in web.calls)


# ---------------------------------------------------------------- live (optional)
@pytest.mark.network
@pytest.mark.parametrize("url", [PAGE, PAGE2])
def test_live_hypebeast(yr, env, url, monkeypatch):
    monkeypatch.setattr(yr, "_group_ai", conftest.REAL_GROUP_AI)
    assert yr.download_metadata_image_from_html(url, "live.jpg") is True
    assert yr._meta_ai_rejects(env.uploads[0][1]) is None
