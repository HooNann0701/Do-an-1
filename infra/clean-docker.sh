#!/usr/bin/env bash
set -euo pipefail

: "${DOCKERHUB_USERNAME:?DOCKERHUB_USERNAME is required}"
APP_IMAGE="$DOCKERHUB_USERNAME/spring-petclinic"
started_ms=$(date +%s%3N)

remove_app_images() {
  docker image ls --quiet --filter "reference=$APP_IMAGE" | sort -u | xargs --no-run-if-empty docker image rm --force >/dev/null
}

case "${1:-}" in
  before-build)
    docker ps --all --quiet --filter label=com.docker.compose.project=petclinic-staging \
      | xargs --no-run-if-empty docker rm --force >/dev/null
    remove_app_images
    base_image=$(sed -n 's/^FROM //p' Dockerfile)
    docker image rm --force "$base_image" >/dev/null 2>&1 || true
    docker builder prune --all --force >/dev/null
    ;;
  before-deploy)
    remove_app_images
    docker builder prune --all --force >/dev/null
    ;;
  *)
    echo "Usage: clean-docker.sh before-build|before-deploy" >&2
    exit 1
    ;;
esac

echo "clean-docker $1 took $(($(date +%s%3N) - started_ms)) ms"
