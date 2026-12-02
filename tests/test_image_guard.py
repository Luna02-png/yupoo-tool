"""One rule for every generic flow: a logo / close-up is never uploaded; cached bad images are rebuilt once."""

import io
import threading
from pathlib import Path

import pytest
from PIL import Image

import conftest
import sim

FIX = Path(__file__).resolve().parent / "fixtures" / "meta"
SBD = "https://sneakerbardetroit.com/chevy-nike-book-2-light-chocolate-io9841-200/"


def fx(name):
    return (FIX / f"{name}.jpg").read_bytes()


def jpeg(color, size=(400, 300)):
    return sim.to_jpeg(Image.new("RGB", size, color))


GOOD = jpeg((30, 140, 60))
BAD = jpeg((200, 20, 20))


@pytest.fixture
def g(yr, env, monkeypatch):
    """Real guard; scripted AI (BAD -> close-up); records real Drive uploads."""
    import types
    ns = types.SimpleNamespace(real_uploads=[], fresh_deletes=[])

    def color_ai(content):
        """Survives re-encoding: a mostly red picture = close-up (BAD)."""
        if not env.ai_enabled:
            return None
        try:
            r, gg, b = Image.open(io.BytesIO(content)).convert("RGB").resize((1, 1)).getpixel((0, 0))
        except Exception:
            return None
        p = 0.03 if r > 150 and gg < 80 else 0.99
        return {"p_full": p, "top_prompt": "a close-up photo of a logo" if p < 0.5 else "a product photo"}
    monkeypatch.setattr(yr, "_group_ai", color_ai)

    def real_upload(path, filename):
        p = Path(path)
        ns.real_uploads.append((filename, p.read_bytes() if p.exists() else None))
        return True

    def real_fresh(path, filename):
        ns.fresh_deletes.append(filename)       # the real one deletes the old Drive file first
        return real_upload(path, filename)

    monkeypatch.setattr(yr, "_upload_drive_before_guard", real_upload)
    monkeypatch.setattr(yr, "_upload_drive_fresh_before_guard", real_fresh)
    monkeypatch.setattr(yr, "upload_drive", conftest.REAL_UPLOAD_DRIVE)
    monkeypatch.setattr(yr, "upload_drive_fresh", conftest.REAL_UPLOAD_DRIVE_FRESH)
    d = sim.FakeDrive()
    monkeypatch.setattr(yr, "get_drive", lambda: d)
    ns.drive = d
    return ns


def save(yr, content, name="f.jpg"):
    p = yr.TEMP_DIR / name
    p.write_bytes(content)
    return p


# ---------------------------------------------------------------- which links the rule covers
class TestScope:
    @pytest.mark.parametrize("url", [
        SBD,
        "https://hypebeast.com/2026/11/nike-caitlin-1",
        "https://sneakernews.com/2026/11/30/air-jordan-1/",
        "https://www.houseofheat.co/sneakers/x",
        "https://stockx.com/air-jordan-1",
        "https://dopekicksworld.com/product/aj-11-cool-grey/",        # old store pages
        "https://streetwearcrib.com/product/x/",
        "https://www.nike.com/t/air-max-1",
        "https://some-new-site.com/article/123",
    ])
    def test_generic_flows_are_guarded(self, yr, url):
        assert yr._image_guard_applies(url)

    @pytest.mark.parametrize("url", [
        "https://ggrrwf1.x.yupoo.com/albums/255993278?uid=1",          # own AI selector
        "https://acc.tangma2088.com/product/1.html",
        "https://x.com/houseofheat/status/2119224861419811189",
        "https://dopekicksworld.com/products/aj-5-phoenix-suns",
        "https://sneakernews.com/wp-content/uploads/2026/11/shoe.jpg",  # direct image link
        "https://cdn.x.com/a.png",
        "", None, "not a url",
    ])
    def test_dedicated_and_direct_untouched(self, yr, url):
        assert not yr._image_guard_applies(url)


# ---------------------------------------------------------------- the guard at upload
class TestUploadGuard:
    def test_bad_image_not_uploaded_when_active(self, yr, g):
        yr._IMG_GUARD.active = True
        try:
            assert yr.upload_drive(save(yr, BAD), "f.jpg") is False
            assert g.real_uploads == []
        finally:
            yr._IMG_GUARD.active = False

    def test_good_image_uploaded_when_active(self, yr, g):
        yr._IMG_GUARD.active = True
        try:
            assert yr.upload_drive(save(yr, GOOD), "f.jpg") is True
            assert g.real_uploads[0][0] == "f.jpg"
        finally:
            yr._IMG_GUARD.active = False

    def test_inactive_guard_uploads_anything(self, yr, g):
        """Dedicated flows (Yupoo grids, tangma composites...) are never second-guessed."""
        assert yr.upload_drive(save(yr, BAD), "f.jpg") is True

    def test_fresh_upload_checks_before_deleting_old_file(self, yr, g):
        yr._IMG_GUARD.active = True
        try:
            assert yr.upload_drive_fresh(save(yr, BAD), "f.jpg") is False
            assert g.fresh_deletes == []          # old Drive file kept
        finally:
            yr._IMG_GUARD.active = False

    def test_ai_unavailable_uploads(self, yr, g, env):
        env.ai_enabled = False
        yr._IMG_GUARD.active = True
        try:
            assert yr.upload_drive(save(yr, BAD), "f.jpg") is True
        finally:
            yr._IMG_GUARD.active = False

    def test_missing_file_passes_to_real_upload(self, yr, g):
        yr._IMG_GUARD.active = True
        try:
            assert yr.upload_drive(yr.TEMP_DIR / "nope.jpg", "f.jpg") is True
        finally:
            yr._IMG_GUARD.active = False

    def test_guard_is_per_thread(self, yr, g):
        yr._IMG_GUARD.active = True
        try:
            out = []
            t = threading.Thread(target=lambda: out.append(yr._image_guard_active()))
            t.start(); t.join()
            assert out == [False]
        finally:
            yr._IMG_GUARD.active = False


# ---------------------------------------------------------------- any candidate loop now skips bad images
class TestCandidateLoops:
    def _loop(self, yr, contents):
        """Shape of every old flow: for each candidate -> normalize+save -> upload_drive; stop on success."""
        for i, c in enumerate(contents):
            path = yr.TEMP_DIR / "x.jpg"
            if yr.normalize_and_save_img(c, path) and yr.upload_drive(path, "x.jpg"):
                return i
        return None

    def test_first_bad_second_good(self, yr, g, monkeypatch):
        monkeypatch.setattr(yr, "_process_before_meta_v74", lambda u, p="": self._loop(yr, [BAD, GOOD]) is not None)
        monkeypatch.setattr(yr, "_cached_image_verdict", lambda u: "none")
        assert yr.process(SBD) is True
        assert len(g.real_uploads) == 1
        im = Image.open(io.BytesIO(g.real_uploads[0][1])).convert("RGB")
        assert im.getpixel((10, 10))[1] > 100                       # green = GOOD

    def test_only_bad_candidates_fail(self, yr, g, monkeypatch):
        monkeypatch.setattr(yr, "_process_before_meta_v74", lambda u, p="": self._loop(yr, [BAD, BAD]) is not None)
        monkeypatch.setattr(yr, "_cached_image_verdict", lambda u: "none")
        assert yr.process(SBD) is False
        assert g.real_uploads == []

    def test_guard_off_after_process_even_on_error(self, yr, g, monkeypatch):
        def boom(u, p=""):
            raise RuntimeError("x")
        monkeypatch.setattr(yr, "_process_before_meta_v74", boom)
        monkeypatch.setattr(yr, "_cached_image_verdict", lambda u: "none")
        assert yr.process(SBD) is False
        assert yr._image_guard_active() is False

    @pytest.mark.parametrize("url", ["https://a.x.yupoo.com/albums/1", "https://x.com/a/status/2119224861419811189",
                                     "https://acc.tangma2088.com/product/1.html"])
    def test_dedicated_flows_run_without_guard(self, yr, g, monkeypatch, url):
        seen = []
        monkeypatch.setattr(yr, "_process_before_meta_v74", lambda u, p="": seen.append(yr._image_guard_active()) or True)
        assert yr.process(url) is True
        assert seen == [False]

    def test_guard_active_inside_generic_flow(self, yr, g, monkeypatch):
        seen = []
        monkeypatch.setattr(yr, "_process_before_meta_v74", lambda u, p="": seen.append(yr._image_guard_active()) or True)
        monkeypatch.setattr(yr, "_cached_image_verdict", lambda u: "none")
        yr.process(SBD)
        assert seen == [True]


# ---------------------------------------------------------------- cached images: keep good, rebuild bad, once
class TestCache:
    fname = None

    @pytest.fixture
    def cached(self, yr, g):
        fname = f"{yr.md5_text(SBD)}.jpg"
        g.drive.by_name[fname] = "old-id"
        return fname

    def test_good_cached_kept_without_download(self, yr, g, cached, monkeypatch):
        save(yr, GOOD, cached)
        yr.remember_image_cache(SBD, cached)
        called = []
        monkeypatch.setattr(yr, "_process_before_meta_v74", lambda u, p="": called.append(u) or True)
        assert yr.process(SBD) is True
        assert called == []
        assert yr._policy_done(SBD, yr.META_POLICY_TAG)

    def test_bad_cached_rebuilt_bypassing_cache(self, yr, g, cached, monkeypatch):
        save(yr, BAD, cached)
        yr.remember_image_cache(SBD, cached)
        seen = []

        def old_flow(u, p=""):
            seen.append(yr.check_drive_cached_image(u))      # old flow's first step
            return True
        monkeypatch.setattr(yr, "_process_before_meta_v74", old_flow)
        assert yr.process(SBD) is True
        assert seen == [False]                                # cache bypassed during rebuild
        assert g.drive.by_name[cached] == "old-id"            # old file not deleted beforehand
        assert yr.check_drive_cached_image(SBD) is True       # bypass ends afterwards
        assert yr._policy_done(SBD, yr.META_POLICY_TAG)

    def test_rebuild_only_once(self, yr, g, cached, monkeypatch):
        save(yr, BAD, cached)
        yr.remember_image_cache(SBD, cached)
        calls = []
        monkeypatch.setattr(yr, "_process_before_meta_v74", lambda u, p="": calls.append(u) or True)
        yr.process(SBD)
        yr.process(SBD)
        assert len(calls) == 2            # 1st = rebuild, 2nd = normal flow (its own cache hit)
        assert yr._policy_done(SBD, yr.META_POLICY_TAG)

    def test_failed_rebuild_retried_next_run(self, yr, g, cached, monkeypatch):
        save(yr, BAD, cached)
        yr.remember_image_cache(SBD, cached)
        monkeypatch.setattr(yr, "_process_before_meta_v74", lambda u, p="": False)
        assert yr.process(SBD) is False
        assert not yr._policy_done(SBD, yr.META_POLICY_TAG)

    def test_nothing_to_judge_runs_normal_flow(self, yr, g, monkeypatch):
        monkeypatch.setattr(yr, "_process_before_meta_v74", lambda u, p="": True)
        assert yr._cached_image_verdict(SBD) == "none"
        assert yr.process(SBD) is True

    def test_reads_cached_image_from_drive_when_not_local(self, yr, g, cached, monkeypatch):
        yr.remember_image_cache(SBD, cached)

        class Media:
            def execute(self):
                return BAD
        g.drive.get_media = lambda fileId=None, **kw: Media()
        assert yr._cached_image_bytes(SBD) == BAD
        assert yr._cached_image_verdict(SBD) == "bad"

    def test_drive_read_error_is_none(self, yr, g, cached, monkeypatch):
        yr.remember_image_cache(SBD, cached)
        monkeypatch.setattr(yr, "get_drive", lambda: (_ for _ in ()).throw(RuntimeError("token")))
        assert yr._cached_image_verdict(SBD) == "none"

    def test_ai_unavailable_keeps_cache(self, yr, g, env, cached, monkeypatch):
        env.ai_enabled = False
        save(yr, BAD, cached)
        yr.remember_image_cache(SBD, cached)
        monkeypatch.setattr(yr, "_process_before_meta_v74", lambda u, p="": pytest.fail("no rebuild"))
        assert yr.process(SBD) is True


# ---------------------------------------------------------------- per-function guards (also outside process)
class TestFunctionGuards:
    def test_sn_save_bytes_skips_close_up(self, yr, g, monkeypatch):
        monkeypatch.setattr(yr, "_sn_save_bytes_before_v75", lambda b, f, l: True)
        assert yr._sn_save_bytes(BAD, "f.jpg", "sn") is False
        assert yr._sn_save_bytes(GOOD, "f.jpg", "sn") is True

    def test_download_image_url_skips_close_up(self, yr, g, monkeypatch):
        monkeypatch.setattr(yr, "_fetch_candidate_image", lambda u, r: BAD if "bad" in u else GOOD)
        assert yr.download_image_url("https://a/bad.jpg", SBD, "f.jpg") is False
        assert yr.download_image_url("https://a/good.jpg", SBD, "f.jpg") is True

    def test_download_image_url_fetch_fail(self, yr, g, monkeypatch):
        monkeypatch.setattr(yr, "_fetch_candidate_image", lambda u, r: None)
        assert yr.download_image_url("https://a/x.jpg", SBD, "f.jpg") is False


# ---------------------------------------------------------------- real AI on the real SBD photos
@pytest.mark.ai
class TestRealAI:
    @pytest.fixture(autouse=True)
    def _need(self, yr, env, monkeypatch):
        if conftest.REAL_GROUP_AI(fx("sbd_side")) is None:
            pytest.skip("OpenCLIP not available")
        monkeypatch.setattr(yr, "_group_ai", conftest.REAL_GROUP_AI)

    def test_heel_close_up_rejected(self, yr):
        assert yr._meta_ai_rejects(fx("sbd_heel_closeup")) is not None

    @pytest.mark.parametrize("name", ["sbd_side", "sbd_three_quarter", "hypebeast_shoe"])
    def test_product_views_accepted(self, yr, name):
        assert yr._meta_ai_rejects(fx(name)) is None

    def test_guard_end_to_end_real_photos(self, yr, g, monkeypatch):
        monkeypatch.setattr(yr, "_group_ai", conftest.REAL_GROUP_AI)   # g installed a fake one
        order = [fx("sbd_heel_closeup"), fx("sbd_three_quarter")]
        monkeypatch.setattr(yr, "_process_before_meta_v74",
                            lambda u, p="": TestCandidateLoops()._loop(yr, order) == 1)
        monkeypatch.setattr(yr, "_cached_image_verdict", lambda u: "none")
        assert yr.process(SBD) is True
        assert len(g.real_uploads) == 1


# ---------------------------------------------------------------- live (optional)
@pytest.mark.network
def test_live_sbd_link(yr, env, monkeypatch):
    """Real page + real AI through the full process chain; Drive is faked."""
    monkeypatch.setattr(yr, "_group_ai", conftest.REAL_GROUP_AI)
    up = []
    monkeypatch.setattr(yr, "_upload_drive_before_guard", lambda p, f: up.append(Path(p).read_bytes()) or True)
    monkeypatch.setattr(yr, "upload_drive", conftest.REAL_UPLOAD_DRIVE)
    d = sim.FakeDrive()
    monkeypatch.setattr(yr, "get_drive", lambda: d)
    assert yr.process(SBD) is True
    assert up and yr._meta_ai_rejects(up[-1]) is None
