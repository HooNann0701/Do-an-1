import argparse
import csv
import http.client
import json
import os
import signal
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

GROUPS = ("runner", "controller", "staging", "docker_engine")
COLUMNS = (
    "platform", "sampled_at", "host_cpu_percent", "host_memory_used_mb", "host_memory_total_mb",
    *(f"{group}_{metric}" for group in GROUPS for metric in ("cpu_percent", "memory_mb")),
)
CGROUP_ROOT = Path("/sys/fs/cgroup/system.slice")
ENGINE_UNITS = ("docker.service", "containerd.service")
DOCKER_SOCKET = "/var/run/docker.sock"
MEBIBYTE = 1024 * 1024


class DockerConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=5):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def list_containers():
    connection = DockerConnection(DOCKER_SOCKET)
    try:
        connection.request("GET", "/containers/json")
        return json.loads(connection.getresponse().read())
    finally:
        connection.close()


def container_group(container):
    labels = container.get("Labels") or {}
    project = labels.get("com.docker.compose.project")
    service = labels.get("com.docker.compose.service")
    if project == "petclinic-staging":
        return "staging"
    if project == "jenkins":
        return "controller" if service == "controller" else "runner"
    if project in ("github-runner", "gitlab-runner"):
        return "runner"
    if any(name.startswith("com.gitlab.gitlab-runner.") for name in labels):
        return "runner"
    return None


def parse_host_cpu(text):
    values = [int(value) for value in text.splitlines()[0].split()[1:9]]
    return sum(values), values[3] + values[4]


def parse_host_memory(text):
    values = {}
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        values[name] = int(rest.split()[0]) / 1024
    return values["MemTotal"] - values["MemAvailable"], values["MemTotal"]


def parse_key_values(text):
    return {name: int(value) for name, value in (line.split() for line in text.splitlines() if line)}


def read_cgroup(path):
    try:
        cpu = parse_key_values((path / "cpu.stat").read_text())["usage_usec"]
        current = int((path / "memory.current").read_text())
        inactive = parse_key_values((path / "memory.stat").read_text())["inactive_file"]
    except OSError:
        return None
    return cpu, max(current - inactive, 0) / MEBIBYTE


def running_containers(root):
    return {path.name.removeprefix("docker-").removesuffix(".scope"): path for path in root.glob("docker-*.scope")}


def update_groups(groups, running, list_all):
    if any(identifier not in groups for identifier in running):
        for container in list_all():
            groups[container["Id"]] = container_group(container)
    for identifier in set(groups) - set(running):
        del groups[identifier]


def take_sample(groups):
    cgroups = {}
    for unit in ENGINE_UNITS:
        reading = read_cgroup(CGROUP_ROOT / unit)
        if reading:
            cgroups[unit] = ("docker_engine", *reading)
    running = running_containers(CGROUP_ROOT)
    update_groups(groups, running, list_containers)
    for identifier, path in running.items():
        group = groups.get(identifier)
        reading = read_cgroup(path) if group else None
        if reading:
            cgroups[identifier] = (group, *reading)
    return {
        "time": time.monotonic(),
        "sampled_at": datetime.now(timezone.utc),
        "host_cpu": parse_host_cpu(Path("/proc/stat").read_text()),
        "host_memory": parse_host_memory(Path("/proc/meminfo").read_text()),
        "cgroups": cgroups,
    }


def make_row(platform, previous, current, cpu_count):
    total = current["host_cpu"][0] - previous["host_cpu"][0]
    idle = current["host_cpu"][1] - previous["host_cpu"][1]
    capacity_usec = (current["time"] - previous["time"]) * cpu_count * 1_000_000
    used, installed = current["host_memory"]
    row = {
        "platform": platform,
        "sampled_at": current["sampled_at"].isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "host_cpu_percent": round(100 * (total - idle) / total, 2) if total else 0.0,
        "host_memory_used_mb": round(used, 1),
        "host_memory_total_mb": round(installed, 1),
    }
    for group in GROUPS:
        members = {key: value for key, value in current["cgroups"].items() if value[0] == group}
        if not members:
            continue
        usage = 0
        for key, (_, cpu, _) in members.items():
            before = previous["cgroups"].get(key)
            usage += cpu - before[1] if before else cpu
        row[f"{group}_cpu_percent"] = round(100 * usage / capacity_usec, 2)
        row[f"{group}_memory_mb"] = round(sum(memory for _, _, memory in members.values()), 1)
    return row


def record(platform, interval, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    is_new = not output.exists() or output.stat().st_size == 0
    cpu_count = os.cpu_count()
    previous = None
    groups = {}
    deadline = time.monotonic()
    with output.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, COLUMNS, lineterminator="\n")
        if is_new:
            writer.writeheader()
        while True:
            try:
                current = take_sample(groups)
            except (OSError, ValueError, http.client.HTTPException) as error:
                print(f"{datetime.now(timezone.utc).isoformat()} sample skipped: {error}", file=sys.stderr, flush=True)
            else:
                if previous:
                    writer.writerow(make_row(platform, previous, current, cpu_count))
                    handle.flush()
                previous = current
            deadline = max(deadline + interval, time.monotonic())
            time.sleep(max(deadline - time.monotonic(), 0))


def stop(signum, frame):
    sys.exit(0)


def main(arguments=None):
    parser = argparse.ArgumentParser(description="Record CPU and memory use of this machine and its CI containers")
    parser.add_argument("--platform", required=True, choices=("github", "gitlab", "jenkins"))
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--interval", type=float, default=2.0, help="seconds between two samples")
    options = parser.parse_args(arguments)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    record(options.platform, options.interval, options.output)


if __name__ == "__main__":
    main()
