#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 the asha-binaural-linux contributors
# asha-auto.py - ASHA monitor + automatic radio parameters for binaural pairs.
#
# Usage:
#   sudo python3 asha-auto.py              # apply 20 ms, latency 10, CE length 3.75 ms
#   sudo python3 asha-auto.py --ce 0       # same but CE length 0 (comparison test)
#   sudo python3 asha-auto.py --no-apply   # monitor only, never sends commands
#   sudo python3 asha-auto.py --quiet      # events only (used by the systemd service)
#   sudo python3 asha-auto.py --no-pre     # do nothing while audio is stopped
#   --name AA:BB:CC:DD:EE:01=left          # friendly label for a device (repeatable)
#   --hci 1                                # follow hci1 (default: the first adapter that is up)
#
# Every second it prints, for each active LE connection:
#   TX = audio packets sent, OK = completed by the controller,
#   CR = LE credits returned by the device, plus the current link parameters,
#   and dSEQ = difference between the two sides' ASHA sequence numbers
#   (should stay small and steady).
#
# When an audio stream starts, BlueZ updates the link parameters (with CE
# length 0). As soon as the controller confirms that update, this script sends
# its own LE Connection Update with the chosen parameters and a non-zero CE
# length, so the controller keeps the two links' connection events apart (if
# the confirmation does not come within --delay seconds it sends it anyway).
# If the stream stops and restarts, it applies them again.
#
# Pre-application (default): while audio is stopped the devices request idle
# parameters (e.g. 30 ms, latency 5). The script brings them back to the chosen
# parameters, so that at stream start the kernel may find the values BlueZ asks
# for already in place. If a device keeps requesting its own parameters, after
# 3 attempts in 60 s the script leaves it alone until the next stream.
#
# Rate watchdog: if, with both sides streaming, one side stays at 22-31 packets/s
# for 3 s in a row (steadily, within 4 packets/s) while the other one runs at
# ~50/s, the two links' connection events are colliding (e.g. after only one of
# them was updated at stream start): the slow side then gets about every other
# event, i.e. a steady ~25/s. The script sends its update again to the slow side
# only, so the controller reschedules it. At most WD_MAX attempts per stream,
# WD_COOLDOWN s apart. Other rates (e.g. 33-44/s) or irregular ones are left
# alone: they are radio problems (retransmissions), and a parameter update during
# a radio fade can drop the link. The healthy side is never touched: re-applying
# its parameters once dropped it (connection update never completed).
#
# If the kernel already sends BlueZ's update with the same CE length (patched
# bluetooth.ko with le_conn_ce_len=6, see patches/), the script sees from the
# HCI command that the link already has its parameters and sends nothing.
#
# Channel map (--channels, off by default): the controller's adaptive frequency
# hopping may keep re-evaluating which data channels to use (an Intel AX210
# switched among 15 of the 37 channels every ~2 s near busy 2.4 GHz Wi-Fi), and
# every change is a link-layer procedure each device must catch. With
# --channels the script restricts the controller to the given BLE data channels
# (HCI LE Set Host Channel Classification), e.g. 0-6,30-36 = 2404-2416 and
# 2466-2478 MHz, the two band edges, with the Wi-Fi kept in the middle (channel
# 6). It is sent at start and again after an adapter reset (HCI Reset), which
# clears it. BLE data channel k is at 2404 + 2k MHz (k <= 10) and at
# 2428 + 2(k - 11) MHz (k >= 11).
#
# Raw HCI commands are not sent while the kernel is setting up an LE
# connection. In a capture, the kernel cancelled a pending LE Create Connection
# right after a raw command from this script; the controller completed the
# connection anyway and the kernel lost track of it. The device then stayed
# connected to the controller but unknown to the host, and could not reconnect
# until the adapter was reset. It happened when the second processor
# reconnected right after the first, e.g. coming back from a phone. The script
# waits until no LE Create Connection is pending and the link layer has been
# quiet for a moment.
#
# Only ASHA devices are touched: a connection counts as one if BlueZ lists the
# ASHA service (UUID 0xFDF0) for it, or once audio has been sent on it. Other LE
# connections (a mouse, a keyboard) keep the parameters they asked for; the
# pre-application above used to move them to the audio parameters as well.
#
# Requires btmon, bluetoothctl and hcitool (Fedora: bluez, bluez-deprecated) and root.
import argparse, os, re, struct, subprocess, tempfile, threading, time, collections

ap = argparse.ArgumentParser()
ap.add_argument("--interval", type=float, default=20.0, help="connection interval, ms (default 20)")
ap.add_argument("--latency", type=int, default=10, help="peripheral latency (default 10)")
ap.add_argument("--timeout", type=int, default=1000, help="supervision timeout ms (default 1000)")
ap.add_argument("--ce", type=float, default=3.75, help="CE length (connection event length), ms (default 3.75)")
ap.add_argument("--delay", type=float, default=1.5, help="fallback delay after stream start, s")
ap.add_argument("--no-apply", action="store_true", help="monitor only, never send commands")
ap.add_argument("--no-pre", action="store_true",
                help="do not apply parameters while audio is stopped")
ap.add_argument("--name", action="append", default=[], metavar="ADDR=LABEL",
                help="friendly label for a device, e.g. --name AA:BB:CC:DD:EE:01=left (repeatable)")
ap.add_argument("--channels", metavar="LIST",
                help="restrict the controller to these BLE data channels (0-36), e.g. 0-6,30-36 "
                     "(default: leave the channel map to the controller)")
ap.add_argument("--quiet", action="store_true", help="events only, no per-second lines (used by the service)")
ap.add_argument("--hci", type=int, metavar="N",
                help="adapter to follow, hciN (default: the first adapter that is up, as hcitool does)")
args = ap.parse_args()

def parse_channels(spec):
    """'0-6,30-36' -> 5-byte LE channel map (bit k = data channel k), at least 2 channels."""
    chans = set()
    for part in spec.split(","):
        a, _, b = part.strip().partition("-")
        lo, hi = int(a), int(b or a)
        if not 0 <= lo <= hi <= 36:
            ap.error("--channels: channels must be 0-36, got %r" % part)
        chans.update(range(lo, hi + 1))
    if len(chans) < 2:
        ap.error("--channels: at least 2 channels are needed")
    m = sum(1 << c for c in chans)
    return ["%02x" % ((m >> (8 * i)) & 0xff) for i in range(5)], len(chans)


CHMAP = parse_channels(args.channels) if args.channels else None
chmap_due = CHMAP is not None and not args.no_apply   # send the channel map at the next chance

NAMES = {}                                   # address -> label, from --name ADDR=LABEL
for item in args.name:
    addr, _, label = item.partition("=")
    if label:
        NAMES[addr.strip().upper()] = label.strip()

# HCI disconnection reasons (Bluetooth Core spec, Vol 1 Part F) most useful here
DISC_REASONS = {
    0x08: "connection timeout: radio link lost",
    0x13: "remote user terminated: the device closed the link",
    0x15: "remote device terminated: power off",
    0x16: "connection terminated by local host",
    0x1f: "unspecified error",
    0x22: "LL response timeout",
    0x28: "instant passed: a parameter/PHY update was missed",
    0x3b: "unacceptable connection parameters",
    0x3d: "MIC failure",
    0x3e: "connection failed to be established",
}
IDLE_GAP = 1.0          # s without audio packets = stream stopped

lock = threading.Lock()
names = {}                                   # handle -> label (from hcitool con)
params = {}                                  # handle -> (interval_ms, latency, timeout_ms)
last_cmd = {}                                # handle -> (min, max, latency, timeout, ce_min, ce_max) of the last LE Connection Update command
tx = collections.Counter(); ok = collections.Counter(); cr = collections.Counter()
last_tx = {}                                 # handle -> time of last audio packet
stream_start = {}                            # handle -> start time of current stream
applied = set()                              # handles our parameters were sent to
waiting = set()                              # stream started, waiting for BlueZ's update
pending = {}                                 # handle -> time our update was sent, waiting for confirmation
PENDING_MAX = 5.0       # s; a confirmation never came (lost reply): stop waiting
upd_cmd_h = None                             # handle of the last LE Connection Update command seen
hci_idx = args.hci                           # adapter index followed (None: not known yet)
sup_tries = collections.Counter()            # handle -> retries after our update was superseded (this stream)
SUP_MAX = 2
queue = []                                   # handles to update now
last_seq = {}                                # handle -> last ASHA sequence number sent
ours_now = set()                             # handles currently running our parameters
pre_due = {}                                 # handle -> when to apply while idle
pre_hist = collections.defaultdict(list)     # handle -> times of idle attempts
PRE_WAIT = 0.5; PRE_MAX = 3; PRE_WINDOW = 60.0
rate_cnt = collections.Counter()             # handle -> audio packets in the current second
rate_hist = collections.defaultdict(lambda: collections.deque(maxlen=3))
wd_attempts = 0                              # watchdog attempts in the current stream (pair)
wd_last = 0.0
WD_LOW = 22; WD_HIGH = 31; WD_GOOD = 45; WD_SPREAD = 4; WD_SETTLE = 3.0
WD_MAX = 4; WD_COOLDOWN = 5.0
create_since = None                          # time of the pending LE (Extended) Create Connection
conn_activity = 0.0                          # time of the last connection setup command or event
chmap_at = 0.0                               # do not send the channel map before this time
RAW_SETTLE = 1.0        # s of quiet after connection setup before a raw HCI command
RAW_MAX_WAIT = 10.0     # s; then send anyway (a lost connection may never complete)
CREATE_STALE = 10.0     # s; an older pending create no longer holds raw commands back
RESET_SETTLE = 3.0      # s after an HCI Reset before sending the channel map
ASHA_UUID = "0000fdf0-0000-1000-8000-00805f9b34fb"
asha = set()                                 # handles of devices BlueZ lists with the ASHA service
others = set()                               # other LE connections (mouse, keyboard...): left alone
asha_cache = {}                              # address -> (is ASHA, time checked)
ASHA_RECHECK = 10.0     # s; ask BlueZ again about a connected device not known as ASHA


def hci_opt():
    """hcitool option for the adapter followed."""
    return ["-i", "hci%d" % hci_idx] if hci_idx is not None else []


def log(msg):
    print(time.strftime("%H:%M:%S"), ">>", msg, flush=True)


def is_asha_addr(addr):
    """True if BlueZ lists the ASHA service (UUID 0xFDF0) for this device."""
    now = time.monotonic()
    hit = asha_cache.get(addr)
    if hit and (hit[0] or now - hit[1] < ASHA_RECHECK):
        return hit[0]
    try:
        out = subprocess.run(["bluetoothctl", "info", addr], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL, timeout=5).stdout.lower()
        res = ASHA_UUID in out
    except Exception:
        res = False
    asha_cache[addr] = (res, now)
    return res


def refresh_names():
    global hci_idx
    while True:
        try:
            if args.hci is None:
                # hcitool without -i uses the first adapter that is up: follow the same one
                devs = subprocess.run(["hcitool", "dev"], capture_output=True, text=True).stdout
                m = re.search(r"\bhci(\d+)\b", devs)
                idx = int(m.group(1)) if m else None
                if idx is not None and idx != hci_idx:
                    with lock:
                        if hci_idx is not None:
                            log("following hci%d (was hci%d)" % (idx, hci_idx))
                        hci_idx = idx
            out = subprocess.run(["hcitool"] + hci_opt() + ["con"], capture_output=True, text=True).stdout
            conns = [(int(m.group(2)), m.group(1).upper())
                     for m in re.finditer(r"LE (\S+) handle (\d+)", out)]
            cur = {h: NAMES.get(a, a[-5:]) for h, a in conns}
            cur_asha = {h for h, a in conns if is_asha_addr(a)}
            with lock:
                for h, a in conns:
                    if h not in cur_asha and h not in others and h not in last_tx:
                        log("%s(%d): not an ASHA device, its parameters are left alone" % (cur[h], h))
                names.clear(); names.update(cur)
                asha.clear(); asha.update(cur_asha)
                others.clear(); others.update(h for h in cur if h not in cur_asha)
        except Exception:
            pass
        time.sleep(2)


def le16(v):
    return ["%02x" % (v & 0xff), "%02x" % ((v >> 8) & 0xff)]


def wait_link_layer_quiet(what):
    """Wait until no LE connection is being set up (see the header)."""
    t0 = time.monotonic()
    while True:
        now = time.monotonic()
        with lock:
            busy = ((create_since is not None and now - create_since < CREATE_STALE)
                    or now - conn_activity < RAW_SETTLE)
        if not busy:
            break
        if now - t0 >= RAW_MAX_WAIT:
            log("%s: LE connection setup still pending after %.0f s, sending anyway" % (what, RAW_MAX_WAIT))
            return
        time.sleep(0.05)
    if time.monotonic() - t0 >= 0.1:
        log("%s: waited %.1f s for LE connection setup to finish" % (what, time.monotonic() - t0))


def send_update(h):
    wait_link_layer_quiet("%s(%d) update" % (names.get(h, "?"), h))
    iv = round(args.interval / 1.25); to = args.timeout // 10; ce = round(args.ce / 0.625)
    cmd = (["hcitool"] + hci_opt() + ["cmd", "0x08", "0x0013"] + le16(h) + le16(iv) + le16(iv)
           + le16(args.latency) + le16(to) + le16(ce) + le16(ce))
    with lock:
        pending[h] = time.monotonic(); applied.add(h); waiting.discard(h)
    r = subprocess.run(cmd, capture_output=True, text=True)
    # hcitool prints the first event it receives: usually the Command Status
    # (0x0f), but during streaming another event, or the Command Status of
    # another command, may arrive first: only trust a status for opcode 0x2013.
    lines = r.stdout.splitlines()
    status = None
    for i, ln in enumerate(lines):
        if "HCI Event: 0x0f" in ln and i + 1 < len(lines):
            t = lines[i + 1].split()
            if len(t) >= 4 and t[2:4] == ["13", "20"]:
                status = t[0]
    if status is None:
        esito = "sent (result follows from the controller's confirmation)"
    elif status == "00":
        esito = "accepted"
    else:
        esito = "REJECTED, status 0x" + status
        with lock:
            pending.pop(h, None)
    log("%s(%d): requested %.2f ms, latency %d, timeout %d ms, CE %.2f ms -> %s"
        % (names.get(h, "?"), h, args.interval, args.latency, args.timeout, args.ce, esito))


def send_channel_map():
    wait_link_layer_quiet("channel map")
    r = subprocess.run(["hcitool"] + hci_opt() + ["cmd", "0x08", "0x0014"] + CHMAP[0], capture_output=True, text=True)
    lines = r.stdout.splitlines()
    status = None
    for i, ln in enumerate(lines):
        if "HCI Event: 0x0e" in ln and i + 1 < len(lines):
            t = lines[i + 1].split()
            if len(t) >= 4 and t[1:3] == ["14", "20"]:
                status = t[3]
    log("channel map: %d data channels (%s) -> %s" % (CHMAP[1], args.channels,
        "accepted" if status == "00" else "status 0x%s" % status if status else "no reply"))


def applier():
    global chmap_due
    while True:
        time.sleep(0.2)
        if args.no_apply:
            continue
        if chmap_due and time.monotonic() >= chmap_at:
            chmap_due = False
            send_channel_map()
        now = time.monotonic()
        with lock:
            todo = list(dict.fromkeys(queue)); queue.clear()
            for h, due in list(pre_due.items()):
                if now >= due:
                    del pre_due[h]
                    if h in names and (h in asha or h in last_tx) \
                            and not (h in last_tx and now - last_tx[h] < IDLE_GAP):
                        hist = [t for t in pre_hist[h] if now - t < PRE_WINDOW]
                        if len(hist) < PRE_MAX:
                            hist.append(now); todo.append(h)
                        elif len(hist) == PRE_MAX:
                            hist.append(now)
                            log("%s(%d): device keeps requesting its idle parameters, "
                                "leaving it alone until the next stream" % (names.get(h, "?"), h))
                        pre_hist[h] = hist
            streaming = [h for h in names if h in last_tx and now - last_tx[h] < IDLE_GAP]
            for h in streaming:
                if h not in applied and h not in todo and now - stream_start.get(h, now) >= args.delay:
                    todo.append(h)
        for h in todo:
            send_update(h)


def watchdog():
    global wd_attempts, wd_last
    while True:
        time.sleep(1)
        now = time.monotonic()
        todo = None
        with lock:
            for h, t in list(pending.items()):
                if now - t >= PENDING_MAX:
                    del pending[h]
                    log("%s(%d): no confirmation of our update after %.0f s, no longer waiting"
                        % (names.get(h, "?"), h, PENDING_MAX))
            streaming = [h for h in sorted(names)
                         if h in last_tx and now - last_tx[h] < IDLE_GAP
                         and now - stream_start.get(h, now) >= WD_SETTLE]
            for h in list(rate_hist):
                if h not in streaming:
                    del rate_hist[h]
            for h in streaming:
                rate_hist[h].append(rate_cnt[h])
            rate_cnt.clear()
            if args.no_apply or len(streaming) != 2 or pending:
                continue
            a, b = streaming
            ha, hb = rate_hist[a], rate_hist[b]
            if len(ha) < 3 or len(hb) < 3:
                continue
            def slow(hist):
                return all(WD_LOW <= v <= WD_HIGH for v in hist) and max(hist) - min(hist) <= WD_SPREAD
            def good(hist):
                return min(hist) >= WD_GOOD
            if slow(ha) and good(hb):
                slow_h, fast_h = a, b
            elif slow(hb) and good(ha):
                slow_h, fast_h = b, a
            else:
                continue
            if wd_attempts >= WD_MAX or now - wd_last < WD_COOLDOWN:
                continue
            todo = slow_h
            wd_attempts += 1; wd_last = now
            log("%s(%d) at %s packets/s while %s(%d) at %s: connection events colliding, "
                "re-applying parameters to %s(%d) (attempt %d/%d)"
                % (names.get(slow_h, "?"), slow_h, "/".join(map(str, rate_hist[slow_h])),
                   names.get(fast_h, "?"), fast_h, "/".join(map(str, rate_hist[fast_h])),
                   names.get(todo, "?"), todo, wd_attempts, WD_MAX))
            rate_hist[a].clear(); rate_hist[b].clear()
        if todo is not None:
            send_update(todo)


def printer():
    while True:
        time.sleep(1)
        with lock:
            parts = []
            for h in sorted(names):
                p = params.get(h)
                ps = "%5.2fms L%-2d" % (p[0], p[1]) if p else "   ?       "
                parts.append("%-6s(%d) %s TX %3d OK %3d CR %3d" % (names[h], h, ps, tx[h], ok[h], cr[h]))
            act = [h for h in sorted(names) if h in last_seq and time.monotonic() - last_tx.get(h, 0) < IDLE_GAP]
            if len(act) == 2:
                ds = (last_seq[act[0]] - last_seq[act[1]] + 128) % 256 - 128
                parts.append("dSEQ %+d" % ds)
            tx.clear(); ok.clear(); cr.clear()
        print(time.strftime("%H:%M:%S"), " | ".join(parts) if parts else "(no LE connections)", flush=True)


def readn(f, n):
    buf = b""
    while len(buf) < n:
        chunk = f.read(n - len(buf))
        if not chunk:
            raise EOFError
        buf += chunk
    return buf


def handle_event(d):
    global create_since, conn_activity, upd_cmd_h
    code = d[0]
    if code == 0x13 and len(d) >= 3:                        # Number of Completed Packets
        for i in range(d[2]):
            h, c = struct.unpack("<HH", d[3 + 4 * i:7 + 4 * i])
            ok[h & 0x0fff] += c
    elif code == 0x05 and len(d) >= 6:                      # Disconnection Complete
        h = struct.unpack("<H", d[3:5])[0] & 0x0fff
        log("%s(%d): disconnected, reason 0x%02x (%s)"
            % (names.get(h, "?"), h, d[5], DISC_REASONS.get(d[5], "see Bluetooth Core spec, Vol 1 Part F")))
        params.pop(h, None); last_tx.pop(h, None); stream_start.pop(h, None); applied.discard(h)
        waiting.discard(h); pending.pop(h, None); last_seq.pop(h, None)
        ours_now.discard(h); pre_due.pop(h, None); pre_hist.pop(h, None); sup_tries.pop(h, None)
        # the handle can be reused by the next connection: forget this link
        last_cmd.pop(h, None); asha.discard(h); others.discard(h)
    elif code == 0x3e and len(d) >= 3:
        sub = d[2]
        if sub == 0x03 and len(d) >= 12:                    # LE Connection Update Complete
            st = d[3]; h = struct.unpack("<H", d[4:6])[0] & 0x0fff
            iv, lat, to = struct.unpack("<HHH", d[6:12])
            if st == 0:
                params[h] = (iv * 1.25, lat, to * 10)
                iv_u = round(args.interval / 1.25); ce_u = round(args.ce / 0.625)
                # While our update is pending, a completion with another interval
                # is not ours: the device's own request (e.g. its idle parameters,
                # asked just as a stream starts) completed in its place.
                mine = h in pending and iv == iv_u
                superseded = h in pending and not mine
                who = "ours" if mine else ("BlueZ/device, ours was pending" if superseded else "BlueZ/device")
                log("%s(%d): now %.2f ms, latency %d, timeout %d ms (%s)"
                    % (names.get(h, "?"), h, iv * 1.25, lat, to * 10, who))
                if mine:
                    pending.pop(h, None); ours_now.add(h)
                elif not superseded and iv == iv_u and ce_u \
                        and last_cmd.get(h) == (iv_u, iv_u, args.latency, args.timeout // 10, ce_u, ce_u):
                    ours_now.add(h); waiting.discard(h)      # BlueZ's update already had our CE
                    if h in last_tx and time.monotonic() - last_tx[h] < IDLE_GAP:
                        applied.add(h)
                    log("%s(%d): BlueZ/kernel update already has CE %.2f ms: nothing to send"
                        % (names.get(h, "?"), h, args.ce))
                else:
                    ours_now.discard(h); pending.pop(h, None)
                    streaming = h in last_tx and time.monotonic() - last_tx[h] < IDLE_GAP
                    if streaming and superseded and not args.no_apply:
                        if sup_tries[h] < SUP_MAX:
                            sup_tries[h] += 1
                            log("%s(%d): our update was superseded, retrying (attempt %d/%d)"
                                % (names.get(h, "?"), h, sup_tries[h], SUP_MAX))
                            waiting.discard(h); applied.discard(h); queue.append(h)
                        else:
                            log("%s(%d): our update was superseded again, leaving it to the watchdog"
                                % (names.get(h, "?"), h))
                    elif streaming and h in waiting and not args.no_apply:
                        waiting.discard(h); applied.discard(h); queue.append(h)
                    elif streaming and h in applied and iv == iv_u and not args.no_apply \
                            and (last_cmd.get(h) or (None,) * 6)[4] != ce_u:
                        # a later update (e.g. BlueZ's, CE 0) replaced ours during the stream
                        if sup_tries[h] < SUP_MAX:
                            sup_tries[h] += 1
                            log("%s(%d): a later update replaced our CE length, re-applying (attempt %d/%d)"
                                % (names.get(h, "?"), h, sup_tries[h], SUP_MAX))
                            applied.discard(h); queue.append(h)
                    elif not streaming:
                        waiting.discard(h)
                        if not args.no_apply and not args.no_pre:
                            pre_due[h] = time.monotonic() + PRE_WAIT
            else:
                pending.pop(h, None)
                log("%s(%d): parameter update FAILED, status 0x%02x" % (names.get(h, "?"), h, st))
        elif sub in (0x01, 0x0a) and len(d) >= 4:          # (Enhanced) Connection Complete
            create_since = None; conn_activity = time.monotonic()
            if d[3] == 0:
                h = struct.unpack("<H", d[4:6])[0] & 0x0fff
                o = 14 if sub == 0x01 else 26
                if len(d) >= o + 6:
                    iv, lat, to = struct.unpack("<HHH", d[o:o + 6])
                    params[h] = (iv * 1.25, lat, to * 10)
                    log("new connection, handle %d: %.2f ms, latency %d" % (h, iv * 1.25, lat))
    elif code == 0x0f and len(d) >= 6:                       # Command Status
        opc = struct.unpack("<H", d[4:6])[0]
        if opc in (0x200d, 0x2043) and d[2] != 0:
            create_since = None                              # create connection rejected
        elif opc == 0x2013 and d[2] != 0 and upd_cmd_h is not None:
            if pending.pop(upd_cmd_h, None) is not None:     # no Update Complete will follow
                log("%s(%d): our update was rejected, status 0x%02x"
                    % (names.get(upd_cmd_h, "?"), upd_cmd_h, d[2]))


tmpdir = tempfile.mkdtemp(prefix="asha-auto-")
fifo = os.path.join(tmpdir, "btmon.fifo")
os.mkfifo(fifo)
p = subprocess.Popen(["btmon", "-w", fifo], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for fn in (refresh_names, applier, watchdog) + (() if args.quiet else (printer,)):
    threading.Thread(target=fn, daemon=True).start()
log("started: %s" % ("monitor only" if args.no_apply else
    "applying %.2f ms, latency %d, timeout %d ms, CE %.2f ms at stream start (fallback %.1f s)"
    % (args.interval, args.latency, args.timeout, args.ce, args.delay)))

try:
    with open(fifo, "rb", buffering=0) as f:
        readn(f, 16)
        while True:
            _ol, ilen, flags, _dr, _ts = struct.unpack(">IIIIq", readn(f, 24))
            d = readn(f, ilen)
            op = flags & 0xffff
            if hci_idx is not None and flags >> 16 != hci_idx:
                continue                                          # another adapter
            now = time.monotonic()
            with lock:
                if op == 4 and len(d) >= 8:                       # ACL TX
                    h = struct.unpack("<H", d[0:2])[0] & 0x0fff
                    pb = (d[1] >> 4) & 0x3
                    cid = struct.unpack("<H", d[6:8])[0]
                    if pb != 1 and cid >= 0x40 and ilen >= 100:
                        tx[h] += 1; rate_cnt[h] += 1
                        if len(d) >= 11:
                            last_seq[h] = d[10]
                        if h not in last_tx or now - last_tx[h] >= IDLE_GAP:
                            stream_start[h] = now; pre_hist.pop(h, None); pre_due.pop(h, None)
                            sup_tries.pop(h, None)
                            if not any(now - t < IDLE_GAP for k, t in last_tx.items() if k != h):
                                wd_attempts = 0      # first side of a new stream
                            if h in ours_now:
                                applied.add(h)       # already ours: nothing to do
                                log("%s(%d): audio stream started (parameters already applied)"
                                    % (names.get(h, "?"), h))
                            else:
                                applied.discard(h)
                                log("%s(%d): audio stream started" % (names.get(h, "?"), h))
                            waiting.add(h)
                        last_tx[h] = now
                elif op == 3 and len(d) >= 2:                     # HCI event
                    handle_event(d)
                elif op == 2 and len(d) >= 3:                     # HCI command
                    opc = struct.unpack("<H", d[0:2])[0]
                    if opc == 0x2013 and len(d) >= 17:            # LE Connection Update
                        h = struct.unpack("<H", d[3:5])[0] & 0x0fff
                        last_cmd[h] = struct.unpack("<HHHHHH", d[5:17]); upd_cmd_h = h
                    elif opc in (0x200d, 0x2043):                 # LE (Extended) Create Connection
                        create_since = now; conn_activity = now
                    elif opc == 0x0c03:                           # HCI Reset: the channel map is lost
                        create_since = None
                        if CHMAP is not None and not args.no_apply:
                            chmap_due = True; chmap_at = now + RESET_SETTLE
                elif op == 5 and len(d) >= 16:                    # ACL RX: credits
                    h = struct.unpack("<H", d[0:2])[0] & 0x0fff
                    cid = struct.unpack("<H", d[6:8])[0]
                    if cid == 0x0005 and d[8] == 0x16:
                        cr[h] += struct.unpack("<H", d[14:16])[0]
except (KeyboardInterrupt, EOFError):
    pass
finally:
    p.terminate()
    try:
        os.unlink(fifo); os.rmdir(tmpdir)
    except OSError:
        pass
