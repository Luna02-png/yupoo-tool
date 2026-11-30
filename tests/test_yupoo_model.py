"""Yupoo albums with model photos: never the size chart; one model photo per garment colour."""

from pathlib import Path

import pytest
from PIL import Image

import conftest
import sim

FIX = Path(__file__).resolve().parent / "fixtures" / "yupoo_model"
PERSON = "a person wearing a complete outfit"


def fx(name):
    return (FIX / f"{name}.jpg").read_bytes()


def colored(rgb, size=(300, 400)):
    return sim.to_jpeg(Image.new("RGB", size, rgb))


@pytest.fixture
def ai(yr, env, monkeypatch):
    """Scripted AI: content -> (p_full, top_prompt) and content -> colour name."""
    import types
    a = types.SimpleNamespace(full={}, color={}, color_enabled=True, color_calls=[])

    def group_ai(content):
        p, top = a.full.get(content, (1.0, PERSON))
        return {"p_full": p, "top_prompt": top, "top_prob": p}

    def color_ai(content):
        a.color_calls.append(content)
        if not a.color_enabled:
            return None
        return {"color": a.color.get(content, "white"), "prob": 0.9}

    monkeypatch.setattr(yr, "_group_ai", group_ai)
    monkeypatch.setattr(yr, "_ai_garment_color", color_ai)
    return a


def item(content, order, cls="FULL"):
    return {"content": content, "record": {"order": order, "urls": [f"u{order}"]}, "url": f"u{order}",
            "metrics": {}, "image_class": cls}


# ---------------------------------------------------------------- AI veto on classes
class TestVeto:
    @pytest.fixture
    def base(self, yr, monkeypatch):
        holder = {"cls": "COLLAGE"}
        monkeypatch.setattr(yr, "_yupoo_v4_classify_before_v73", lambda it: holder["cls"])
        return holder

    @pytest.mark.parametrize("cls", ["COLLAGE", "FULL", "INTACT"])
    def test_size_chart_becomes_detail(self, yr, ai, base, cls):
        chart = colored((250, 250, 250))
        ai.full[chart] = (0.0, "a size chart table")
        base["cls"] = cls
        assert yr._yupoo_v4_classify(item(chart, 1)) == "DETAIL"

    @pytest.mark.parametrize("cls", ["COLLAGE", "FULL", "INTACT", "DETAIL", "REJECT"])
    def test_real_product_keeps_class(self, yr, ai, base, cls):
        base["cls"] = cls
        assert yr._yupoo_v4_classify(item(colored((20, 20, 20)), 0)) == cls

    def test_threshold(self, yr, ai, base):
        a, b = colored((1, 2, 3)), colored((4, 5, 6))
        ai.full[a] = (yr.GROUP_AI_MIN_FULL - 0.01, "a hang tag")
        ai.full[b] = (yr.GROUP_AI_MIN_FULL, PERSON)
        assert yr._yupoo_v4_classify(item(a, 0)) == "DETAIL"
        assert yr._yupoo_v4_classify(item(b, 0)) == "COLLAGE"

    def test_ai_unavailable_keeps_geometry(self, yr, env, base, monkeypatch):
        monkeypatch.setattr(yr, "_group_ai", lambda c: None)
        assert yr._yupoo_v4_classify(item(colored((9, 9, 9)), 0)) == "COLLAGE"

    def test_rescue_blocked_for_size_chart(self, yr, ai, monkeypatch):
        monkeypatch.setattr(yr, "_yupoo_v68_ai_rescue_eligible_before_v73", lambda it: True)
        chart = colored((240, 240, 240))
        ai.full[chart] = (0.02, "a size chart table")
        assert yr._yupoo_v68_ai_rescue_eligible(item(chart, 1)) is False
        assert yr._yupoo_v68_ai_rescue_eligible(item(colored((10, 10, 10)), 0)) is True

    def test_rescue_still_respects_old_rules(self, yr, ai, monkeypatch):
        monkeypatch.setattr(yr, "_yupoo_v68_ai_rescue_eligible_before_v73", lambda it: False)
        assert yr._yupoo_v68_ai_rescue_eligible(item(colored((10, 10, 10)), 0)) is False


# ---------------------------------------------------------------- colour grouping of model photos
class TestPersonGrouping:
    def test_one_per_colour_in_album_order(self, yr, ai):
        photos = [colored((i * 10, 0, 0)) for i in range(8)]
        names = ["white", "black", "black", "navy blue", "navy blue", "grey", "grey", "white"]
        for p, n in zip(photos, names):
            ai.color[p] = n
        reps = yr._yupoo_v4_pick_distinct([item(p, i) for i, p in enumerate(photos)])
        assert [r["color_name"] for r in reps] == ["white", "black", "navy blue", "grey"]
        assert [r["record"]["order"] for r in reps] == [0, 1, 3, 5]

    def test_input_order_does_not_matter(self, yr, ai):
        a, b = colored((1, 1, 1)), colored((2, 2, 2))
        ai.color[a], ai.color[b] = "white", "black"
        reps = yr._yupoo_v4_pick_distinct([item(b, 5), item(a, 2)])
        assert [r["record"]["order"] for r in reps] == [2, 5]

    def test_mislabelled_later_photo_merges_into_existing_group(self, yr, ai):
        """White sweater in shadow named 'grey' after the real grey photo -> no extra tile."""
        photos = [colored((i * 30, 0, 0)) for i in range(4)]
        for p, n in zip(photos, ["white", "grey", "white", "grey"]):
            ai.color[p] = n
        assert len(yr._yupoo_v4_pick_distinct([item(p, i) for i, p in enumerate(photos)])) == 2

    def test_single_colour_album(self, yr, ai):
        photos = [colored((i * 30, 0, 0)) for i in range(5)]
        for p in photos:
            ai.color[p] = "beige"
        assert len(yr._yupoo_v4_pick_distinct([item(p, i) for i, p in enumerate(photos)])) == 1

    def test_limit_9(self, yr, ai):
        names = ["white", "black", "grey", "navy blue", "blue", "light blue", "red", "pink",
                 "green", "olive green", "yellow"]
        photos = [colored((i * 20, 1, 1)) for i in range(len(names))]
        for p, n in zip(photos, names):
            ai.color[p] = n
        assert len(yr._yupoo_v4_pick_distinct([item(p, i) for i, p in enumerate(photos)])) == 9

    def test_close_ups_skipped(self, yr, ai):
        chart, model = colored((250, 250, 250)), colored((5, 5, 5))
        ai.full[chart] = (0.0, "a size chart table")
        ai.color[model] = "black"
        reps = yr._yupoo_v4_pick_distinct([item(chart, 0), item(model, 1)])
        assert [r["record"]["order"] for r in reps] == [1]

    def test_product_album_uses_geometric_grouping(self, yr, ai, monkeypatch):
        photos = [colored((i * 30, 0, 0)) for i in range(3)]
        for p in photos:
            ai.full[p] = (0.99, "a product photo of a complete t-shirt")
        called = []
        monkeypatch.setattr(yr, "_yupoo_v4_pick_distinct_before_v73", lambda it, limit=9: called.append(1) or ["geo"])
        assert yr._yupoo_v4_pick_distinct([item(p, i) for i, p in enumerate(photos)]) == ["geo"]
        assert called and ai.color_calls == []

    def test_half_model_photos_counts_as_model_album(self, yr, ai):
        a, b = colored((1, 0, 0)), colored((2, 0, 0))
        ai.full[b] = (0.99, "a product photo of a complete hoodie or jacket")
        ai.color[a], ai.color[b] = "white", "black"
        assert [r["color_name"] for r in yr._yupoo_v4_pick_distinct([item(a, 0), item(b, 1)])] == ["white", "black"]

    def test_mostly_product_photos_uses_geometry(self, yr, ai, monkeypatch):
        photos = [colored((i * 30, 0, 0)) for i in range(3)]
        ai.full[photos[1]] = (0.99, "a product photo of a complete t-shirt")
        ai.full[photos[2]] = (0.99, "a product photo of a complete t-shirt")
        monkeypatch.setattr(yr, "_yupoo_v4_pick_distinct_before_v73", lambda it, limit=9: ["geo"])
        assert yr._yupoo_v4_pick_distinct([item(p, i) for i, p in enumerate(photos)]) == ["geo"]

    def test_colour_ai_unavailable_falls_back_to_geometry(self, yr, ai, monkeypatch):
        ai.color_enabled = False
        monkeypatch.setattr(yr, "_yupoo_v4_pick_distinct_before_v73", lambda it, limit=9: ["geo"])
        assert yr._yupoo_v4_pick_distinct([item(colored((1, 1, 1)), 0)]) == ["geo"]

    def test_colour_ai_not_installed(self, yr, ai, monkeypatch):
        monkeypatch.setattr(yr, "_ai_garment_color", None)
        monkeypatch.setattr(yr, "_yupoo_v4_pick_distinct_before_v73", lambda it, limit=9: ["geo"])
        assert yr._yupoo_v4_pick_distinct([item(colored((1, 1, 1)), 0)]) == ["geo"]

    def test_colour_ai_raises(self, yr, ai, monkeypatch):
        def boom(c):
            raise RuntimeError("cuda")
        monkeypatch.setattr(yr, "_ai_garment_color", boom)
        monkeypatch.setattr(yr, "_yupoo_v4_pick_distinct_before_v73", lambda it, limit=9: ["geo"])
        assert yr._yupoo_v4_pick_distinct([item(colored((1, 1, 1)), 0)]) == ["geo"]

    def test_empty(self, yr, ai, monkeypatch):
        monkeypatch.setattr(yr, "_yupoo_v4_pick_distinct_before_v73", lambda it, limit=9: [])
        assert yr._yupoo_v4_pick_distinct([]) == []


# ---------------------------------------------------------------- whole album selection (fake page)
class TestAlbumSelection:
    @pytest.fixture
    def album(self, yr, env, ai, monkeypatch):
        import types
        al = types.SimpleNamespace(photos=[], classes={}, saved=[])

        monkeypatch.setattr(yr, "collect_yupoo_gallery_records",
                            lambda page, url: [{"order": i, "urls": [f"https://photo.yupoo.com/x/{i}/big.jpg"],
                                                "src": f"s{i}", "text": ""} for i in range(len(al.photos))])
        monkeypatch.setattr(yr, "fetch_image_bytes_with_browser_context",
                            lambda ctx, u, ref: al.photos[int(u.split("/")[-2])])
        monkeypatch.setattr(yr, "_safe_yupoo_candidate_metrics", lambda c, r: {"score": 0.0})
        monkeypatch.setattr(yr, "_yupoo_v4_classify_before_v73", lambda it: al.classes.get(it["content"], "FULL"))

        def save(content, filename, label):
            al.saved.append(label)
            return True
        monkeypatch.setattr(yr, "_save_yupoo_bytes", save)
        monkeypatch.setattr(yr, "save_yupoo_element_screenshot", lambda page, f: False)
        return al

    def test_user_album_size_chart_collage_not_used(self, yr, env, ai, album):
        """Real album 255993278: size chart (2nd photo) + model photos in 4 colours."""
        chart = colored((250, 250, 250), (1080, 487))
        album.classes[chart] = "COLLAGE"
        ai.full[chart] = (0.0, "a size chart table")
        names = ["white", None, "black", "black", "navy blue", "navy blue", "grey", "grey", "white", "white"]
        photos = []
        for i, n in enumerate(names):
            if n is None:
                photos.append(chart)
                continue
            p = colored((i * 20, 40, 60))
            ai.color[p] = n
            photos.append(p)
        album.photos = photos
        ok, reason = yr.select_and_save_yupoo_hero(None, None, "https://x.yupoo.com/albums/1", "a.jpg")
        assert ok and reason == "v68_full_grid_4"
        assert album.saved == []                      # the collage path was not taken
        assert env.uploads and env.uploads[-1][0] == "a.jpg"

    def test_real_collage_still_wins(self, yr, env, ai, album):
        collage = colored((100, 100, 100))
        album.classes[collage] = "COLLAGE"
        album.photos = [colored((1, 1, 1)), collage]
        ok, reason = yr.select_and_save_yupoo_hero(None, None, "u", "a.jpg")
        assert reason == "v68_existing_collage"

    def test_single_colour_model_album_one_photo(self, yr, env, ai, album):
        photos = [colored((i * 30, 2, 3)) for i in range(4)]
        for p in photos:
            ai.color[p] = "beige"
        album.photos = photos
        ok, reason = yr.select_and_save_yupoo_hero(None, None, "u", "a.jpg")
        assert ok and reason == "v68_full_product"

    def test_only_size_chart_fails_instead_of_saving_it(self, yr, env, ai, album):
        chart = colored((250, 250, 250))
        album.classes[chart] = "COLLAGE"
        ai.full[chart] = (0.0, "a size chart table")
        album.photos = [chart]
        ok, reason = yr.select_and_save_yupoo_hero(None, None, "u", "a.jpg")
        assert not ok and album.saved == [] and env.uploads == []


# ---------------------------------------------------------------- real photos + real AI
def _ai_ready(yr):
    try:
        return yr._ai_garment_color is not None and yr._ai_garment_color(fx("white_1")) is not None \
            and conftest.REAL_GROUP_AI(fx("white_1")) is not None
    except Exception:
        return False


@pytest.mark.ai
class TestRealAI:
    @pytest.fixture(autouse=True)
    def _need(self, yr, env, monkeypatch):
        if not _ai_ready(yr):
            pytest.skip("OpenCLIP not available")
        monkeypatch.setattr(yr, "_group_ai", conftest.REAL_GROUP_AI)

    def test_size_chart_is_not_a_product(self, yr):
        r = conftest.REAL_GROUP_AI(fx("size_chart"))
        assert r["p_full"] < 0.1 and "size chart" in r["top_prompt"]

    @pytest.mark.parametrize("name", ["white_1", "black_front", "navy_1", "grey_1", "white_sitting", "plaid_1"])
    def test_model_photos_are_person_products(self, yr, name):
        r = conftest.REAL_GROUP_AI(fx(name))
        assert r["p_full"] >= 0.9 and r["top_prompt"] == PERSON

    @pytest.mark.parametrize("name,colour", [
        ("white_1", "white"), ("white_2", "white"), ("black_back", "black"), ("black_front", "black"),
        ("navy_1", "navy blue"), ("navy_2", "navy blue"), ("grey_1", "grey"), ("grey_2", "grey"),
    ])
    def test_garment_colour_named(self, yr, name, colour):
        assert yr._ai_garment_color(fx(name))["color"] == colour

    def test_real_album_order_gives_4_colours(self, yr, env):
        order = ["white_1", "size_chart", "black_back", "black_front", "navy_1", "navy_2",
                 "grey_1", "grey_2", "white_sitting", "white_2"]
        items = [item(fx(n), i) for i, n in enumerate(order)]
        reps = yr._yupoo_v4_pick_distinct(items)
        assert [r["color_name"] for r in reps] == ["white", "black", "navy blue", "grey"]
        assert [order[r["record"]["order"]] for r in reps] == ["white_1", "black_back", "navy_1", "grey_1"]

    def test_real_single_pattern_album(self, yr, env):
        reps = yr._yupoo_v4_pick_distinct([item(fx("plaid_1"), 0), item(fx("plaid_2"), 1)])
        assert len(reps) == 1

    def test_real_grid_image(self, yr, env):
        reps = yr._yupoo_v4_pick_distinct([item(fx(n), i) for i, n in enumerate(
            ["white_1", "black_back", "navy_1", "grey_1"])])
        path = env.tmp / "grid.jpg"
        assert yr.compose_variant_grid([r["content"] for r in reps], path)
        im = Image.open(path)
        assert abs(im.width / im.height - 1.0) < 0.05          # 2x2
