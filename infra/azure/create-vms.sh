#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/common.sh"

[ -f "$SSH_KEY.pub" ] || fail "missing SSH public key: $SSH_KEY.pub"

targets=("$@")
if [ "${#targets[@]}" -eq 0 ]; then
  targets=("${VM_NAMES[@]}")
fi
for name in "${targets[@]}"; do
  vm_size "$name" >/dev/null
done

ip_list=$(current_ip_prefixes)
mapfile -t my_ip_prefixes <<<"$ip_list"

create_network() {
  az group create --name "$RESOURCE_GROUP" --location "$LOCATION" --output none
  az network nsg create --resource-group "$RESOURCE_GROUP" --name "$NSG_NAME" --location "$LOCATION" --output none
  az network nsg rule create --resource-group "$RESOURCE_GROUP" --nsg-name "$NSG_NAME" --name "$SSH_RULE_NAME" \
    --priority 100 --direction Inbound --access Allow --protocol Tcp \
    --source-address-prefixes "${my_ip_prefixes[@]}" --source-port-ranges '*' \
    --destination-address-prefixes '*' --destination-port-ranges 22 --output none
  if ! az network vnet show --resource-group "$RESOURCE_GROUP" --name "$VNET_NAME" --output none 2>/dev/null; then
    az network vnet create --resource-group "$RESOURCE_GROUP" --name "$VNET_NAME" --location "$LOCATION" \
      --address-prefixes 10.20.0.0/24 --subnet-name "$SUBNET_NAME" --subnet-prefixes 10.20.0.0/27 \
      --network-security-group "$NSG_NAME" --output none
  fi
}

create_vm() {
  local name="$1"
  if ! az network public-ip show --resource-group "$RESOURCE_GROUP" --name "$name-ip" --output none 2>/dev/null; then
    az network public-ip create --resource-group "$RESOURCE_GROUP" --name "$name-ip" --location "$LOCATION" \
      --sku Standard --allocation-method Static --version IPv4 --zone "$ZONE" --output none
  fi
  if ! az network nic show --resource-group "$RESOURCE_GROUP" --name "$name-nic" --output none 2>/dev/null; then
    az network nic create --resource-group "$RESOURCE_GROUP" --name "$name-nic" --location "$LOCATION" \
      --vnet-name "$VNET_NAME" --subnet "$SUBNET_NAME" --public-ip-address "$name-ip" \
      --accelerated-networking true --output none
  fi
  az vm create --resource-group "$RESOURCE_GROUP" --name "$name" --location "$LOCATION" --zone "$ZONE" \
    --size "$(vm_size "$name")" --image "$VM_IMAGE" --nics "$name-nic" --nic-delete-option Detach \
    --storage-sku StandardSSD_LRS --os-disk-size-gb 64 --os-disk-caching None --os-disk-delete-option Delete \
    --admin-username "$ADMIN_USER" --authentication-type ssh --ssh-key-values "$(local_path "$SSH_KEY.pub")" \
    --custom-data "$(local_path "$SCRIPT_DIR/cloud-init.yml")" --output none
  ssh-keygen -R "$(vm_ip "$name")" -f "$KNOWN_HOSTS" >/dev/null 2>&1 || true
  echo "$name created"
}

create_network

pids=()
for name in "${targets[@]}"; do
  create_vm "$name" &
  pids+=("$!")
done
failed=0
for pid in "${pids[@]}"; do
  wait "$pid" || failed=1
done
[ "$failed" -eq 0 ] || fail "at least one VM was not created"

for name in "${targets[@]}"; do
  ip=$(vm_ip "$name")
  for attempt in $(seq 1 30); do
    if vm_ssh "$ip" true 2>/dev/null; then
      break
    fi
    [ "$attempt" -lt 30 ] || fail "$name is not reachable over SSH"
    sleep 5
  done
  vm_ssh "$ip" 'cloud-init status --wait && docker --version'
done
