export MSYS_NO_PATHCONV=1

RESOURCE_GROUP="rg-petclinic-ci"
LOCATION="japaneast"
ZONE="${ZONE:-2}"
VNET_NAME="vnet-petclinic-ci"
SUBNET_NAME="snet-runners"
NSG_NAME="nsg-petclinic-ci"
SSH_RULE_NAME="allow-ssh-from-team"
ADMIN_USER="azureuser"
VM_IMAGE="Canonical:ubuntu-24_04-lts:server:24.04.202612220"
VM_NAMES=(vm-github vm-gitlab vm-jenkins)
SSH_KEY="${SSH_KEY:-$HOME/.ssh/id_rsa}"
KNOWN_HOSTS="$HOME/.ssh/known_hosts_petclinic_ci"

WINDOWS_AZ_DIR="/c/Program Files/Microsoft SDKs/Azure/CLI2/wbin"
if ! command -v az >/dev/null && [ -d "$WINDOWS_AZ_DIR" ]; then
  PATH="$PATH:$WINDOWS_AZ_DIR"
fi

fail() {
  echo "ERROR: $*" >&2
  exit 1
}

local_path() {
  if command -v cygpath >/dev/null; then
    cygpath -m "$1"
  else
    echo "$1"
  fi
}

vm_size() {
  case "$1" in
    vm-github) echo "Standard_D2_v4" ;;
    vm-gitlab | vm-jenkins) echo "Standard_D2s_v4" ;;
    *) fail "unknown VM: $1" ;;
  esac
}

vm_ip() {
  az network public-ip show --resource-group "$RESOURCE_GROUP" --name "$1-ip" --query ipAddress --output tsv | tr -d '\r'
}

current_ip() {
  local trace ip
  trace=$(curl --ipv4 --fail --silent --max-time 15 https://www.cloudflare.com/cdn-cgi/trace) || fail "cannot detect public IP"
  if grep -qE '^warp=(on|plus)' <<<"$trace"; then
    fail "Cloudflare WARP is on, turn it off so the SSH rule matches the real IP"
  fi
  ip=$(sed -n 's/^ip=//p' <<<"$trace")
  [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "unexpected public IP format"
  echo "$ip"
}

vm_ssh() {
  local ip="$1"
  shift
  ssh -i "$SSH_KEY" -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=30 \
    -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$KNOWN_HOSTS" \
    "$ADMIN_USER@$ip" "$@"
}
