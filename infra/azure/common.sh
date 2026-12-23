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

IP_ECHO_URLS=(
  https://ifconfig.me/ip
  https://api.ipify.org
  https://checkip.amazonaws.com
  https://ipv4.icanhazip.com
  https://v4.ident.me
  https://ipinfo.io/ip
  https://api-ipv4.ip.sb/ip
  https://ipecho.net/plain
  https://ipv4.wtfismyip.com/text
  https://ifconfig.co/ip
  https://eth0.me
  https://myexternalip.com/raw
  https://ipv4.seeip.org
  https://4.tnedi.me
  https://www.trackip.net/ip
  https://ipapi.co/ip
  https://ip.me
  https://am.i.mullvad.net/ip
)

current_ip_prefixes() {
  local trace prefixes url
  trace=$(curl --ipv4 --fail --silent --max-time 15 https://www.cloudflare.com/cdn-cgi/trace) || fail "cannot detect public IP"
  if grep -qE '^warp=(on|plus)' <<<"$trace"; then
    fail "Cloudflare WARP is on, turn it off so the SSH rule matches the real IP"
  fi
  prefixes=$(
    {
      sed -n 's/^ip=//p' <<<"$trace"
      for url in "${IP_ECHO_URLS[@]}"; do
        { curl --ipv4 --fail --silent --location --max-time 10 --user-agent curl --write-out '\n' "$url" || true; } &
      done
      wait
    } | tr -d '\r ' | grep -E '^([0-9]{1,3}\.){3}[0-9]{1,3}$' | sort -u | sed 's|$|/32|'
  )
  [ -n "$prefixes" ] || fail "cannot detect public IP"
  echo "$prefixes"
}

vm_ssh() {
  local ip="$1"
  shift
  ssh -i "$SSH_KEY" -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=30 \
    -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$KNOWN_HOSTS" \
    "$ADMIN_USER@$ip" "$@"
}
