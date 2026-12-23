#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/../azure/common.sh"

GITHUB_REPO="HooNann0701/Do-an-1"

usage() {
  cat <<TEXT
Usage: runner.sh <command> <vm>
  build <vm>    copy the runner files to the VM and build the images
  secrets <vm>  prompt for the tokens the VM needs and store them there (vm-gitlab, vm-jenkins)
  start <vm>    start the runner containers
TEXT
}

copy_files() {
  tar --create --directory "$SCRIPT_DIR" toolbox.Dockerfile github gitlab jenkins \
    | vm_ssh "$ip" 'rm -rf /opt/petclinic/runner && mkdir -p /opt/petclinic/runner && tar --extract --no-same-owner --directory /opt/petclinic/runner'
}

build_images() {
  copy_files
  vm_ssh "$ip" 'cd /opt/petclinic/runner && docker build --quiet --tag petclinic/ci-toolbox:1 --file toolbox.Dockerfile .'
  case "$vm" in
    vm-github)
      vm_ssh "$ip" 'cd /opt/petclinic/runner/github && docker build --quiet --tag petclinic/github-runner:1 .'
      ;;
    vm-gitlab)
      vm_ssh "$ip" 'docker pull --quiet gitlab/gitlab-runner:v19.7.0'
      ;;
    vm-jenkins)
      vm_ssh "$ip" 'cd /opt/petclinic/runner/jenkins \
        && docker build --quiet --tag petclinic/jenkins-controller:1 --file controller.Dockerfile . \
        && docker build --quiet --tag petclinic/jenkins-agent:1 --file agent.Dockerfile .'
      ;;
  esac
}

prompt_secret() {
  local value
  read -rsp "$1: " value </dev/tty
  echo >/dev/tty
  [ -n "$value" ] || fail "$1 is empty"
  printf '%s' "$value"
}

store_secrets() {
  local value
  case "$vm" in
    vm-gitlab)
      value=$(prompt_secret "GitLab runner authentication token (glrt-...)")
      [[ "$value" == glrt-* ]] || fail "the runner token must start with glrt-"
      printf '%s' "$value" | vm_ssh "$ip" 'umask 077; mkdir -p /opt/petclinic/gitlab; token=$(cat); \
        sed "s|@RUNNER_TOKEN@|$token|" /opt/petclinic/runner/gitlab/config.toml.template > /opt/petclinic/gitlab/config.toml'
      ;;
    vm-jenkins)
      vm_ssh "$ip" 'umask 077; mkdir -p /opt/petclinic/jenkins; cd /opt/petclinic/jenkins; \
        [ -s ADMIN_PASSWORD ] || openssl rand -hex 16 | tr -d "\n" > ADMIN_PASSWORD'
      value=$(prompt_secret "Docker Hub username")
      printf '%s' "$value" | vm_ssh "$ip" 'umask 077; cat > /opt/petclinic/jenkins/DOCKERHUB_USERNAME'
      value=$(prompt_secret "Docker Hub access token")
      printf '%s' "$value" | vm_ssh "$ip" 'umask 077; cat > /opt/petclinic/jenkins/DOCKERHUB_TOKEN'
      ;;
    *)
      fail "$vm has no secrets to store"
      ;;
  esac
  echo "secrets stored on $vm"
}

start_containers() {
  case "$vm" in
    vm-github)
      gh api --method POST "repos/$GITHUB_REPO/actions/runners/registration-token" --jq .token \
        | vm_ssh "$ip" "read -r RUNNER_TOKEN; export RUNNER_TOKEN; export REPO_URL=https://github.com/$GITHUB_REPO; \
          docker compose --file /opt/petclinic/runner/github/compose.yml up --detach --force-recreate"
      ;;
    vm-gitlab)
      vm_ssh "$ip" '[ -s /opt/petclinic/gitlab/config.toml ] || { echo "run: runner.sh secrets vm-gitlab" >&2; exit 1; }; \
        docker compose --file /opt/petclinic/runner/gitlab/compose.yml up --detach --force-recreate'
      ;;
    vm-jenkins)
      vm_ssh "$ip" '[ -s /opt/petclinic/jenkins/DOCKERHUB_TOKEN ] || { echo "run: runner.sh secrets vm-jenkins" >&2; exit 1; }; \
        docker compose --file /opt/petclinic/runner/jenkins/compose.yml up --detach --force-recreate'
      ;;
  esac
}

if [ "$#" -ne 2 ]; then
  usage
  exit 1
fi
command="$1"
vm="$2"
vm_size "$vm" >/dev/null
ip=$(vm_ip "$vm")

case "$command" in
  build) build_images ;;
  secrets) store_secrets ;;
  start) start_containers ;;
  *)
    usage
    exit 1
    ;;
esac
