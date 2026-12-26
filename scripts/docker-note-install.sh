#!/usr/bin/env bash
# Rode UMA VEZ no notebook (pede senha do sudo):
#   curl -fsSL ...  ou: ./scripts/docker-note-install.sh
set -euo pipefail
sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io
sudo usermod -aG docker "$USER"
echo
echo "Docker instalado. Faça logout/login (ou: newgrp docker) e rode:"
echo "  cd ~/ktsentinel-guard && ./scripts/docker-note.sh up"