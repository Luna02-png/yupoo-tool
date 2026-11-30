"""select_group_image (decision rules) + Yupoo grid overrides."""

import io

from PIL import Image

import sim


def _size(b):
    return Image.open(io.BytesIO(b)).size


class TestSelectGroupImage:
    def test_rule1_composite_wins(self, yr, env):
        contents = [sim.product(sim.BLACK), sim.composite(), sim.product(sim.WHITE), sim.closeup_fabric()]
        ok, reason = yr.select_group_image(contents, "a.jpg", "T")
        assert (ok, reason) == (True, "existing_composite")
        assert len(env.uploads) == 1 and env.uploads[0][0] == "a.jpg"
        assert _size(env.uploads[0][1]) == (800, 800)   # the composite photo itself, not a grid

    def test_rule2_grid_one_per_colour(self, yr, env):
        contents = [
            sim.product(sim.GREY, logo=sim.BLACK), sim.product(sim.GREY),       # grey front/back
            sim.product(sim.NAVY, logo=sim.WHITE), sim.product(sim.BLACK, logo=sim.WHITE),
            sim.closeup_fabric(), sim.size_chart(), sim.hang_tag(),
        ]
        ok, reason = yr.select_group_image(contents, "b.jpg", "T")
        assert (ok, reason) == (True, "color_grid_3")
        w, h = _size(env.uploads[0][1])
        assert w > 2.5 * h          # 3 x 1 layout

    def test_rule2_grid_capped_at_nine(self, yr, env):
        colors = [sim.RED, sim.GREEN, sim.BLUE, sim.YELLOW, sim.PINK, sim.BROWN,
                  sim.ORANGE, sim.PURPLE, sim.BLACK, sim.GREY, sim.NAVY]
        ok, reason = yr.select_group_image([sim.product(c) for c in colors], "c.jpg", "T")
        assert (ok, reason) == (True, "color_grid_9")
        assert _size(env.uploads[0][1]) == (900, 900)

    def test_rule4_single_colour_uses_single_photo(self, yr, env):
        contents = [sim.product(sim.BLACK, logo=sim.WHITE), sim.product(sim.BLACK), sim.closeup_fabric()]
        ok, reason = yr.select_group_image(contents, "d.jpg", "T")
        assert (ok, reason) == (True, "single_color_product")
        assert env.uploads[0][1] and _size(env.uploads[0][1]) == (800, 800)

    def test_rule3_only_closeups_fails(self, yr, env):
        contents = [sim.closeup_fabric(), sim.size_chart(), sim.hang_tag(), sim.empty()]
        for c in contents:
            env.ai_scores[c] = 0.0     # real OpenCLIP scores close-ups 0.00-0.22
        assert yr.select_group_image(contents, "e.jpg", "T") == (False, "no_product_photo")
        assert env.uploads == []

    def test_empty_input(self, yr, env):
        assert yr.select_group_image([], "f.jpg", "T") == (False, "no_product_photo")

    def test_logo_closeup_never_enters_grid(self, yr, env):
        # Regression for Drive file 20c8af...: grid of [black shorts, logo patch]
        logo = sim.logo_patch_on_white()
        env.ai_scores[logo] = 0.01
        ok, reason = yr.select_group_image([sim.product(sim.BLACK), logo], "g.jpg", "T")
        assert (ok, reason) == (True, "single_color_product")

    def test_ai_vetoed_composite_falls_back_to_grid(self, yr, env):
        comp = sim.composite()
        env.ai_scores[comp] = 0.1
        ok, reason = yr.select_group_image([comp, sim.product(sim.WHITE), sim.product(sim.BLACK)], "i.jpg", "T")
        assert reason == "color_grid_2"

    def test_ai_rescue_when_no_studio_photo(self, yr, env):
        a, b = sim.lifestyle_hanger(sim.BLACK), sim.lifestyle_hanger(sim.BLUE)
        close = sim.closeup_fabric()
        env.ai_scores[a] = 0.95
        env.ai_scores[b] = 0.90
        env.ai_scores[close] = 0.0
        ok, reason = yr.select_group_image([a, b, close], "j.jpg", "T")
        assert ok and reason == "color_grid_2"

    def test_ai_rescue_needs_high_confidence(self, yr, env):
        a = sim.lifestyle_hanger(sim.BLACK)
        env.ai_scores[a] = yr.GROUP_AI_RESCUE_FULL - 0.05
        assert yr.select_group_image([a], "k.jpg", "T") == (False, "no_product_photo")

    def test_ai_rescue_skipped_when_ai_unavailable(self, yr, env):
        env.ai_enabled = False
        assert yr.select_group_image([sim.lifestyle_hanger()], "l.jpg", "T") == (False, "no_product_photo")

    def test_no_rescue_when_studio_singles_exist(self, yr, env):
        hanger = sim.lifestyle_hanger(sim.BLUE)
        env.ai_scores[hanger] = 0.99
        ok, reason = yr.select_group_image([sim.product(sim.BLACK), hanger], "m.jpg", "T")
        assert reason == "single_color_product"   # hanger photo not added

    def test_upload_failure_on_composite_falls_back(self, yr, env, monkeypatch):
        calls = []

        def flaky(path, filename):
            calls.append(filename)
            return len(calls) > 1          # first upload (composite) fails
        monkeypatch.setattr(yr, "upload_drive_fresh", flaky)
        ok, reason = yr.select_group_image(
            [sim.composite(), sim.product(sim.WHITE), sim.product(sim.BLACK)], "n.jpg", "T")
        assert ok and reason == "color_grid_2"

    def test_all_uploads_fail(self, yr, env, monkeypatch):
        monkeypatch.setattr(yr, "upload_drive_fresh", lambda p, f: False)
        ok, _ = yr.select_group_image([sim.product(sim.BLACK)], "o.jpg", "T")
        assert ok is False


class TestYupooOverrides:
    def _items(self, contents):
        return [{"content": c, "record": {"order": i}, "metrics": {}} for i, c in enumerate(contents)]

    def test_pick_one_per_colour_in_album_order(self, yr, env):
        contents = [sim.product(sim.WHITE), sim.product(sim.WHITE), sim.product(sim.BLACK), sim.product(sim.NAVY)]
        items = self._items(contents)
        reps = yr._yupoo_v4_pick_distinct(list(reversed(items)))     # input order must not matter
        assert [r["record"]["order"] for r in reps] == [0, 2, 3]

    def test_pick_drops_ai_close_ups(self, yr, env):
        logo = sim.logo_patch_on_white()
        env.ai_scores[logo] = 0.05
        reps = yr._yupoo_v4_pick_distinct(self._items([sim.product(sim.BLACK), logo]))
        assert len(reps) == 1

    def test_pick_keeps_lifestyle_full_items(self, yr, env):
        # V6.8 already said FULL; non-studio background must not be dropped
        reps = yr._yupoo_v4_pick_distinct(self._items([sim.lifestyle_hanger(sim.BLACK), sim.lifestyle_hanger(sim.BLUE)]))
        assert len(reps) == 2

    def test_pick_limit_nine(self, yr, env):
        colors = [sim.RED, sim.GREEN, sim.BLUE, sim.YELLOW, sim.PINK, sim.BROWN,
                  sim.ORANGE, sim.PURPLE, sim.BLACK, sim.GREY, sim.NAVY]
        reps = yr._yupoo_v4_pick_distinct(self._items([sim.product(c) for c in colors]))
        assert len(reps) == 9

    def test_pick_skips_unreadable(self, yr, env):
        reps = yr._yupoo_v4_pick_distinct(self._items([b"junk", sim.product(sim.BLACK)]))
        assert len(reps) == 1

    def test_compose_variant_grid_uses_3_cols(self, yr, env):
        out = env.tmp / "v.jpg"
        contents = [sim.product(c) for c in (sim.RED, sim.GREEN, sim.BLUE, sim.BLACK, sim.WHITE)]
        assert yr.compose_variant_grid(contents, out)
        w, h = Image.open(out).size
        assert abs((w / h) / 1.5 - 1) < 0.03    # 3 x 2
