"""Run progress + GET /status, used by the Sheet's Auto Retry to know whether Python is still downloading."""

import threading

import pytest


@pytest.fixture
def status(yr, env, monkeypatch):
    monkeypatch.setattr(yr, "RUN_STATUS", {
        "running": False, "total": 0, "done": 0, "ok": 0, "fail": 0,
        "current_row": None, "current_url": "", "started_at": None, "finished_at": None,
        "last_summary": None,
    })
    monkeypatch.setattr(yr, "_run_status_rows", {})
    return yr


def jobs(n):
    return [{"url": f"https://x.yupoo.com/albums/{i}", "password": "", "row": 3 + i, "source": "B"} for i in range(n)]


class TestProgress:
    def test_counts_ok_and_fail(self, status, monkeypatch):
        yr = status
        seen = []

        def fake_inner(url, password=""):
            seen.append(yr.run_status_snapshot())
            return not url.endswith("/1")
        monkeypatch.setattr(yr, "_process_before_status", fake_inner)

        def fake_run_jobs(js):
            for j in js:
                yr.process(j["url"], j["password"])
            return {"ok": 2, "fail": 1, "total": 3}
        monkeypatch.setattr(yr, "_run_jobs_before_status", fake_run_jobs)

        summary = yr.run_jobs(jobs(3))
        s = yr.run_status_snapshot()
        assert summary == {"ok": 2, "fail": 1, "total": 3}
        assert (s["running"], s["total"], s["done"], s["ok"], s["fail"]) == (False, 3, 3, 2, 1)
        assert s["last_summary"] == {"ok": 2, "fail": 1, "total": 3}
        assert s["finished_at"] and s["started_at"] <= s["finished_at"]
        # while running: running flag, current row, progress so far
        assert [x["running"] for x in seen] == [True, True, True]
        assert [x["current_row"] for x in seen] == [3, 4, 5]
        assert [x["done"] for x in seen] == [0, 1, 2]

    def test_exception_in_process_counts_fail(self, status, monkeypatch):
        yr = status

        def boom(url, password=""):
            raise RuntimeError("x")
        monkeypatch.setattr(yr, "_process_before_status", boom)
        with pytest.raises(RuntimeError):
            yr.process("u")
        # not tracking outside a run
        assert yr.RUN_STATUS["done"] == 0

        def run(js):
            for j in js:
                try:
                    yr.process(j["url"])
                except RuntimeError:
                    pass
            return {"ok": 0, "fail": 2, "total": 2}
        monkeypatch.setattr(yr, "_run_jobs_before_status", run)
        yr.run_jobs(jobs(2))
        assert (yr.RUN_STATUS["done"], yr.RUN_STATUS["fail"]) == (2, 2)

    def test_crash_in_run_still_marks_finished(self, status, monkeypatch):
        yr = status

        def crash(js):
            raise RuntimeError("sheet read failed")
        monkeypatch.setattr(yr, "_run_jobs_before_status", crash)
        with pytest.raises(RuntimeError):
            yr.run_jobs(jobs(2))
        s = yr.run_status_snapshot()
        assert s["running"] is False and s["finished_at"] is not None

    def test_new_run_resets_counters(self, status, monkeypatch):
        yr = status
        monkeypatch.setattr(yr, "_process_before_status", lambda u, p="": True)

        def run(js):
            for j in js:
                yr.process(j["url"])
            return {"ok": len(js), "fail": 0, "total": len(js)}
        monkeypatch.setattr(yr, "_run_jobs_before_status", run)
        yr.run_jobs(jobs(5))
        yr.run_jobs(jobs(2))
        assert (yr.RUN_STATUS["total"], yr.RUN_STATUS["done"]) == (2, 2)

    def test_manual_process_outside_run_not_counted(self, status, monkeypatch):
        yr = status
        monkeypatch.setattr(yr, "_process_before_status", lambda u, p="": True)
        assert yr.process("u") is True
        assert yr.RUN_STATUS["done"] == 0

    def test_empty_job_list(self, status, monkeypatch):
        yr = status
        monkeypatch.setattr(yr, "_run_jobs_before_status", lambda js: {"ok": 0, "fail": 0, "total": 0})
        yr.run_jobs([])
        assert yr.run_status_snapshot()["total"] == 0

    def test_busy_reflects_lock(self, status):
        yr = status
        assert yr.run_status_snapshot()["busy"] is False
        assert yr.RUNNER_BUSY_LOCK.acquire(blocking=False)
        try:
            assert yr.run_status_snapshot()["busy"] is True
        finally:
            yr.RUNNER_BUSY_LOCK.release()

    def test_status_readable_while_running_in_other_thread(self, status, monkeypatch):
        yr = status
        gate, release = threading.Event(), threading.Event()

        def slow(url, password=""):
            gate.set()
            release.wait(5)
            return True
        monkeypatch.setattr(yr, "_process_before_status", slow)
        monkeypatch.setattr(yr, "_run_jobs_before_status",
                            lambda js: [yr.process(j["url"]) for j in js] and {"ok": 1, "fail": 0, "total": 1})
        t = threading.Thread(target=yr.run_jobs, args=(jobs(1),))
        t.start()
        assert gate.wait(5)
        s = yr.run_status_snapshot()
        assert s["running"] is True and s["current_row"] == 3 and s["done"] == 0
        release.set()
        t.join(5)
        assert yr.run_status_snapshot()["done"] == 1


class TestEndpoint:
    @pytest.fixture
    def client(self, status):
        return status.flask_app.test_client()

    def test_requires_token(self, client):
        assert client.get("/status").status_code == 403
        assert client.get("/status?token=wrong").status_code == 403

    def test_token_query(self, yr, client):
        r = client.get(f"/status?token={yr.RUNNER_TOKEN}")
        assert r.status_code == 200
        body = r.get_json()
        for k in ("running", "busy", "total", "done", "ok", "fail", "current_row", "now"):
            assert k in body

    def test_token_header(self, yr, client):
        assert client.get("/status", headers={"X-Runner-Token": yr.RUNNER_TOKEN}).status_code == 200

    def test_reports_running_job(self, yr, client):
        yr.RUN_STATUS.update(running=True, total=10, done=4, current_row=7)
        body = client.get(f"/status?token={yr.RUNNER_TOKEN}").get_json()
        assert (body["running"], body["busy"], body["done"], body["total"], body["current_row"]) == (True, True, 4, 10, 7)

    def test_not_blocked_by_busy_runner(self, yr, client):
        """/status must answer while /run holds the busy lock."""
        assert yr.RUNNER_BUSY_LOCK.acquire(blocking=False)
        try:
            r = client.get(f"/status?token={yr.RUNNER_TOKEN}")
            assert r.status_code == 200 and r.get_json()["busy"] is True
        finally:
            yr.RUNNER_BUSY_LOCK.release()
