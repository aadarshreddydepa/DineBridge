#!/bin/bash
# Local Mac only. Use on a trusted Wi-Fi network with test data.
set -eu
cd "$(dirname "$0")/../.."
compose=(docker compose -p dinebridge -f compose.yaml -f infrastructure/docker/local.yaml -f infrastructure/docker/portals.yaml)
case "${1:-}" in
  on)
    export MOBILE_IP="${MOBILE_IP:-$(ipconfig getifaddr en0)}"
    case "$MOBILE_IP" in
      192.168.*|10.*|172.1[6-9].*|172.2[0-9].*|172.3[01].*) ;;
      *) echo 'Set MOBILE_IP to the private IPv4 address of your Wi-Fi interface.' >&2; exit 1 ;;
    esac
    compose+=(-f infrastructure/docker/mobile.yaml)
    ;;
  off) ;;
  *) echo 'Usage: bash infrastructure/docker/mobile.sh on|off' >&2; exit 1 ;;
esac
"${compose[@]}" up -d --no-deps --wait api web
