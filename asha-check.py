#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 the asha-binaural-linux contributors
# asha-check.py - check whether a Bluetooth adapter is suitable for ASHA streaming.
#
# Usage:  sudo python3 asha-check.py [hciN] [--force]      (default hci0)
#
# Run it with nothing connected to the adapter: the buffer-size reads make the
# kernel reset its count of free controller buffers (hci_cc_*read_buffer_size*),
# which can disturb audio playing on that adapter, and they undo a host-side
# LE MTU override such as the TP-Link UB500 patch. --force skips that check.
#
# Reads from the controller (no devices needed):
#   - manufacturer, HCI version, USB/PCI ID
#   - LE ACL buffer size (how big an LE packet the host may hand to the controller)
#   - LE Data Length Extension support and maximum link-layer payload
#   - LE 2M PHY support
#   - LE Audio support: CIS Central (unicast), Isochronous Broadcaster and
#     Synchronized Receiver (Auracast). Information only, not part of the
#     ASHA verdict; LE Audio also needs kernel, BlueZ and PipeWire support.
# and prints a verdict. Only read commands are sent; nothing is changed.
# No extra packages: the commands go through Python's raw HCI socket (Linux).
# If Python was built without Bluetooth support, `hcitool` is used instead
# (Fedora: bluez-deprecated; Debian/Ubuntu: bluez).
#
# An ASHA audio packet is 161 bytes of SDU; on the air it is a 167-byte L2CAP
# frame, sent every 20 ms per device. If the controller accepts only 27-byte
# LE packets, every audio packet is split in 7 fragments and streaming fails.
import errno, os, re, select, socket, struct, subprocess, sys, time

ARGS = [a for a in sys.argv[1:] if not a.startswith("-")]
FORCE = "--force" in sys.argv[1:]
HCI = ARGS[0] if ARGS else "hci0"
IDX = HCI.replace("hci", "")
ASHA_FRAME = 167

MANUFACTURERS = {2: "Intel", 10: "Qualcomm (CSR)", 15: "Broadcom", 29: "Qualcomm",
                 70: "MediaTek", 93: "Realtek", 305: "Cypress"}

# Known controller-specific notes (vendor:product as in the USB modalias).
KNOWN = {
    "8087:0032": ("ok", "Intel AX210: tested, works with two devices (with asha-auto)."),
    "8087:0aaa": ("warn", "Intel 9560/9462: link drops when connection parameters are "
                          "updated while the device uses peripheral latency (tested)."),
    "2357:0604": ("bad", "TP-Link UB500 (RTL8761BU): 27-byte LE buffer, no audio with current "
                         "kernels. With a pending kernel patch (LE MTU 251, see the README) one "
                         "device is clean and two work with dropouts; reading the buffer size, as "
                         "this script does, undoes the patch until the adapter is powered off and on."),
}
# MediaTek chip from the USB ID, as listed in the kernel's btusb device table
# (Linux 7.3). Many MediaTek adapters match there by vendor only (0e8d), so
# the chip is often unknown; 0489:e0f2 is listed under both MT7921 and MT7922A.
MEDIATEK_IDS = {
    "MT7615E": "13d3:3560",
    "MT7663": "043e:310c 04ca:3801",
    "MT7668": "043e:3109",
    "MT7902": "0489:e156 0e8d:1ede 13d3:3579 13d3:3580 13d3:3594 13d3:3596",
    "MT7920": "0489:e134 0489:e135 0489:e158 13d3:3620 13d3:3621 13d3:3622",
    "MT7921": "0489:e0c8 0489:e0cd 0489:e0e0 0489:e0f2 04ca:3802 0e8d:0608 13d3:3563 "
              "13d3:3564 13d3:3567 13d3:3576 13d3:3578 13d3:3583 13d3:3606",
    "MT7922": "13d3:3585 13d3:3610",
    "MT7922A": "0489:e0d8 0489:e0d9 0489:e0e2 0489:e0e4 0489:e0f1 0489:e0f2 0489:e0f5 "
               "0489:e0f6 0489:e102 0489:e11d 0489:e152 0489:e153 0489:e170 0489:e174 "
               "04ca:3804 04ca:3807 04ca:38e4 0e8d:223c 13d3:3568 13d3:3584 13d3:3605 "
               "13d3:3607 13d3:3614 13d3:3615 13d3:3633 35f5:7922",
    "MT7925": "0489:e0fa 0489:e10f 0489:e110 0489:e111 0489:e113 0489:e116 0489:e118 "
              "0489:e11e 0489:e124 0489:e139 0489:e13a 0489:e14e 0489:e14f 0489:e150 "
              "0489:e151 0e8d:8c38 13d3:3588 13d3:3602 13d3:3603 13d3:3604 13d3:3608 "
              "13d3:3609 13d3:3613 13d3:3625 13d3:3627 13d3:3628 13d3:3630 2c7c:7009",
}


def mediatek_note(devid):
    """The MediaTek caveat comes from one MT7922 (cochcoder's tests): name the
    chip only when the USB ID tells it, and do not extend the finding to others."""
    chip = " or ".join(c for c, ids in MEDIATEK_IDS.items() if devid in ids.split())
    fix = ("explicit LE Set Data Length request (kernel patch under discussion on "
           "linux-bluetooth)")
    if chip == "MT7921":
        return ("MediaTek MT7921 (from the USB ID): one tester (MT7921K, two Oticon More 1) "
                "needed no Data Length request; each device alone was stable, but with two "
                "one side often fell to ~20 packets/s and reconnecting was unreliable.")
    if chip in ("MT7922", "MT7922A"):
        return ("MediaTek %s (from the USB ID): may need an %s; otherwise ASHA stays at "
                "~21 packets/s (seen on an MT7922)." % (chip, fix))
    who = ("the " + chip) if chip else "other MediaTek chips"
    return ("MediaTek %s: an MT7922 needed an %s, otherwise ASHA stayed at ~21 packets/s; "
            "not known whether %s need%s it too."
            % ((chip + " (from the USB ID)") if chip else "(chip not known from the USB ID)",
               fix, who, "s" if chip else ""))


SOCK = None                                      # raw HCI socket, opened in main()


def open_hci():
    """Open a raw HCI socket on the adapter that receives only Command Complete
    and Command Status events. None if Python has no Bluetooth support."""
    try:
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
        # struct hci_filter: type mask (event packets), event mask, opcode (any)
        s.setsockopt(socket.SOL_HCI, socket.HCI_FILTER,
                     struct.pack("<IIIH2x", 1 << 0x04, (1 << 0x0e) | (1 << 0x0f), 0, 0))
        s.bind((int(IDX),))
        return s
    except (AttributeError, ValueError, OSError):
        return None


def cmd(ogf, ocf):
    """Send an HCI command without parameters and return the return parameters
    (bytes) of its Command Complete event, starting from the status byte."""
    if SOCK is None:
        return cmd_hcitool(ogf, ocf)
    op = (ogf << 10) | ocf
    try:
        SOCK.send(struct.pack("<BHB", 0x01, op, 0))
    except OSError as e:
        if e.errno == errno.ENETDOWN:
            sys.exit("%s is down: turn Bluetooth on" % HCI)
        return None
    end = time.monotonic() + 2
    while True:
        left = end - time.monotonic()
        if left <= 0 or not select.select([SOCK], [], [], left)[0]:
            return None
        p = SOCK.recv(260)
        if len(p) < 7 or p[0] != 0x04:
            continue
        if p[1] == 0x0e and le16(p, 4) == op:            # Command Complete
            return bytes(p[6:])
        if p[1] == 0x0f and le16(p, 5) == op and p[3]:   # Command Status: failed
            return bytes([p[3]])


def cmd_hcitool(ogf, ocf):
    """Same as cmd(), through hcitool."""
    args = ["hcitool", "-i", HCI, "cmd", "0x%02x" % ogf, "0x%04x" % ocf]
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=5).stdout
    except FileNotFoundError:
        sys.exit("This Python has no Bluetooth socket support and hcitool is not installed:\n"
                 "install hcitool (Fedora: sudo dnf install bluez-deprecated; Debian/Ubuntu: bluez)")
    except subprocess.TimeoutExpired:
        return None
    lines = out.splitlines()
    for i, ln in enumerate(lines):
        if "HCI Event: 0x0e" in ln:
            data = []
            for l2 in lines[i + 1:]:
                if l2.startswith((">", "<")):
                    break
                data += [int(x, 16) for x in l2.split()]
            # Command Complete: num_cmd(1) opcode(2) then return parameters
            return bytes(data[3:]) if len(data) > 3 else None
    return None


def le16(b, o):
    return b[o] | (b[o + 1] << 8)


def modalias_id():
    try:
        m = open("/sys/class/bluetooth/%s/device/modalias" % HCI).read().strip()
    except OSError:
        return None, None
    u = re.match(r"usb:v([0-9A-F]{4})p([0-9A-F]{4})", m)
    if u:
        return "usb", ("%s:%s" % (u.group(1), u.group(2))).lower()
    p = re.match(r"pci:v0000([0-9A-F]{4})d0000([0-9A-F]{4})", m)
    if p:
        return "pci", ("%s:%s" % (p.group(1), p.group(2))).lower()
    return None, m


def main():
    global SOCK
    if not os.path.exists("/sys/class/bluetooth/%s" % HCI):
        sys.exit("%s not found (is Bluetooth on? rfkill?)" % HCI)
    conns = [c for c in os.listdir("/sys/class/bluetooth") if c.startswith(HCI + ":")]
    if conns and not FORCE:
        sys.exit("%s has %d active connection(s). This check reads the controller's buffer\n"
                 "sizes, and the kernel then resets its count of free buffers: that can disturb\n"
                 "audio playing on this adapter. Switch the hearing devices (or headphones) off\n"
                 "or disconnect them, then run it again. If only a mouse or keyboard is\n"
                 "connected and nothing is playing, add --force." % (HCI, len(conns)))
    if os.geteuid() != 0:
        sys.exit("run as root: sudo python3 %s" % sys.argv[0])
    SOCK = open_hci()

    verdict = "ok"; notes = []

    def worse(level):
        nonlocal verdict
        order = {"ok": 0, "warn": 1, "bad": 2}
        if order[level] > order[verdict]:
            verdict = level

    bus, devid = modalias_id()
    ver = cmd(0x04, 0x0001)                      # Read Local Version Information
    manuf = None
    print("Adapter %s" % HCI)
    if devid:
        print("  ID:                 %s %s" % (bus or "", devid))
    if ver and ver[0] == 0:
        hci_ver = ver[1]; manuf = le16(ver, 5)   # status, hci_ver, hci_rev(2), lmp_ver, manufacturer(2)
        names = {6: "4.0", 7: "4.1", 8: "4.2", 9: "5.0", 10: "5.1", 11: "5.2",
                 12: "5.3", 13: "5.4", 14: "6.0", 15: "6.1"}
        print("  Manufacturer:       %s (%d)" % (MANUFACTURERS.get(manuf, "?"), manuf))
        print("  HCI version:        %s" % names.get(hci_ver, str(hci_ver)))
        if hci_ver < 6:
            worse("bad"); notes.append("No Bluetooth LE (version < 4.0).")

    # LE buffer size: v2 first, then v1, then shared BR/EDR buffers
    le_len = le_num = None
    r = cmd(0x08, 0x0060)
    if r and r[0] == 0 and len(r) >= 4:
        le_len, le_num = le16(r, 1), r[3]
    else:
        r = cmd(0x08, 0x0002)
        if r and r[0] == 0 and len(r) >= 4:
            le_len, le_num = le16(r, 1), r[3]
    if le_len == 0:
        r = cmd(0x04, 0x0005)                    # Read Buffer Size (shared)
        if r and r[0] == 0 and len(r) >= 6:
            le_len, le_num = le16(r, 1), le16(r, 4)
            notes.append("LE shares the BR/EDR ACL buffers.")
    if le_len == 0:                              # shared buffers, but the shared read failed
        le_len = None
    if le_len is None:
        worse("warn"); notes.append("Could not read the LE buffer size.")
        print("  LE ACL buffer:      ?")
    else:
        print("  LE ACL buffer:      %d bytes x %d packets" % (le_len, le_num))
        if le_len < ASHA_FRAME:
            frags = -(-ASHA_FRAME // le_len)
            if frags == 2:
                # Only 27-byte buffers (7 fragments) have been tried and failed;
                # 2 fragments cannot be ruled out without a test with devices.
                worse("warn")
                notes.append("LE buffer of %d bytes: each ASHA packet (%d bytes) is split in 2 "
                             "fragments. Not tested with ASHA devices yet: it may work (only "
                             "27-byte buffers, 7 fragments, are known to fail)."
                             % (le_len, ASHA_FRAME))
            else:
                worse("bad")
                notes.append("LE buffer of %d bytes: each ASHA packet (%d bytes) is split in %d "
                             "fragments. Not usable for ASHA." % (le_len, ASHA_FRAME, frags))
        elif le_num < 3:
            worse("warn"); notes.append("Only %d LE buffers: may be tight with two devices." % le_num)

    feat = cmd(0x08, 0x0003)                     # LE Read Local Supported Features
    dle = phy2m = None
    if feat and feat[0] == 0 and len(feat) >= 3:
        f = int.from_bytes(feat[1:9], "little")
        dle = bool(f & (1 << 5)); phy2m = bool(f & (1 << 8))
        yn = lambda bit: "yes" if f & (1 << bit) else "no"
        print("  Data Length Ext.:   %s" % ("yes" if dle else "no"))
        print("  LE 2M PHY:          %s" % ("yes" if phy2m else "no"))
        print("  LE Audio unicast:   %s (CIS Central)" % yn(28))
        print("  Auracast send:      %s (Isochronous Broadcaster)" % yn(30))
        print("  Auracast receive:   %s (Synchronized Receiver)" % yn(31))
        if not dle:
            worse("bad"); notes.append("No LE Data Length Extension: link-layer payload "
                                       "limited to 27 bytes. Not usable for ASHA.")
    if dle:
        m = cmd(0x08, 0x002F)                    # LE Read Maximum Data Length
        if m and m[0] == 0 and len(m) >= 9:
            max_tx = le16(m, 1)
            print("  Max LL TX payload:  %d bytes" % max_tx)
            if max_tx < ASHA_FRAME:                  # the 167-byte frame includes the L2CAP header
                worse("warn"); notes.append("Maximum link-layer payload %d < %d: audio packets "
                                            "are fragmented on the air." % (max_tx, ASHA_FRAME))

    if devid in KNOWN:
        lvl, msg = KNOWN[devid]; worse(lvl); notes.append(msg)
    elif manuf == 70:                            # MediaTek
        worse("warn"); notes.append(mediatek_note(devid))

    print()
    label = {"ok": "SUITABLE (as far as can be checked without devices)",
             "warn": "USABLE WITH CAVEATS", "bad": "NOT SUITABLE"}[verdict]
    print("Verdict: %s" % label)
    for n in notes:
        print("  - " + n)
    if feat and feat[0] == 0:
        print("\nThe LE Audio and Auracast lines are what the controller supports; they are\n"
              "not part of the verdict. LE Audio also needs kernel, BlueZ and PipeWire support.")
    print("\nNext: pair your devices and check that each one reaches ~50 packets/s with\n"
          "  sudo python3 asha-auto.py --no-apply")
    print("\nPlease share this output, even without hearing devices (it builds the\n"
          "adapter table): https://github.com/artu72/asha-binaural-linux/issues/1")


if __name__ == "__main__":
    main()
