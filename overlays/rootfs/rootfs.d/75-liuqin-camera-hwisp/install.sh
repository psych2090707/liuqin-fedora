#!/bin/bash
# Enable front/rear camera per-device EEPROM calibration services for IFE680 HW ISP.
set -euo pipefail

for unit in liuqin-front-calibration.service liuqin-rear-calibration.service; do
	test -f "/usr/lib/systemd/system/$unit"
done
test -f /usr/lib/systemd/system-preset/90-liuqin-camera.preset
test -x /usr/libexec/liuqin-front-calibrate
test -f /etc/libcamera/configuration.yaml

systemctl preset liuqin-front-calibration.service liuqin-rear-calibration.service
systemctl is-enabled --quiet liuqin-front-calibration.service
systemctl is-enabled --quiet liuqin-rear-calibration.service
