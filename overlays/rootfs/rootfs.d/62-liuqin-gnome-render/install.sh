#!/bin/bash
set -euo pipefail
test -f /etc/environment.d/50-liuqin-gnome-render.conf
grep -qx 'GDK_DISABLE=dmabuf' /etc/environment.d/50-liuqin-gnome-render.conf
grep -qx 'WEBKIT_DISABLE_DMABUF_RENDERER=1' /etc/environment.d/50-liuqin-gnome-render.conf
