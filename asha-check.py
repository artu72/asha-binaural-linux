#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 the asha-binaural-linux contributors
# asha-check.py - check whether a Bluetooth adapter is suitable for ASHA streaming.
#
# Usage:  sudo python3 asha-check.py [hciN]      (default hci0)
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

HCI = sys.argv[1] if len(sys.argv) > 1 else "hci0"
IDX = HCI.replace("hci", "")
ASHA_FRAME = 167

MANUFACTURERS = {2: "Intel", 10: "Qualcomm (CSR)", 15: "Broadcom", 29: "Qualcomm",
                 70: "MediaTek", 93: "Realtek", 305: "Cypress"}

# Known controller-specific notes (vendor:product as in the USB modalias).
KNOWN = {
    "8087:0032": ("ok", "Intel AX210: tested, works with two devices (with asha-auto)."),
    "8087:0aaa": ("warn", "Intel 9560/9462: link drops when connection parameters are "
                          "updated while the device uses peripheral latency (tested)."),
    "2357:0604": ("bad", "TP-Link UB500 (RTL8761BU): 27-byte LE buffer; kernel patch "
                         "under discussion on linux-bluetooth."),
}
VENDOR_NOTES = {
    70: ("warn", "MediaTek MT7922: may need an explicit LE Set Data Length request "
                 "(kernel patch under discussion on linux-bluetooth); otherwise "
                 "ASHA stays at ~21 packets/s."),
}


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
    if os.geteuid() != 0:
        sys.exit("run as root: sudo python3 %s" % sys.argv[0])
    if not os.path.exists("/sys/class/bluetooth/%s" % HCI):
        sys.exit("%s not found (is Bluetooth on? rfkill?)" % HCI)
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
            if max_tx < ASHA_FRAME + 4:
                worse("warn"); notes.append("Maximum link-layer payload %d < %d: audio packets "
                                            "are fragmented on the air." % (max_tx, ASHA_FRAME + 4))

    if devid in KNOWN:
        lvl, msg = KNOWN[devid]; worse(lvl); notes.append(msg)
    elif manuf in VENDOR_NOTES:
        lvl, msg = VENDOR_NOTES[manuf]; worse(lvl); notes.append(msg)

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
