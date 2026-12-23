#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/common.sh"

usage() {
  cat <<TEXT
Usage: vm-power.sh <command> [vm...]
  status              show power state, size and IP
  start [vm...]       start the VMs
  stop [vm...]        deallocate the VMs so compute is no longer billed
  update-ip           allow SSH only from the current public IP addresses
  ssh <vm> [args...]  open an SSH session or run a command
  delete <vm...>      delete the named VMs and their OS disks
TEXT
}

for_each_vm() {
  local action="$1" pids=() failed=0 name
  shift
  local names=("$@")
  if [ "${#names[@]}" -eq 0 ]; then
    names=("${VM_NAMES[@]}")
  fi
  for name in "${names[@]}"; do
    vm_size "$name" >/dev/null
  done
  for name in "${names[@]}"; do
    az vm "$action" --resource-group "$RESOURCE_GROUP" --name "$name" --output none &
    pids+=("$!")
  done
  for pid in "${pids[@]}"; do
    wait "$pid" || failed=1
  done
  [ "$failed" -eq 0 ] || fail "az vm $action failed for at least one VM"
}

show_status() {
  az vm list --resource-group "$RESOURCE_GROUP" --show-details \
    --query "[].{name:name,size:hardwareProfile.vmSize,zone:zones[0],state:powerState,ip:publicIps}" --output table
}

command="${1:-}"
[ "$#" -gt 0 ] && shift

case "$command" in
  status)
    show_status
    ;;
  start)
    for_each_vm start "$@"
    show_status
    ;;
  stop)
    for_each_vm deallocate "$@"
    show_status
    ;;
  update-ip)
    ip_list=$(current_ip_prefixes)
    mapfile -t my_ip_prefixes <<<"$ip_list"
    az network nsg rule update --resource-group "$RESOURCE_GROUP" --nsg-name "$NSG_NAME" --name "$SSH_RULE_NAME" \
      --source-address-prefixes "${my_ip_prefixes[@]}" --output none
    echo "SSH rule updated: ${#my_ip_prefixes[@]} address(es)"
    ;;
  ssh)
    [ "$#" -gt 0 ] || fail "missing VM name"
    vm_size "$1" >/dev/null
    ip=$(vm_ip "$1")
    shift
    vm_ssh "$ip" "$@"
    ;;
  delete)
    [ "$#" -gt 0 ] || fail "name the VMs to delete"
    for name in "$@"; do
      vm_size "$name" >/dev/null
      az vm delete --resource-group "$RESOURCE_GROUP" --name "$name" --yes --output none
      echo "$name deleted"
    done
    ;;
  *)
    usage
    exit 1
    ;;
esac
