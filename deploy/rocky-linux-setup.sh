#!/usr/bin/env bash
# Rocky Linux 9 host bootstrap (run as root). Does not mutate Cloud Agent VMs.
set -euo pipefail
dnf install -y python3.12 python3.12-pip git nginx
useradd --system --home /opt/ecomr --shell /sbin/nologin ecomr || true
mkdir -p /opt/ecomr
rsync -a --delete --exclude .git --exclude .venv ./ /opt/ecomr/
python3.12 -m venv /opt/ecomr/.venv
/opt/ecomr/.venv/bin/pip install -r /opt/ecomr/requirements.txt
chown -R ecomr:ecomr /opt/ecomr
install -m 0644 /opt/ecomr/deploy/ecomr.service /etc/systemd/system/ecomr.service
install -m 0644 /opt/ecomr/deploy/nginx.conf /etc/nginx/conf.d/ecomr.conf
systemctl daemon-reload
systemctl enable --now ecomr nginx
echo "Ecomr is listening behind nginx on port 80."
