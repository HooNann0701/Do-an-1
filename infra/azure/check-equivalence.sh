#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/common.sh"

DATA_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)/benchmark/data"
RESULT_CSV="$DATA_DIR/vm_equivalence.csv"
ITERATIONS="${ITERATIONS:-5}"
SOURCE_REPO="https://github.com/HooNann0701/Do-an-1.git"
SOURCE_COMMIT="977301c"
JDK_IMAGE="eclipse-temurin:21.0.13.1_2-jdk-jammy"
PYTHON="$(command -v python3 || command -v python)"

run_id=$(date -u +%Y-%m-%dT%H:%M:%SZ)
work_dir=$(mktemp -d)
trap 'rm -rf "$work_dir"' EXIT

cat > "$work_dir/remote.sh" <<'REMOTE'
set -euo pipefail
iterations="$1"
repo="$2"
commit="$3"
jdk_image="$4"
bench_dir=/opt/petclinic/equivalence
fio_file="$bench_dir/fio.bin"

maven() {
  docker run --rm --user "$(id -u):$(id -g)" --env HOME=/work/home --env MAVEN_USER_HOME=/work/m2 \
    --env MAVEN_ARGS=-Dmaven.repo.local=/work/m2/repository \
    --volume "$bench_dir:/work" --workdir /work/source "$jdk_image" ./mvnw -B "$@"
}

disk() {
  fio --name=bench --filename="$fio_file" --size=256M --bs=4k --iodepth=32 --ioengine=libaio --direct=1 \
    --rw="$1" --runtime=3 --time_based --output-format=json | jq ".jobs[0].$2.iops"
}

mkdir -p "$bench_dir/home"
if [ ! -d "$bench_dir/source" ]; then
  git clone --quiet "$repo" "$bench_dir/source"
fi
git -C "$bench_dir/source" checkout --quiet "$commit"
docker pull --quiet "$jdk_image" >/dev/null
rm -rf "$bench_dir/source/target"
maven compile >"$bench_dir/warmup.log" 2>&1 || { tail -30 "$bench_dir/warmup.log" >&2; exit 1; }
rm -rf "$bench_dir/source/target"
maven -o compile >"$bench_dir/warmup.log" 2>&1 || { tail -30 "$bench_dir/warmup.log" >&2; exit 1; }
disk randread read >/dev/null

{
  echo "== lscpu"
  lscpu
  echo "== memory"
  free -m | sed -n '1,2p'
  echo "== kernel"
  uname -r
  echo "== docker"
  docker version --format '{{.Server.Version}}'
} | sed 's/^/INFO|/'

for i in $(seq 1 "$iterations"); do
  echo "DATA|cpu_1_thread|events_per_second|$i|$(sysbench cpu --threads=1 --time=3 --cpu-max-prime=20000 run | awk '/events per second/{print $4}')"
  echo "DATA|cpu_2_threads|events_per_second|$i|$(sysbench cpu --threads=2 --time=3 --cpu-max-prime=20000 run | awk '/events per second/{print $4}')"
  echo "DATA|memory_throughput|mib_per_second|$i|$(sysbench memory --threads=1 --memory-block-size=1M --memory-total-size=1T --time=2 run | sed -n 's/.*(\([0-9.]*\) MiB\/sec).*/\1/p')"
  echo "DATA|disk_random_read|iops|$i|$(disk randread read)"
  echo "DATA|disk_random_write|iops|$i|$(disk randwrite write)"
  rm -rf "$bench_dir/source/target"
  started=$(date +%s.%N)
  maven -o compile >"$bench_dir/compile.log" 2>&1
  finished=$(date +%s.%N)
  echo "DATA|maven_offline_compile|seconds|$i|$(awk -v a="$started" -v b="$finished" 'BEGIN{printf "%.3f", b-a}')"
done
rm -f "$fio_file"
REMOTE

pids=()
for name in "${VM_NAMES[@]}"; do
  ip=$(vm_ip "$name")
  vm_ssh "$ip" bash -s -- "$ITERATIONS" "$SOURCE_REPO" "$SOURCE_COMMIT" "$JDK_IMAGE" \
    <"$work_dir/remote.sh" >"$work_dir/$name.out" &
  pids+=("$!")
done
failed=0
for pid in "${pids[@]}"; do
  wait "$pid" || failed=1
done
[ "$failed" -eq 0 ] || fail "the benchmark failed on at least one VM"

mkdir -p "$DATA_DIR"
if [ ! -f "$RESULT_CSV" ]; then
  echo "run_id,vm,vm_size,cpu_model,metric,unit,iteration,value" >"$RESULT_CSV"
fi
for name in "${VM_NAMES[@]}"; do
  cpu_model=$(tr -d '\r' <"$work_dir/$name.out" | sed -n 's/^INFO|Model name: *//p')
  {
    echo "=== $run_id"
    tr -d '\r' <"$work_dir/$name.out" | sed -n 's/^INFO|//p'
  } >>"$DATA_DIR/lscpu_${name//-/_}.txt"
  tr -d '\r' <"$work_dir/$name.out" | awk -F'|' -v run="$run_id" -v vm="$name" -v size="$(vm_size "$name")" -v cpu="$cpu_model" \
    '$1 == "DATA" { printf "%s,%s,%s,%s,%s,%s,%s,%s\n", run, vm, size, cpu, $2, $3, $4, $5 }' >>"$RESULT_CSV"
done

"$PYTHON" "$(local_path "$SCRIPT_DIR/summarize_equivalence.py")" "$(local_path "$RESULT_CSV")" "$run_id"
