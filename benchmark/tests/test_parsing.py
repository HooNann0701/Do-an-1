import json
from pathlib import Path

import pytest

import trigger_and_collect as collector

FIXTURES = Path(__file__).parent / "fixtures"
FROZEN_SHA = "69f801ce3feb3b2ef02c05e61ff154e1bb82199a"
FIXTURE_DOWNLOADS = 12


def load(name):
    raw = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    platform = name.split("_")[0]
    return getattr(collector, f"parse_{platform}")(raw)


def rows(name, phase="1", run_index=2):
    run = load(name)
    item = collector.PlanItem(phase, run.cache, run.mode, run_index)
    run_row, job_rows = collector.make_rows(run, item, 1, "experiment-v1", run.commit_sha, FIXTURE_DOWNLOADS)
    return run_row, {row["step"]: row for row in job_rows}


def test_github_step_seconds_match_the_job_timestamps():
    run_row, _ = rows("github_long_wait")
    assert [run_row[f"{step.replace('-', '_')}_seconds"] for step in collector.STEPS] == [46, 86, 61, 52, 57, 36]
    assert run_row["commit_sha"] == FROZEN_SHA


def test_long_wait_is_separated_from_the_running_time():
    run_row, jobs = rows("github_long_wait")
    assert jobs["docker-image"]["wait_seconds"] == 68
    assert jobs["docker-image"]["duration_seconds"] == 57
    assert run_row["total_seconds"] == 421
    assert run_row["waiting_seconds"] == 83
    assert run_row["pipeline_formula_seconds"] == 338


def test_skipped_static_analysis_is_dropped():
    run = load("github_parallel_no_cache")
    assert sorted(job.step for job in run.jobs) == sorted(collector.STEPS)


def test_parallel_total_counts_overlapping_jobs_once():
    run_row, jobs = rows("github_parallel_no_cache", "2a")
    assert run_row["total_seconds"] == 327
    assert run_row["waiting_seconds"] == 12
    assert run_row["pipeline_formula_seconds"] == 416
    assert jobs["static-analysis"]["wait_seconds"] == 2
    assert jobs["package"]["ready_at"] == jobs["unit-test"]["finished_at"]


def test_github_cache_steps():
    _, cached = rows("github_parallel_cache", "2b")
    assert cached["build"]["cache_restore_seconds"] == 9
    assert cached["build"]["cache_save_seconds"] == 1
    _, uncached = rows("github_parallel_no_cache", "2a")
    assert uncached["build"]["cache_restore_seconds"] is None


def test_failed_run_keeps_the_failed_step_and_drops_the_steps_that_never_ran():
    run_row, jobs = rows("github_failed")
    assert run_row["status"] == "failed"
    assert run_row["failed_step"] == "build"
    assert run_row["validation"] == "not_successful"
    assert run_row["pipeline_formula_seconds"] is None
    assert list(jobs) == ["build"]


def test_cancelled_run_without_runner_has_no_timings():
    run_row, jobs = rows("github_cancelled")
    assert run_row["status"] == "cancelled"
    assert run_row["total_seconds"] is None
    assert run_row["maven_downloads"] is None
    assert jobs == {}


def test_gitlab_busy_time_matches_the_reported_duration():
    run_row, jobs = rows("gitlab_sequential_no_cache")
    assert run_row["platform_reported_seconds"] == 328
    assert run_row["total_seconds"] - run_row["waiting_seconds"] == pytest.approx(328, abs=0.5)
    assert jobs["deploy"]["wait_seconds"] == 11.312
    assert jobs["deploy"]["platform_queue_seconds"] == 2.975


def test_gitlab_sections_give_checkout_and_cache_time():
    _, jobs = rows("gitlab_parallel_cache", "2b")
    assert jobs["build"]["checkout_seconds"] == 2
    assert jobs["build"]["cache_restore_seconds"] == 4
    assert jobs["build"]["cache_save_seconds"] == 1
    assert jobs["docker-image"]["cache_restore_seconds"] is None


def test_jenkins_duration_excludes_the_wait_for_an_executor():
    run_row, jobs = rows("jenkins_sequential_no_cache")
    assert jobs["build"]["platform_queue_seconds"] == 0.728
    assert jobs["build"]["duration_seconds"] == 41.14
    assert run_row["commit_sha"] == FROZEN_SHA
    assert run_row["clean_docker_seconds"] == 6.476
    assert jobs["docker-image"]["clean_docker_seconds"] == 5.277


def test_jenkins_echoed_commands_are_not_counted_as_cleaning_time():
    text = "+ echo clean-maven took 16 ms\nclean-maven took 16 ms\n"
    assert collector.read_log_stats(text).clean_maven_seconds == 0.016


def test_jenkins_parallel_log_is_not_attributed_to_a_single_step():
    run_row, jobs = rows("jenkins_parallel_cache", "2b")
    assert run_row["maven_downloads"] == 0
    assert jobs["unit-test"]["maven_downloads"] is None
    assert jobs["package"]["maven_downloads"] == 0


def test_jenkins_uses_the_queue_time_when_known():
    raw = json.loads((FIXTURES / "jenkins_sequential_no_cache.json").read_text(encoding="utf-8"))
    raw["in_queue_since"] = raw["run"]["timestamp"] - 2000
    item = collector.PlanItem("1", "false", "sequential", 2)
    run_row, _ = collector.make_rows(collector.parse_jenkins(raw), item, 1, "experiment-v1", FROZEN_SHA, 12)
    assert run_row["queue_seconds"] == 6.998


@pytest.mark.parametrize("name", [
    "github_parallel_no_cache", "github_parallel_cache", "gitlab_sequential_no_cache",
    "gitlab_parallel_cache", "jenkins_sequential_no_cache", "jenkins_parallel_cache",
])
def test_rows_match_the_documented_columns(name):
    run_row, jobs = rows(name)
    assert set(run_row) == set(collector.RUN_COLUMNS)
    assert all(set(row) == set(collector.JOB_COLUMNS) for row in jobs.values())
    assert run_row["validation"] == "ok"
    readme = (Path(collector.__file__).parent / "data" / "README.md").read_text(encoding="utf-8")
    assert all(f"`{column}`" in readme for column in (*collector.RUN_COLUMNS, *collector.JOB_COLUMNS))


@pytest.mark.parametrize("change, expected", [
    ({"commit_sha": "0" * 40}, "sha_mismatch"),
    ({"commit_sha": ""}, "sha_mismatch"),
    ({"mode": "parallel"}, "variant_mismatch"),
    ({"logs": collector.LogStats(maven_downloads=11)}, "unexpected_download_count"),
    ({"logs": collector.LogStats()}, "missing_log"),
    ({}, "ok"),
])
def test_validation(change, expected):
    run = load("gitlab_sequential_no_cache")
    for name, value in change.items():
        setattr(run, name, value)
    item = collector.PlanItem("1", "false", "sequential", 2)
    assert collector.validate(run, item, FROZEN_SHA, FIXTURE_DOWNLOADS) == expected


def test_cache_miss_is_allowed_only_in_the_warmup():
    run = load("gitlab_parallel_cache")
    run.logs.maven_downloads = 40
    warmup = collector.PlanItem("2b", "true", "parallel", 1)
    measured = collector.PlanItem("2b", "true", "parallel", 2)
    assert collector.validate(run, warmup, run.commit_sha, FIXTURE_DOWNLOADS) == "ok"
    assert collector.validate(run, measured, run.commit_sha, FIXTURE_DOWNLOADS) == "cache_miss"
