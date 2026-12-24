#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 the asha-binaural-linux contributors
#
# bt-module.sh - install a locally patched bluetooth.ko or btusb.ko on a Secure
# Boot system, signed with a key already enrolled in MOK (by default the akmods
# key), reload the Bluetooth stack, or roll back to the distribution module.
#
# Usage (as root):
#   bt-module.sh install <module.ko>      sign a copy and install it in updates/
#                                         (bluetooth.ko or btusb.ko)
#   bt-module.sh reload                   unload and reload the Bluetooth modules
#   bt-module.sh status                   which bluetooth/btusb modules are installed / loaded
#   bt-module.sh rollback [module]        remove the patched module (default: bluetooth),
#                                         back to the distro one
#
# Environment: SIGN_KEY, SIGN_CERT (default: akmods key pair), KVER (default: uname -r).
set -euo pipefail

KVER=${KVER:-$(uname -r)}
SIGN_KEY=${SIGN_KEY:-/etc/pki/akmods/private/private_key.priv}
SIGN_CERT=${SIGN_CERT:-/etc/pki/akmods/certs/public_key.der}
SIGN_FILE=/usr/src/kernels/$KVER/scripts/sign-file
MODULES="bluetooth btusb"
REMOVED=""              # modules unloaded by reload, loaded again afterwards
AA_ACTIVE=no            # was asha-auto running before reload?

die() { echo "error: $*" >&2; exit 1; }

unload() {	# $1 module: unload what depends on it (from sysfs), then the module itself
	local m=$1 h
	for h in /sys/module/"$m"/holders/*; do
		[ -e "$h" ] && unload "$(basename "$h")"
	done
	if [ -d "/sys/module/$m" ]; then
		modprobe -r "$m" || die "cannot unload $m (in use? a running btmon or a service may hold a Bluetooth socket)"
		REMOVED="$REMOVED $m"
	fi
}

load_and_start() {	# load what was unloaded (btusb at least), start the services again
	local m
	for m in btusb $REMOVED; do modprobe "$m" 2>/dev/null || echo "warning: cannot load $m" >&2; done
	modprobe rfcomm 2>/dev/null || true
	modprobe bnep 2>/dev/null || true
	sleep 1
	dmesg | tail -n 30 | grep -iE "bluetooth|module verification|key was rejected|signature" || true
	status
	systemctl start bluetooth.service || echo "warning: bluetooth.service did not start" >&2
	if [ "$AA_ACTIVE" = active ]; then systemctl start asha-auto.service || true; fi
}
[ "$(id -u)" = 0 ] || die "run as root"

status() {
	echo "kernel:            $KVER"
	for m in $MODULES; do
		echo "$m: $(modinfo -k "$KVER" -n "$m")"
		echo "  signer:          $(modinfo -k "$KVER" -F signer "$m")"
		echo "  srcversion:      $(modinfo -k "$KVER" -F srcversion "$m")"
		if [ -r "/sys/module/$m/srcversion" ]; then
			echo "  loaded:          $(cat "/sys/module/$m/srcversion")"
		else
			echo "  loaded:          no"
		fi
	done
}

case "${1:-}" in
install)
	src=${2:-}
	[ -f "$src" ] || die "usage: $0 install <bluetooth.ko|btusb.ko>"
	name=$(basename "$src" .ko)
	case " $MODULES " in *" $name "*) ;; *) die "$src: only $MODULES are supported" ;; esac
	DEST=/lib/modules/$KVER/updates/$name.ko
	[ -x "$SIGN_FILE" ] || die "$SIGN_FILE missing (kernel-devel-$KVER installed?)"
	[ -r "$SIGN_KEY" ] && [ -r "$SIGN_CERT" ] || die "signing key/cert not readable: $SIGN_KEY $SIGN_CERT"
	[ "$(modinfo -F vermagic "$src" | awk '{print $1}')" = "$KVER" ] || die "$src was not built for $KVER"
	echo "== checking that the signing certificate is enrolled in MOK"
	# mokutil --test-key exits non-zero when the key IS enrolled: check its output only.
	mok=$(mokutil --test-key "$SIGN_CERT" 2>&1 || true)
	echo "$mok"
	echo "$mok" | grep -q "already enrolled" ||
		die "$SIGN_CERT is not enrolled: mokutil --import $SIGN_CERT, then reboot and enroll it"
	tmp=$(mktemp --suffix=.ko)
	trap 'rm -f "$tmp"' EXIT
	# Strip debug info first: signing must be the last change to the file.
	strip --strip-debug -o "$tmp" "$src"
	"$SIGN_FILE" sha256 "$SIGN_KEY" "$SIGN_CERT" "$tmp"
	echo "== signer: $(modinfo -F signer "$tmp")"
	install -D -m 0644 "$tmp" "$DEST"
	depmod -a "$KVER"
	if lsinitrd "/boot/initramfs-$KVER.img" 2>/dev/null | grep -q "/$name.ko"; then
		echo "warning: $name.ko is in the initramfs; run 'dracut -f --kver $KVER' or the old module may load at boot"
	fi
	status
	echo "== installed. Now: $0 reload (or reboot)"
	;;
reload)
	echo "== stopping asha-auto and bluetooth"
	AA_ACTIVE=$(systemctl is-active asha-auto.service 2>/dev/null || true)
	systemctl stop asha-auto.service 2>/dev/null || true
	systemctl stop bluetooth.service
	# On any failure from here on, do not leave Bluetooth stopped.
	trap 'echo "== reload failed: loading the modules and starting the services again" >&2; load_and_start' EXIT
	echo "== unloading Bluetooth modules"
	unload bluetooth
	echo "== loading"
	trap - EXIT
	load_and_start
	echo "== done. As the user: systemctl --user restart pipewire pipewire-pulse wireplumber"
	;;
status)
	status
	;;
rollback)
	name=${2:-bluetooth}
	case " $MODULES " in *" $name "*) ;; *) die "rollback: only $MODULES are supported" ;; esac
	rm -f "/lib/modules/$KVER/updates/$name.ko"
	depmod -a "$KVER"
	status
	echo "== removed. Now: $0 reload (or reboot)"
	;;
*)
	sed -n '5,17p' "$0" | sed 's/^# \{0,1\}//'
	exit 1
	;;
esac
