import argparse
import base64
import csv
import gzip
import http.client
import http.cookiejar
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

STEPS = ("build", "unit-test", "static-analysis", "package", "docker-image", "deploy")
MAVEN_STEPS = ("build", "unit-test", "static-analysis", "package")
PHASES = ("discard", "1", "2a", "2b")
WORKFLOW_FILE = "ci-pipeline.yml"
JENKINS_JOB = "ci-pipeline"

POLL_SECONDS = 10
PAUSE_SECONDS = 15
RUN_TIMEOUT_SECONDS = 45 * 60
CANCEL_GRACE_SECONDS = 10 * 60
JOB_SETTLE_ATTEMPTS = 6
FAILURE_DELAYS_SECONDS = (60, 300, 900, 1800)
MAX_CONSECUTIVE_FAILURES = 5
RETRY_DELAYS_SECONDS = (5, 10, 20, 40, 60)
RETRY_BUDGET_SECONDS = 2 * 3600

EXIT_CONFIGURATION = 2
EXIT_TOO_MANY_FAILURES = 3
EXIT_INVALID_RUN = 4
EXIT_API = 5

FATAL_VALIDATIONS = ("sha_mismatch", "variant_mismatch")

VARIANT = re.compile(r"cache=(\S+) mode=(\S+)")
CLEAN_DOCKER = re.compile(r"(?<!echo )clean-docker [a-z-]+ took (\d+) ms")
CLEAN_MAVEN = re.compile(r"(?<!echo )clean-maven took (\d+) ms")
GITLAB_SECTION = re.compile(r"section_(start|end):(\d+):(\w+)")
JENKINS_STAGE = re.compile(r"^\[Pipeline\] \{ \((?:Branch: )?(.+)\)\s*$")

RUN_COLUMNS = (
    "platform", "experiment_tag", "phase", "cache", "mode", "run_index", "attempt", "is_warmup",
    "run_id", "commit_sha", "status", "failed_step", "created_at", "started_at", "finished_at",
    "total_seconds", "queue_seconds", "waiting_seconds", "pipeline_formula_seconds",
    "build_seconds", "unit_test_seconds", "static_analysis_seconds", "package_seconds",
    "docker_image_seconds", "deploy_seconds", "platform_reported_seconds",
    "clean_docker_seconds", "clean_maven_seconds", "maven_downloads", "validation",
)
JOB_COLUMNS = (
    "platform", "run_id", "phase", "cache", "mode", "run_index", "attempt", "is_warmup",
    "step", "status", "runner_name", "ready_at", "started_at", "finished_at", "wait_seconds",
    "platform_queue_seconds", "duration_seconds", "setup_seconds", "checkout_seconds",
    "cache_restore_seconds", "cache_save_seconds", "clean_docker_seconds", "clean_maven_seconds",
    "maven_downloads",
)

log = logging.getLogger("collector")


class ConfigurationError(Exception):
    pass


class NetworkError(Exception):
    pass


class TooManyFailures(Exception):
    pass


class InvalidRun(Exception):
    pass


class ApiError(Exception):
    def __init__(self, status, message, retry_after=None):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.retry_after = retry_after

    @property
    def is_temporary(self):
        return self.status in (408, 429) or self.status >= 500


@dataclass(frozen=True)
class PlanItem:
    phase: str
    cache: str
    mode: str
    run_index: int

    @property
    def is_warmup(self):
        return self.run_index == 1


@dataclass
class LogStats:
    maven_downloads: int | None = None
    clean_docker_seconds: float | None = None
    clean_maven_seconds: float | None = None


@dataclass
class Job:
    step: str
    status: str
    started_at: datetime
    finished_at: datetime
    runner_name: str = ""
    platform_queue_seconds: float | None = None
    setup_seconds: float | None = None
    checkout_seconds: float | None = None
    cache_restore_seconds: float | None = None
    cache_save_seconds: float | None = None
    logs: LogStats = field(default_factory=LogStats)


@dataclass
class Run:
    platform: str
    run_id: str
    commit_sha: str
    status: str
    cache: str
    mode: str
    created_at: datetime
    platform_reported_seconds: float | None
    jobs: list
    logs: LogStats


def build_plan(phases, runs_per_config):
    unknown = [phase for phase in phases if phase not in PHASES]
    if unknown:
        raise ConfigurationError(f"unknown phase: {', '.join(unknown)}")
    indexes = range(1, runs_per_config + 1)
    plan = []
    for phase in phases:
        if phase == "discard":
            plan.append(PlanItem("discard", "false", "sequential", 1))
        elif phase == "1":
            plan += [PlanItem("1", "false", "sequential", index) for index in indexes]
        elif phase == "2a":
            plan += [PlanItem("2a", "false", "parallel", index) for index in indexes]
        else:
            plan += [PlanItem("2b", "true", mode, index) for index in indexes for mode in ("sequential", "parallel")]
    return plan


def item_key(row):
    return row["phase"], row["cache"], row["mode"], int(row["run_index"])


def next_item(plan, rows):
    done = {item_key(row) for row in rows if row["status"] == "success"}
    for item in plan:
        if (item.phase, item.cache, item.mode, item.run_index) not in done:
            return item
    return None


def next_attempt(item, rows):
    key = (item.phase, item.cache, item.mode, item.run_index)
    return 1 + sum(1 for row in rows if item_key(row) == key)


def parse_time(value):
    return datetime.fromisoformat(value).astimezone(timezone.utc) if value else None


def from_millis(value):
    return datetime.fromtimestamp(value / 1000, tz=timezone.utc)


def format_time(value):
    if value is None:
        return ""
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def seconds_between(start, end):
    if start is None or end is None:
        return None
    return round((end - start).total_seconds(), 3)


def sum_known(values):
    known = [value for value in values if value is not None]
    return round(sum(known), 3) if known else None


def total_clean_seconds(pattern, text):
    matches = pattern.findall(text)
    return round(sum(int(value) for value in matches) / 1000, 3) if matches else None


def read_log_stats(text):
    if text is None:
        return LogStats()
    return LogStats(
        maven_downloads=text.count("Downloaded from "),
        clean_docker_seconds=total_clean_seconds(CLEAN_DOCKER, text),
        clean_maven_seconds=total_clean_seconds(CLEAN_MAVEN, text),
    )


def add_log_stats(stats):
    if not stats or any(item.maven_downloads is None for item in stats):
        downloads = None
    else:
        downloads = sum(item.maven_downloads for item in stats)
    return LogStats(
        maven_downloads=downloads,
        clean_docker_seconds=sum_known(item.clean_docker_seconds for item in stats),
        clean_maven_seconds=sum_known(item.clean_maven_seconds for item in stats),
    )


def parse_variant(text):
    match = VARIANT.search(text or "")
    return match.groups() if match else ("", "")


GITHUB_STATUS = {"success": "success", "cancelled": "cancelled"}


def github_step_seconds(job, name):
    for step in job.get("steps") or []:
        if step["name"] == name and step["conclusion"] not in (None, "skipped"):
            return seconds_between(parse_time(step["started_at"]), parse_time(step["completed_at"]))
    return None


def parse_github(raw):
    run = raw["run"]
    jobs = []
    for job in raw["jobs"]:
        if job["conclusion"] in (None, "skipped") or not job.get("runner_name"):
            continue
        started_at = parse_time(job["started_at"])
        jobs.append(Job(
            step=job["name"],
            status=GITHUB_STATUS.get(job["conclusion"], "failed"),
            started_at=started_at,
            finished_at=parse_time(job["completed_at"]),
            runner_name=job["runner_name"],
            platform_queue_seconds=seconds_between(parse_time(job["created_at"]), started_at),
            setup_seconds=github_step_seconds(job, "Set up job"),
            checkout_seconds=github_step_seconds(job, "Checkout"),
            cache_restore_seconds=github_step_seconds(job, "Restore Maven cache"),
            cache_save_seconds=github_step_seconds(job, "Post Restore Maven cache"),
            logs=read_log_stats(raw["logs"].get(job["name"])),
        ))
    cache, mode = parse_variant(run["display_title"])
    return Run(
        platform="github",
        run_id=str(run["id"]),
        commit_sha=run["head_sha"],
        status=GITHUB_STATUS.get(run["conclusion"], "failed"),
        cache=cache,
        mode=mode,
        created_at=parse_time(run["created_at"]),
        platform_reported_seconds=seconds_between(parse_time(run["run_started_at"]), parse_time(run["updated_at"])),
        jobs=jobs,
        logs=add_log_stats([job.logs for job in jobs]),
    )


GITLAB_STATUS = {"success": "success", "canceled": "cancelled", "canceling": "cancelled"}


def gitlab_sections(text):
    sections = {}
    for kind, stamp, name in GITLAB_SECTION.findall(text or ""):
        sections.setdefault(name, {})[kind] = int(stamp)
    return sections


def section_seconds(sections, first, last=None):
    start = sections.get(first, {}).get("start")
    end = sections.get(last or first, {}).get("end")
    return float(end - start) if start is not None and end is not None else None


def parse_gitlab(raw):
    run = raw["run"]
    jobs = []
    for job in raw["jobs"]:
        if not job["started_at"] or not job["finished_at"]:
            continue
        text = raw["logs"].get(job["name"])
        sections = gitlab_sections(text)
        jobs.append(Job(
            step=job["name"],
            status=GITLAB_STATUS.get(job["status"], "failed"),
            started_at=parse_time(job["started_at"]),
            finished_at=parse_time(job["finished_at"]),
            runner_name=(job.get("runner") or {}).get("description") or "",
            platform_queue_seconds=round(job["queued_duration"], 3) if job["queued_duration"] is not None else None,
            setup_seconds=section_seconds(sections, "prepare_executor", "prepare_script"),
            checkout_seconds=section_seconds(sections, "get_sources"),
            cache_restore_seconds=section_seconds(sections, "restore_cache"),
            cache_save_seconds=section_seconds(sections, "archive_cache"),
            logs=read_log_stats(text),
        ))
    cache, mode = parse_variant(run["name"])
    return Run(
        platform="gitlab",
        run_id=str(run["id"]),
        commit_sha=run["sha"],
        status=GITLAB_STATUS.get(run["status"], "failed"),
        cache=cache,
        mode=mode,
        created_at=parse_time(run["created_at"]),
        platform_reported_seconds=run["duration"],
        jobs=jobs,
        logs=add_log_stats([job.logs for job in jobs]),
    )


JENKINS_RESULT = {"SUCCESS": "success", "ABORTED": "cancelled"}


def split_jenkins_console(text, mode):
    shared = ("unit-test", "static-analysis") if mode == "parallel" else ()
    sections = {}
    current = None
    for line in text.splitlines(keepends=True):
        match = JENKINS_STAGE.match(line)
        if match and match.group(1) in STEPS:
            current = match.group(1)
        if current and current not in shared:
            sections.setdefault(current, []).append(line)
    return {step: "".join(lines) for step, lines in sections.items()}


def parse_jenkins(raw):
    run = raw["run"]
    console = raw["logs"].get("console")
    cache, mode = parse_variant(run["description"])
    sections = split_jenkins_console(console or "", mode)
    revisions = {
        action["lastBuiltRevision"]["SHA1"] for action in run["actions"] if action.get("lastBuiltRevision")
    }
    jobs = []
    for stage in raw["jobs"]:
        nodes = stage.get("stageFlowNodes") or []
        if stage["name"] not in STEPS or not nodes:
            continue
        stage_started = stage["startTimeMillis"]
        checkout = [node["durationMillis"] for node in nodes if node["name"] == "Check out from version control"]
        jobs.append(Job(
            step=stage["name"],
            status=JENKINS_RESULT.get(stage["status"], "failed"),
            started_at=from_millis(nodes[0]["startTimeMillis"]),
            finished_at=from_millis(stage_started + stage["durationMillis"]),
            runner_name=nodes[0].get("execNode") or "",
            platform_queue_seconds=round((nodes[0]["startTimeMillis"] - stage_started) / 1000, 3),
            checkout_seconds=round(checkout[0] / 1000, 3) if checkout else None,
            logs=read_log_stats(sections.get(stage["name"])),
        ))
    return Run(
        platform="jenkins",
        run_id=str(run["number"]),
        commit_sha="+".join(sorted(revisions)),
        status=JENKINS_RESULT.get(run["result"], "failed"),
        cache=cache,
        mode=mode,
        created_at=from_millis(raw.get("in_queue_since") or run["timestamp"]),
        platform_reported_seconds=round(run["duration"] / 1000, 3),
        jobs=jobs,
        logs=read_log_stats(console),
    )


def dependencies(mode):
    analysis_needs = ("build",) if mode == "parallel" else ("unit-test",)
    return {
        "build": (),
        "unit-test": ("build",),
        "static-analysis": analysis_needs,
        "package": ("unit-test", "static-analysis"),
        "docker-image": ("package",),
        "deploy": ("docker-image",),
    }


def busy_seconds(jobs):
    total = 0.0
    covered_until = None
    for job in sorted(jobs, key=lambda item: item.started_at):
        start = job.started_at if covered_until is None else max(job.started_at, covered_until)
        if job.finished_at > start:
            total += (job.finished_at - start).total_seconds()
            covered_until = job.finished_at
    return round(total, 3)


def validate(run, item, expected_sha, expected_downloads):
    succeeded = run.status == "success"
    if run.commit_sha != expected_sha and (run.commit_sha or succeeded):
        return "sha_mismatch"
    if (run.cache, run.mode) != (item.cache, item.mode) and (run.cache or succeeded):
        return "variant_mismatch"
    if not succeeded:
        return "not_successful"
    if sorted(job.step for job in run.jobs) != sorted(STEPS):
        return "missing_step"
    if run.logs.maven_downloads is None:
        return "missing_log"
    if item.cache == "false" and run.logs.maven_downloads != expected_downloads:
        return "unexpected_download_count"
    if item.cache == "true" and not item.is_warmup and run.logs.maven_downloads != 0:
        return "cache_miss"
    return "ok"


def make_rows(run, item, attempt, tag, expected_sha, expected_downloads):
    jobs = {job.step: job for job in run.jobs}
    ordered = [jobs[step] for step in STEPS if step in jobs]
    durations = {step: seconds_between(job.started_at, job.finished_at) for step, job in jobs.items()}
    complete = len(jobs) == len(STEPS) and all(job.status == "success" for job in ordered)
    started_at = min((job.started_at for job in ordered), default=None)
    finished_at = max((job.finished_at for job in ordered), default=None)
    total = seconds_between(run.created_at, finished_at)
    shared = {
        "platform": run.platform,
        "phase": item.phase,
        "cache": item.cache,
        "mode": item.mode,
        "run_index": item.run_index,
        "attempt": attempt,
        "is_warmup": str(item.is_warmup).lower(),
        "run_id": run.run_id,
    }
    run_row = {
        **shared,
        "experiment_tag": tag,
        "commit_sha": run.commit_sha,
        "status": run.status,
        "failed_step": next((job.step for job in ordered if job.status != "success"), ""),
        "created_at": format_time(run.created_at),
        "started_at": format_time(started_at),
        "finished_at": format_time(finished_at),
        "total_seconds": total,
        "queue_seconds": seconds_between(run.created_at, started_at),
        "waiting_seconds": round(total - busy_seconds(ordered), 3) if total is not None else None,
        "pipeline_formula_seconds": sum_known(durations.values()) if complete else None,
        "platform_reported_seconds": run.platform_reported_seconds,
        **{f"{step.replace('-', '_')}_seconds": durations.get(step) for step in STEPS},
        **asdict(run.logs),
        "validation": validate(run, item, expected_sha, expected_downloads),
    }
    needs = dependencies(item.mode)
    job_rows = []
    for job in ordered:
        required = [jobs[step].finished_at for step in needs[job.step] if step in jobs]
        ready_at = max(required) if required else run.created_at
        job_rows.append({
            **shared,
            "step": job.step,
            "status": job.status,
            "runner_name": job.runner_name,
            "ready_at": format_time(ready_at),
            "started_at": format_time(job.started_at),
            "finished_at": format_time(job.finished_at),
            "wait_seconds": seconds_between(ready_at, job.started_at),
            "platform_queue_seconds": job.platform_queue_seconds,
            "duration_seconds": durations[job.step],
            "setup_seconds": job.setup_seconds,
            "checkout_seconds": job.checkout_seconds,
            "cache_restore_seconds": job.cache_restore_seconds,
            "cache_save_seconds": job.cache_save_seconds,
            **asdict(job.logs),
        })
    return run_row, job_rows


class StripAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected and urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            for name in ("Authorization", "Private-token"):
                redirected.headers.pop(name, None)
                redirected.unredirected_hdrs.pop(name, None)
        return redirected


def decode_json(data):
    try:
        return json.loads(data)
    except ValueError:
        raise NetworkError("the response is not valid JSON") from None


def read_error_body(error):
    try:
        return error.read(500).decode("utf-8", "replace")
    except (http.client.HTTPException, OSError):
        return "error body could not be read"


class Http:
    def __init__(self, base_url, headers, sleep=time.sleep):
        self.base_url = base_url.rstrip("/")
        self.headers = headers
        self.sleep = sleep
        self.opener = urllib.request.build_opener(
            StripAuthOnRedirect(), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def send(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else b"" if method == "POST" else None
        request = urllib.request.Request(self.base_url + path, data=data, method=method)
        for name, value in {**self.headers, **(headers or {})}.items():
            request.add_header(name, value)
        if body is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with self.opener.open(request, timeout=60) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            text = read_error_body(error)
            retry_after = error.headers.get("Retry-After")
            limited = error.code == 403 and (retry_after or error.headers.get("X-RateLimit-Remaining") == "0")
            raise ApiError(
                429 if limited else error.code,
                f"{method} {path}: {text}",
                int(retry_after) if retry_after and retry_after.isdigit() else None,
            ) from None
        except (urllib.error.URLError, http.client.HTTPException, OSError) as error:
            raise NetworkError(f"{method} {path}: {error}") from None

    def get(self, path, missing_ok=False, decode=bytes):
        waited = 0
        attempt = 0
        while True:
            try:
                return decode(self.send("GET", path)[2])
            except (ApiError, NetworkError) as error:
                status = getattr(error, "status", None)
                if missing_ok and status in (404, 410) and attempt >= len(RETRY_DELAYS_SECONDS):
                    return None
                retryable = status is None or error.is_temporary or (missing_ok and status in (404, 410))
                if not retryable or waited >= RETRY_BUDGET_SECONDS:
                    raise
                delay = getattr(error, "retry_after", None) or RETRY_DELAYS_SECONDS[
                    min(attempt, len(RETRY_DELAYS_SECONDS) - 1)
                ]
                log.warning("%s, retry in %s s", error, delay)
                self.sleep(delay)
                waited += delay
                attempt += 1

    def get_json(self, path):
        return self.get(path, decode=decode_json)

    def get_new_json(self, path):
        data = self.get(path, missing_ok=True, decode=decode_json)
        if data is None:
            raise ApiError(404, f"GET {path}: still missing after several attempts")
        return data

    def get_text(self, path):
        data = self.get(path, missing_ok=True)
        return data.decode("utf-8", "replace") if data is not None else None


class GitHub:
    name = "github"
    parse = staticmethod(parse_github)

    def __init__(self, env):
        self.repo = f"/repos/{env['GITHUB_REPOSITORY']}/actions"
        self.http = Http(env.get("GITHUB_API_URL", "https://api.github.com"), {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {env['GITHUB_TOKEN']}",
            "User-Agent": "pipeline-benchmark",
        })

    def recent_runs(self):
        path = f"{self.repo}/workflows/{WORKFLOW_FILE}/runs?event=workflow_dispatch&per_page=10"
        return self.http.get_json(path)["workflow_runs"]

    def latest_id(self):
        return max((run["id"] for run in self.recent_runs()), default=0)

    def find_after(self, latest_id, tag):
        found = [run["id"] for run in self.recent_runs() if run["id"] > latest_id and run["head_branch"] == tag]
        return {"run_id": str(min(found))} if found else None

    def is_busy(self):
        return any(run["status"] != "completed" for run in self.recent_runs())

    def trigger(self, item, tag):
        body = {"ref": tag, "inputs": {"cache": item.cache, "mode": item.mode}, "return_run_details": True}
        _, _, data = self.http.send("POST", f"{self.repo}/workflows/{WORKFLOW_FILE}/dispatches", body)
        run_id = decode_json(data).get("workflow_run_id") if data else None
        return {"run_id": str(run_id)} if run_id else None

    def is_finished(self, run_id):
        return self.http.get_new_json(f"{self.repo}/runs/{run_id}")["status"] == "completed"

    def cancel(self, run_id):
        self.http.send("POST", f"{self.repo}/runs/{run_id}/cancel")

    def fetch(self, run):
        run_id = run["run_id"]
        for _ in range(JOB_SETTLE_ATTEMPTS):
            jobs = self.http.get_json(f"{self.repo}/runs/{run_id}/jobs?per_page=100")["jobs"]
            if jobs and all(job["status"] == "completed" for job in jobs):
                break
            self.http.sleep(POLL_SECONDS)
        logs = {
            job["name"]: self.http.get_text(f"{self.repo}/jobs/{job['id']}/logs")
            for job in jobs if job["conclusion"] != "skipped" and job.get("runner_name")
        }
        return {"run": self.http.get_json(f"{self.repo}/runs/{run_id}"), "jobs": jobs, "logs": logs}


class GitLab:
    name = "gitlab"
    parse = staticmethod(parse_gitlab)
    active = {"created", "waiting_for_resource", "preparing", "pending", "running", "canceling"}

    def __init__(self, env):
        self.project = f"/api/v4/projects/{urllib.parse.quote(env['GITLAB_PROJECT'], safe='')}"
        self.http = Http(env.get("GITLAB_URL", "https://gitlab.com"), {
            "Private-Token": env["GITLAB_TOKEN"],
            "User-Agent": "pipeline-benchmark",
        })

    def recent_runs(self):
        return self.http.get_json(f"{self.project}/pipelines?order_by=id&sort=desc&per_page=10")

    def latest_id(self):
        return max((run["id"] for run in self.recent_runs()), default=0)

    def find_after(self, latest_id, tag):
        found = [run["id"] for run in self.recent_runs() if run["id"] > latest_id and run["ref"] == tag]
        return {"run_id": str(min(found))} if found else None

    def is_busy(self):
        return any(run["status"] in self.active for run in self.recent_runs())

    def trigger(self, item, tag):
        body = {"ref": tag, "inputs": {"cache": item.cache, "mode": item.mode}}
        _, _, data = self.http.send("POST", f"{self.project}/pipeline", body)
        return {"run_id": str(decode_json(data)["id"])}

    def is_finished(self, run_id):
        return self.http.get_new_json(f"{self.project}/pipelines/{run_id}")["status"] not in self.active

    def cancel(self, run_id):
        self.http.send("POST", f"{self.project}/pipelines/{run_id}/cancel")

    def fetch(self, run):
        run_id = run["run_id"]
        jobs = self.http.get_json(f"{self.project}/pipelines/{run_id}/jobs?per_page=100")
        logs = {
            job["name"]: self.http.get_text(f"{self.project}/jobs/{job['id']}/trace")
            for job in jobs if job["started_at"]
        }
        return {"run": self.http.get_json(f"{self.project}/pipelines/{run_id}"), "jobs": jobs, "logs": logs}


class Jenkins:
    name = "jenkins"
    parse = staticmethod(parse_jenkins)

    def __init__(self, env):
        credentials = f"{env.get('JENKINS_USER', 'admin')}:{env['JENKINS_PASSWORD']}"
        self.job = f"/job/{JENKINS_JOB}"
        self.http = Http(env["JENKINS_URL"], {
            "Authorization": f"Basic {base64.b64encode(credentials.encode()).decode()}",
        })

    def post(self, path):
        crumb = self.http.get_json("/crumbIssuer/api/json")
        return self.http.send("POST", path, headers={crumb["crumbRequestField"]: crumb["crumb"]})

    def state(self):
        return self.http.get_json(f"{self.job}/api/json?tree=inQueue,lastBuild%5Bnumber,building%5D")

    def latest_id(self):
        return (self.state()["lastBuild"] or {}).get("number", 0)

    def find_after(self, latest_id, tag):
        number = self.latest_id()
        return {"run_id": str(number)} if number > latest_id else None

    def is_busy(self):
        state = self.state()
        return state["inQueue"] or bool((state["lastBuild"] or {}).get("building"))

    def trigger(self, item, tag):
        query = urllib.parse.urlencode({"GIT_REF": f"refs/tags/{tag}", "CACHE": item.cache, "MODE": item.mode})
        _, headers, _ = self.post(f"{self.job}/buildWithParameters?{query}")
        queue_path = urllib.parse.urlsplit(headers["Location"]).path.rstrip("/")
        for _ in range(60):
            queued = self.http.get_json(f"{queue_path}/api/json")
            if queued.get("executable"):
                return {"run_id": str(queued["executable"]["number"]), "in_queue_since": queued["inQueueSince"]}
            self.http.sleep(1)
        return None

    def is_finished(self, run_id):
        return not self.http.get_new_json(f"{self.job}/{run_id}/api/json?tree=building")["building"]

    def cancel(self, run_id):
        self.post(f"{self.job}/{run_id}/stop")

    def fetch(self, run):
        base = f"{self.job}/{run['run_id']}"
        stages = self.http.get_json(f"{base}/wfapi/describe")["stages"]
        return {
            "run": self.http.get_json(f"{base}/api/json"),
            "jobs": [self.http.get_json(f"{base}/execution/node/{stage['id']}/wfapi/describe") for stage in stages],
            "logs": {"console": self.http.get_text(f"{base}/consoleText")},
            "in_queue_since": run.get("in_queue_since"),
        }


PLATFORMS = {
    "github": (GitHub, ("GITHUB_REPOSITORY", "GITHUB_TOKEN")),
    "gitlab": (GitLab, ("GITLAB_PROJECT", "GITLAB_TOKEN")),
    "jenkins": (Jenkins, ("JENKINS_URL", "JENKINS_PASSWORD")),
}


def create_platform(name, env):
    platform, required = PLATFORMS[name]
    missing = [variable for variable in required if not env.get(variable)]
    if missing:
        raise ConfigurationError(f"missing environment variable: {', '.join(missing)}")
    return platform(env)


class Store:
    def __init__(self, directory, platform):
        self.directory = Path(directory)
        self.raw_directory = self.directory / "raw" / platform
        self.raw_directory.mkdir(parents=True, exist_ok=True)
        self.runs_path = self.directory / f"runs_{platform}.csv"
        self.jobs_path = self.directory / f"jobs_{platform}.csv"
        self.pending_path = self.raw_directory / "pending.json"

    @staticmethod
    def read(path):
        if not path.exists():
            return []
        with path.open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    @staticmethod
    def append(path, columns, rows):
        is_new = not path.exists() or path.stat().st_size == 0
        with path.open("a", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, columns, lineterminator="\n")
            if is_new:
                writer.writeheader()
            writer.writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())

    def runs(self, tag):
        return [row for row in self.read(self.runs_path) if row["experiment_tag"] == tag]

    def save(self, run_row, job_rows, raw):
        with gzip.open(self.raw_directory / f"{run_row['run_id']}.json.gz", "wt", encoding="utf-8") as handle:
            json.dump(raw, handle)
        run_id = run_row["run_id"]
        if all(row["run_id"] != run_id for row in self.read(self.jobs_path)):
            self.append(self.jobs_path, JOB_COLUMNS, job_rows)
        if all(row["run_id"] != run_id for row in self.read(self.runs_path)):
            self.append(self.runs_path, RUN_COLUMNS, [run_row])

    def load_pending(self):
        return json.loads(self.pending_path.read_text(encoding="utf-8")) if self.pending_path.exists() else None

    def save_pending(self, pending):
        temporary = self.pending_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(pending), encoding="utf-8")
        temporary.replace(self.pending_path)

    def clear_pending(self):
        self.pending_path.unlink(missing_ok=True)


class Collector:
    def __init__(self, platform, store, tag, expected_sha, expected_downloads, sleep=time.sleep, clock=time.time):
        self.platform = platform
        self.store = store
        self.tag = tag
        self.expected_sha = expected_sha
        self.expected_downloads = expected_downloads
        self.sleep = sleep
        self.clock = clock

    def run(self, plan, repeat_discard=False):
        failures = 0
        ignored = {row["run_id"] for row in self.store.runs(self.tag) if repeat_discard and row["phase"] == "discard"}
        if self.store.load_pending() is None and self.platform.is_busy():
            raise ConfigurationError(f"{self.platform.name} already has an active run, wait for it or cancel it")
        while True:
            pending = self.store.load_pending()
            rows = [row for row in self.store.runs(self.tag) if row["run_id"] not in ignored]
            item = PlanItem(**pending["item"]) if pending else next_item(plan, rows)
            if item is None:
                log.info("plan finished")
                return
            row = self.execute(item, pending)
            if row["validation"] in FATAL_VALIDATIONS:
                raise InvalidRun(f"run {row['run_id']}: {row['validation']}")
            if row["status"] == "success":
                failures = 0
                self.sleep(PAUSE_SECONDS)
                continue
            failures += 1
            if failures >= MAX_CONSECUTIVE_FAILURES:
                raise TooManyFailures(f"{failures} consecutive runs failed, last run {row['run_id']}")
            delay = FAILURE_DELAYS_SECONDS[failures - 1]
            log.warning("run %s ended with %s, next attempt in %s s", row["run_id"], row["status"], delay)
            self.sleep(delay)

    def execute(self, item, pending):
        if pending is None:
            pending = {"item": asdict(item), "latest_id": self.platform.latest_id(), "run": None}
            self.store.save_pending(pending)
        else:
            log.info("resuming %s", pending)
            pending["run"] = pending["run"] or self.platform.find_after(pending["latest_id"], self.tag)
        if pending["run"] is None:
            pending["run"] = self.trigger(item, pending["latest_id"])
        pending.setdefault("triggered_at", self.clock())
        self.store.save_pending(pending)
        run_id = pending["run"]["run_id"]
        attempt = next_attempt(item, self.store.runs(self.tag))
        log.info("phase=%s cache=%s mode=%s index=%s attempt=%s run=%s started",
                 item.phase, item.cache, item.mode, item.run_index, attempt, run_id)
        timed_out = self.wait(run_id, pending["triggered_at"])
        raw = self.platform.fetch(pending["run"])
        run = self.platform.parse(raw)
        if timed_out:
            run.status = "timeout"
        run_row, job_rows = make_rows(run, item, attempt, self.tag, self.expected_sha, self.expected_downloads)
        self.store.save(run_row, job_rows, raw)
        self.store.clear_pending()
        log.info("run=%s status=%s total=%s waiting=%s downloads=%s validation=%s", run_id, run_row["status"],
                 run_row["total_seconds"], run_row["waiting_seconds"], run_row["maven_downloads"],
                 run_row["validation"])
        return run_row

    def trigger(self, item, latest_id):
        waited = 0
        attempt = 0
        while True:
            try:
                started = self.platform.trigger(item, self.tag)
                if started:
                    return started
                error = "no run id in the response"
            except NetworkError as failure:
                error = failure
            except ApiError as failure:
                if not failure.is_temporary:
                    raise
                error = failure
            for _ in range(6):
                self.sleep(5)
                found = self.platform.find_after(latest_id, self.tag)
                if found:
                    return found
            if waited >= RETRY_BUDGET_SECONDS:
                raise NetworkError(f"cannot trigger a run: {error}")
            delay = RETRY_DELAYS_SECONDS[min(attempt, len(RETRY_DELAYS_SECONDS) - 1)]
            log.warning("trigger failed (%s), retry in %s s", error, delay)
            self.sleep(delay)
            waited += delay + 30
            attempt += 1

    def wait(self, run_id, triggered_at):
        while not self.platform.is_finished(run_id):
            if self.clock() - triggered_at > RUN_TIMEOUT_SECONDS:
                self.cancel(run_id)
                return True
            self.sleep(POLL_SECONDS)
        return False

    def cancel(self, run_id):
        log.error("run %s exceeded %s s, cancelling", run_id, RUN_TIMEOUT_SECONDS)
        try:
            self.platform.cancel(run_id)
        except (ApiError, NetworkError) as error:
            log.error("cancel failed: %s", error)
        deadline = self.clock() + CANCEL_GRACE_SECONDS
        while not self.platform.is_finished(run_id):
            if self.clock() > deadline:
                raise InvalidRun(f"run {run_id} cannot be cancelled")
            self.sleep(POLL_SECONDS)


def configure_logging(path):
    formatter = logging.Formatter("%(asctime)sZ %(levelname)s %(message)s", "%Y-%m-%dT%H:%M:%S")
    formatter.converter = time.gmtime
    for handler in (logging.StreamHandler(sys.stdout), logging.FileHandler(path, encoding="utf-8")):
        handler.setFormatter(formatter)
        log.addHandler(handler)
    log.setLevel(logging.INFO)


def parse_arguments(arguments):
    parser = argparse.ArgumentParser(description="Trigger pipeline runs one at a time and record their timings")
    parser.add_argument("--platform", required=True, choices=sorted(PLATFORMS))
    parser.add_argument("--tag", required=True, help="frozen git tag to run, for example experiment-v1")
    parser.add_argument("--expected-sha", required=True, help="full commit SHA the tag points to")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--phases", default=",".join(PHASES), help="comma separated, run in the given order")
    parser.add_argument("--runs-per-config", type=int, default=21)
    parser.add_argument("--repeat-discard", action="store_true",
                        help="run the discard phase again, needed when resuming after the VM was restarted")
    parser.add_argument("--expected-downloads", type=int, default=4078,
                        help="Maven files a run without cache downloads")
    return parser.parse_args(arguments)


def main(arguments=None):
    options = parse_arguments(arguments)
    store = Store(options.output_dir, options.platform)
    configure_logging(store.directory / f"collector_{options.platform}.log")
    try:
        plan = build_plan(options.phases.split(","), options.runs_per_config)
        platform = create_platform(options.platform, os.environ)
        collector = Collector(platform, store, options.tag, options.expected_sha, options.expected_downloads)
        collector.run(plan, options.repeat_discard)
    except ConfigurationError as error:
        log.error("%s", error)
        return EXIT_CONFIGURATION
    except TooManyFailures as error:
        log.error("%s", error)
        return EXIT_TOO_MANY_FAILURES
    except InvalidRun as error:
        log.error("%s", error)
        return EXIT_INVALID_RUN
    except (ApiError, NetworkError) as error:
        log.error("%s", error)
        return EXIT_API
    return 0


if __name__ == "__main__":
    sys.exit(main())
