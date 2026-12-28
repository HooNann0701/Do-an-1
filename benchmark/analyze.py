import argparse
import gzip
import itertools
import json
import re
import sys
import warnings
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator
from scipy import stats

from trigger_and_collect import STEPS

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
RESULTS_DIR = BASE_DIR / "results"

PLATFORMS = ("github", "gitlab", "jenkins")
PLATFORM_LABELS = {"github": "GitHub Actions", "gitlab": "GitLab CI", "jenkins": "Jenkins"}
PLATFORM_COLORS = {"github": "#257de0", "gitlab": "#f47230", "jenkins": "#00b894"}
MODES = ("sequential", "parallel")
MODE_LABELS = {"sequential": "Tuần tự", "parallel": "Song song"}
CACHE_LABELS = {False: "Không cache", True: "Có cache"}
CONFIGS = tuple((cache, mode) for cache in (False, True) for mode in MODES)

EXPECTED_RUNS = 20
ALPHA = 0.05
BOOTSTRAP_RESAMPLES = 10_000
SEED = 20261225
IDLE_MARGIN_SECONDS = 60
ACCEPTED_VALIDATIONS = ("ok", "cache_miss")

TOTAL = "total_seconds"
FORMULA = "pipeline_formula_seconds"
TEST_METRICS = (TOTAL, FORMULA)
STEP_COLUMNS = {step: step.replace("-", "_") + "_seconds" for step in STEPS}

SLOW_PACE_START = pd.Timestamp("2026-12-24T02:30:00Z")
PACE_CHANGE = pd.Timestamp("2026-12-24T17:20:00Z")
BLOCK_START = pd.Timestamp("2026-12-23T20:14:00Z")
BLOCK_END = pd.Timestamp("2026-12-23T22:32:00Z")
LOCAL_TIMEZONE = "Asia/Ho_Chi_Minh"

OVERHEAD_COMPONENTS = (
    ("first_wait_seconds", "Chờ trước bước đầu"),
    ("between_wait_seconds", "Chờ giữa các bước"),
    ("setup_seconds", "Khởi tạo môi trường"),
    ("checkout_seconds", "Lấy mã nguồn"),
    ("cache_restore_seconds", "Khôi phục cache"),
    ("cache_save_seconds", "Lưu cache"),
)

MAVEN_STEPS = ("build", "unit-test", "static-analysis", "package")
DOCKER_STEPS = ("docker-image", "deploy")
MAVEN_TOTAL_TIME = re.compile(r"Total time:\s+(?:(\d+):(\d+) min|([\d.]+) s\b)")
GITLAB_SECTION = re.compile(r"section_(start|end):(\d+):(\w+)")
GITLAB_LINE = re.compile(r"^(\S+Z) (\d\d)[OE]")
ARTIFACT_OPERATIONS = {
    "github": ("Upload static analysis reports", "Upload jar", "Download jar"),
    "gitlab": ("upload_artifacts_on_success", "download_artifacts"),
    "jenkins": ("Stash some files to be used later in the build", "Archive the artifacts",
                "Restore files previously stashed"),
}
ORCHESTRATION_COMPONENTS = (
    "waiting_seconds",
    "job_edge_seconds",
    "preparation_seconds",
    "cache_seconds",
    "artifact_seconds",
)
WORK_COMPONENTS = ("maven_seconds", "docker_seconds", "other_seconds")

RESOURCE_COLUMNS = (
    "host_cpu_percent",
    "host_memory_used_mb",
    "runner_cpu_percent",
    "runner_memory_mb",
    "controller_cpu_percent",
    "controller_memory_mb",
    "docker_engine_cpu_percent",
    "docker_engine_memory_mb",
    "staging_cpu_percent",
    "staging_memory_mb",
)

INK = "#191919"
MUTED_INK = "#666666"
GRID = "#e7e7e7"
NEUTRAL = "#c4c4c4"
UNIT_TEST_COLOR = "#6a4ce2"
STATIC_ANALYSIS_COLOR = "#ee7fac"
FIGURE_WIDTH = 6.3


class AnalysisError(Exception):
    pass


def load_table(kind, data_dir=DATA_DIR):
    frames = []
    for platform in PLATFORMS:
        path = Path(data_dir) / f"{kind}_{platform}.csv"
        if not path.exists():
            raise AnalysisError(f"missing data file: {path}")
        frames.append(pd.read_csv(path, dtype={"run_id": str, "phase": str}))
    table = pd.concat(frames, ignore_index=True)
    for column in table.columns:
        if column.endswith("_at"):
            table[column] = pd.to_datetime(table[column], utc=True, format="ISO8601")
    return table


def select_valid_runs(runs, expected=EXPECTED_RUNS):
    valid = runs[(runs["status"] == "success") & (runs["phase"] != "discard") & ~runs["is_warmup"].astype(bool)]
    if valid["commit_sha"].nunique() != 1:
        raise AnalysisError("runs come from more than one commit")
    unexpected = sorted(set(valid["validation"]) - set(ACCEPTED_VALIDATIONS))
    if unexpected:
        raise AnalysisError(f"unexpected validation values: {', '.join(unexpected)}")
    for platform in PLATFORMS:
        for cache, mode in CONFIGS:
            group = pick(valid, platform, cache, mode)
            name = f"{platform} cache={cache} mode={mode}"
            if len(group) != expected:
                raise AnalysisError(f"{name}: expected {expected} runs, found {len(group)}")
            if group["run_index"].duplicated().any():
                raise AnalysisError(f"{name}: duplicated run_index")
    return valid.reset_index(drop=True)


def pick(table, platform, cache, mode):
    return table[(table["platform"] == platform) & (table["cache"] == cache) & (table["mode"] == mode)]


def describe(values):
    values = np.asarray(values, dtype=float)
    values = values[~np.isnan(values)]
    if len(values) == 0:
        return {"n": 0, "median_seconds": np.nan, "mean_seconds": np.nan, "sd_seconds": np.nan,
                "p95_seconds": np.nan, "min_seconds": np.nan, "max_seconds": np.nan}
    return {
        "n": len(values),
        "median_seconds": np.median(values),
        "mean_seconds": np.mean(values),
        "sd_seconds": np.std(values, ddof=1) if len(values) > 1 else np.nan,
        "p95_seconds": np.percentile(values, 95),
        "min_seconds": np.min(values),
        "max_seconds": np.max(values),
    }


def holm(p_values):
    p_values = np.asarray(p_values, dtype=float)
    order = np.argsort(p_values, kind="stable")
    adjusted = np.empty(len(p_values))
    running = 0.0
    for rank, index in enumerate(order):
        running = max(running, min(1.0, (len(p_values) - rank) * p_values[index]))
        adjusted[index] = running
    return adjusted


def cliffs_delta(first, second):
    difference = np.sign(np.subtract.outer(np.asarray(first, dtype=float), np.asarray(second, dtype=float)))
    return float(difference.mean())


def effect_magnitude(delta):
    size = abs(delta)
    if size < 0.147:
        return "negligible"
    if size < 0.33:
        return "small"
    if size < 0.474:
        return "medium"
    return "large"


def bootstrap_median_difference(first, second, resamples=BOOTSTRAP_RESAMPLES, seed=SEED):
    first = np.asarray(first, dtype=float)
    second = np.asarray(second, dtype=float)
    generator = np.random.default_rng(seed)
    first_medians = np.median(generator.choice(first, (resamples, len(first))), axis=1)
    second_medians = np.median(generator.choice(second, (resamples, len(second))), axis=1)
    low, high = np.percentile(first_medians - second_medians, [2.5, 97.5])
    return float(low), float(high)


def compare(first, second):
    first = np.asarray(first, dtype=float)
    second = np.asarray(second, dtype=float)
    first_median, second_median = np.median(first), np.median(second)
    low, high = bootstrap_median_difference(first, second)
    delta = cliffs_delta(first, second)
    test = stats.mannwhitneyu(first, second, alternative="two-sided")
    return {
        "n_first": len(first),
        "n_second": len(second),
        "median_first_seconds": first_median,
        "median_second_seconds": second_median,
        "difference_seconds": first_median - second_median,
        "difference_ci_low_seconds": low,
        "difference_ci_high_seconds": high,
        "difference_percent": 100 * (first_median - second_median) / first_median,
        "u_statistic": test.statistic,
        "p_value": test.pvalue,
        "cliffs_delta": delta,
        "effect_magnitude": effect_magnitude(delta),
    }


def finish_family(rows):
    adjusted = holm([row["p_value"] for row in rows])
    for row, value in zip(rows, adjusted):
        row["p_holm"] = value
        row["significant"] = bool(value < ALPHA)
    return rows


def summary_table(valid):
    rows = []
    for metric in (TOTAL, FORMULA, "waiting_seconds"):
        for cache, mode in CONFIGS:
            for platform in PLATFORMS:
                values = pick(valid, platform, cache, mode)[metric]
                rows.append({"metric": metric, "platform": platform, "cache": cache, "mode": mode, **describe(values)})
    return pd.DataFrame(rows)


def stage_table(valid):
    rows = []
    for step, column in STEP_COLUMNS.items():
        for cache, mode in CONFIGS:
            for platform in PLATFORMS:
                values = pick(valid, platform, cache, mode)[column]
                rows.append({"step": step, "platform": platform, "cache": cache, "mode": mode, **describe(values)})
    return pd.DataFrame(rows)


def platform_tests(valid, metrics=TEST_METRICS):
    rows = []
    for metric in metrics:
        family = []
        for cache, mode in CONFIGS:
            groups = [pick(valid, platform, cache, mode)[metric].to_numpy(dtype=float) for platform in PLATFORMS]
            result = stats.kruskal(*groups)
            total = sum(len(group) for group in groups)
            family.append({
                "metric": metric,
                "cache": cache,
                "mode": mode,
                "n": total,
                "h_statistic": result.statistic,
                "p_value": result.pvalue,
                "epsilon_squared": result.statistic / (total - 1),
            })
        rows += finish_family(family)
    return pd.DataFrame(rows)


def platform_pairs(valid, metrics=TEST_METRICS):
    rows = []
    for metric in metrics:
        family = []
        for cache, mode in CONFIGS:
            for first, second in itertools.combinations(PLATFORMS, 2):
                family.append({
                    "metric": metric,
                    "cache": cache,
                    "mode": mode,
                    "first": first,
                    "second": second,
                    **compare(pick(valid, first, cache, mode)[metric], pick(valid, second, cache, mode)[metric]),
                })
        rows += finish_family(family)
    return pd.DataFrame(rows)


def cache_effect(valid, metrics=TEST_METRICS):
    rows = []
    for metric in metrics:
        family = []
        for mode in MODES:
            for platform in PLATFORMS:
                family.append({
                    "metric": metric,
                    "platform": platform,
                    "mode": mode,
                    "first": "no_cache",
                    "second": "cache",
                    **compare(pick(valid, platform, False, mode)[metric], pick(valid, platform, True, mode)[metric]),
                })
        rows += finish_family(family)
    return pd.DataFrame(rows)


def parallel_effect(valid, metrics=TEST_METRICS):
    rows = []
    for metric in metrics:
        family = []
        for cache in (False, True):
            for platform in PLATFORMS:
                family.append({
                    "metric": metric,
                    "platform": platform,
                    "cache": cache,
                    "first": "sequential",
                    "second": "parallel",
                    **compare(pick(valid, platform, cache, "sequential")[metric],
                              pick(valid, platform, cache, "parallel")[metric]),
                })
        rows += finish_family(family)
    return pd.DataFrame(rows)


COMPARISONS = {
    "platform": (platform_pairs, ["cache", "mode", "first", "second"]),
    "cache": (cache_effect, ["platform", "mode", "first", "second"]),
    "parallel": (parallel_effect, ["platform", "cache", "first", "second"]),
}


def without_cache_miss(valid):
    return valid[valid["validation"] != "cache_miss"]


def without_cleaning_time(valid):
    cleaning = valid[["clean_docker_seconds", "clean_maven_seconds"]].fillna(0).sum(axis=1)
    return valid.assign(**{TOTAL: valid[TOTAL] - cleaning})


def slow_pace_only(valid):
    fast = (valid["phase"] == "1") & (valid["platform"] != "jenkins") & (valid["created_at"] < SLOW_PACE_START)
    return valid[~fast]


def fast_pace_only(valid):
    slow = (valid["phase"] == "1") & (valid["created_at"] >= SLOW_PACE_START)
    return valid[~slow]


def without_missed_overlap(valid):
    return valid[(valid["mode"] == "sequential") | valid["steps_overlap"].astype(bool)]


def every_row(table):
    return table


def without_jenkins(table):
    return table[(table["first"] != "jenkins") & (table["second"] != "jenkins")]


CHECKS = {
    "without_cache_miss": (without_cache_miss, {"platform": every_row, "cache": every_row, "parallel": every_row}),
    "without_cleaning_time": (without_cleaning_time, {"platform": every_row, "cache": every_row, "parallel": every_row}),
    "without_missed_overlap": (without_missed_overlap, {"platform": every_row, "cache": every_row, "parallel": every_row}),
    "fast_pace_only": (fast_pace_only, {"platform": every_row, "cache": every_row}),
    "slow_pace_only": (slow_pace_only, {"platform": without_jenkins, "parallel": every_row}),
}


def mark_overlap(valid, jobs):
    steps = jobs[jobs["step"].isin(["unit-test", "static-analysis"])].groupby(["platform", "run_id"])
    overlap = (steps["finished_at"].min() - steps["started_at"].max()).dt.total_seconds()
    marked = pd.DataFrame({"steps_overlap": overlap >= steps["duration_seconds"].min() / 2}).reset_index()
    return valid.merge(marked, on=["platform", "run_id"], how="left", validate="one_to_one")


def sensitivity(valid):
    kept = ["n_first", "n_second", "difference_seconds", "difference_percent", "p_holm", "significant"]
    frames = []
    for question, (function, keys) in COMPARISONS.items():
        main = function(valid, (TOTAL,))[keys + kept]
        for check, (transform, questions) in CHECKS.items():
            if question not in questions:
                continue
            checked = questions[question](function(transform(valid), (TOTAL,)))[keys + kept]
            merged = main.merge(checked, on=keys, suffixes=("_main", "_check"), validate="one_to_one")
            changed = (merged["n_first_main"] != merged["n_first_check"]) | (
                merged["n_second_main"] != merged["n_second_check"]) | (
                merged["difference_seconds_main"].round(6) != merged["difference_seconds_check"].round(6))
            merged = merged[changed].copy()
            merged.insert(0, "question", question)
            merged.insert(0, "check", check)
            same_sign = np.sign(merged["difference_seconds_main"]) == np.sign(merged["difference_seconds_check"])
            both_significant = merged["significant_main"] & merged["significant_check"]
            neither_significant = ~merged["significant_main"] & ~merged["significant_check"]
            merged["difference_change_seconds"] = merged["difference_seconds_check"] - merged["difference_seconds_main"]
            merged["same_conclusion"] = (both_significant & same_sign) | neither_significant
            frames.append(merged)
    columns = ["check", "question", "platform", "cache", "mode", "first", "second"]
    table = pd.concat(frames, ignore_index=True)
    return table[columns + [column for column in table.columns if column not in columns]]


def pace_checks(valid):
    rows = []
    for platform in ("github", "gitlab"):
        sequential = pick(valid, platform, False, "sequential")
        parallel = pick(valid, platform, False, "parallel")
        for name, table, limit in (
            ("back_to_back_vs_55_minutes", sequential, SLOW_PACE_START),
            ("55_minutes_vs_41_minutes", parallel, PACE_CHANGE),
        ):
            before = table[table["created_at"] < limit][TOTAL]
            after = table[table["created_at"] >= limit][TOTAL]
            rows.append({"comparison": name, "platform": platform, "cache": False,
                         "mode": table["mode"].iloc[0], **compare(before, after)})
    return pd.DataFrame(finish_family(rows))


def overhead_runs(valid, jobs):
    columns = ["setup_seconds", "checkout_seconds", "cache_restore_seconds", "cache_save_seconds"]
    sums = jobs.groupby(["platform", "run_id"])[columns].sum(min_count=1).reset_index()
    table = valid[["platform", "run_id", "cache", "mode", "queue_seconds", "waiting_seconds"]].merge(
        sums, on=["platform", "run_id"], validate="one_to_one")
    table["first_wait_seconds"] = table["queue_seconds"]
    table["between_wait_seconds"] = table["waiting_seconds"] - table["queue_seconds"]
    return table


def overhead_table(valid, jobs):
    table = overhead_runs(valid, jobs)
    rows = []
    for component, _ in OVERHEAD_COMPONENTS:
        for cache, mode in CONFIGS:
            for platform in PLATFORMS:
                values = pick(table, platform, cache, mode)[component]
                rows.append({"component": component, "platform": platform, "cache": cache, "mode": mode,
                             **describe(values)})
    return pd.DataFrame(rows)


def read_maven_seconds(text):
    return [int(minutes) * 60 + int(seconds) if minutes else float(short)
            for minutes, seconds, short in MAVEN_TOTAL_TIME.findall(text)]


def github_operations(job):
    times = [(step["name"], pd.Timestamp(step["started_at"]), pd.Timestamp(step["completed_at"]))
             for step in job["steps"]]
    operations = [(name, (end - start).total_seconds()) for name, start, end in times]
    return operations, (times[-1][2] - times[0][1]).total_seconds()


def gitlab_container_seconds(text):
    opened = closed = first = last = None
    for line in text.splitlines():
        found = GITLAB_LINE.match(line)
        if not found:
            continue
        time = pd.Timestamp(found.group(1))
        if ":step_script" in line and "section_start:" in line:
            opened = time
        elif ":step_script" in line and "section_end:" in line:
            closed = time
        elif opened is not None and closed is None and found.group(2) != "00":
            first = first or time
            last = time
    if closed is None or first is None:
        raise AnalysisError("gitlab: job script not found in the log")
    return ((first - opened) + (closed - last)).total_seconds()


def gitlab_operations(text):
    started, operations, marks = {}, [], []
    for kind, seconds, section in GITLAB_SECTION.findall(text):
        marks.append(int(seconds))
        if kind == "start":
            started[section] = int(seconds)
        else:
            operations.append((section, float(int(seconds) - started[section])))
    return operations, max(marks) - min(marks) - gitlab_container_seconds(text)


def jenkins_operations(stage):
    operations = [(node["name"], node["durationMillis"] / 1000) for node in stage["stageFlowNodes"]]
    return operations, sum(seconds for _, seconds in operations)


def read_log_times(platform, raw):
    logs = raw["logs"]
    if platform == "github":
        jobs = {job["name"]: github_operations(job) for job in raw["jobs"] if job["conclusion"] == "success"}
    elif platform == "gitlab":
        jobs = {job["name"]: gitlab_operations(logs[job["name"]]) for job in raw["jobs"]}
    else:
        jobs = {stage["name"]: jenkins_operations(stage) for stage in raw["jobs"]}
    if platform == "jenkins":
        maven = read_maven_seconds(logs["console"])
    else:
        maven = [seconds for step in MAVEN_STEPS for seconds in read_maven_seconds(logs[step])]
    if set(jobs) != set(STEPS) or len(maven) != len(MAVEN_STEPS):
        raise AnalysisError(f"{platform}: raw data does not hold six steps and four Maven commands")
    maven = dict(zip(MAVEN_STEPS, maven))
    rows = []
    for step in STEPS:
        operations, measured = jobs[step]
        artifact = sum(seconds for name, seconds in operations if name in ARTIFACT_OPERATIONS[platform])
        rows.append({"step": step, "maven_seconds": maven.get(step, np.nan), "artifact_seconds": artifact,
                     "measured_seconds": measured})
    return rows


def extract_log_times(runs, data_dir=DATA_DIR):
    rows = []
    sequential = runs[(runs["status"] == "success") & (runs["mode"] == "sequential")]
    for run in sequential.itertuples():
        path = Path(data_dir) / "raw" / run.platform / f"{run.run_id}.json.gz"
        if not path.exists():
            raise AnalysisError(f"missing raw file: {path}")
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            raw = json.load(handle)
        rows += [{"platform": run.platform, "run_id": run.run_id, **row} for row in read_log_times(run.platform, raw)]
    return pd.DataFrame(rows)


def load_log_times(data_dir=DATA_DIR):
    path = Path(data_dir) / "log_times.csv"
    if not path.exists():
        raise AnalysisError(f"missing data file: {path}")
    return pd.read_csv(path, dtype={"run_id": str})


def breakdown_runs(valid, jobs, log_times):
    keys = ["platform", "run_id"]
    sequential = valid.loc[valid["mode"] == "sequential", keys + ["cache", "mode", "waiting_seconds", TOTAL]]
    steps = jobs.merge(sequential[keys], on=keys, validate="many_to_one").merge(
        log_times, on=keys + ["step"], validate="one_to_one")
    if len(steps) != len(sequential) * len(STEPS):
        raise AnalysisError("log_times.csv does not cover every sequential run")
    steps["job_edge_seconds"] = steps["duration_seconds"] - steps["measured_seconds"]
    steps["preparation_seconds"] = steps[["setup_seconds", "checkout_seconds"]].fillna(0).sum(axis=1)
    steps["cache_seconds"] = steps[["cache_restore_seconds", "cache_save_seconds"]].fillna(0).sum(axis=1)
    docker = steps["measured_seconds"] - steps["preparation_seconds"] - steps["artifact_seconds"]
    steps["docker_seconds"] = docker.where(steps["step"].isin(DOCKER_STEPS), 0)
    parts = ["job_edge_seconds", "preparation_seconds", "cache_seconds", "artifact_seconds", "maven_seconds",
             "docker_seconds", "other_seconds"]
    steps["other_seconds"] = steps["duration_seconds"] - steps[parts[:-1]].sum(axis=1)
    sums = steps.groupby(keys, as_index=False)[parts].sum()
    table = sequential.merge(sums, on=keys, validate="one_to_one")
    table["orchestration_seconds"] = table[list(ORCHESTRATION_COMPONENTS)].sum(axis=1)
    table["work_seconds"] = table[list(WORK_COMPONENTS)].sum(axis=1)
    if not np.allclose(table["orchestration_seconds"] + table["work_seconds"], table[TOTAL], atol=0.01):
        raise AnalysisError("the parts of a sequential run do not add up to its total time")
    return table


def breakdown_table(valid, jobs, log_times):
    table = breakdown_runs(valid, jobs, log_times)
    rows = []
    for component in (*ORCHESTRATION_COMPONENTS, "orchestration_seconds", *WORK_COMPONENTS, "work_seconds"):
        for cache in (False, True):
            for platform in PLATFORMS:
                values = pick(table, platform, cache, "sequential")[component]
                rows.append({"component": component, "platform": platform, "cache": cache, "mode": "sequential",
                             **describe(values)})
    return pd.DataFrame(rows)


def to_seconds(times):
    return (pd.DatetimeIndex(times) - pd.Timestamp("1970-01-01", tz="UTC")).total_seconds().to_numpy()


def usage_per_run(runs, samples):
    sample_times = to_seconds(samples["sampled_at"])
    if np.any(np.diff(sample_times) < 0):
        raise AnalysisError("resource samples are not in time order")
    values = samples[list(RESOURCE_COLUMNS)].to_numpy(dtype=float)
    starts = np.searchsorted(sample_times, to_seconds(runs["created_at"]), side="left")
    ends = np.searchsorted(sample_times, to_seconds(runs["finished_at"]), side="right")
    rows = []
    for run_id, start, end in zip(runs["run_id"], starts, ends):
        if end <= start:
            raise AnalysisError(f"no resource samples for run {run_id}")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            means = np.nanmean(values[start:end], axis=0)
            peaks = np.nanmax(values[start:end], axis=0)
        row = {"run_id": run_id, "samples": end - start}
        for column, mean, peak in zip(RESOURCE_COLUMNS, means, peaks):
            row[f"{column}_mean"] = mean
            row[f"{column}_peak"] = peak
        rows.append(row)
    return pd.DataFrame(rows)


def idle_samples(runs, samples, margin=IDLE_MARGIN_SECONDS):
    sample_times = to_seconds(samples["sampled_at"])
    starts = np.sort(to_seconds(runs["created_at"]))
    ends = np.sort(to_seconds(runs["finished_at"]))
    if np.any(starts[1:] < ends[:-1]):
        raise AnalysisError("runs overlap on one platform")
    previous = np.searchsorted(starts - margin, sample_times, side="right") - 1
    busy = (previous >= 0) & (sample_times <= ends[np.clip(previous, 0, None)] + margin)
    return samples[~busy]


def resource_table(runs, valid, jobs, resources):
    rows = []
    machine_minutes = jobs.groupby(["platform", "run_id"])["duration_seconds"].sum() / 60
    measures = [f"{column}_{kind}" for column in RESOURCE_COLUMNS for kind in ("mean", "peak")]
    for platform in PLATFORMS:
        samples = resources[resources["platform"] == platform]
        idle = idle_samples(runs[runs["platform"] == platform], samples)
        row = {"platform": platform, "state": "idle", "cache": np.nan, "mode": np.nan, "n": len(idle)}
        for column in RESOURCE_COLUMNS:
            row[f"{column}_mean"] = idle[column].mean()
            row[f"{column}_peak"] = idle[column].max()
        rows.append(row)
        for cache, mode in CONFIGS:
            group = pick(valid, platform, cache, mode)
            usage = usage_per_run(group, samples)
            minutes = machine_minutes.loc[[(platform, run_id) for run_id in group["run_id"]]]
            rows.append({"platform": platform, "state": "running", "cache": cache, "mode": mode, "n": len(group),
                         "machine_minutes": minutes.median(), **usage[measures].median().to_dict()})
    return pd.DataFrame(rows)[["platform", "state", "cache", "mode", "n", "machine_minutes"] + measures]


def failure_table(runs):
    failed = runs[runs["status"] != "success"]
    columns = ["platform", "run_id", "phase", "cache", "mode", "run_index", "attempt", "status", "failed_step",
               "created_at"]
    table = failed[columns].copy()
    table["created_at"] = table["created_at"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return table.reset_index(drop=True)


def timeline_table(valid, jobs):
    merged = jobs.merge(valid[["platform", "run_id", "created_at"]], on=["platform", "run_id"], validate="many_to_one")
    merged["start_offset_seconds"] = (merged["started_at"] - merged["created_at"]).dt.total_seconds()
    merged["finish_offset_seconds"] = (merged["finished_at"] - merged["created_at"]).dt.total_seconds()
    table = merged.groupby(["platform", "cache", "mode", "step"], as_index=False)[
        ["start_offset_seconds", "finish_offset_seconds", "duration_seconds"]].median()
    table["step"] = pd.Categorical(table["step"], STEPS, ordered=True)
    return table.sort_values(["platform", "cache", "mode", "step"]).astype({"step": str}).reset_index(drop=True)


def vietnamese_number(value, digits=0):
    if pd.isna(value):
        return "–"
    exact = Decimal(repr(round(float(value), 6))).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    return f"{exact:,f}".translate(str.maketrans({",": ".", ".": ","}))


def apply_style():
    plt.rcParams.update({
        "font.family": ["Arial", "DejaVu Sans"],
        "font.size": 9,
        "axes.edgecolor": GRID,
        "axes.labelcolor": MUTED_INK,
        "axes.labelsize": 9,
        "axes.titlesize": 9,
        "axes.titlecolor": INK,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.axisbelow": True,
        "grid.color": GRID,
        "grid.linewidth": 0.6,
        "xtick.color": MUTED_INK,
        "ytick.color": MUTED_INK,
        "xtick.major.size": 0,
        "ytick.major.size": 0,
        "legend.frameon": False,
        "legend.fontsize": 9,
        "text.color": INK,
        "savefig.dpi": 300,
        "figure.dpi": 100,
    })


def platform_legend(figure, **options):
    handles = [Patch(color=PLATFORM_COLORS[platform], label=PLATFORM_LABELS[platform]) for platform in PLATFORMS]
    figure.legend(handles=handles, loc="outside upper center", ncols=3, **options)


def number_axis(axis):
    axis.set_major_locator(MaxNLocator(nbins=6, integer=True, steps=[1, 2, 5, 10]))
    axis.set_major_formatter(lambda value, _: vietnamese_number(value))


def grouped_bars(axis, labels, series, digits=0, unit_room=1.16):
    height = 0.26
    positions = np.arange(len(labels))
    largest = np.nanmax([np.nanmax(np.abs(values)) for values in series.values()])
    for order, platform in enumerate(PLATFORMS):
        offsets = positions + (order - 1) * (height + 0.02)
        values = np.asarray(series[platform], dtype=float)
        axis.barh(offsets, np.nan_to_num(values), height=height, color=PLATFORM_COLORS[platform])
        for offset, value in zip(offsets, values):
            axis.text(max(0, 0 if np.isnan(value) else value) + largest * 0.015, offset,
                      vietnamese_number(value, digits), va="center", ha="left", fontsize=7.5, color=INK)
    axis.set_yticks(positions, labels, color=INK)
    axis.invert_yaxis()
    axis.set_xlim(right=largest * unit_room)
    axis.grid(axis="x")
    axis.spines["bottom"].set_visible(False)
    number_axis(axis.xaxis)


def figure_total(valid):
    figure, axis = plt.subplots(figsize=(FIGURE_WIDTH, 3.9), layout="constrained")
    generator = np.random.default_rng(SEED)
    for position, (cache, mode) in enumerate(CONFIGS):
        for order, platform in enumerate(PLATFORMS):
            center = position + (order - 1) * 0.28
            values = pick(valid, platform, cache, mode)[TOTAL].to_numpy()
            color = PLATFORM_COLORS[platform]
            axis.boxplot(values, positions=[center], widths=0.2, showfliers=False, patch_artist=True,
                         manage_ticks=False,
                         boxprops={"facecolor": color, "alpha": 0.25, "edgecolor": color},
                         whiskerprops={"color": color}, capprops={"color": color},
                         medianprops={"color": INK, "linewidth": 1.5})
            axis.scatter(center + generator.uniform(-0.07, 0.07, len(values)), values, s=9, color=color,
                         edgecolor="white", linewidth=0.3, zorder=3)
            axis.annotate(vietnamese_number(np.median(values)), (center, values.min()), xytext=(0, -5),
                          textcoords="offset points", ha="center", va="top", fontsize=8, color=INK)
    axis.set_xticks(range(len(CONFIGS)), [f"{CACHE_LABELS[cache]}\n{MODE_LABELS[mode].lower()}" for cache, mode in CONFIGS],
                    color=INK)
    axis.set_ylabel("Tổng thời gian (giây)")
    axis.set_ylim(150, None)
    axis.grid(axis="y")
    platform_legend(figure)
    return figure


def figure_steps(valid):
    stages = stage_table(valid)
    figure, axes = plt.subplots(1, 2, figsize=(FIGURE_WIDTH, 4.6), layout="constrained", sharex=True, sharey=True)
    for axis, cache in zip(axes, (False, True)):
        table = stages[(stages["cache"] == cache) & (stages["mode"] == "sequential")]
        series = {platform: table[table["platform"] == platform].set_index("step").loc[list(STEPS), "median_seconds"]
                  for platform in PLATFORMS}
        grouped_bars(axis, STEPS, series)
        axis.set_title(CACHE_LABELS[cache], loc="left")
        axis.set_xlabel("Thời gian trung vị (giây)")
    axes[0].set_xlim(right=stages[stages["mode"] == "sequential"]["median_seconds"].max() * 1.16)
    axes[0].set_ylim(len(STEPS) - 0.5, -0.5)
    platform_legend(figure)
    return figure


def figure_cache_savings(valid):
    stages = stage_table(valid)
    stages = stages[stages["mode"] == "sequential"].set_index(["cache", "platform", "step"])["median_seconds"].sort_index()
    figure, axis = plt.subplots(figsize=(FIGURE_WIDTH, 4.0), layout="constrained")
    series = {platform: (stages.loc[(False, platform)] - stages.loc[(True, platform)]).loc[list(STEPS)]
              for platform in PLATFORMS}
    grouped_bars(axis, STEPS, series, digits=1, unit_room=1.1)
    axis.set_xlabel("Số giây tiết kiệm được nhờ cache (chênh lệch trung vị)")
    platform_legend(figure)
    return figure


def figure_timeline(valid, jobs):
    table = timeline_table(valid, jobs)
    figure, axes = plt.subplots(3, 1, figsize=(FIGURE_WIDTH, 4.8), layout="constrained", sharex=True)
    colors = {"unit-test": UNIT_TEST_COLOR, "static-analysis": STATIC_ANALYSIS_COLOR}
    lanes = {"sequential": 0, "parallel": 1}
    for axis, platform in zip(axes, PLATFORMS):
        rows = table[(table["platform"] == platform) & table["cache"].astype(bool)]
        for row in rows.itertuples():
            lane = lanes[row.mode] + (0.36 if row.mode == "parallel" and row.step == "static-analysis" else 0)
            width = row.finish_offset_seconds - row.start_offset_seconds
            axis.barh(lane, width, left=row.start_offset_seconds, height=0.32, color=colors.get(row.step, NEUTRAL),
                      edgecolor="white", linewidth=0.8)
            if row.step in colors:
                axis.text(row.start_offset_seconds + width / 2, lane, f"{vietnamese_number(row.duration_seconds)} s", ha="center",
                          va="center", fontsize=8, color="white" if row.step == "unit-test" else INK)
        axis.set_yticks([0, 1.18], [MODE_LABELS["sequential"], MODE_LABELS["parallel"]], color=INK)
        axis.set_ylim(1.62, -0.28)
        axis.set_title(PLATFORM_LABELS[platform], loc="left")
        axis.grid(axis="x")
        axis.spines["bottom"].set_visible(False)
    axes[-1].set_xlim(left=0)
    number_axis(axes[-1].xaxis)
    axes[-1].set_xlabel("Số giây tính từ lúc nền tảng tạo pipeline")
    figure.legend(handles=[Patch(color=UNIT_TEST_COLOR, label="unit-test"),
                           Patch(color=STATIC_ANALYSIS_COLOR, label="static-analysis"),
                           Patch(color=NEUTRAL, label="build, package, docker-image, deploy")],
                  loc="outside upper center", ncols=3)
    return figure


def figure_overhead(valid, jobs):
    table = overhead_table(valid, jobs)
    figure, axes = plt.subplots(1, 2, figsize=(FIGURE_WIDTH, 4.6), layout="constrained", sharex=True, sharey=True)
    components = [component for component, _ in OVERHEAD_COMPONENTS]
    labels = [label for _, label in OVERHEAD_COMPONENTS]
    selected = table[table["mode"] == "sequential"]
    for axis, cache in zip(axes, (False, True)):
        rows = selected[selected["cache"] == cache]
        series = {platform: rows[rows["platform"] == platform].set_index("component").loc[components, "median_seconds"]
                  for platform in PLATFORMS}
        grouped_bars(axis, labels, series, digits=1)
        axis.set_title(CACHE_LABELS[cache], loc="left")
        axis.set_xlabel("Tổng cả pipeline, trung vị (giây)")
    axes[0].set_xlim(right=selected["median_seconds"].max() * 1.2)
    axes[0].set_ylim(len(labels) - 0.5, -0.5)
    platform_legend(figure)
    return figure


def figure_resources(usage):
    figure, axes = plt.subplots(1, 2, figsize=(FIGURE_WIDTH, 3.0), layout="constrained", sharey=True)
    running = usage[(usage["state"] == "running") & (usage["mode"] == "sequential") & usage["cache"].eq(False)]
    idle = usage[usage["state"] == "idle"].set_index("platform")
    running = running.set_index("platform")
    labels = ["Khi rảnh", "Khi chạy, trung bình", "Khi chạy, đỉnh"]
    for axis, column, title, digits in ((axes[0], "host_cpu_percent", "CPU của máy ảo (%)", 1),
                                        (axes[1], "host_memory_used_mb", "RAM đã dùng của máy ảo (MB)", 0)):
        series = {platform: np.array([idle.loc[platform, f"{column}_mean"], running.loc[platform, f"{column}_mean"],
                                      running.loc[platform, f"{column}_peak"]]) for platform in PLATFORMS}
        grouped_bars(axis, labels, series, digits=digits, unit_room=1.25)
        axis.set_title(title, loc="left")
    axes[0].set_xticks(range(0, 101, 20))
    axes[0].set_ylim(len(labels) - 0.5, -0.5)
    platform_legend(figure)
    return figure


def figure_run_order(valid):
    figure, axes = plt.subplots(3, 1, figsize=(FIGURE_WIDTH, 6.0), layout="constrained", sharex=True, sharey=True)
    markers = {"sequential": "o", "parallel": "^"}
    for axis, platform in zip(axes, PLATFORMS):
        color = PLATFORM_COLORS[platform]
        axis.axvspan(BLOCK_START.tz_convert(LOCAL_TIMEZONE), BLOCK_END.tz_convert(LOCAL_TIMEZONE), color="#f3f3f3", zorder=0)
        limits = (SLOW_PACE_START,) if platform == "jenkins" else (SLOW_PACE_START, PACE_CHANGE)
        for limit in limits:
            axis.axvline(limit.tz_convert(LOCAL_TIMEZONE), color=MUTED_INK, linewidth=1, linestyle=(0, (6, 4)))
        for cache, mode in CONFIGS:
            rows = pick(valid, platform, cache, mode)
            axis.scatter(rows["created_at"].dt.tz_convert(LOCAL_TIMEZONE), rows[TOTAL], s=18, marker=markers[mode],
                         facecolor=color if cache else "white", edgecolor=color, linewidth=0.9, zorder=3)
        axis.set_title(PLATFORM_LABELS[platform], loc="left")
        axis.set_ylabel("Tổng (giây)")
        axis.grid(axis="y")
    axes[-1].xaxis.set_major_locator(mdates.HourLocator(byhour=range(0, 24, 4), tz=LOCAL_TIMEZONE))
    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter("%H:%M\n%d/%m", tz=LOCAL_TIMEZONE))
    axes[-1].set_xlabel("Lúc bắt đầu chạy (giờ Việt Nam)")
    shape = {"color": MUTED_INK, "linestyle": "none", "markersize": 5}
    figure.legend(handles=[
        Line2D([], [], marker="o", markerfacecolor="white", label="Không cache, tuần tự", **shape),
        Line2D([], [], marker="^", markerfacecolor="white", label="Không cache, song song", **shape),
        Patch(color="#f3f3f3", label="Maven Central chặn"),
        Line2D([], [], marker="o", label="Có cache, tuần tự", **shape),
        Line2D([], [], marker="^", label="Có cache, song song", **shape),
        Line2D([], [], color=MUTED_INK, linewidth=1, linestyle=(0, (6, 4)), label="Đổi nhịp chạy"),
    ], loc="outside upper center", ncols=2)
    return figure


def write_csv(table, path):
    rounded = table.copy()
    for column in rounded.columns:
        if rounded[column].map(lambda value: isinstance(value, (bool, np.bool_))).any():
            rounded[column] = rounded[column].map(lambda value: str(value).lower() if isinstance(value, (bool, np.bool_)) else value)
    for column in rounded.select_dtypes("float").columns:
        if column in ("p_value", "p_holm", "p_holm_main", "p_holm_check"):
            rounded[column] = rounded[column].map(lambda value: "" if pd.isna(value) else f"{value:.4g}")
        else:
            rounded[column] = rounded[column].round(4)
    rounded.to_csv(path, index=False, lineterminator="\n")


def analyze(data_dir=DATA_DIR):
    runs = load_table("runs", data_dir)
    jobs = load_table("jobs", data_dir)
    resources = load_table("resources", data_dir)
    valid = select_valid_runs(runs)
    jobs = jobs.merge(valid[["platform", "run_id"]], on=["platform", "run_id"], validate="many_to_one")
    if len(jobs) != len(valid) * len(STEPS):
        raise AnalysisError(f"expected {len(valid) * len(STEPS)} jobs, found {len(jobs)}")
    valid = mark_overlap(valid, jobs)
    tables = {
        "summary": summary_table(valid),
        "stages": stage_table(valid),
        "platform_tests": platform_tests(valid),
        "platform_pairs": platform_pairs(valid),
        "cache_effect": cache_effect(valid),
        "parallel_effect": parallel_effect(valid),
        "sensitivity": sensitivity(valid),
        "pace_checks": pace_checks(valid),
        "overhead": overhead_table(valid, jobs),
        "breakdown": breakdown_table(valid, jobs, load_log_times(data_dir)),
        "timeline": timeline_table(valid, jobs),
        "resources": resource_table(runs, valid, jobs, resources),
        "failures": failure_table(runs),
    }
    return {"runs": runs, "valid": valid, "jobs": jobs, "tables": tables}


def draw_figures(result, output_dir):
    apply_style()
    valid, jobs = result["valid"], result["jobs"]
    figures = {
        "total_time": figure_total(valid),
        "step_time": figure_steps(valid),
        "cache_savings": figure_cache_savings(valid),
        "timeline": figure_timeline(valid, jobs),
        "overhead": figure_overhead(valid, jobs),
        "resources": figure_resources(result["tables"]["resources"]),
        "run_order": figure_run_order(valid),
    }
    for name, figure in figures.items():
        figure.savefig(output_dir / f"{name}.png", metadata={"Software": None})
        plt.close(figure)


def main(arguments=None):
    parser = argparse.ArgumentParser(description="Analyze the benchmark data and write tables and figures.")
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--output", type=Path, default=RESULTS_DIR)
    parser.add_argument("--no-figures", action="store_true")
    parser.add_argument("--extract-logs", action="store_true",
                        help="rebuild log_times.csv from the raw platform responses before analyzing")
    options = parser.parse_args(arguments)
    try:
        if options.extract_logs:
            write_csv(extract_log_times(load_table("runs", options.data), options.data), options.data / "log_times.csv")
        result = analyze(options.data)
    except AnalysisError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    options.output.mkdir(parents=True, exist_ok=True)
    for name, table in result["tables"].items():
        write_csv(table, options.output / f"{name}.csv")
    if not options.no_figures:
        figure_dir = options.output / "figures"
        figure_dir.mkdir(exist_ok=True)
        draw_figures(result, figure_dir)
    print(f"{len(result['valid'])} valid runs, results written to {options.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
