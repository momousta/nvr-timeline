#!/bin/sh
# Run the app without Home Assistant, at http://localhost:8099. $DIR (else ./dev, which git ignores) holds go2rtc
# (github.com/AlexxIT/go2rtc, v1.11.0) and options.json: {"address": "...", "username": "...", "password": "..."}
cd "$(dirname "$0")" || exit 1
D=$(realpath "${DIR:-dev}")
export NT_VERSION=dev NT_OPTIONS="$D/options.json" NT_GO2RTC="$D/go2rtc" NT_GO2RTC_CONFIG="$D/go2rtc.json" NT_EXPORTS="$D/exports" NT_DATA="$D/data"
exec "${PYTHON:-python3}" -u nvr_timeline/app/main.py
