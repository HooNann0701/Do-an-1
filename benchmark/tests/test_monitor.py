from datetime import datetime, timezone

import pytest

import monitor

PROC_STAT = """cpu  1000 0 500 8000 400 0 100 0 0 0
cpu0 500 0 250 4000 200 0 50 0 0 0
"""
MEMINFO = """MemTotal:        8122368 kB
MemFree:         6068224 kB
MemAvailable:    6774784 kB
"""


def sample(seconds, host_cpu, cgroups):
    return {
        "time": seconds,
        "sampled_at": datetime(2026, 12, 24, 1, 2, 3, 456000, tzinfo=timezone.utc),
        "host_cpu": host_cpu,
        "host_memory": (1000.04, 8000.0),
        "cgroups": cgroups,
    }


def test_host_cpu_counts_iowait_as_idle():
    assert monitor.parse_host_cpu(PROC_STAT) == (10000, 8400)


def test_host_memory_uses_available_memory():
    used, total = monitor.parse_host_memory(MEMINFO)
    assert used == pytest.approx(1316, abs=0.1)
    assert total == 7932


def test_cgroup_reading_ignores_inactive_file_cache(tmp_path):
    (tmp_path / "cpu.stat").write_text("usage_usec 5000000\nuser_usec 4000000\n")
    (tmp_path / "memory.current").write_text(f"{300 * 1024 * 1024}\n")
    (tmp_path / "memory.stat").write_text(f"anon 1\ninactive_file {100 * 1024 * 1024}\n")
    assert monitor.read_cgroup(tmp_path) == (5000000, 200.0)


def test_container_that_disappeared_is_skipped(tmp_path):
    assert monitor.read_cgroup(tmp_path / "gone") is None


@pytest.mark.parametrize("labels, group", [
    ({"com.docker.compose.project": "github-runner", "com.docker.compose.service": "runner-1"}, "runner"),
    ({"com.docker.compose.project": "gitlab-runner", "com.docker.compose.service": "runner"}, "runner"),
    ({"com.docker.compose.project": "jenkins", "com.docker.compose.service": "controller"}, "controller"),
    ({"com.docker.compose.project": "jenkins", "com.docker.compose.service": "agent"}, "runner"),
    ({"com.docker.compose.project": "petclinic-staging", "com.docker.compose.service": "petclinic"}, "staging"),
    ({"com.gitlab.gitlab-runner.job.id": "1"}, "runner"),
    ({}, None),
    (None, None),
])
def test_container_groups(labels, group):
    assert monitor.container_group({"Labels": labels}) == group


def test_row_uses_the_whole_machine_as_100_percent():
    before = sample(0.0, (1000, 800), {"a": ("runner", 1_000_000, 100.0), "c": ("controller", 0, 500.0)})
    after = sample(2.0, (1400, 900), {
        "a": ("runner", 2_000_000, 110.0),
        "b": ("runner", 1_000_000, 50.0),
        "c": ("controller", 400_000, 510.0),
    })
    row = monitor.make_row("jenkins", before, after, 2)
    assert row["host_cpu_percent"] == 75.0
    assert row["runner_cpu_percent"] == 50.0
    assert row["runner_memory_mb"] == 160.0
    assert row["controller_cpu_percent"] == 10.0
    assert row["sampled_at"] == "2026-12-24T01:02:03.456Z"
    assert "staging_cpu_percent" not in row
    assert set(row) <= set(monitor.COLUMNS)


def test_docker_is_asked_only_when_a_new_container_appears(tmp_path):
    calls = []

    def list_all():
        calls.append(1)
        return [{"Id": "a", "Labels": {"com.docker.compose.project": "github-runner"}}, {"Id": "b", "Labels": {}}]

    (tmp_path / "docker-a.scope").mkdir()
    (tmp_path / "docker.service").mkdir()
    groups = {}
    monitor.update_groups(groups, monitor.running_containers(tmp_path), list_all)
    monitor.update_groups(groups, monitor.running_containers(tmp_path), list_all)
    assert groups == {"a": "runner"}
    assert len(calls) == 1
    (tmp_path / "docker-b.scope").mkdir()
    monitor.update_groups(groups, monitor.running_containers(tmp_path), list_all)
    assert groups == {"a": "runner", "b": None}
    assert len(calls) == 2
