#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 the asha-binaural-linux contributors
#
# asha-rssi.sh - print the RSSI of every LE connection once per second, to
# position the Bluetooth antenna(s) and to log the radio during a test.
#
# Usage: asha-rssi.sh [-m] [interval_seconds]   (Ctrl-C prints min/avg/max per device)
#   -m  also read the channel map of each connection (HCI LE Read Channel Map):
#       number of the 37 data channels in use and the excluded ones, so that the
#       controller's adaptive frequency hopping (interference) shows up. Needs root.
# Uses HCI Read RSSI (OGF 0x05, OCF 0x0005) and LE Read Channel Map (OGF 0x08,
# OCF 0x0015) through hcitool (bluez-deprecated). Connections are looked up
# again every interval, so a reconnection (new handle) is followed.
set -u
MAP=0
if [ "${1:-}" = "-m" ]; then MAP=1; shift; fi
INTERVAL=${1:-1}
if [ $MAP = 1 ] && [ "$(id -u)" != 0 ]; then echo "-m needs root" >&2; exit 1; fi

declare -A SUM N MIN MAX

hci() {	# $1 OGF, $2 OCF, $3 handle (decimal): prints the return parameters as hex bytes
	local lo=$(printf '%02x' $(($3 & 0xff))) hi=$(printf '%02x' $(($3 >> 8)))
	hcitool cmd "$1" "$2" "$lo" "$hi" 2>/dev/null | awk '/^>/{f=1; next} f{printf "%s ", $0}'
}

hex2dec='function h(s,  i, v) {v = 0; s = tolower(s); for (i = 1; i <= length(s); i++) v = v * 16 + index("0123456789abcdef", substr(s, i, 1)) - 1; return v}'	# no strtonum: mawk (Debian/Ubuntu) lacks it

read_rssi() {	# $1 handle; prints dBm or "?"
	hci 0x05 0x0005 "$1" | awk "$hex2dec"'{if (NF < 7 || $4 != "00") {print "?"; exit}
		v = h($NF); if (v > 127) v -= 256; print v}'
}

read_map() {	# $1 handle; prints "<n>ch" or "<n>ch -<excluded channel list>" or "?"
	hci 0x08 0x0015 "$1" | awk "$hex2dec"'{if (NF < 11 || $4 != "00") {print "?"; exit}
		n = 0; ex = ""
		for (c = 0; c < 37; c++) {
			byte = h($(7 + int(c / 8)))
			if (int(byte / 2 ^ (c % 8)) % 2) n++
			else ex = ex (ex == "" ? "" : ",") c
		}
		printf "%2dch%s", n, (ex == "" ? "" : " -" ex)}'
}

summary() {
	echo
	for a in $(printf '%s\n' "${!N[@]}" | sort); do
		awk -v a="$a" -v s="${SUM[$a]}" -v n="${N[$a]}" -v lo="${MIN[$a]}" -v hi="${MAX[$a]}" \
			'BEGIN{printf "%s  n=%d  min %d  avg %.1f  max %d dBm\n", a, n, lo, s/n, hi}'
	done
	exit 0
}
trap summary INT TERM

while :; do
	line=$(date +%T)
	conns=$(hcitool con | awk '/ LE /{for(i=1;i<=NF;i++) if($i=="handle") print $(i+1), $3}' | sort -n)
	[ -n "$conns" ] || line+="   no LE connections"
	while read -r h a; do
		[ -n "${h:-}" ] || continue
		r=$(read_rssi "$h")
		if [ "$r" = "?" ] || [ -z "$r" ]; then
			line+=$(printf '   %s(%d)    ?' "${a: -5}" "$h")
		else
			SUM[$a]=$(( ${SUM[$a]:-0} + r )); N[$a]=$(( ${N[$a]:-0} + 1 ))
			{ [ -z "${MIN[$a]:-}" ] || [ "$r" -lt "${MIN[$a]}" ]; } && MIN[$a]=$r
			{ [ -z "${MAX[$a]:-}" ] || [ "$r" -gt "${MAX[$a]}" ]; } && MAX[$a]=$r
			if [ $MAP = 1 ]; then
				line+=$(printf '   %s(%d) %4d %-14s' "${a: -5}" "$h" "$r" "$(read_map "$h")")
			else
				# bar: one '#' per dB above -90 dBm
				bar=$(printf '%*s' $(( r > -90 ? r + 90 : 0 )) '' | tr ' ' '#')
				line+=$(printf '   %s %4d %-32s' "${a: -5}" "$r" "$bar")
			fi
		fi
	done <<< "$conns"
	echo "$line"
	sleep "$INTERVAL"
done
