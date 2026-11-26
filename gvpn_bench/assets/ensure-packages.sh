#!/bin/bash
# Install every named package that is missing, retrying around a stale or
# failing APT mirror. cloud-init installs the same list at first boot, but
# when its one attempt fails (a mirror answering 404) the VM still reports
# ready. Run as root by `gnosis_vpn-bench provision` on every machine.
# Usage: ensure-packages.sh PACKAGE...
set -euo pipefail
missing=()
for package in "$@"; do
  if ! dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q "install ok installed"; then
    missing+=("$package")
  fi
done
if [ "${#missing[@]}" -eq 0 ]; then
  echo "all packages present"
  exit 0
fi
export DEBIAN_FRONTEND=noninteractive
for attempt in 1 2 3 4; do
  if apt-get update -q && apt-get install -y -q "${missing[@]}"; then
    echo "installed: ${missing[*]}"
    exit 0
  fi
  echo "attempt $attempt failed for: ${missing[*]}" >&2
  sleep 15
done
echo "could not install: ${missing[*]}" >&2
exit 1
