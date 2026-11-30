"""Unit tests: photo classification, AI veto, colour grouping, grid composition."""

import io

import pytest
from PIL import Image

import sim


def kind(yr, content):
    return yr.analyze_group_photo(content)["kind"]


# ------------------------------------------------------------------ geometry
class TestAnalyzeGroupPhoto:
    def test_composite_three_colours(self, yr):
        a = yr.analyze_group_photo(sim.composite())
        assert a["kind"] == "COMPOSITE"
        assert a["n_colors"] >= 3

    def test_composite_touching_left_right_edges(self, yr):
        # items lined up edge to edge (real tangma case tm2) must still be composite
        assert kind(yr, sim.composite(touch_edges=True)) == "COMPOSITE"

    def test_composite_four_colours(self, yr):
        assert kind(yr, sim.composite((sim.WHITE, sim.YELLOW, sim.BLACK, sim.RED))) == "COMPOSITE"

    @pytest.mark.parametrize("color", [sim.WHITE, sim.YELLOW, sim.BLACK, sim.NAVY, sim.GREY, sim.RED])
    def test_single_product_each_colour(self, yr, color):
        assert kind(yr, sim.product(color)) == "SINGLE"

    def test_single_on_white_background(self, yr):
        assert kind(yr, sim.product(sim.BLACK, bg=sim.BG_WHITE)) == "SINGLE"

    def test_single_non_square_photo(self, yr):
        assert kind(yr, sim.product(sim.BLACK, size=(800, 533))) == "SINGLE"

    def test_two_tone_garment_is_not_composite(self, yr):
        assert kind(yr, sim.two_tone_product(sim.BLACK, sim.WHITE)) == "SINGLE"

    def test_single_with_small_logo_print_stays_single_colour(self, yr):
        a = yr.analyze_group_photo(sim.product(sim.BLACK, logo=sim.WHITE))
        assert a["kind"] == "SINGLE" and a["n_colors"] == 1

    def test_closeup_fabric_is_detail(self, yr):
        assert kind(yr, sim.closeup_fabric()) == "DETAIL"

    def test_size_chart_is_detail(self, yr):
        assert kind(yr, sim.size_chart()) == "DETAIL"

    def test_hang_tag_full_height_is_detail(self, yr):
        assert kind(yr, sim.hang_tag()) == "DETAIL"

    def test_lifestyle_hanger_cut_by_edges_is_detail_geometrically(self, yr):
        a = yr.analyze_group_photo(sim.lifestyle_hanger())
        assert a["kind"] == "DETAIL"
        assert a.get("main_lab") is not None  # still usable for AI rescue

    def test_empty_background(self, yr):
        a = yr.analyze_group_photo(sim.empty())
        assert a["kind"] == "DETAIL" and a["reason"] == "empty"

    def test_too_small(self, yr):
        a = yr.analyze_group_photo(sim.tiny())
        assert a["kind"] == "DETAIL" and a["reason"] == "too_small"

    def test_invalid_bytes(self, yr):
        a = yr.analyze_group_photo(b"<html>not an image</html>")
        assert a["kind"] == "DETAIL" and a["reason"].startswith("error")

    def test_logo_patch_on_white_fools_geometry(self, yr):
        # Documents the known limit of geometry; the AI veto below must catch it.
        assert kind(yr, sim.logo_patch_on_white()) == "SINGLE"

    def test_crop_box_inside_image(self, yr):
        a = yr.analyze_group_photo(sim.product(sim.BLACK))
        x0, y0, x1, y1 = a["crop"]
        assert 0 <= x0 < x1 <= 800 and 0 <= y0 < y1 <= 800


# ------------------------------------------------------------------ AI layer
class TestClassifyWithAI:
    def test_ai_vetoes_logo_patch(self, yr, env):
        c = sim.logo_patch_on_white()
        env.ai_scores[c] = 0.10
        a = yr.classify_group_photo(c)
        assert a["kind"] == "DETAIL" and a["reason"].startswith("ai_close_up")

    def test_ai_vetoes_composite_too(self, yr, env):
        c = sim.composite()
        env.ai_scores[c] = 0.2
        assert yr.classify_group_photo(c)["kind"] == "DETAIL"

    def test_ai_threshold_boundary(self, yr, env):
        c = sim.product(sim.BLACK)
        env.ai_scores[c] = yr.GROUP_AI_MIN_FULL  # exactly at threshold -> kept
        assert yr.classify_group_photo(c)["kind"] == "SINGLE"
        env.ai_scores[c] = yr.GROUP_AI_MIN_FULL - 0.01
        assert yr.classify_group_photo(c)["kind"] == "DETAIL"

    def test_ai_confirms_product(self, yr, env):
        c = sim.product(sim.NAVY)
        a = yr.classify_group_photo(c)
        assert a["kind"] == "SINGLE" and a["ai_p_full"] == 1.0

    def test_ai_not_called_for_geometric_detail(self, yr, env):
        yr.classify_group_photo(sim.closeup_fabric())
        assert env.ai_calls == []

    def test_ai_unavailable_falls_back_to_geometry(self, yr, env):
        env.ai_enabled = False
        c = sim.logo_patch_on_white()
        a = yr.classify_group_photo(c)
        assert a["kind"] == "SINGLE" and "ai_p_full" not in a

    def test_group_ai_wrapper_survives_exception(self, yr, monkeypatch):
        def boom(content):
            raise RuntimeError("cuda oom")
        monkeypatch.setattr(yr, "_ai_full_vs_detail", boom)
        assert yr._group_ai(b"x") is None

    def test_group_ai_wrapper_without_model(self, yr, monkeypatch):
        monkeypatch.setattr(yr, "_ai_full_vs_detail", None)
        assert yr._group_ai(b"x") is None


# ------------------------------------------------------------------ grouping
def _items(yr, contents):
    return [{"content": c, "analysis": yr.analyze_group_photo(c), "order": i} for i, c in enumerate(contents)]


class TestGroupByColour:
    def test_front_and_back_same_colour_merge(self, yr):
        items = _items(yr, [sim.product(sim.YELLOW, logo=sim.BLACK), sim.product(sim.YELLOW)])
        reps = yr.group_single_photos_by_color(items)
        assert len(reps) == 1 and reps[0]["order"] == 0   # front (first) kept

    def test_navy_and_black_are_different(self, yr):
        reps = yr.group_single_photos_by_color(_items(yr, [sim.product(sim.NAVY), sim.product(sim.BLACK)]))
        assert len(reps) == 2

    def test_grey_and_white_are_different(self, yr):
        reps = yr.group_single_photos_by_color(_items(yr, [sim.product(sim.GREY), sim.product(sim.WHITE)]))
        assert len(reps) == 2

    def test_same_colour_different_item_kept_apart(self, yr):
        reps = yr.group_single_photos_by_color(
            _items(yr, [sim.product(sim.BLACK), sim.product(sim.BLACK, shape="tshirt")]))
        assert len(reps) == 2

    def test_page_order_preserved(self, yr):
        colors = [sim.WHITE, sim.WHITE, sim.YELLOW, sim.BLACK, sim.YELLOW, sim.NAVY]
        reps = yr.group_single_photos_by_color(_items(yr, [sim.product(c) for c in colors]))
        assert [r["order"] for r in reps] == [0, 2, 3, 5]

    def test_empty_input(self, yr):
        assert yr.group_single_photos_by_color([]) == []


# ------------------------------------------------------------------ grid
TEN_COLORS = [sim.RED, sim.GREEN, sim.BLUE, sim.YELLOW, sim.PINK, sim.BROWN,
              sim.ORANGE, sim.PURPLE, sim.BLACK, sim.GREY, sim.NAVY, sim.WHITE]


def _grid(yr, env, n, tile=sim.solid_tile):
    items = [{"content": tile(TEN_COLORS[i]), "analysis": {}} for i in range(n)]
    out = env.tmp / f"grid{n}.jpg"
    ok = yr.compose_group_grid(items, out)
    return ok, (Image.open(out) if ok else None)


def _cell_colours(img, cols, rows):
    w, h = img.size
    out = []
    for r in range(rows):
        for c in range(cols):
            out.append(img.getpixel((int((c + 0.5) * w / cols), int((r + 0.5) * h / rows))))
    return out


def _close(a, b, tol=40):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


class TestComposeGrid:
    def test_one_image_is_not_a_grid(self, yr, env):
        ok, _ = _grid(yr, env, 1)
        assert ok is False

    @pytest.mark.parametrize("n,cols,rows", [
        (2, 2, 1), (3, 3, 1), (4, 2, 2), (5, 3, 2), (6, 3, 2), (7, 3, 3), (8, 3, 3), (9, 3, 3),
    ])
    def test_layout(self, yr, env, n, cols, rows):
        ok, img = _grid(yr, env, n)
        assert ok
        w, h = img.size
        assert max(w, h) <= yr.MAX_EDGE and w * h <= yr.BLOB_MAX_PIXELS
        assert abs((w / h) / (cols / rows) - 1) < 0.03   # gaps make it slightly off
        cells = _cell_colours(img, cols, rows)
        for i in range(n):
            assert _close(cells[i], TEN_COLORS[i]), f"cell {i} wrong colour {cells[i]}"
        for i in range(n, cols * rows):
            assert _close(cells[i], (255, 255, 255), 8), "empty cell must stay white"

    def test_more_than_nine_is_capped_to_3x3(self, yr, env):
        ok, img = _grid(yr, env, 12)
        assert ok and img.size == (900, 900)
        cells = _cell_colours(img, 3, 3)
        for i in range(9):
            assert _close(cells[i], TEN_COLORS[i])

    def test_tiles_are_cropped_to_product(self, yr, env):
        # A small product in a big frame should fill most of its cell after cropping.
        c = sim.product(sim.BLACK)
        items = [{"content": c, "analysis": yr.analyze_group_photo(c)},
                 {"content": c, "analysis": yr.analyze_group_photo(c)}]
        out = env.tmp / "crop.jpg"
        assert yr.compose_group_grid(items, out)
        img = Image.open(out).convert("L")
        dark = sum(1 for p in img.tobytes() if p < 80) / (img.width * img.height)
        assert dark > 0.35

    def test_unreadable_tile_returns_false(self, yr, env):
        items = [{"content": b"junk", "analysis": {}}, {"content": b"junk", "analysis": {}}]
        assert yr.compose_group_grid(items, env.tmp / "bad.jpg") is False

    def test_output_is_baseline_jpeg(self, yr, env):
        ok, img = _grid(yr, env, 4)
        assert ok and img.format == "JPEG" and not img.info.get("progressive")
