#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/common.sh"

BUDGET_NAME="budget-petclinic-ci"
AMOUNT_USD="${1:-30}"
ALERT_EMAIL="${ALERT_EMAIL:-$(az account show --query user.name --output tsv | tr -d '\r')}"
[[ "$ALERT_EMAIL" == *@*.* ]] || fail "set ALERT_EMAIL to the address that receives the alerts"

body=$(mktemp)
trap 'rm -f "$body"' EXIT

notification() {
  printf '"%s": {"enabled": true, "operator": "GreaterThanOrEqualTo", "threshold": %s, "thresholdType": "%s", "contactEmails": ["%s"]}' \
    "$1" "$2" "$3" "$ALERT_EMAIL"
}

cat > "$body" <<JSON
{
  "properties": {
    "category": "Cost",
    "amount": $AMOUNT_USD,
    "timeGrain": "Annually",
    "timePeriod": {"startDate": "2026-12-01T00:00:00Z", "endDate": "2027-11-30T00:00:00Z"},
    "notifications": {
      $(notification actual50 50 Actual),
      $(notification actual80 80 Actual),
      $(notification actual100 100 Actual),
      $(notification forecast100 100 Forecasted)
    }
  }
}
JSON

az rest --method put \
  --url "https://management.azure.com/subscriptions/{subscriptionId}/providers/Microsoft.Consumption/budgets/$BUDGET_NAME?api-version=2023-05-01" \
  --body "@$(local_path "$body")" \
  --query "{name:name,amount:properties.amount,timeGrain:properties.timeGrain,alerts:keys(properties.notifications)}" --output json
