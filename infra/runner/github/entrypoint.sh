#!/usr/bin/env bash
set -euo pipefail

cd /runner
if [ ! -f .runner ]; then
  ./config.sh --unattended --replace --disableupdate \
    --url "$REPO_URL" --token "$RUNNER_TOKEN" \
    --name "$RUNNER_NAME" --labels petclinic-azure --no-default-labels --work _work
fi
unset RUNNER_TOKEN
exec ./run.sh
