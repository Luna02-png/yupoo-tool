"""Real tangma photos (tests/fixtures/real) with geometry and the real OpenCLIP model."""

import io

import pytest
from PIL import Image

import conftest
import sim
from conftest import real

COMPOSITES = ["composite_3color.jpg", "composite_touch_edge.jpg"]
SINGLES = ["single_yellow_front.jpg", "single_yellow_back.jpg", "single_grey_front.jpg",
           "single_grey_back.jpg", "single_navy.jpg", "single_black.jpg", "orig_374383_black_shorts.jpg"]
DETAILS = ["detail_logo_print.jpg", "detail_hang_tag.jpg", "detail_size_chart.jpg", "detail_zipper.jpg"]


def _ai_available(yr):
    return yr._ai_full_vs_detail is not None and conftest.REAL_GROUP_AI(real("single_black.jpg")) is not None


# ---------------------------------------------------------------- geometry only
class TestRealGeometry:
    @pytest.mark.parametrize("name", COMPOSITES)
    def test_composites(self, yr, name):
        assert yr.analyze_group_photo(real(name))["kind"] == "COMPOSITE"

    @pytest.mark.parametrize("name", SINGLES)
    def test_singles(self, yr, name):
        assert yr.analyze_group_photo(real(name))["kind"] == "SINGLE"

    @pytest.mark.parametrize("name", DETAILS)
    def test_details(self, yr, name):
        assert yr.analyze_group_photo(real(name))["kind"] == "DETAIL"

    def test_logo_patch_tile_needs_ai(self, yr):
        # The photo behind Drive file 20c8af...: geometry alone accepts it.
        assert yr.analyze_group_photo(real("orig_374383_logo_patch.jpg"))["kind"] == "SINGLE"

    def _reps(self, yr, names):
        items = [{"content": real(n), "analysis": yr.analyze_group_photo(real(n)), "order": i}
                 for i, n in enumerate(names)]
        return yr.group_single_photos_by_color(items)

    def test_front_back_merge(self, yr):
        assert len(self._reps(yr, ["single_yellow_front.jpg", "single_yellow_back.jpg"])) == 1
        assert len(self._reps(yr, ["single_grey_front.jpg", "single_grey_back.jpg"])) == 1

    def test_grey_navy_black_are_three_groups(self, yr):
        reps = self._reps(yr, ["single_grey_front.jpg", "single_grey_back.jpg",
                               "single_navy.jpg", "single_black.jpg"])
        assert [r["order"] for r in reps] == [0, 2, 3]


# ---------------------------------------------------------------- real OpenCLIP
@pytest.mark.ai
class TestRealAI:
    @pytest.fixture(autouse=True)
    def _need_ai(self, yr):
        if not _ai_available(yr):
            pytest.skip("OpenCLIP not available")

    @pytest.mark.parametrize("name", COMPOSITES + SINGLES)
    def test_products_score_high(self, yr, name):
        assert conftest.REAL_GROUP_AI(real(name))["p_full"] >= yr.GROUP_AI_MIN_FULL

    @pytest.mark.parametrize("name", DETAILS + ["orig_374383_logo_patch.jpg"])
    def test_closeups_score_low(self, yr, name):
        assert conftest.REAL_GROUP_AI(real(name))["p_full"] < yr.GROUP_AI_MIN_FULL

    def test_logo_patch_vetoed_by_classifier(self, yr, monkeypatch):
        monkeypatch.setattr(yr, "_group_ai", conftest.REAL_GROUP_AI)
        a = yr.classify_group_photo(real("orig_374383_logo_patch.jpg"))
        assert a["kind"] == "DETAIL" and a["reason"].startswith("ai_close_up")


# ---------------------------------------------------------------- end to end
PAGE = "https://tangma2088.com/product_374383_0.html?path=0_1580_57358_428880_374383"


@pytest.mark.ai
class TestEndToEndRealAI:
    """Real photos + real AI, served by the fake tangma server, uploaded to a fake Drive."""

    @pytest.fixture
    def run(self, yr, env, monkeypatch):
        if not _ai_available(yr):
            pytest.skip("OpenCLIP not available")
        monkeypatch.setattr(yr, "_group_ai", conftest.REAL_GROUP_AI)
        srv = sim.FakeTangmaServer()
        monkeypatch.setattr(yr, "_tangma_session", lambda: srv)
        monkeypatch.setattr(yr, "time", sim.FakeClock())

        def go(names):
            paths = [f"/upfile/product/202607/Amiri test ({i})_{i}.jpg" for i in range(1, len(names) + 1)]
            srv.page(PAGE, paths)
            for p, n in zip(paths, names):
                srv.image(p, real(n))
            result = yr.download_tangma_product(PAGE, "out.jpg")
            img = Image.open(io.BytesIO(env.uploads[-1][1])) if env.uploads else None
            return result, img
        return go

    def test_regression_374383_logo_patch_excluded(self, run):
        (ok, complete), img = run(["orig_374383_black_shorts.jpg", "orig_374383_black_shorts.jpg",
                                   "orig_374383_logo_patch.jpg", "detail_zipper.jpg",
                                   "detail_logo_print.jpg", "detail_hang_tag.jpg"])
        assert ok and complete
        w, h = img.size
        assert abs(w / h - 1) < 0.1          # one photo, not a 2-tile grid

    def test_grey_navy_black_grid(self, run):
        (ok, complete), img = run(["single_grey_front.jpg", "single_grey_back.jpg", "single_navy.jpg",
                                   "single_black.jpg", "detail_zipper.jpg", "detail_size_chart.jpg",
                                   "detail_hang_tag.jpg"])
        assert ok and complete
        w, h = img.size
        assert abs((w / h) / 3 - 1) < 0.05   # 3 x 1 grid

    def test_composite_page(self, run):
        (ok, complete), img = run(["composite_3color.jpg", "single_yellow_front.jpg", "single_yellow_back.jpg",
                                   "single_black.jpg", "detail_logo_print.jpg", "detail_size_chart.jpg"])
        assert ok and complete and img.size == (800, 800)
