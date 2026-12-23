#!/bin/bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
[ "$(id -u)" = 0 ] || { echo 'Run via sudo'; exit 1; }
[ ! -e /run/dsmc-bench-session.json ] || { echo 'Active maintenance session: restore first'; exit 1; }
if systemctl is-active --quiet dsmc-bench.service; then echo 'Stop and restore existing bench first'; exit 1; fi
pm2path=$(command -v pm2 || true)
for h in /home/pi /root; do [ -n "$pm2path" ] || [ ! -x "$h/.nvm" ] || pm2path=$(ls -1d "$h"/.nvm/versions/node/*/bin/pm2 2>/dev/null | tail -1); done
# No PM2 is allowed only when no PM2 daemon exists; a running daemon without a usable pm2 binary must not be ignored.
if [ -z "$pm2path" ] && { [ -e /root/.pm2/rpc.sock ] || [ -e /home/pi/.pm2/rpc.sock ]; }; then echo 'PM2 daemon running but pm2 binary not found'; exit 1; fi
# Only provision a dedicated ed25519 public key; no arbitrary authorized_keys options.
read -r type key comment < service_key.pub
[ "$type" = ssh-ed25519 ] && [[ "$key" =~ ^[A-Za-z0-9+/=]+$ ]] || { echo 'Invalid key'; exit 1; }
ssh-keygen -lf service_key.pub >/dev/null
install -d -m 0755 -o root -g root /opt/dsmc-bench
for f in dsmc_web.py dsmc_can.py dsmc_test.py motor_control.py token_store.py service_control.py service_entry.py sd_clone.py env_sensor.py; do install -m 0644 -o root -g root "$f" /opt/dsmc-bench/; done
printf '%s\n' "$pm2path" >/opt/dsmc-bench/pm2.path
chmod 644 /opt/dsmc-bench/pm2.path
install -m 0755 -o root -g root dsmc-service-ssh /usr/local/bin/dsmc-service-ssh
install -m 0755 -o root -g root dsmc-service-control /usr/local/sbin/dsmc-service-control
install -m 0644 -o root -g root dsmc-bench.service /etc/systemd/system/dsmc-bench.service
printf '%s\n' 'pi ALL=(root) NOPASSWD: /usr/local/sbin/dsmc-service-control status, /usr/local/sbin/dsmc-service-control enter, /usr/local/sbin/dsmc-service-control enter-1.3, /usr/local/sbin/dsmc-service-control enter-1.8, /usr/local/sbin/dsmc-service-control restore, /usr/local/sbin/dsmc-service-control clone-scan, /usr/local/sbin/dsmc-service-control clone-status, /usr/local/sbin/dsmc-service-control clone-cancel, /usr/local/sbin/dsmc-service-control clone-start-sda, /usr/local/sbin/dsmc-service-control clone-start-sdb, /usr/local/sbin/dsmc-service-control clone-start-sdc, /usr/local/sbin/dsmc-service-control clone-start-sdd' > /etc/sudoers.d/dsmc-bench.tmp
chmod 440 /etc/sudoers.d/dsmc-bench.tmp
visudo -cf /etc/sudoers.d/dsmc-bench.tmp >/dev/null
mv /etc/sudoers.d/dsmc-bench.tmp /etc/sudoers.d/dsmc-bench
# sshd (StrictModes) refuses every key while the home folder is writable by others or owned by a third user.
case "$(stat -c %U /home/pi)" in pi|root) ;; *) chown pi /home/pi ;; esac
chmod go-w /home/pi
# Append dedicated restricted key as pi (do not modify existing keys).
sudo -u pi mkdir -p /home/pi/.ssh
sudo -u pi chmod 700 /home/pi/.ssh
line="restrict,command=\"/usr/local/bin/dsmc-service-ssh\" $type $key M3SEN-DSMC-service"
sudo -u pi sh -c 'umask 077; touch /home/pi/.ssh/authorized_keys; chmod 600 /home/pi/.ssh/authorized_keys; grep -qxF "$1" /home/pi/.ssh/authorized_keys || { [ -z "$(tail -c1 /home/pi/.ssh/authorized_keys)" ] || echo >> /home/pi/.ssh/authorized_keys; printf "%s\n" "$1" >> /home/pi/.ssh/authorized_keys; }' sh "$line"
systemctl daemon-reload
# Do not enable the bench server on boot or stop existing PM2 processes during installation.
echo 'Installed. Existing PM2 services unchanged.'
