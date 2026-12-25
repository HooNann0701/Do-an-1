import itertools

import numpy as np
import pandas as pd
import pytest

import analyze


def make_runs(runs_per_config=analyze.EXPECTED_RUNS, total=lambda platform, cache, mode, index: 100 + index):
    rows = []
    start = pd.Timestamp("2026-12-24T00:00:00Z")
    for platform in analyze.PLATFORMS:
        clock = start
        rows.append({"platform": platform, "phase": "discard", "cache": False, "mode": "sequential", "run_index": 1,
                     "is_warmup": True, "status": "success", "seconds": 100.0})
        for cache, mode in analyze.CONFIGS:
            phase = "2b" if cache else "1" if mode == "sequential" else "2a"
            for index in range(1, runs_per_config + 2):
                rows.append({"platform": platform, "phase": phase, "cache": cache, "mode": mode, "run_index": index,
                             "is_warmup": index == 1, "status": "success",
                             "seconds": float(total(platform, cache, mode, index))})
        for number, row in enumerate(item for item in rows if item["platform"] == platform):
            row["run_id"] = str(number)
            row["created_at"] = clock
            row["finished_at"] = clock + pd.Timedelta(seconds=row["seconds"])
            clock += pd.Timedelta(seconds=1000)
    table = pd.DataFrame(rows).rename(columns={"seconds": "total_seconds"})
    table["pipeline_formula_seconds"] = table["total_seconds"] - 10
    table["waiting_seconds"] = 10.0
    table["queue_seconds"] = 4.0
    table["validation"] = "ok"
    table["steps_overlap"] = True
    table["commit_sha"] = "abc"
    table["clean_docker_seconds"] = np.where(table["cache"], np.nan, 3.0)
    table["clean_maven_seconds"] = np.nan
    for column in analyze.STEP_COLUMNS.values():
        table[column] = 10.0
    return table


def test_select_valid_runs_drops_discard_warmup_and_failures():
    runs = make_runs()
    failed = runs.iloc[[5]].assign(status="failed", run_id="failed")
    valid = analyze.select_valid_runs(pd.concat([runs, failed], ignore_index=True))
    assert len(valid) == 3 * 4 * 20
    assert not valid["is_warmup"].any()
    assert set(valid["phase"]) == {"1", "2a", "2b"}
    assert "failed" not in set(valid["run_id"])


def test_select_valid_runs_rejects_missing_run():
    runs = make_runs()
    with pytest.raises(analyze.AnalysisError, match="expected 20 runs, found 19"):
        analyze.select_valid_runs(runs.drop(index=runs.index[-1]))


def test_select_valid_runs_rejects_duplicated_index():
    runs = make_runs()
    runs.loc[runs.index[-1], "run_index"] = 20
    with pytest.raises(analyze.AnalysisError, match="duplicated run_index"):
        analyze.select_valid_runs(runs)


def test_select_valid_runs_rejects_mixed_commits():
    runs = make_runs()
    runs.loc[runs.index[-1], "commit_sha"] = "def"
    with pytest.raises(analyze.AnalysisError, match="more than one commit"):
        analyze.select_valid_runs(runs)


def test_select_valid_runs_rejects_unexpected_validation():
    runs = make_runs()
    runs.loc[runs.index[-1], "validation"] = "missing_step"
    with pytest.raises(analyze.AnalysisError, match="unexpected validation values: missing_step"):
        analyze.select_valid_runs(runs)


def test_describe_uses_sample_deviation_and_interpolated_percentile():
    result = analyze.describe([1, 2, 3, 4, np.nan])
    assert result["n"] == 4
    assert result["median_seconds"] == 2.5
    assert result["sd_seconds"] == pytest.approx(1.2909944)
    assert result["p95_seconds"] == pytest.approx(3.85)


def test_describe_empty_group():
    result = analyze.describe([np.nan, np.nan])
    assert result["n"] == 0
    assert np.isnan(result["median_seconds"])


def test_holm_matches_hand_calculation():
    assert analyze.holm([0.01, 0.04, 0.03, 0.005]) == pytest.approx([0.03, 0.06, 0.06, 0.02])


def test_holm_never_exceeds_one():
    assert analyze.holm([0.6, 0.9]) == pytest.approx([1.0, 1.0])


def test_cliffs_delta():
    assert analyze.cliffs_delta([4, 5, 6], [1, 2, 3]) == 1
    assert analyze.cliffs_delta([1, 2, 3], [4, 5, 6]) == -1
    assert analyze.cliffs_delta([1, 2], [1, 2]) == 0
    assert analyze.cliffs_delta([1, 3], [2, 2]) == 0
    assert analyze.cliffs_delta([2, 3], [1, 2]) == 0.75


@pytest.mark.parametrize("delta, expected", [
    (0.1, "negligible"), (-0.2, "small"), (0.4, "medium"), (-0.474, "large"),
])
def test_effect_magnitude(delta, expected):
    assert analyze.effect_magnitude(delta) == expected


def test_compare_reports_reduction_from_first_to_second():
    result = analyze.compare([200, 201, 202, 203, 204], [150, 151, 152, 153, 154])
    assert result["difference_seconds"] == 50
    assert result["difference_percent"] == pytest.approx(100 * 50 / 202)
    assert result["difference_ci_low_seconds"] <= 50 <= result["difference_ci_high_seconds"]
    assert result["cliffs_delta"] == 1


def test_compare_is_repeatable():
    first, second = np.arange(20) + 5.0, np.arange(20) * 1.1
    assert analyze.compare(first, second) == analyze.compare(first, second)


def test_effects_keep_direction_and_family_size():
    seconds = {(False, "sequential"): 300, (False, "parallel"): 280, (True, "sequential"): 200, (True, "parallel"): 190}
    shift = {"github": 60, "gitlab": 30, "jenkins": 0}
    valid = analyze.select_valid_runs(
        make_runs(total=lambda platform, cache, mode, index: seconds[cache, mode] + shift[platform] + index / 10))
    cache = analyze.cache_effect(valid, ("total_seconds",))
    parallel = analyze.parallel_effect(valid, ("total_seconds",))
    pairs = analyze.platform_pairs(valid, ("total_seconds",))
    assert len(cache) == 6 and len(parallel) == 6 and len(pairs) == 12
    assert cache.query("mode == 'sequential'")["difference_seconds"].tolist() == pytest.approx([100, 100, 100])
    assert parallel.query("cache == False")["difference_seconds"].tolist() == pytest.approx([20, 20, 20])
    assert pairs.query("first == 'github' and second == 'jenkins'")["difference_seconds"].tolist() == pytest.approx([60] * 4)
    assert (cache["p_holm"] >= cache["p_value"]).all()
    assert cache["significant"].all()


def test_sensitivity_lists_only_changed_comparisons():
    runs = make_runs(total=lambda platform, cache, mode, index: 300 - 100 * cache + index)
    affected = (runs["platform"] == "github") & (runs["phase"] == "2b") & (runs["run_index"] > 16)
    runs.loc[affected, "validation"] = "cache_miss"
    table = analyze.sensitivity(analyze.select_valid_runs(runs))
    missed = table[(table["check"] == "without_cache_miss") & (table["question"] == "cache")]
    assert set(missed["platform"]) == {"github"}
    assert set(missed["n_second_check"]) == {15}
    cleaned = table[(table["check"] == "without_cleaning_time") & (table["question"] == "cache")]
    assert (cleaned["difference_seconds_main"] - cleaned["difference_seconds_check"]).tolist() == pytest.approx([3] * 6)


def test_slow_pace_only_keeps_jenkins_and_late_runs():
    valid = analyze.select_valid_runs(make_runs())
    valid.loc[valid["phase"] == "1", "created_at"] = analyze.SLOW_PACE_START - pd.Timedelta(hours=1)
    late = (valid["phase"] == "1") & (valid["run_index"] >= 17)
    valid.loc[late, "created_at"] = analyze.SLOW_PACE_START + pd.Timedelta(hours=1)
    counts = analyze.slow_pace_only(valid).query("phase == '1'").groupby("platform").size()
    assert counts.to_dict() == {"github": 5, "gitlab": 5, "jenkins": 20}


def test_pace_checks_compare_runs_at_the_same_pace():
    valid = analyze.select_valid_runs(make_runs(total=lambda platform, cache, mode, index: 300 - 100 * cache + index))
    valid["created_at"] = analyze.SLOW_PACE_START - pd.Timedelta(hours=1)
    late = (valid["phase"] == "2a") | (valid["phase"] == "1") & (valid["platform"] != "jenkins") & (valid["run_index"] >= 17)
    valid.loc[late, "created_at"] = analyze.SLOW_PACE_START + pd.Timedelta(hours=1)
    table = analyze.sensitivity(valid)
    slow = table[table["check"] == "slow_pace_only"]
    assert set(slow["question"]) == {"platform", "parallel"}
    assert "jenkins" not in set(slow["first"]) | set(slow["second"]) | set(slow["platform"].dropna())
    fast = table[(table["check"] == "fast_pace_only") & (table["question"] == "cache")]
    assert set(fast["platform"]) == {"github", "gitlab"} and set(fast["mode"]) == {"sequential"}
    assert set(fast["n_first_check"]) == {15}


def test_mark_overlap_finds_steps_that_ran_one_after_another():
    base = pd.Timestamp("2026-12-24T00:00:00Z")
    jobs = pd.DataFrame([
        {"platform": "github", "run_id": run, "step": step, "started_at": base + pd.Timedelta(seconds=start),
         "finished_at": base + pd.Timedelta(seconds=start + 100), "duration_seconds": 100.0}
        for run, step, start in [("1", "unit-test", 0), ("1", "static-analysis", 5), ("2", "unit-test", 99),
                                 ("2", "static-analysis", 0), ("3", "unit-test", 104), ("3", "static-analysis", 0)]])
    valid = pd.DataFrame({"platform": "github", "run_id": ["1", "2", "3"], "mode": "parallel"})
    marked = analyze.mark_overlap(valid, jobs)
    assert marked["steps_overlap"].tolist() == [True, False, False]
    assert analyze.without_missed_overlap(marked)["run_id"].tolist() == ["1"]


def make_samples(times, cpu):
    samples = pd.DataFrame({"sampled_at": pd.to_datetime(times, utc=True)})
    for column in analyze.RESOURCE_COLUMNS:
        samples[column] = np.nan
    samples["host_cpu_percent"] = cpu
    return samples


def test_usage_per_run_uses_samples_inside_the_run_and_skips_blanks():
    base = pd.Timestamp("2026-12-24T00:00:00Z")
    samples = make_samples([base + pd.Timedelta(seconds=2 * index) for index in range(6)], [5, 10, 30, np.nan, 50, 90])
    runs = pd.DataFrame({"run_id": ["1"], "created_at": [base + pd.Timedelta(seconds=2)],
                         "finished_at": [base + pd.Timedelta(seconds=8)]})
    usage = analyze.usage_per_run(runs, samples).iloc[0]
    assert usage["samples"] == 4
    assert usage["host_cpu_percent_mean"] == 30
    assert usage["host_cpu_percent_peak"] == 50
    assert np.isnan(usage["controller_cpu_percent_mean"])


def test_usage_per_run_rejects_run_without_samples():
    base = pd.Timestamp("2026-12-24T00:00:00Z")
    runs = pd.DataFrame({"run_id": ["1"], "created_at": [base + pd.Timedelta(hours=1)],
                         "finished_at": [base + pd.Timedelta(hours=2)]})
    with pytest.raises(analyze.AnalysisError, match="no resource samples"):
        analyze.usage_per_run(runs, make_samples([base], [1]))


def test_idle_samples_keep_distance_from_every_run():
    base = pd.Timestamp("2026-12-24T00:00:00Z")
    seconds = [0, 39, 40, 100, 200, 260, 261, 500]
    samples = make_samples([base + pd.Timedelta(seconds=value) for value in seconds], seconds)
    runs = pd.DataFrame({"created_at": [base + pd.Timedelta(seconds=100)], "finished_at": [base + pd.Timedelta(seconds=200)]})
    assert analyze.idle_samples(runs, samples)["host_cpu_percent"].tolist() == [0, 39, 261, 500]


def test_overhead_splits_waiting_time():
    valid = analyze.select_valid_runs(make_runs())
    jobs = pd.DataFrame([
        {"platform": row.platform, "run_id": row.run_id, "setup_seconds": np.nan if row.platform == "jenkins" else 2.0,
         "checkout_seconds": 1.0, "cache_restore_seconds": np.nan, "cache_save_seconds": np.nan}
        for row, _ in itertools.product(valid.itertuples(), range(6))])
    table = analyze.overhead_table(valid, jobs).query("cache == False and mode == 'sequential'")
    median = table.set_index(["component", "platform"])["median_seconds"]
    assert median["first_wait_seconds", "github"] == 4
    assert median["between_wait_seconds", "github"] == 6
    assert median["setup_seconds", "github"] == 12
    assert np.isnan(median["setup_seconds", "jenkins"])


@pytest.mark.parametrize("value, digits, expected", [
    (366.5, 0, "367"), (350.5, 0, "351"), (1156.681, 0, "1.157"), (0.467, 1, "0,5"), (99.75, 1, "99,8"), (18.4495, 1, "18,4"),
    (2447.45, 1, "2.447,5"), (0.1 + 0.2, 1, "0,3"), (np.nan, 0, "–"),
])
def test_vietnamese_number(value, digits, expected):
    assert analyze.vietnamese_number(value, digits) == expected


MAVEN_LOG = "[INFO] Total time:  {} \n"


def github_raw():
    def job(name, steps):
        return {"name": name, "conclusion": "success", "steps": [
            {"name": step, "started_at": f"2026-12-24T00:00:{start:02}Z", "completed_at": f"2026-12-24T00:00:{end:02}Z"}
            for step, start, end in steps]}

    jobs = [job("build", [("Set up job", 2, 5), ("Compile", 5, 25), ("Complete job", 25, 25)]),
            job("unit-test", [("Run tests", 0, 40)]),
            job("static-analysis", [("Upload static analysis reports", 10, 13)]),
            {"name": "static-analysis", "conclusion": "skipped", "steps": []},
            job("package", [("Upload jar", 10, 16)]),
            job("docker-image", [("Download jar", 3, 13), ("Push image", 13, 30)]),
            job("deploy", [("Check health", 0, 9)])]
    logs = {"build": "17.845 s", "unit-test": "01:02 min", "static-analysis": "33.2 s", "package": "20 s"}
    return {"jobs": jobs, "logs": {name: MAVEN_LOG.format(time) for name, time in logs.items()}}


def by_step(rows, column):
    return {row["step"]: row[column] for row in rows}


def test_read_log_times_of_github():
    rows = analyze.read_log_times("github", github_raw())
    maven = by_step(rows, "maven_seconds")
    assert [maven[step] for step in analyze.MAVEN_STEPS] == [17.845, 62, 33.2, 20.0]
    assert np.isnan(maven["deploy"])
    assert by_step(rows, "artifact_seconds") == {
        "build": 0, "unit-test": 0, "static-analysis": 3, "package": 6, "docker-image": 10, "deploy": 0}
    assert by_step(rows, "measured_seconds")["build"] == 23


def test_read_log_times_of_gitlab():
    def line(second, stream, text):
        return f"2026-12-24T00:00:{second:06.3f}Z {stream}O {text}\n"

    def section(name, start, end):
        return line(start, "00", f"section_start:{1000 + start}:{name}") + line(end, "00", f"section_end:{1000 + end}:{name}")

    script = (line(12, "00", "section_start:1012:step_script") + line(12.2, "00", "Using docker image")
              + line(12.5, "01", "$ ./mvnw") + line(28, "01", MAVEN_LOG.format("10.5 s").strip())
              + line(30, "00", "section_end:1030:step_script"))
    logs = {step: section("prepare_executor", 0, 1) + script for step in analyze.STEPS}
    for step in analyze.DOCKER_STEPS:
        logs[step] = logs[step].replace("Total time", "Push time")
    logs["package"] += section("upload_artifacts_on_success", 30, 35)
    logs["docker-image"] = section("download_artifacts", 2, 10) + logs["docker-image"]
    rows = analyze.read_log_times("gitlab", {"jobs": [{"name": step} for step in analyze.STEPS], "logs": logs})
    assert by_step(rows, "maven_seconds")["package"] == 10.5
    assert by_step(rows, "artifact_seconds")["package"] == 5
    assert by_step(rows, "artifact_seconds")["docker-image"] == 8
    assert by_step(rows, "measured_seconds")["build"] == 30 - 0.5 - 2
    assert by_step(rows, "measured_seconds")["package"] == 35 - 0.5 - 2


def test_gitlab_container_time_needs_the_job_script():
    with pytest.raises(analyze.AnalysisError, match="job script not found"):
        analyze.gitlab_container_seconds("2026-12-24T00:00:00.000Z 00O section_start:1:step_script\n")


def test_read_log_times_of_jenkins():
    stages = [{"name": step, "stageFlowNodes": [{"name": "Shell Script", "durationMillis": 2500}]}
              for step in analyze.STEPS]
    stages[3]["stageFlowNodes"].append(
        {"name": "Stash some files to be used later in the build", "durationMillis": 4700})
    console = "".join(MAVEN_LOG.format(time) for time in ("1.0 s", "2.0 s", "3.0 s", "4.0 s"))
    rows = analyze.read_log_times("jenkins", {"jobs": stages, "logs": {"console": console}})
    assert by_step(rows, "maven_seconds")["package"] == 4
    assert by_step(rows, "artifact_seconds")["package"] == 4.7
    assert by_step(rows, "measured_seconds")["package"] == pytest.approx(7.2)


def test_read_log_times_rejects_missing_maven_command():
    raw = github_raw()
    raw["logs"]["package"] = "BUILD FAILURE"
    with pytest.raises(analyze.AnalysisError, match="six steps and four Maven commands"):
        analyze.read_log_times("github", raw)


def test_breakdown_adds_up_to_total_time():
    valid = pd.DataFrame([{"platform": "github", "run_id": "1", "cache": True, "mode": "sequential",
                           "waiting_seconds": 7.0, "total_seconds": 187.0}])
    jobs = pd.DataFrame([{"platform": "github", "run_id": "1", "step": step, "duration_seconds": 30.0,
                          "setup_seconds": 2.0, "checkout_seconds": 1.0,
                          "cache_restore_seconds": 4.0 if step in analyze.MAVEN_STEPS else np.nan,
                          "cache_save_seconds": np.nan} for step in analyze.STEPS])
    log_times = pd.DataFrame([{"platform": "github", "run_id": "1", "step": step, "measured_seconds": 25.0,
                               "maven_seconds": 15.0 if step in analyze.MAVEN_STEPS else np.nan,
                               "artifact_seconds": 2.0 if step in ("package", "docker-image") else 0.0}
                              for step in analyze.STEPS])
    row = analyze.breakdown_runs(valid, jobs, log_times).iloc[0]
    assert row["job_edge_seconds"] == 30
    assert row["preparation_seconds"] == 18
    assert row["cache_seconds"] == 16
    assert row["maven_seconds"] == 60
    assert row["artifact_seconds"] == 4
    assert row["docker_seconds"] == 42
    assert row["other_seconds"] == 10
    assert row["orchestration_seconds"] + row["work_seconds"] == row["total_seconds"]
    with pytest.raises(analyze.AnalysisError, match="does not cover every sequential run"):
        analyze.breakdown_runs(valid, jobs, log_times.iloc[1:])
    with pytest.raises(analyze.AnalysisError, match="do not add up"):
        analyze.breakdown_runs(valid.assign(total_seconds=200.0), jobs, log_times)


def test_real_data_gives_the_same_tables_twice(tmp_path):
    outputs = []
    for name in ("first", "second"):
        assert analyze.main(["--output", str(tmp_path / name), "--no-figures"]) == 0
        outputs.append({path.name: path.read_bytes() for path in sorted((tmp_path / name).glob("*.csv"))})
    assert outputs[0] == outputs[1]
    assert len(outputs[0]) == 13


def test_missing_data_reports_an_error(tmp_path, capsys):
    assert analyze.main(["--data", str(tmp_path), "--output", str(tmp_path / "results")]) == 1
    assert "missing data file" in capsys.readouterr().err
