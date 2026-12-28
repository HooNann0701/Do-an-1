#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/../infra/azure/common.sh"

VM_POWER="$SCRIPT_DIR/../infra/azure/vm-power.sh"
REMOTE_DIR="/opt/petclinic/benchmark"
TAG="${TAG:-experiment-v1}"
WATCH_SECONDS="${WATCH_SECONDS:-300}"

usage() {
  cat <<TEXT
Usage: remote.sh <command> [args...]
  allow-ssh                      allow SSH from every public IP address this network uses
  deploy <vm>                    copy the measurement scripts to the VM
  token <vm>                     prompt for the API token and store it on the VM (vm-github, vm-gitlab)
  runners <vm> stop|start        stop or start every container on the VM
  start <vm> <dir> [options...]  start the collector and the monitor, options go to trigger_and_collect.py
  stop <vm>                      stop the collector and the monitor, a later start resumes the plan
  status [vm...]                 show the state, the number of recorded runs and the last log line
  fetch <vm> <dir>               copy the results to benchmark/<dir>
  watch <dir> [vm...]            wait for each VM to finish, fetch its results, then deallocate it
<dir> is data for the real experiment and pilot for a trial.
TEXT
}

platform_of() {
  vm_size "$1" >/dev/null
  echo "${1#vm-}"
}

check_dir() {
  case "$1" in
    data | pilot) ;;
    *) fail "unknown output directory: $1" ;;
  esac
}

probe_public_ips() {
  local prefix suffix
  for prefix in 104.16 104.17 104.18 104.19 104.20 104.21 104.22 104.24 104.25 104.26 172.64 172.65 172.66 172.67; do
    for suffix in 1.10 40.77 123.96 200.45; do
      { curl --ipv4 --silent --max-time 8 --resolve "www.cloudflare.com:443:$prefix.$suffix" \
        https://www.cloudflare.com/cdn-cgi/trace | sed -n 's/^ip=//p' || true; } &
    done
  done
  wait
}

allow_ssh() {
  local known probed prefixes
  known=$(current_ip_prefixes) || return 1
  probed=$(probe_public_ips | tr -d '\r ' | grep -E '^([0-9]{1,3}\.){3}[0-9]{1,3}$' | sort -u | sed 's|$|/32|')
  mapfile -t prefixes < <(printf '%s\n' "$known" "$probed" | sed '/^$/d' | sort -u)
  az network nsg rule update --resource-group "$RESOURCE_GROUP" --nsg-name "$NSG_NAME" --name "$SSH_RULE_NAME" \
    --source-address-prefixes "${prefixes[@]}" --output none || return 1
  echo "SSH rule updated: ${#prefixes[@]} address(es)"
}

deploy_scripts() {
  tar --create --directory "$SCRIPT_DIR" trigger_and_collect.py monitor.py \
    | vm_ssh "$1" "mkdir -p $REMOTE_DIR/state && tar --extract --no-same-owner --directory $REMOTE_DIR"
  echo "scripts copied"
}

store_token() {
  local ip="$1" platform="$2" value
  case "$platform" in
    github | gitlab) ;;
    *) fail "$platform does not need a token" ;;
  esac
  read -rsp "$platform API token: " value </dev/tty
  echo >/dev/tty
  [ -n "$value" ] || fail "the token is empty"
  printf '%s' "$value" | vm_ssh "$ip" "umask 077; mkdir -p $REMOTE_DIR/state; cat > $REMOTE_DIR/state/token"
  echo "token stored on vm-$platform"
}

control_runners() {
  case "$2" in
    stop) vm_ssh "$1" 'docker ps --quiet | xargs --no-run-if-empty docker stop >/dev/null; docker ps' ;;
    start) vm_ssh "$1" 'docker ps --all --quiet --filter label=com.docker.compose.project | xargs --no-run-if-empty docker start >/dev/null; docker ps' ;;
    *) fail "use stop or start" ;;
  esac
}

start_collector() {
  local ip="$1" platform="$2" dir="$3" sha
  shift 3
  sha=$(git -C "$(local_path "$SCRIPT_DIR")" rev-parse --verify "$TAG^{commit}")
  vm_ssh "$ip" bash -s -- "$platform" "$dir" "$TAG" "$sha" "$@" <<'REMOTE'
set -euo pipefail
cd /opt/petclinic/benchmark
if grep -qa state/session.sh "/proc/$(cat state/pid 2>/dev/null)/cmdline" 2>/dev/null; then
  echo "ERROR: the collector is already running" >&2
  exit 1
fi
if [ "$1" != jenkins ] && [ ! -s state/token ]; then
  echo "ERROR: run remote.sh token vm-$1 first" >&2
  exit 1
fi
mkdir -p "$2"
rm -f state/exit_code
cat > state/session.sh <<'SESSION'
platform="$1" dir="$2" tag="$3" sha="$4"
shift 4
python3 monitor.py --platform "$platform" --output "$dir/resources_$platform.csv" 2>>"$dir/monitor_$platform.log" &
monitor=$!
case "$platform" in
  github) export GITHUB_REPOSITORY=HooNann0701/Do-an-1 GITHUB_TOKEN="$(cat state/token)" ;;
  gitlab) export GITLAB_PROJECT=tchnhan0701/doan1 GITLAB_TOKEN="$(cat state/token)" ;;
  jenkins) export JENKINS_URL=http://127.0.0.1:8080 JENKINS_PASSWORD="$(cat /opt/petclinic/jenkins/ADMIN_PASSWORD)" ;;
esac
code=0
python3 trigger_and_collect.py --platform "$platform" --tag "$tag" --expected-sha "$sha" --output-dir "$dir" "$@" \
  >/dev/null 2>>"$dir/collector_$platform.log" || code=$?
kill "$monitor" || true
echo "$code" >state/exit_code
SESSION
setsid nohup bash state/session.sh "$@" </dev/null >/dev/null 2>&1 &
echo "$!" >state/pid
echo "$2" >state/dir
sleep 3
kill -0 "$(cat state/pid)" 2>/dev/null || { tail -n 5 "$2/collector_$1.log" >&2; exit 1; }
echo "collector started, results in $2"
REMOTE
}

stop_collector() {
  vm_ssh "$1" bash -s <<'REMOTE'
cd /opt/petclinic/benchmark
if grep -qa state/session.sh "/proc/$(cat state/pid 2>/dev/null)/cmdline" 2>/dev/null && kill -TERM -- "-$(cat state/pid)"; then
  echo "collector stopped"
else
  echo "the collector is not running"
fi
REMOTE
}

show_state() {
  vm_ssh "$1" bash -s -- "$2" <<'REMOTE'
cd /opt/petclinic/benchmark 2>/dev/null && [ -f state/pid ] || { echo "idle"; exit 0; }
dir=$(cat state/dir)
if [ -f state/exit_code ]; then
  state="exited $(cat state/exit_code)"
elif grep -qa state/session.sh "/proc/$(cat state/pid)/cmdline" 2>/dev/null; then
  state="running"
else
  state="died"
fi
runs="$dir/runs_$1.csv"
echo "$state | dir=$dir | runs=$(tail -n +2 "$runs" 2>/dev/null | wc -l) green=$(cat "$runs" 2>/dev/null | grep -c ',success,') | $(tail -n 1 "$dir/collector_$1.log" 2>/dev/null)"
REMOTE
}

fetch_results() {
  local ip="$1" platform="$2" dir="$3"
  vm_ssh "$ip" "tar --create --gzip --directory $REMOTE_DIR $dir" | tar --extract --gzip --directory "$SCRIPT_DIR"
  echo "$platform results copied to benchmark/$dir"
}

verify_results() {
  local ip="$1" platform="$2" dir="$3"
  vm_ssh "$ip" "cd $REMOTE_DIR/$dir && sha256sum runs_$platform.csv jobs_$platform.csv resources_$platform.csv" \
    | (cd "$SCRIPT_DIR/$dir" && sha256sum --check --quiet)
}

watch_vms() {
  local dir="$1" vm platform state misses=0
  local -A ips=()
  shift
  local remaining=("$@") next attention=()
  [ "${#remaining[@]}" -gt 0 ] || remaining=("${VM_NAMES[@]}")
  for vm in "${remaining[@]}"; do
    ips[$vm]=$(vm_ip "$vm")
  done
  while true; do
    next=()
    for vm in "${remaining[@]}"; do
      platform=$(platform_of "$vm")
      if ! state=$(show_state "${ips[$vm]}" "$platform" 2>&1); then
        echo "$(date -u +%FT%TZ) $vm unreachable"
        misses=$((misses + 1))
        next+=("$vm")
        continue
      fi
      echo "$(date -u +%FT%TZ) $vm $state"
      case "$state" in
        *"| dir=$dir |"*) ;;
        *)
          echo "$vm is not collecting into $dir, no longer watched"
          attention+=("$vm")
          continue
          ;;
      esac
      case "$state" in
        "exited 0 "*)
          if fetch_results "${ips[$vm]}" "$platform" "$dir" && verify_results "${ips[$vm]}" "$platform" "$dir"; then
            "$VM_POWER" stop "$vm" || next+=("$vm")
          else
            echo "$vm finished but its results were not copied, trying again later"
            next+=("$vm")
          fi
          ;;
        running*) next+=("$vm") ;;
        *)
          fetch_results "${ips[$vm]}" "$platform" "$dir" || true
          echo "$vm needs attention and stays on, no longer watched"
          attention+=("$vm")
          ;;
      esac
    done
    [ "${#next[@]}" -gt 0 ] || break
    remaining=("${next[@]}")
    if [ "$misses" -ge 3 ]; then
      allow_ssh || true
      misses=0
    fi
    sleep "$WATCH_SECONDS"
  done
  [ "${#attention[@]}" -eq 0 ] || fail "check these VMs: ${attention[*]}"
  echo "all VMs finished"
}

command="${1:-}"
[ "$#" -gt 0 ] && shift

case "$command" in
  allow-ssh) allow_ssh ;;
  watch)
    check_dir "${1:-}"
    watch_vms "$@"
    ;;
  status)
    [ "$#" -gt 0 ] || set -- "${VM_NAMES[@]}"
    for vm in "$@"; do
      echo "$vm $(show_state "$(vm_ip "$vm")" "$(platform_of "$vm")")"
    done
    ;;
  deploy | token | runners | start | stop | fetch)
    [ "$#" -gt 0 ] || fail "missing VM name"
    vm="$1"
    shift
    platform=$(platform_of "$vm")
    ip=$(vm_ip "$vm")
    case "$command" in
      deploy) deploy_scripts "$ip" ;;
      token) store_token "$ip" "$platform" ;;
      runners) control_runners "$ip" "${1:-}" ;;
      stop) stop_collector "$ip" ;;
      start)
        check_dir "${1:-}"
        start_collector "$ip" "$platform" "$@"
        ;;
      fetch)
        check_dir "${1:-}"
        fetch_results "$ip" "$platform" "$1"
        ;;
    esac
    ;;
  *)
    usage
    exit 1
    ;;
esac
