"""process() routing, rebuild-once cache policy, and Drive replace-by-new-file."""

import pytest

import sim

TANGMA = "https://tangma2088.com/product_374383_0.html?path=0_1580_57358_428880_374383"


@pytest.fixture
def drive(yr, env, monkeypatch):
    d = sim.FakeDrive()
    monkeypatch.setattr(yr, "get_drive", lambda: d)
    return d


@pytest.fixture
def flow(yr, env, drive, monkeypatch):
    """Stub the heavy parts: tangma download and the pre-existing process chain."""
    import types
    f = types.SimpleNamespace(download_results=[], downloads=0, old_calls=[])

    def fake_download(url, filename):
        f.downloads += 1
        ok, complete = f.download_results.pop(0) if f.download_results else (True, True)
        if ok:
            drive.by_name[filename] = f"id-{filename}"
        return ok, complete

    def fake_old(url, password=""):
        f.old_calls.append(url)
        return "old-result"

    monkeypatch.setattr(yr, "download_tangma_product", fake_download)
    monkeypatch.setattr(yr, "_process_before_group_v70", fake_old)
    return f


class TestProcessRouting:
    def test_non_tangma_goes_to_old_flow(self, yr, flow):
        assert yr.process("https://abc.x.yupoo.com/albums/1", "pw") == "old-result"
        assert flow.downloads == 0

    def test_tangma_uses_group_flow(self, yr, flow):
        assert yr.process(TANGMA) is True
        assert flow.downloads == 1 and flow.old_calls == []

    def test_group_flow_failure_falls_back_to_old_flow(self, yr, flow):
        flow.download_results = [(False, False)]
        assert yr.process(TANGMA) == "old-result"
        assert flow.old_calls == [TANGMA]

    def test_exception_is_contained(self, yr, flow, monkeypatch):
        def boom(url, filename):
            raise RuntimeError("unexpected")
        monkeypatch.setattr(yr, "download_tangma_product", boom)
        assert yr.process(TANGMA) is False

    def test_uses_md5_filename_expected_by_apps_script(self, yr, flow, drive):
        yr.process(TANGMA)
        assert f"{yr.md5_text(TANGMA)}.jpg" in drive.by_name


class TestRebuildOncePolicy:
    def test_old_single_image_is_rebuilt_once_then_cached(self, yr, flow, drive):
        fname = f"{yr.md5_text(TANGMA)}.jpg"
        drive.by_name[fname] = "old-id"                 # image from the old single-image flow
        yr.remember_image_cache(TANGMA, fname)          # cache entry without policy
        assert yr.process(TANGMA) is True
        assert flow.downloads == 1                      # rebuilt
        for _ in range(3):
            assert yr.process(TANGMA) is True
        assert flow.downloads == 1                      # every later run is a cache hit

    def test_incomplete_result_is_rebuilt_next_run(self, yr, flow):
        flow.download_results = [(True, False), (True, True)]
        yr.process(TANGMA)
        yr.process(TANGMA)
        yr.process(TANGMA)
        assert flow.downloads == 2

    def test_policy_tag_bump_forces_rebuild(self, yr, flow, monkeypatch):
        yr.process(TANGMA)
        monkeypatch.setattr(yr, "GROUP_POLICY_TAG", "group_v99_future")
        yr.process(TANGMA)
        assert flow.downloads == 2

    def test_cache_hit_requires_file_on_drive(self, yr, flow, drive):
        yr.process(TANGMA)
        drive.by_name.clear()                           # someone deleted it on Drive
        yr.process(TANGMA)
        assert flow.downloads == 2

    def test_remember_image_cache_keeps_policy(self, yr, env):
        yr.remember_image_cache(TANGMA, "a.jpg")
        yr._mark_group_policy_done(TANGMA)
        yr.remember_image_cache(TANGMA, "a.jpg")        # what a cache hit does
        assert yr._group_policy_done(TANGMA)

    def test_mark_without_entry_is_noop(self, yr, env):
        yr._mark_group_policy_done(TANGMA)
        assert yr._group_policy_done(TANGMA) is False

    def test_corrupt_cache_file(self, yr, env):
        yr.IMAGE_CACHE_FILE.write_text("{not json", encoding="utf-8")
        assert yr._group_policy_done(TANGMA) is False


class TestUploadDriveFresh:
    """Fix for Apps Script 'server error ... reading from storage. INTERNAL'."""

    @pytest.fixture
    def local(self, yr, env, monkeypatch):
        # use the REAL upload functions against the fake Drive
        import conftest
        monkeypatch.setattr(yr, "upload_drive", conftest.REAL_UPLOAD_DRIVE)
        monkeypatch.setattr(yr, "upload_drive_fresh", conftest.REAL_UPLOAD_DRIVE_FRESH)
        p = env.tmp / "img.jpg"
        p.write_bytes(sim.product(sim.BLACK))
        return p

    def test_existing_file_is_deleted_then_created(self, yr, drive, local):
        drive.by_name["img.jpg"] = "old"
        assert yr.upload_drive_fresh(local, "img.jpg") is True
        assert drive.ops() == ["delete", "create"]      # never an in-place update
        assert drive.by_name["img.jpg"] != "old"

    def test_new_file_is_created(self, yr, drive, local):
        assert yr.upload_drive_fresh(local, "img.jpg") is True
        assert drive.ops() == ["create"]

    def test_delete_refused_falls_back_to_update(self, yr, drive, local):
        drive.by_name["img.jpg"] = "old"
        drive.fail_delete = True
        assert yr.upload_drive_fresh(local, "img.jpg") is True
        assert drive.ops() == ["delete", "delete", "update"]   # fresh, then upload_drive retries once

    def test_drive_list_error_is_contained(self, yr, drive, local):
        drive.fail_list = True
        assert yr.upload_drive_fresh(local, "img.jpg") is False   # reported, not raised
        assert "delete" not in drive.ops()

    def test_quote_in_filename(self, yr, drive, local):
        drive.by_name["it's.jpg"] = "old"
        assert yr.upload_drive_fresh(local, "it's.jpg") is True
        assert drive.ops() == ["delete", "create"]
