#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 the asha-binaural-linux contributors
# Change the parameters of one LE link by hand (raw HCI command).
# Usage:
#   sudo ./asha-param.sh conn HANDLE INTERVAL_MS LATENCY TIMEOUT_MS [CE_MS]
#       e.g. sudo ./asha-param.sh conn 2048 20 10 1000 3.75
#   sudo ./asha-param.sh phy HANDLE 1m|2m
# HANDLE is the decimal handle shown by "hcitool con" or by asha-auto.py.
set -e
le16() { printf '%02x %02x' $(( $1 & 255 )) $(( ($1 >> 8) & 255 )); }
cmd=$1; h=$2
case "$cmd" in
  conn)
    iv=$(python3 -c "print(round($3/1.25))")
    lat=$4
    to=$(( $5 / 10 ))
    ce=$(python3 -c "print(round(${6:-0}/0.625))")
    echo "handle $h: interval $3 ms (0x$(printf %04x $iv)), latency $lat, timeout $5 ms, CE ${6:-0} ms"
    hcitool cmd 0x08 0x0013 $(le16 $h) $(le16 $iv) $(le16 $iv) $(le16 $lat) $(le16 $to) $(le16 $ce) $(le16 $ce)
    ;;
  phy)
    case "$3" in 1m) p=01 ;; 2m) p=02 ;; *) echo "phy: 1m or 2m"; exit 1 ;; esac
    echo "handle $h: PHY $3"
    hcitool cmd 0x08 0x0032 $(le16 $h) 00 $p $p 00 00
    ;;
  *) sed -n '4,9p' "$0"; exit 1 ;;
esac
