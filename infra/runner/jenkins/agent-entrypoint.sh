#!/usr/bin/env bash
set -euo pipefail

JENKINS_URL="http://127.0.0.1:8080"
AGENT_NAME="petclinic-azure"

agent_secret() {
  printf 'user = "admin:%s"\n' "$(cat /run/secrets/ADMIN_PASSWORD)" \
    | curl --config - --fail --silent --max-time 10 "$JENKINS_URL/computer/$AGENT_NAME/jenkins-agent.jnlp" \
    | sed -n 's/.*<application-desc[^>]*><argument>\([0-9a-f]*\)<\/argument>.*/\1/p'
}

until secret=$(agent_secret) && [ -n "$secret" ]; do
  sleep 3
done
printf '%s' "$secret" >/run/agent-secret
unset secret

exec java -jar /usr/share/jenkins/agent.jar -url "$JENKINS_URL" -name "$AGENT_NAME" -secret @/run/agent-secret \
  -webSocket -workDir /home/jenkins/agent
