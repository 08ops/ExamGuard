#!/usr/bin/env bash
# Creates the ExamGuard server on Microsoft Azure: one Ubuntu 24.04 VM with Docker, a public web
# address (NAME-xxxxxx.REGION.cloudapp.azure.com) and the ports ExamGuard needs.
#
# Run it in Azure Cloud Shell: portal.azure.com -> the >_ icon at the top -> Bash. There:
#
#   git clone https://github.com/08ops/ExamGuard.git
#   bash ExamGuard/deploy/all-in-cloud/azure-create-vm.sh
#
# To also log in from your own computer, pass its public SSH key (the one line in ~/.ssh/id_ed25519.pub):
#
#   SSH_PUBLIC_KEY="ssh-ed25519 AAAA... you@laptop" bash ExamGuard/deploy/all-in-cloud/azure-create-vm.sh
#
# Optional settings:
#   LOCATION   Azure region. Default southafricanorth. Others: westeurope, uksouth, northeurope.
#              (Student subscriptions only allow some regions; the error message lists them.)
#   SIZE       VM size. Default Standard_B2ms (2 vCPU, 8 GB RAM): a demo and 1 camera.
#              Standard_D4s_v5 (4 vCPU, 16 GB) for 2-3 cameras; a GPU VM for more (see README.md).
#   NAME       Name prefix for everything created. Default examguard.
#
# Costs money while the VM runs. Stop it when not needed:   az vm deallocate -g examguard-rg -n examguard-vm
# Delete everything:                                        az group delete -n examguard-rg
set -euo pipefail

NAME=${NAME:-examguard}
LOCATION=${LOCATION:-southafricanorth}
SIZE=${SIZE:-Standard_B2ms}
RG=${RG:-$NAME-rg}
VM=${VM:-$NAME-vm}
DNS_LABEL=${DNS_LABEL:-$NAME-$(openssl rand -hex 3)}
ADMIN_USER=${ADMIN_USER:-azureuser}

echo "Subscription: $(az account show --query name -o tsv)"
echo "Creating $VM ($SIZE) in $LOCATION ..."

# Keys allowed to log in: this Cloud Shell's own key, plus your computer's key if given.
[ -f ~/.ssh/id_rsa.pub ] || ssh-keygen -t rsa -b 4096 -N "" -f ~/.ssh/id_rsa -q
KEYS=(~/.ssh/id_rsa.pub)
if [ -n "${SSH_PUBLIC_KEY:-}" ]; then
  printf '%s\n' "$SSH_PUBLIC_KEY" > ~/examguard_extra_key.pub
  KEYS+=(~/examguard_extra_key.pub)
fi

# Installed on first boot: Docker, Docker Compose and git.
cat > ~/examguard-cloud-init.yml <<EOF
#cloud-config
package_update: true
packages: [docker.io, docker-compose-v2, git]
runcmd:
  - systemctl enable --now docker
  - usermod -aG docker $ADMIN_USER
EOF

az group create -n "$RG" -l "$LOCATION" -o none
az vm create -g "$RG" -n "$VM" -l "$LOCATION" \
  --image Canonical:ubuntu-24_04-lts:server:latest --size "$SIZE" \
  --admin-username "$ADMIN_USER" --ssh-key-values "${KEYS[@]}" \
  --public-ip-sku Standard --public-ip-address-dns-name "$DNS_LABEL" \
  --os-disk-size-gb 64 --custom-data ~/examguard-cloud-init.yml -o none

# Web (HTTP for the certificate, HTTPS for the dashboard) and the stream receiver (RTSP 8554, SRT 8890).
az vm open-port -g "$RG" -n "$VM" --port 80,443 --priority 1010 -o none
az vm open-port -g "$RG" -n "$VM" --port 8554,8890 --priority 1020 -o none

FQDN=$(az vm show -d -g "$RG" -n "$VM" --query fqdns -o tsv)
IP=$(az vm show -d -g "$RG" -n "$VM" --query publicIps -o tsv)

cat <<EOF

Done. Your server:
  Web address  $FQDN
  IP address   $IP
  Log in       ssh $ADMIN_USER@$FQDN

Next: copy ExamGuard to it and start it. From the project folder on your computer (Git Bash):
  deploy/all-in-cloud/push-to-server.sh $ADMIN_USER@$FQDN

The VM costs money while it runs. Stop it:  az vm deallocate -g $RG -n $VM
                                   Start:   az vm start -g $RG -n $VM
EOF
