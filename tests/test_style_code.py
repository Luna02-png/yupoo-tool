"""Style-code rows (#IR2074-400) get their own colourway image; the Sheet can always find the file."""

import shutil

import pytest
from PIL import Image

import sim

BASE = "https://sneakerbardetroit.com/victor-solomon-nike-blue-trophies/"
AM90 = BASE + "#IR2074-400"
AF1 = BASE + "#IR2076-400"
UP = "https://sneakerbardetroit.com/wp-content/uploads/2026/10/"

PAGE_HTML = f"""
<meta property="og:image" content="{UP}victor-solomon-nike-blue-trophies-collection-release-date.jpg">
<img src="{UP}victor-solomon-nike-air-max-90-blue-trophies-ir2074-400-1-768x544.jpg">
<img src="{UP}victor-solomon-nike-air-max-90-blue-trophies-ir2074-400-2.jpg">
<img src="{UP}victor-solomon-nike-air-max-90-blue-trophies-ir2074-400.jpg">
<img src="{UP}victor-solomon-nike-air-force-1-low-blue-trophies-ir2076-400.jpg">
<img src="{UP}victor-solomon-nike-air-force-1-low-blue-trophies-ir2076-400-1068x802.jpg">
<img src="{UP}victor-solomon-nike-air-foamposite-one-blue-trophies-ir2077-400.jpg">
"""


@pytest.fixture
def job(yr):
    def set_(url):
        yr._IMG_GUARD.job_url = url
    yield set_
    yr._IMG_GUARD.job_url = None


# ---------------------------------------------------------------- style code parsing
class TestStyleCode:
    @pytest.mark.parametrize("url,code", [
        (AM90, "ir2074-400"),
        (AF1, "ir2076-400"),
        ("https://x.com/a#DD1391-100", "dd1391-100"),
        ("https://x.com/a#fq8080_133", "fq8080_133"),
        ("https://x.com/a/#CW2288111", "cw2288111"),
    ])
    def test_codes(self, yr, url, code):
        assert yr._style_code_from_url(url) == code

    @pytest.mark.parametrize("url", [
        BASE, "https://x.com/a#comments", "https://x.com/a#respond", "https://x.com/a#123456",
        "https://x.com/a#ab", "https://x.com/a#" + "a1" * 20, "https://x.com/a#size chart 2", "", None,
    ])
    def test_not_codes(self, yr, url):
        assert yr._style_code_from_url(url) == ""


# ---------------------------------------------------------------- cache keys
class TestCacheKey:
    def test_each_code_has_its_own_key(self, yr):
        keys = {yr.normalize_cache_url(u) for u in (BASE, AM90, AF1)}
        assert len(keys) == 3

    def test_case_insensitive_code(self, yr):
        assert yr.normalize_cache_url(BASE + "#ir2074-400") == yr.normalize_cache_url(AM90)

    def test_plain_links_unchanged(self, yr):
        assert yr.normalize_cache_url(BASE) == "https://sneakerbardetroit.com/victor-solomon-nike-blue-trophies"
        assert yr.normalize_cache_url(BASE + "#comments") == yr.normalize_cache_url(BASE)

    def test_cache_no_longer_shared(self, yr, env):
        yr.remember_image_cache(BASE, "collection.jpg")
        assert "collection.jpg" not in yr.get_cached_filenames_for_url(AM90)


# ---------------------------------------------------------------- candidate ranking
class TestRanking:
    def test_meta_candidates_prefer_code_original(self, yr, job):
        job(AM90)
        first = yr.extract_metadata_image_urls_from_html(PAGE_HTML, BASE)[0]["src"]
        assert first.endswith("ir2074-400.jpg")

    def test_other_code(self, yr, job):
        job(AF1)
        first = yr.extract_metadata_image_urls_from_html(PAGE_HTML, BASE)[0]["src"]
        assert first.endswith("ir2076-400.jpg")

    def test_no_code_keeps_og_first(self, yr, job):
        job(BASE)
        first = yr.extract_metadata_image_urls_from_html(PAGE_HTML, BASE)[0]
        assert first["source"] == "og:image"

    def test_unknown_code_keeps_normal_order(self, yr, job):
        job(BASE + "#ZZ9999-999")
        assert yr.extract_metadata_image_urls_from_html(PAGE_HTML, BASE)[0]["source"] == "og:image"

    def test_boost_order(self, yr, job):
        job(AM90)
        b = yr._style_code_boost
        main = b(UP + "victor-solomon-nike-air-max-90-blue-trophies-ir2074-400.jpg")
        alt = b(UP + "victor-solomon-nike-air-max-90-blue-trophies-ir2074-400-2.jpg")
        thumb = b(UP + "victor-solomon-nike-air-max-90-blue-trophies-ir2074-400-1-768x544.jpg")
        other = b(UP + "victor-solomon-nike-air-force-1-low-blue-trophies-ir2076-400.jpg")
        assert main > alt > thumb > other == 0

    def test_boost_ignores_query_and_folders(self, yr, job):
        job(AM90)
        assert yr._style_code_boost("https://cdn.x.com/ir2074-400/photo.jpg") == 0
        assert yr._style_code_boost(UP + "x-ir2074-400.jpg?v=2") > 0

    def test_browser_scores_boosted(self, yr, job, monkeypatch):
        monkeypatch.setattr(yr, "_score_browser_image_url_before_v76", lambda u, s, w, h: 1280.0)
        job(AM90)
        assert yr._score_browser_image_url(UP + "a-ir2074-400.jpg", "meta", 0, 0) > 6000
        assert yr._score_browser_image_url(UP + "b.jpg", "meta", 0, 0) == 1280.0

    def test_browser_rejects_stay_rejected(self, yr, job, monkeypatch):
        monkeypatch.setattr(yr, "_score_browser_image_url_before_v76", lambda u, s, w, h: -999999)
        job(AM90)
        assert yr._score_browser_image_url(UP + "a-ir2074-400.jpg", "meta", 0, 0) == -999999

    def test_process_sets_job_url_only_during_call(self, yr, env, monkeypatch):
        seen = []
        monkeypatch.setattr(yr, "_process_before_v76", lambda u, p="": seen.append(yr._IMG_GUARD.job_url) or False)
        yr.process(AM90)
        assert seen == [AM90]
        assert getattr(yr._IMG_GUARD, "job_url", None) is None

    def test_job_url_restored_after_error(self, yr, env, monkeypatch):
        def boom(u, p=""):
            raise RuntimeError("x")
        monkeypatch.setattr(yr, "_process_before_v76", boom)
        with pytest.raises(RuntimeError):
            yr.process(AM90)
        assert getattr(yr._IMG_GUARD, "job_url", None) is None


# ---------------------------------------------------------------- the Sheet can always find the file
class TestSheetFile:
    @pytest.fixture
    def drive(self, yr, env, monkeypatch):
        d = sim.FakeDrive()
        monkeypatch.setattr(yr, "get_drive", lambda: d)
        uploaded = []

        def up(path, name):
            d.by_name[name] = "up-" + name
            uploaded.append(name)
            return True
        monkeypatch.setattr(yr, "_upload_drive_before_guard", up)
        d.uploaded = uploaded
        return d

    def test_expected_name(self, yr):
        assert yr._expected_sheet_filename(AM90) == f"{yr.md5_text(AM90)}.jpg"
        assert yr._expected_sheet_filename("https://a.x.yupoo.com/albums/1") is None
        assert yr._expected_sheet_filename("") is None

    def test_already_there(self, yr, drive):
        drive.by_name[f"{yr.md5_text(BASE)}.jpg"] = "x"
        assert yr.ensure_sheet_file(BASE) is True
        assert drive.uploaded == [] and "copy" not in drive.ops()

    def test_copies_local_cached_file(self, yr, env, drive):
        # trailing-slash twin: same cache entry, different md5 name
        twin = BASE.rstrip("/")
        other = f"{yr.md5_text(BASE)}.jpg"
        (yr.TEMP_DIR / other).write_bytes(sim.product(sim.BLACK))
        drive.by_name[other] = "orig"
        yr.remember_image_cache(BASE, other)
        assert yr.ensure_sheet_file(twin) is True
        want = f"{yr.md5_text(twin)}.jpg"
        assert drive.uploaded == [want]
        assert (yr.TEMP_DIR / want).exists()
        assert want in yr.get_cached_filenames_for_url(twin)

    def test_copies_on_drive_when_not_local(self, yr, env, drive):
        twin = BASE.rstrip("/")
        other = f"{yr.md5_text(BASE)}.jpg"
        drive.by_name[other] = "orig"
        yr.remember_image_cache(BASE, other)
        assert yr.ensure_sheet_file(twin) is True
        assert ("copy", "orig", f"{yr.md5_text(twin)}.jpg") in drive.calls

    def test_nothing_to_copy(self, yr, env, drive, capsys):
        assert yr.ensure_sheet_file(AM90) is False
        assert "will not find this image" in capsys.readouterr().out

    def test_yupoo_skipped(self, yr, drive):
        assert yr.ensure_sheet_file("https://a.x.yupoo.com/albums/123") is True
        assert drive.calls == []

    def test_drive_error_contained(self, yr, env, monkeypatch):
        monkeypatch.setattr(yr, "get_drive", lambda: (_ for _ in ()).throw(RuntimeError("token")))
        assert yr.ensure_sheet_file(AM90) is False

    def test_process_ensures_after_success_only(self, yr, env, monkeypatch):
        calls = []
        monkeypatch.setattr(yr, "ensure_sheet_file", lambda u: calls.append(u) or True)
        monkeypatch.setattr(yr, "_process_before_v76", lambda u, p="": True)
        assert yr.process(AM90) is True
        monkeypatch.setattr(yr, "_process_before_v76", lambda u, p="": False)
        assert yr.process(AF1) is False
        assert calls == [AM90]

    def test_user_bug_rows_45_46(self, yr, env, drive, monkeypatch):
        """Row 44 cached -> rows 45/46 used to hit its cache and never got their own file."""
        fname44 = f"{yr.md5_text(BASE)}.jpg"
        drive.by_name[fname44] = "id44"
        yr.remember_image_cache(BASE, fname44)
        assert yr.check_drive_cached_image(AM90) is False        # no longer the article's cache
        downloads = []

        def fake_flow(u, p=""):
            name = f"{yr.md5_text(u)}.jpg"
            downloads.append(u)
            drive.by_name[name] = "new"
            yr.remember_image_cache(u, name)
            return True
        monkeypatch.setattr(yr, "_process_before_v76", fake_flow)
        for u in (AM90, AF1):
            assert yr.process(u) is True
            assert f"{yr.md5_text(u)}.jpg" in drive.by_name
        assert downloads == [AM90, AF1]


# ---------------------------------------------------------------- live (optional)
@pytest.mark.network
@pytest.mark.parametrize("url,code", [(AM90, "ir2074-400"), (AF1, "ir2076-400")])
def test_live_style_code_rows(yr, env, url, code, monkeypatch):
    import conftest
    monkeypatch.setattr(yr, "_group_ai", conftest.REAL_GROUP_AI)
    d = sim.FakeDrive()
    monkeypatch.setattr(yr, "get_drive", lambda: d)
    got = []

    def up(p, f):
        d.by_name[f] = "x"
        got.append(f)
        return True
    monkeypatch.setattr(yr, "_upload_drive_before_guard", up)
    monkeypatch.setattr(yr, "upload_drive", conftest.REAL_UPLOAD_DRIVE)
    assert yr.process(url) is True
    assert f"{yr.md5_text(url)}.jpg" in d.by_name
