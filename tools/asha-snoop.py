#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 the asha-binaural-linux contributors
#
# asha-snoop.py - offline analysis of a btmon capture (btsnoop) of ASHA streaming.
#
# Usage: python3 asha-snoop.py capture.btsnoop [--from HH:MM:SS] [--to HH:MM:SS] [--utc-offset 1]
#
# Prints:
#   - connection parameter updates (with CE length of the commands), PHY updates,
#     disconnections with reason
#   - per second and per handle: TX audio packets, OK (completed), CR (credits
#     returned), and dSEQ (difference of the last sequence numbers sent by the
#     two sides within the same second)
#   - sequence-number jumps (gaps) per handle
import argparse, collections, datetime, struct, sys

EPOCH = 0x00dcddb30f2f8000          # btsnoop timestamp epoch (year 0, microseconds)

ap = argparse.ArgumentParser()
ap.add_argument("file")
ap.add_argument("--from", dest="t_from")
ap.add_argument("--to", dest="t_to")
ap.add_argument("--utc-offset", type=float, default=None,
                help="hours to add to UTC for display (default: local time zone)")
args = ap.parse_args()


def wall(t):
    if args.utc_offset is None:
        return datetime.datetime.fromtimestamp(t)
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc) + datetime.timedelta(hours=args.utc_offset)


def in_range(s):
    return (not args.t_from or s >= args.t_from) and (not args.t_to or s <= args.t_to)


data = open(args.file, "rb").read()
if data[:8] != b"btsnoop\0":
    sys.exit("not a btsnoop file")
off = 16
per = collections.defaultdict(collections.Counter)
last_seq_sec = {}
seq_last = {}
events = []
while off + 24 <= len(data):
    _ol, il, fl, _dr, ts = struct.unpack(">IIIIq", data[off:off + 24]); off += 24
    d = data[off:off + il]; off += il
    t = (ts - EPOCH) / 1e6
    op = fl & 0xffff
    w = wall(t)
    sec = w.strftime("%H:%M:%S")
    if not in_range(sec):
        continue
    if op == 4 and len(d) >= 11:                               # ACL TX
        h = struct.unpack("<H", d[0:2])[0] & 0x0fff
        pb = (d[1] >> 4) & 3
        cid = struct.unpack("<H", d[6:8])[0]
        if pb != 1 and cid >= 0x40 and il >= 100:
            seq = d[10]
            per[sec]["TX%d" % h] += 1
            last_seq_sec[(sec, h)] = seq
            if h in seq_last and (seq - seq_last[h]) % 256 != 1:
                events.append((w, "h%d seq jump %d -> %d" % (h, seq_last[h], seq)))
            seq_last[h] = seq
    elif op == 5 and len(d) >= 16:                             # ACL RX: credits
        h = struct.unpack("<H", d[0:2])[0] & 0x0fff
        cid = struct.unpack("<H", d[6:8])[0]
        if cid == 5 and d[8] == 0x16:
            per[sec]["CR%d" % h] += struct.unpack("<H", d[14:16])[0]
    elif op == 2 and len(d) >= 3:                              # HCI command
        opcode = struct.unpack("<H", d[0:2])[0]
        if opcode == 0x2013 and len(d) >= 17:                  # LE Connection Update
            h, imin, imax, lat, to, cemin, cemax = struct.unpack("<HHHHHHH", d[3:17])
            events.append((w, "h%d CMD conn update %.2f-%.2f ms lat %d to %d ms CE %.3f-%.3f ms"
                           % (h, imin * 1.25, imax * 1.25, lat, to * 10, cemin * 0.625, cemax * 0.625)))
    elif op == 3 and len(d) >= 2:                              # HCI event
        if d[0] == 0x13:
            for i in range(d[2]):
                h, c = struct.unpack("<HH", d[3 + 4 * i:7 + 4 * i])
                per[sec]["OK%d" % (h & 0xfff)] += c
        elif d[0] == 0x05 and len(d) >= 6:
            h = struct.unpack("<H", d[3:5])[0] & 0xfff
            events.append((w, "h%d DISCONNECT reason 0x%02x" % (h, d[5])))
        elif d[0] == 0x3e and len(d) >= 3:
            sub = d[2]
            if sub == 0x03 and len(d) >= 12:
                st = d[3]; h = struct.unpack("<H", d[4:6])[0] & 0xfff
                iv, lat, to = struct.unpack("<HHH", d[6:12])
                events.append((w, "h%d conn update complete st %d: %.2f ms lat %d to %d ms"
                               % (h, st, iv * 1.25, lat, to * 10)))
            elif sub == 0x0c and len(d) >= 8:
                h = struct.unpack("<H", d[4:6])[0] & 0xfff
                events.append((w, "h%d PHY update st %d tx %d rx %d" % (h, d[3], d[6], d[7])))
            elif sub in (0x01, 0x0a) and len(d) >= 6 and d[3] == 0:
                h = struct.unpack("<H", d[4:6])[0] & 0xfff
                events.append((w, "h%d CONNECTED" % h))

print("== events")
for w, e in events:
    print(w.strftime("%H:%M:%S.%f")[:-3], e)
print("\n== per second (TX/OK/CR per handle, dSEQ = first handle - second)")
# Columns only for the links that carry audio (not a mouse or keyboard on the same adapter).
audio = sorted({int(k[2:]) for c in per.values() for k in c if k.startswith("TX")})
handles = audio or sorted({int(k[2:]) for c in per.values() for k in c})
for sec in sorted(per):
    c = per[sec]
    parts = ["h%d TX %3d OK %3d CR %3d" % (h, c["TX%d" % h], c["OK%d" % h], c["CR%d" % h]) for h in handles]
    ds = ""
    act = [h for h in audio if (sec, h) in last_seq_sec]     # sides streaming in this second
    if len(act) == 2:
        ds = " | dSEQ %+d" % ((last_seq_sec[(sec, act[0])] - last_seq_sec[(sec, act[1])] + 128) % 256 - 128)
    print(sec, " | ".join(parts) + ds)
