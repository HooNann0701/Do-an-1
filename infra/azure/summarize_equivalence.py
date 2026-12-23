import csv
import statistics
import sys
from collections import defaultdict

THRESHOLD_PERCENT = 5.0


def load(path, run_id):
    with open(path, encoding="utf-8", newline="") as handle:
        return [row for row in csv.DictReader(handle) if row["run_id"] == run_id]


def medians_by_metric(rows):
    values = defaultdict(lambda: defaultdict(list))
    for row in rows:
        values[(row["metric"], row["unit"])][row["vm"]].append(float(row["value"]))
    return {
        metric: {vm: statistics.median(samples) for vm, samples in by_vm.items()}
        for metric, by_vm in values.items()
    }


def spread_percent(medians):
    lowest = min(medians.values())
    highest = max(medians.values())
    return (highest - lowest) / lowest * 100


def main():
    path, run_id = sys.argv[1:3]
    rows = load(path, run_id)
    if not rows:
        sys.exit(f"no rows for run {run_id}")

    cpu_models = {row["vm"]: row["cpu_model"] for row in rows}
    for vm, model in sorted(cpu_models.items()):
        print(f"{vm}: {model}")
    same_cpu = len(set(cpu_models.values())) == 1

    vms = sorted(cpu_models)
    print(f"{'metric':<24}{'unit':<20}" + "".join(f"{vm:>14}" for vm in vms) + f"{'spread_%':>10}")
    within_threshold = True
    for (metric, unit), medians in medians_by_metric(rows).items():
        spread = spread_percent(medians)
        within_threshold = within_threshold and spread < THRESHOLD_PERCENT
        print(f"{metric:<24}{unit:<20}" + "".join(f"{medians[vm]:>14.2f}" for vm in vms) + f"{spread:>10.2f}")

    print(f"same_cpu={same_cpu} within_{THRESHOLD_PERCENT:g}_percent={within_threshold}")
    sys.exit(0 if within_threshold else 2)


if __name__ == "__main__":
    main()
