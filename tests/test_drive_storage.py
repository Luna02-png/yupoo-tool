"""Drive storage: replacing an image never keeps old revisions; trashed images are deleted for good."""

import pytest

import conftest
import sim


@pytest.fixture
def drive(yr, env, monkeypatch):
    d = sim.FakeDrive()
    monkeypatch.setattr(yr, "get_drive", lambda: d)
    return d


@pytest.fixture
def local(yr, env, monkeypatch):
    monkeypatch.setattr(yr, "upload_drive", conftest.REAL_UPLOAD_DRIVE)
    monkeypatch.setattr(yr, "upload_drive_fresh", conftest.REAL_UPLOAD_DRIVE_FRESH)
    p = env.tmp / "img.jpg"
    p.write_bytes(sim.product(sim.BLACK))
    return p


def trashed(n, mime="image/jpeg", size=60000, prefix="t"):
    return [{"id": f"{prefix}{i}", "name": f"{prefix}{i}.jpg", "size": str(size), "mimeType": mime} for i in range(n)]


# ---------------------------------------------------------------- upload_drive (used by every old flow)
class TestUploadDriveReplace:
    def test_existing_file_deleted_permanently_then_created(self, yr, drive, local):
        drive.by_name["img.jpg"] = "old"
        assert yr.upload_drive(local, "img.jpg") is True
        assert drive.ops() == ["delete", "create"]          # no in-place update -> no old revision kept
        assert drive.by_name["img.jpg"] != "old"

    def test_new_file_created(self, yr, drive, local):
        assert yr.upload_drive(local, "img.jpg") is True
        assert drive.ops() == ["create"]

    def test_delete_refused_falls_back_to_update(self, yr, drive, local):
        drive.by_name["img.jpg"] = "old"
        drive.fail_delete = True
        assert yr.upload_drive(local, "img.jpg") is True
        assert drive.ops() == ["delete", "update"]
        assert drive.by_name["img.jpg"] == "old"

    def test_delete_uses_files_delete_not_trash(self, yr, drive, local, monkeypatch):
        """files.delete is the permanent API; trashing would be files.update(trashed=True)."""
        drive.by_name["img.jpg"] = "old"
        yr.upload_drive(local, "img.jpg")
        assert ("update", "old") not in drive.calls

    def test_list_error_reported(self, yr, drive, local):
        drive.fail_list = True
        assert yr.upload_drive(local, "img.jpg") is False


# ---------------------------------------------------------------- trash purge
class TestPurgeTrash:
    def test_deletes_all_trashed_images_of_folder(self, yr, drive):
        drive.trash = trashed(5)
        assert yr.purge_drive_folder_trash() == 5
        assert drive.trash == []
        assert [c[0] for c in drive.calls].count("delete") == 5

    def test_query_limited_to_folder_trash_and_images(self, yr, drive):
        drive.trash = []
        yr.purge_drive_folder_trash()
        q = drive.calls[0][1]
        assert f"'{yr.DRIVE_FOLDER_ID}' in parents" in q
        assert "trashed=true" in q
        assert "mimeType contains 'image/'" in q

    def test_non_images_kept(self, yr, drive):
        drive.trash = trashed(2) + trashed(1, mime="application/pdf", prefix="doc")
        assert yr.purge_drive_folder_trash() == 2
        assert [t["id"] for t in drive.trash] == ["doc0"]

    def test_pagination(self, yr, drive):
        drive.trash = trashed(7)
        drive.trash_page_size = 3
        # list all pages first, then delete: nothing skipped by shifting pages
        assert yr.purge_drive_folder_trash() == 7
        assert drive.trash == []

    def test_empty_trash_quiet(self, yr, drive, capsys):
        drive.trash = []
        assert yr.purge_drive_folder_trash() == 0
        assert "DRIVE PURGE" not in capsys.readouterr().out

    def test_one_delete_fails_others_continue(self, yr, drive, capsys):
        drive.trash = trashed(3)
        drive.fail_delete = {"t1"}
        assert yr.purge_drive_folder_trash() == 2
        assert [t["id"] for t in drive.trash] == ["t1"]
        assert "2/3" in capsys.readouterr().out

    def test_already_gone_404_counts_as_deleted_quietly(self, yr, drive, capsys, monkeypatch):
        drive.trash = trashed(3)
        real_delete = drive.delete

        def delete(fileId=None, **kw):
            if fileId == "t1":
                return sim._Exec(lambda: (_ for _ in ()).throw(
                    RuntimeError('<HttpError 404 "File not found: t1.">')))
            return real_delete(fileId=fileId, **kw)
        monkeypatch.setattr(drive, "delete", delete)
        assert yr.purge_drive_folder_trash() == 3
        assert "WARN" not in capsys.readouterr().out

    def test_reports_freed_space(self, yr, drive, capsys):
        drive.trash = trashed(10, size=500000)
        yr.purge_drive_folder_trash()
        assert "freed 5.0 MB" in capsys.readouterr().out

    def test_missing_size_ok(self, yr, drive):
        drive.trash = [{"id": "a", "name": "a.jpg", "mimeType": "image/jpeg"}]
        assert yr.purge_drive_folder_trash() == 1

    def test_list_error_contained(self, yr, drive):
        drive.fail_list = True
        assert yr.purge_drive_folder_trash() == 0

    def test_drive_unavailable_contained(self, yr, monkeypatch):
        def boom():
            raise RuntimeError("token expired")
        monkeypatch.setattr(yr, "get_drive", boom)
        assert yr.purge_drive_folder_trash() == 0

    def test_live_folder_files_untouched(self, yr, drive):
        drive.by_name = {"live.jpg": "live-id"}
        drive.trash = trashed(1)
        yr.purge_drive_folder_trash()
        assert drive.by_name == {"live.jpg": "live-id"}


class TestPurger:
    def test_disabled(self, yr, monkeypatch):
        monkeypatch.setattr(yr, "DRIVE_PURGE_TRASH", False)
        assert yr.start_drive_trash_purger() is None

    def test_runs_now_and_repeats(self, yr, monkeypatch):
        import threading
        runs, done = [], threading.Event()

        def fake_purge(service=None):
            runs.append(1)
            if len(runs) >= 3:
                done.set()
            return 0

        class Clock:
            @staticmethod
            def sleep(s):
                assert s == yr.DRIVE_PURGE_INTERVAL_SEC
                if done.is_set():
                    threading.Event().wait()      # park the daemon thread

        monkeypatch.setattr(yr, "purge_drive_folder_trash", fake_purge)
        monkeypatch.setattr(yr, "time", Clock)
        t = yr.start_drive_trash_purger()
        assert done.wait(5)
        assert t.daemon and len(runs) >= 3

    def test_error_does_not_kill_thread(self, yr, monkeypatch):
        import threading
        runs, done = [], threading.Event()

        def flaky(service=None):
            runs.append(1)
            if len(runs) == 1:
                raise RuntimeError("network")
            done.set()
            return 0

        class Clock:
            @staticmethod
            def sleep(s):
                if done.is_set():
                    threading.Event().wait()

        monkeypatch.setattr(yr, "purge_drive_folder_trash", flaky)
        monkeypatch.setattr(yr, "time", Clock)
        yr.start_drive_trash_purger()
        assert done.wait(5) and len(runs) == 2

    def test_interval_is_15_minutes(self, yr):
        assert yr.DRIVE_PURGE_INTERVAL_SEC == 900
