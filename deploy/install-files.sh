#!/bin/sh
# Fresh Debian/Ubuntu host only. No package downloads or service activation here.
set -eu
cd "$(dirname "$0")/.."
app=/opt/huginn
data=/var/lib/huginn
backup=/var/backups/huginn
units=/etc/systemd/system
for path in "$app" "$data" "$backup" /etc/huginn "$units/huginn.service" \
            "$units/huginn-backup.service" "$units/huginn-backup.timer"; do
    if [ -e "$path" ] || [ -L "$path" ]; then
        echo "已存在 $path，停止首次安装。升级请参阅 SERVER.md。" >&2
        exit 1
    fi
done
if getent passwd huginn >/dev/null || getent group huginn >/dev/null; then
    echo "已有 huginn 用户或组，停止首次安装。" >&2
    exit 1
fi

useradd --system --user-group --no-create-home --home-dir "$data" --shell /usr/sbin/nologin huginn
mkdir -m 0755 "$app" "$app/collector"
install -m 0644 manage.py monitor.py ai.py backup.py upgrade_sources.py requirements.txt requirements-mcp.txt "$app/"
install -m 0644 collector/*.py collector/*.html collector/*.css collector/*.js "$app/collector/"
mkdir -m 0700 /etc/huginn "$data" "$backup"
install -m 0600 -o huginn -g huginn sources.json "$data/sources.json"
chown huginn:huginn "$data" "$backup"
install -m 0644 deploy/huginn.service deploy/huginn-backup.service deploy/huginn-backup.timer "$units/"
