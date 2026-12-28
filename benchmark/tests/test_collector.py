import csv
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest

import trigger_and_collect as collector

SHA = "a" * 40
START = datetime(2026, 12, 24, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.now = 0

    def sleep(self, seconds):
        self.now += seconds

    def time(self):
        return self.now


class FakePlatform:
    name = "github"

    def __init__(self, statuses=(), sha=SHA):
        self.statuses = list(statuses)
        self.sha = sha
        self.runs = []
        self.trigger_errors = []
        self.lose_response = False
        self.never_finishes = False
        self.cancelled = []
        self.crash_on_fetch = False

    def latest_id(self):
        return len(self.runs)

    def find_after(self, latest_id, tag):
        return {"run_id": str(latest_id + 1)} if len(self.runs) > latest_id else None

    def is_busy(self):
        return False

    def trigger(self, item, tag):
        if self.trigger_errors:
            raise self.trigger_errors.pop(0)
        self.runs.append(item)
        if self.lose_response:
            self.lose_response = False
            raise collector.NetworkError("response lost")
        return {"run_id": str(len(self.runs))}

    def is_finished(self, run_id):
        return not self.never_finishes or run_id in self.cancelled

    def cancel(self, run_id):
        self.cancelled.append(run_id)

    def fetch(self, run):
        if self.crash_on_fetch:
            raise KeyboardInterrupt
        return {"run_id": run["run_id"]}

    def parse(self, raw):
        item = self.runs[int(raw["run_id"]) - 1]
        status = self.statuses.pop(0) if self.statuses else "success"
        jobs = [
            collector.Job(step, status, START + timedelta(seconds=index * 10), START + timedelta(seconds=index * 10 + 8))
            for index, step in enumerate(collector.STEPS)
        ]
        downloads = 0 if item.cache == "true" else 100
        return collector.Run("github", raw["run_id"], self.sha, status, item.cache, item.mode, START, 58.0, jobs,
                             collector.LogStats(maven_downloads=downloads))


@pytest.fixture
def clock():
    return Clock()


def make(platform, directory, clock):
    store = collector.Store(directory, "github")
    return collector.Collector(platform, store, "experiment-v1", SHA, 100, clock.sleep, clock.time)


def read(directory, kind):
    with (directory / f"{kind}_github.csv").open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_default_plan_has_84_measured_or_warmup_runs_in_the_agreed_order():
    plan = collector.build_plan(collector.PHASES, 21)
    assert len(plan) == 85
    assert [item.phase for item in plan] == ["discard"] + ["1"] * 21 + ["2a"] * 21 + ["2b"] * 42
    assert [item.mode for item in plan if item.phase == "2b"][:4] == ["sequential", "parallel"] * 2
    assert {(item.cache, item.mode) for item in plan if item.phase == "2a"} == {("false", "parallel")}
    assert sum(item.is_warmup for item in plan if item.phase != "discard") == 4


def test_unknown_phase_is_rejected():
    with pytest.raises(collector.ConfigurationError):
        collector.build_plan(["3"], 21)


def test_missing_token_is_reported():
    with pytest.raises(collector.ConfigurationError, match="GITHUB_TOKEN"):
        collector.create_platform("github", {"GITHUB_REPOSITORY": "owner/name"})


def test_whole_plan_is_recorded(tmp_path, clock):
    platform = FakePlatform()
    make(platform, tmp_path, clock).run(collector.build_plan(["1", "2b"], 2))
    runs = read(tmp_path, "runs")
    assert [(row["phase"], row["mode"], row["run_index"], row["is_warmup"]) for row in runs] == [
        ("1", "sequential", "1", "true"), ("1", "sequential", "2", "false"),
        ("2b", "sequential", "1", "true"), ("2b", "parallel", "1", "true"),
        ("2b", "sequential", "2", "false"), ("2b", "parallel", "2", "false"),
    ]
    assert len(read(tmp_path, "jobs")) == 36
    assert not (tmp_path / "raw" / "github" / "pending.json").exists()


def test_failed_run_is_kept_and_repeated_before_the_plan_goes_on(tmp_path, clock):
    platform = FakePlatform(["success", "failed", "success", "success"])
    make(platform, tmp_path, clock).run(collector.build_plan(["1"], 3))
    assert [(row["run_index"], row["attempt"], row["status"]) for row in read(tmp_path, "runs")] == [
        ("1", "1", "success"), ("2", "1", "failed"), ("2", "2", "success"), ("3", "1", "success"),
    ]


def test_collector_gives_up_after_five_consecutive_failures(tmp_path, clock):
    platform = FakePlatform(["failed"] * 10)
    with pytest.raises(collector.TooManyFailures):
        make(platform, tmp_path, clock).run(collector.build_plan(["1"], 3))
    assert len(read(tmp_path, "runs")) == 5


def test_restart_continues_after_the_last_recorded_run(tmp_path, clock):
    make(FakePlatform(), tmp_path, clock).run(collector.build_plan(["1"], 2))
    platform = FakePlatform()
    platform.runs = [None, None]
    make(platform, tmp_path, clock).run(collector.build_plan(["1"], 4))
    assert [row["run_index"] for row in read(tmp_path, "runs")] == ["1", "2", "3", "4"]


def test_interrupted_run_is_collected_after_a_restart(tmp_path, clock):
    platform = FakePlatform()
    platform.crash_on_fetch = True
    with pytest.raises(KeyboardInterrupt):
        make(platform, tmp_path, clock).run(collector.build_plan(["1"], 2))
    platform.crash_on_fetch = False
    make(platform, tmp_path, clock).run(collector.build_plan(["1"], 2))
    assert [row["run_id"] for row in read(tmp_path, "runs")] == ["1", "2"]
    assert len(platform.runs) == 2


def test_lost_trigger_response_does_not_start_a_second_run(tmp_path, clock):
    platform = FakePlatform()
    platform.lose_response = True
    make(platform, tmp_path, clock).run(collector.build_plan(["1"], 1))
    assert len(platform.runs) == 1


def test_trigger_is_retried_after_a_server_error(tmp_path, clock):
    platform = FakePlatform()
    platform.trigger_errors = [collector.ApiError(502, "bad gateway"), collector.NetworkError("timeout")]
    make(platform, tmp_path, clock).run(collector.build_plan(["1"], 1))
    assert len(read(tmp_path, "runs")) == 1


def test_rejected_token_stops_at_once(tmp_path, clock):
    platform = FakePlatform()
    platform.trigger_errors = [collector.ApiError(401, "bad credentials")]
    with pytest.raises(collector.ApiError):
        make(platform, tmp_path, clock).run(collector.build_plan(["1"], 1))


def test_stuck_run_is_cancelled_and_recorded_as_timeout(tmp_path, clock):
    platform = FakePlatform(["cancelled"])
    platform.never_finishes = True
    test = make(platform, tmp_path, clock)
    item = collector.PlanItem("1", "false", "sequential", 1)
    row = test.execute(item, None)
    assert row["status"] == "timeout"
    assert platform.cancelled == ["1"]
    assert clock.now > collector.RUN_TIMEOUT_SECONDS


def test_wrong_commit_stops_the_experiment(tmp_path, clock):
    platform = FakePlatform(sha="b" * 40)
    with pytest.raises(collector.InvalidRun):
        make(platform, tmp_path, clock).run(collector.build_plan(["1"], 3))
    assert read(tmp_path, "runs")[0]["validation"] == "sha_mismatch"


def test_get_retries_temporary_errors(clock):
    http = collector.Http("https://example.invalid", {}, clock.sleep)
    answers = [collector.NetworkError("reset"), collector.ApiError(429, "slow down", 30), (200, {}, b"{}")]

    def send(method, path):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    http.send = send
    assert http.get_json("/x") == {}
    assert clock.now == 35


def test_get_does_not_retry_a_refused_request(clock):
    http = collector.Http("https://example.invalid", {}, clock.sleep)

    def send(method, path):
        raise collector.ApiError(401, "bad credentials")

    http.send = send
    with pytest.raises(collector.ApiError):
        http.get("/x")
    assert clock.now == 0


@pytest.mark.parametrize("target, kept", [("https://api.example/other", True), ("https://blob.example/log", False)])
def test_credentials_are_not_sent_to_another_host(target, kept):
    request = urllib.request.Request("https://api.example/logs")
    request.add_header("Authorization", "Bearer secret")
    request.add_header("Private-Token", "secret")
    redirected = collector.StripAuthOnRedirect().redirect_request(request, None, 302, "Found", {}, target)
    assert redirected.has_header("Authorization") is kept
    assert redirected.has_header("Private-token") is kept


def test_discard_run_can_be_repeated_after_the_machine_was_restarted(tmp_path, clock):
    platform = FakePlatform()
    make(platform, tmp_path, clock).run(collector.build_plan(["discard", "1"], 1))
    make(platform, tmp_path, clock).run(collector.build_plan(["discard", "1"], 2), repeat_discard=True)
    assert [(row["phase"], row["run_index"], row["attempt"]) for row in read(tmp_path, "runs")] == [
        ("discard", "1", "1"), ("1", "1", "1"), ("discard", "1", "2"), ("1", "2", "1"),
    ]


@pytest.mark.parametrize("status", [408, 429, 500, 501, 502, 503, 504, 520, 522, 524, 525])
def test_every_temporary_status_is_retried(clock, status):
    platform = github_with_answers(clock, [collector.ApiError(status, "try later"), {"status": "completed"}])
    assert platform.is_finished("1") is True


@pytest.mark.parametrize("status", [501, 520, 524])
def test_trigger_survives_proxy_errors(tmp_path, clock, status):
    platform = FakePlatform()
    platform.trigger_errors = [collector.ApiError(status, "proxy error")]
    make(platform, tmp_path, clock).run(collector.build_plan(["1"], 1))
    assert len(read(tmp_path, "runs")) == 1


def test_html_answer_with_status_200_is_retried(clock):
    http = collector.Http("https://example.invalid", {}, clock.sleep)
    answers = [b"<html>checking your browser</html>", b'{"id": 1}']
    http.send = lambda method, path: (200, {}, answers.pop(0))
    assert http.get_json("/x") == {"id": 1}


def test_error_with_an_unreadable_body_is_still_an_api_error():
    class Broken:
        def read(self, size):
            raise ConnectionResetError("reset by peer")

    assert collector.read_error_body(Broken()) == "error body could not be read"


def github_with_answers(clock, answers):
    platform = collector.GitHub({"GITHUB_REPOSITORY": "owner/name", "GITHUB_TOKEN": "x"})
    platform.http.sleep = clock.sleep

    def send(method, path):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return 200, {}, collector.json.dumps(answer).encode()

    platform.http.send = send
    return platform


def test_run_that_is_not_visible_yet_is_asked_again(clock):
    platform = github_with_answers(clock, [collector.ApiError(404, "Not Found"), {"status": "queued"}])
    assert platform.is_finished("1") is False
    assert clock.now == 5


def test_run_that_never_appears_is_an_error(clock):
    platform = github_with_answers(clock, [collector.ApiError(404, "Not Found")] * 10)
    with pytest.raises(collector.ApiError):
        platform.is_finished("1")


def test_jobs_are_read_again_until_all_have_ended(clock):
    unfinished = {"jobs": [{"id": 1, "name": "deploy", "status": "in_progress", "conclusion": None}]}
    finished = {"jobs": [{"id": 1, "name": "deploy", "status": "completed", "conclusion": "skipped"}]}
    platform = github_with_answers(clock, [unfinished, finished, {"id": 1}])
    assert platform.fetch({"run_id": "1"})["jobs"] == finished["jobs"]
    assert clock.now == collector.POLL_SECONDS
