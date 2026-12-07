#!/bin/bash
set -euo pipefail
test -f /etc/dnf/versionlock.toml
chmod 0644 /etc/dnf/versionlock.toml
