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
# The watchdog stays quiet during an active LE scan (bluetoothctl scan, GNOME's
# Bluetooth panel, the probe of --unstick) and WD_SCAN_QUIET s after it: such a
# scan keeps the controller listening almost all the time (11.25 ms window every
# 11.25 ms), one side may drop to ~28/s for its duration, and that is not a
# collision (an update sent then changed nothing).
#
# Device flags (on by default, --no-flags to disable): when bluetoothd starts
# while the adapter is still off, its MGMT Add Device fails ("Failed to add
# device ... Failed (0x03)") and it never sends the device flags. Without the
# Address Resolution flag the kernel does not load the device's IRK into the
# controller's resolving list, while it still puts its identity address in the
# accept list: a device that advertises with a resolvable private address (a
# Nucleus 8) is then filtered out by the controller and never reconnects by
# itself, until an active scan (which does not use the accept list) or a
# restart of bluetooth with the adapter on. At start, after every HCI Reset
# (adapter powered on) and every FLAGS_PERIOD s the script reads the flags of
# the paired ASHA devices (btmgmt get-flags) and, if Address Resolution is
# missing, sets Device Privacy and Address Resolution, as bluetoothd does when
# its Add Device succeeds. No disconnection: a missing device connects about a
# second later.
#
# Credit starvation (on by default, --no-credit-fix to disable): the devices
# give the host LE credits (8 when the audio channel opens) and return them as
# they consume packets, so the host normally has a reserve of 4-8. Once (30/12)
# both processors, just after the second one joined, kept the reserve at 0-2
# for 11 minutes: every packet had to wait for the credit of the one before,
# each side got ~25 packets/s, half the audio was dropped, and only a new
# channel (reconnection) cleared it. The script counts the credits of each audio
# channel it saw open (initial credits + credits returned - packets sent, the
# same count as the kernel's) and the packets still in the controller. If, while
# streaming, a side's reserve stays at most STARVE_BAL with at most
# STARVE_INFLIGHT packets in the controller (so it is not the radio, nor
# colliding links) and fewer than STARVE_RATE packets/s for STARVE_SECS s, it
# disconnects that device (MGMT Disconnect: BlueZ keeps it auto-connected and it
# comes back in 1-2 s with a new channel). With two sides starved, the one that
# connected last goes first (the other one is usually the leader of the audio
# set), then the other one STARVE_GAP s later if it is still starved. At most
# STARVE_MAX repairs every STARVE_WINDOW s.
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
# Stuck reconnections (--unstick observe, off by default; observation only, it
# never resets anything): sometimes one device of a pair does not come back
# although it is switched on and in range (switching it off and on does not
# help; restarting bluetooth does), or BlueZ reports a device connected while the
# kernel has no link to it. The script logs:
#  - a paired ASHA device that BlueZ reports connected while the kernel has no
#    link to it (or the reverse) for A_GRACE s;
#  - a member of a pair (same HiSyncId, when known) that stays unconnected for
#    MISSING_GRACE s while the other one is connected, with what the kernel is
#    doing (LE scan on or off, connection attempts, one pending);
#  - an LE connection attempt pending for CREATE_LONG s without completing;
# and, for a missing member, runs a short active LE scan (bluetoothctl scan le,
# SCAN_TIME s): after MISSING_GRACE s, SCAN_STREAM_DELAY s after an audio stream
# starts, and every SCAN_REPEAT s (at most SCAN_PERIODIC times). If the device
# is seen but still does not connect SCAN_WAIT s later, the log says what the
# remedy would do (power-cycle the adapter, then restart bluetooth.service); if
# it is not seen, it is switched off, out of range or connected elsewhere. The
# packets sent and completed on the streaming links during each scan are logged
# too, to see whether scanning disturbs the audio. No scan with --no-apply or
# with more than one adapter (bluetoothctl scans on its default one).
#
# Requires btmon, btmgmt, bluetoothctl, busctl and hcitool (Fedora: bluez, bluez-deprecated) and root.
import argparse, json, os, re, struct, subprocess, tempfile, threading, time, collections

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
ap.add_argument("--unstick", choices=["observe"],
                help="watch for devices that do not reconnect (observe: log and probe with a short LE scan, "
                     "never reset anything)")
ap.add_argument("--no-flags", action="store_true",
                help="do not give paired ASHA devices back the Address Resolution flag (see the header)")
ap.add_argument("--no-credit-fix", action="store_true",
                help="do not reconnect a device that keeps the host short of LE credits (see the header)")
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
# --unstick (see the header)
kernel_links = {}                            # address -> hcitool con state (1 = connected, 5 = connecting)
create_addr = None                           # peer address of the last LE (Extended) Create Connection
n_creates = collections.Counter()            # address -> LE create connection commands since start
n_create_all = 0; n_fail_all = 0             # all create commands / failed connection completions since start
scan_on = (None, 0.0)                        # last LE Set (Extended) Scan Enable value and its time
scanning = False                             # our active scan is running
found = collections.defaultdict(list)        # address -> RSSIs of MGMT Device Found during our scan
scan_tx = collections.Counter(); scan_ok = collections.Counter()   # handle -> audio packets during our scan
A_GRACE = 10.0          # s BlueZ and the kernel may disagree about a link (connection setup, teardown)
MISSING_GRACE = 60.0    # s a member of a pair stays away, while the other one is connected, before it counts
CREATE_LONG = 30.0      # s an LE Create Connection may stay pending (the kernel gives up after 20 s)
SCAN_TIME = 10          # s of active LE scan
SCAN_WAIT = 15.0        # s after the scan for a device that was seen to connect
SCAN_GAP = 60.0         # s at least between two scans
SCAN_REPEAT = 600.0     # s between the periodic scans for one missing device
SCAN_PERIODIC = 3       # periodic scans for one missing device (stream starts add more)
SCAN_STREAM_DELAY = 10.0  # s after a stream starts with a device missing before scanning
# active LE scans (see the header, rate watchdog)
scan_active_cfg = False                      # the last LE Set (Extended) Scan Parameters asked for an active scan
active_scan = False                          # an active LE scan is running (anyone's)
active_scan_end = -1e9                       # when the last one stopped
WD_SCAN_QUIET = 1.0     # s after an active scan before the watchdog looks again
# device flags (see the header)
FLAG_DEVICE_PRIVACY = 0x02; FLAG_ADDRESS_RESOLUTION = 0x04
flags_at = 0.0                               # check the device flags at this time (None: periodic only)
FLAGS_SETTLE = 3.0      # s after an HCI Reset (adapter powered on) before checking
FLAGS_PERIOD = 300.0    # s between periodic checks
# credit starvation (see the header)
addrs = {}                                   # handle -> address (from hcitool con)
conn_time = {}                               # handle -> when its connection completed (seen by this script)
acl_out = collections.Counter()              # handle -> ACL packets sent since its connection
acl_done = collections.Counter()             # handle -> ACL packets completed since its connection
coc = {}                                     # handle -> [remote CID, credit reserve, max reserve this second]
coc_req = {}                                 # (handle, ident) -> time of an LE Credit Based Connection Request
starve = collections.Counter()               # handle -> consecutive starved seconds
starve_dev = {}                              # address -> time of its last repair
starve_log = collections.deque()             # times of all repairs
STARVE_BAL = 3          # credits: a reserve at most this high for a whole second counts (healthy: 5-8)
STARVE_INFLIGHT = 2     # packets in the controller at most (more: radio or colliding links)
STARVE_RATE = 40        # packets/s below which the side is starved
STARVE_SECS = 5         # consecutive starved seconds before the repair
STARVE_GAP = 20.0       # s between two repairs
STARVE_DEV_GAP = 120.0  # s between two repairs of the same device
STARVE_MAX = 4; STARVE_WINDOW = 600.0
starve_limit_noted = False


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
            links = {m.group(1).upper(): int(m.group(2))
                     for m in re.finditer(r"LE (\S+) handle \d+ state (\d+)", out)}
            with lock:
                kernel_links.clear(); kernel_links.update(links)
                for h, a in conns:
                    if h not in cur_asha and h not in others and h not in last_tx:
                        log("%s(%d): not an ASHA device, its parameters are left alone" % (cur[h], h))
                names.clear(); names.update(cur)
                addrs.clear(); addrs.update((h, a) for h, a in conns)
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


def collision_check(now, streaming):
    """Rate watchdog (see the header), with the lock held: the handle to update, or None."""
    global wd_attempts, wd_last
    if args.no_apply or len(streaming) != 2 or pending:
        return None
    a, b = streaming
    ha, hb = rate_hist[a], rate_hist[b]
    if len(ha) < 3 or len(hb) < 3:
        return None
    def slow(hist):
        return all(WD_LOW <= v <= WD_HIGH for v in hist) and max(hist) - min(hist) <= WD_SPREAD
    def good(hist):
        return min(hist) >= WD_GOOD
    if slow(ha) and good(hb):
        slow_h, fast_h = a, b
    elif slow(hb) and good(ha):
        slow_h, fast_h = b, a
    else:
        return None
    if wd_attempts >= WD_MAX or now - wd_last < WD_COOLDOWN:
        return None
    wd_attempts += 1; wd_last = now
    log("%s(%d) at %s packets/s while %s(%d) at %s: connection events colliding, "
        "re-applying parameters to %s(%d) (attempt %d/%d)"
        % (names.get(slow_h, "?"), slow_h, "/".join(map(str, rate_hist[slow_h])),
           names.get(fast_h, "?"), fast_h, "/".join(map(str, rate_hist[fast_h])),
           names.get(slow_h, "?"), slow_h, wd_attempts, WD_MAX))
    rate_hist[a].clear(); rate_hist[b].clear()
    return slow_h


def starvation_check(now, streaming):
    """Credit starvation (see the header), with the lock held, once a second:
    the handle to reconnect, or None."""
    starved = []
    for h in list(starve):
        if h not in streaming:
            del starve[h]
    for h in streaming:
        c = coc.get(h)
        if c is None or h not in conn_time or not rate_hist[h]:
            continue                             # channel or link opened before this script started
        inflight = acl_out[h] - acl_done[h]
        rate = rate_hist[h][-1]
        if rate < STARVE_RATE and c[2] <= STARVE_BAL and inflight <= STARVE_INFLIGHT:
            starve[h] += 1
            if starve[h] == STARVE_SECS:
                log("%s(%d): short of LE credits for %d s: reserve at most %d, packets in the controller %d, "
                    "%d packets/s (the device returns credits only for what it receives; not the radio)"
                    % (names.get(h, "?"), h, STARVE_SECS, c[2], inflight, rate))
            if starve[h] >= STARVE_SECS:
                starved.append(h)
        else:
            starve.pop(h, None)
    for c in coc.values():
        c[2] = c[1]                              # the next second starts from the current reserve
    if not starved:
        return None
    global starve_limit_noted
    while starve_log and now - starve_log[0] > STARVE_WINDOW:
        starve_log.popleft()
    if len(starve_log) < STARVE_MAX:
        starve_limit_noted = False
    if starve_log and now - starve_log[-1] < STARVE_GAP:
        return None
    for h in sorted(starved, key=lambda k: conn_time[k], reverse=True):   # the one connected last first
        a = addrs.get(h)
        if a is None or now - starve_dev.get(a, -1e9) < STARVE_DEV_GAP:
            continue
        if len(starve_log) >= STARVE_MAX:
            if not starve_limit_noted:
                starve_limit_noted = True
                log("credit starvation: already %d reconnections in %.0f min, leaving it alone"
                    % (STARVE_MAX, STARVE_WINDOW / 60))
            return None
        if args.no_apply or args.no_credit_fix:
            if starve[h] == STARVE_SECS:
                log("%s(%d): would reconnect it for a new audio channel [%s]"
                    % (names.get(h, "?"), h, "--no-apply" if args.no_apply else "--no-credit-fix"))
            return None
        starve_dev[a] = now; starve_log.append(now); starve.pop(h, None)
        others_starved = [k for k in starved if k != h]
        log("%s(%d): reconnecting it for a new audio channel (repair %d/%d in %.0f min)%s"
            % (names.get(h, "?"), h, len(starve_log), STARVE_MAX, STARVE_WINDOW / 60,
               "; %s also starved, next if it stays so" % ", ".join("%s(%d)" % (names.get(k, "?"), k)
                                                                    for k in others_starved)
               if others_starved else ""))
        return h
    return None


def btmgmt(*argv):
    """btmgmt on the followed adapter: its output without colour codes ('' on error,
    None if btmgmt is not installed)."""
    try:
        out = subprocess.run(["btmgmt", "--index", str(hci_idx)] + list(argv), capture_output=True,
                             text=True, stdin=subprocess.DEVNULL, timeout=10).stdout
    except FileNotFoundError:
        return None
    except Exception:
        return ""
    return re.sub(r"\x1b\[[0-9;]*m", "", out)


LE_TYPE = {"public": "1", "random": "2"}     # BlueZ AddressType -> btmgmt -t


def reconnect(h, a):
    """MGMT Disconnect: the kernel keeps the device in its auto-connect list (a D-Bus
    Disconnect would make BlueZ drop it until the next Connect), so it comes back."""
    try:
        _powered, _n, devs = bluez_state()
    except Exception:
        devs = {}
    t = LE_TYPE.get((devs.get(a) or (None, None, None))[2])
    if t is None:
        log("%s(%d): address type unknown to BlueZ, not reconnecting it" % (lbl(a), h))
        return
    out = btmgmt("disconnect", "-t", t, a)
    if out is None:
        log("%s(%d): btmgmt not found (package bluez), cannot reconnect it" % (lbl(a), h))
    elif "failed" in out.lower():
        log("%s(%d): disconnect FAILED: %s" % (lbl(a), h, out.strip().splitlines()[-1]))


def watchdog():
    scan_noted = False
    while True:
        time.sleep(1)
        now = time.monotonic()
        todo = fix = None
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
            if scanning or active_scan or now - active_scan_end < WD_SCAN_QUIET:
                # an active LE scan takes the radio: low rates now are neither colliding links
                # nor credit starvation (see the header)
                slow = ["%s(%d) at %d/s" % (names.get(h, "?"), h, rate_hist[h][-1])
                        for h in streaming if rate_hist[h][-1] < WD_GOOD]
                if slow and not scan_noted:
                    scan_noted = True
                    log("%s during an active LE scan: the scan takes the radio, left alone" % ", ".join(slow))
                for h in streaming:
                    rate_hist[h].clear()
                starve.clear()
                for c in coc.values():
                    c[2] = c[1]
                continue
            scan_noted = False
            fix = starvation_check(now, streaming)
            if fix is None:
                todo = collision_check(now, streaming)
            fix_addr = addrs.get(fix)
        if fix is not None:
            reconnect(fix, fix_addr)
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


def fmt_addr(b):
    return ":".join("%02X" % x for x in reversed(b))


def lbl(a):
    return NAMES.get(a, a[-5:])


def dur(s):
    return "%.0f min" % (s / 60) if s >= 120 else "%.0f s" % s


def bluez_state():
    """(followed adapter powered, number of adapters, paired ASHA devices on it:
    address -> (BlueZ connected, HiSyncId or None, AddressType)), from BlueZ's object tree."""
    out = subprocess.run(["busctl", "--json=short", "call", "org.bluez", "/",
                          "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=5).stdout
    objs = json.loads(out)["data"][0]
    ad = "/org/bluez/hci%d" % hci_idx
    n_adapters = sum(1 for i in objs.values() if "org.bluez.Adapter1" in i)
    powered = bool(objs.get(ad, {}).get("org.bluez.Adapter1", {}).get("Powered", {}).get("data"))
    devs = {}
    for path, ifs in objs.items():
        dev = ifs.get("org.bluez.Device1")
        if not dev or not path.startswith(ad + "/"):
            continue
        prop = lambda k, default=None: dev.get(k, {}).get("data", default)
        if not prop("Paired") or ASHA_UUID not in [u.lower() for u in prop("UUIDs", [])]:
            continue
        sync = objs.get(path + "/asha", {}).get("org.bluez.MediaEndpoint1", {}).get("HiSyncId", {}).get("data")
        devs[prop("Address", "").upper()] = (bool(prop("Connected")), tuple(sync) if sync else None,
                                             prop("AddressType"))
    return powered, n_adapters, devs


def flags_keeper():
    """Device flags (see the header): give paired ASHA devices back Address Resolution."""
    global flags_at
    last = -1e9
    noted = {}                                   # address -> last state logged ("unreadable", "would", "failed")
    while True:
        time.sleep(1)
        now = time.monotonic()
        with lock:
            due = flags_at is not None and now >= flags_at
            if due:
                flags_at = None
        if hci_idx is None or not (due or now - last >= FLAGS_PERIOD):
            continue
        last = now
        try:
            powered, _n, devs = bluez_state()
        except Exception:
            continue                             # BlueZ not running (e.g. restarting): next time
        if not powered:
            continue
        for a, (_conn, _sync, atype) in sorted(devs.items()):
            t = LE_TYPE.get(atype)
            if t is None:
                continue
            out = btmgmt("get-flags", "-t", t, a)
            if out is None:
                log("btmgmt not found (package bluez): device flags not checked")
                return
            m = re.search(r"Supported Flags:\s*0x([0-9a-fA-F]+)\s+Current Flags:\s*0x([0-9a-fA-F]+)", out)
            if not m:
                if noted.get(a) != "unreadable":
                    noted[a] = "unreadable"
                    last_line = (out.strip().splitlines() or ["no output"])[-1]
                    log("%s: cannot read its device flags (btmgmt get-flags: %s)" % (lbl(a), last_line))
                continue
            sup, cur = int(m.group(1), 16), int(m.group(2), 16)
            if not sup & FLAG_ADDRESS_RESOLUTION or cur & FLAG_ADDRESS_RESOLUTION:
                noted.pop(a, None)
                continue
            want = cur | (sup & (FLAG_DEVICE_PRIVACY | FLAG_ADDRESS_RESOLUTION))
            why = ("device flags 0x%02x, without Address Resolution (bluetoothd could not add it to the kernel, "
                   "e.g. it started with the adapter off): if it advertises with a private address, the "
                   "controller filters it out and it does not reconnect by itself" % cur)
            if args.no_apply:
                if noted.get(a) != "would":
                    noted[a] = "would"
                    log("%s: %s; would set 0x%02x [--no-apply]" % (lbl(a), why, want))
                continue
            btmgmt("set-flags", "-f", "0x%x" % want, "-t", t, a)
            m = re.search(r"Current Flags:\s*0x([0-9a-fA-F]+)", btmgmt("get-flags", "-t", t, a) or "")
            done = m is not None and int(m.group(1), 16) & FLAG_ADDRESS_RESOLUTION
            if done or noted.get(a) != "failed":
                log("%s: %s; set 0x%02x -> %s" % (lbl(a), why, want,
                    "done" if done else "FAILED (now %s)" % ("0x" + m.group(1) if m else "unreadable")))
            if done:
                noted.pop(a, None)
            else:
                noted[a] = "failed"


def kernel_summary(a, ep, now):
    """What the kernel did about a missing device since its episode started."""
    with lock:
        sv, st = scan_on
        cs, state = create_since, kernel_links.get(a)
        ca = n_creates[a] - ep["c_a"]; call = n_create_all - ep["c_all"]; fails = n_fail_all - ep["f_all"]
    s = ("LE scan %s for %s" % ("on" if sv else "off", dur(now - st)) if sv is not None
         else "LE scan state not seen yet")
    s += "; connection attempts: %d to it, %d to other addresses, %d failed" % (ca, call - ca, fails)
    if cs is not None:
        s += "; one pending for %.0f s" % (now - cs)
    if state is not None:
        s += "; hcitool con: state %d" % state
    return s


def probe_scan(targets):
    """Short active LE scan: which missing devices advertise, and what the audio did meanwhile."""
    global scanning
    with lock:
        found.clear(); scan_tx.clear(); scan_ok.clear(); scanning = True
    t0 = time.monotonic()
    try:
        subprocess.run(["bluetoothctl", "--timeout", str(SCAN_TIME), "scan", "le"], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=SCAN_TIME + 15)
    except Exception:
        pass
    with lock:
        scanning = False
        seen = {a: list(found.get(a, ())) for a in targets}
        audio = ["%s(%d) TX %d OK %d" % (names.get(h, "?"), h, scan_tx[h], scan_ok[h]) for h in sorted(scan_tx)]
    took = time.monotonic() - t0
    if audio:
        log("audio during the %.0f s scan: %s (50/s would be %d)" % (took, ", ".join(audio), round(50 * took)))
    return t0, seen


def observer():
    """--unstick observe: see the header."""
    miss = {}                                # address -> episode of a pair member that does not reconnect
    odd = {}                                 # address -> [kind, since, reported]: BlueZ and kernel disagree
    sync_ids = {}                            # address -> HiSyncId (kept while BlueZ does not show it)
    last_scan = -1e9; create_logged = None; noscan_logged = False; last_err = None
    while True:
        time.sleep(2)
        try:
            if hci_idx is None:
                continue
            try:
                powered, n_adapters, devs = bluez_state()
            except Exception:
                powered, n_adapters, devs = False, 0, {}       # BlueZ not running (e.g. restarting)
            now = time.monotonic()
            with lock:
                links = {a for a, s in kernel_links.items() if s == 1}
                starts = [stream_start[h] for h in stream_start if h in last_tx and now - last_tx[h] < IDLE_GAP]
                cs, ca = create_since, create_addr
            if cs is not None and now - cs >= CREATE_LONG and create_logged != cs:
                create_logged = cs
                log("LE connection attempt to %s pending for %.0f s, no completion" % (ca or "?", now - cs))
            if not powered:
                for a, ep in miss.items():
                    if ep["logged"]:
                        log("%s: adapter off or BlueZ restarting after %s missing, no longer watching"
                            % (lbl(a), dur(now - ep["since"])))
                miss.clear(); odd.clear()
                continue
            for a, (_conn, sync, _t) in devs.items():
                if sync:
                    sync_ids[a] = sync

            # BlueZ and the kernel disagree about a link
            for a, (conn, _sync, _t) in devs.items():
                kind = "A" if conn and a not in links else "K" if a in links and not conn else None
                o = odd.get(a)
                if kind is None:
                    if o and o[2]:
                        log("%s: BlueZ and the kernel agree again after %s" % (lbl(a), dur(now - o[1])))
                    odd.pop(a, None)
                elif o is None or o[0] != kind:
                    odd[a] = [kind, now, False]
                elif not o[2] and now - o[1] >= A_GRACE:
                    o[2] = True
                    if kind == "A":
                        log("%s: BlueZ reports it connected but the kernel has no link, for %.0f s (stuck): "
                            "would power-cycle the adapter [observe only]" % (lbl(a), now - o[1]))
                    else:
                        log("%s: the kernel has a link but BlueZ reports it disconnected, for %.0f s"
                            % (lbl(a), now - o[1]))

            # a member of a pair that does not reconnect
            for a in list(miss):
                if a not in devs or a in links:
                    ep = miss.pop(a)
                    if ep["logged"] and a in links:
                        after = ""
                        if ep["scans"] and now - ep["scan_t"] < SCAN_TIME + SCAN_WAIT + 10:
                            after = ", %.0f s after the last scan started" % (now - ep["scan_t"])
                        log("%s: connected again after %s missing (%d scans, seen in %d)%s"
                            % (lbl(a), dur(now - ep["since"]), ep["scans"], ep["seen"], after))
            due = []
            for a, (conn, _sync, _t) in devs.items():
                if a in links or conn:
                    continue
                mates = [b for b in devs if b != a and b in links
                         and not (a in sync_ids and b in sync_ids and sync_ids[a] != sync_ids[b])]
                ep = miss.get(a)
                if ep is None:
                    if not mates:
                        continue
                    with lock:
                        miss[a] = ep = {"since": now, "logged": False, "scans": 0, "seen": 0, "scan_t": -1e9,
                                        "periodic": 0, "verdict": None,
                                        "c_a": n_creates[a], "c_all": n_create_all, "f_all": n_fail_all}
                if now - ep["since"] < MISSING_GRACE or not mates:
                    continue
                if not ep["logged"]:
                    ep["logged"] = True
                    log("%s: not connected for %s while %s is; %s" % (lbl(a), dur(now - ep["since"]),
                        " and ".join(lbl(b) for b in mates), kernel_summary(a, ep, now)))
                if ep["verdict"] is not None and now >= ep["verdict"]:
                    ep["verdict"] = None
                    log("%s: seen in the scan but still not connected %.0f s later: would power-cycle the adapter "
                        "now, then restart bluetooth.service if still missing 30 s after that [observe only]; %s"
                        % (lbl(a), SCAN_WAIT, kernel_summary(a, ep, now)))
                if ep["verdict"] is not None:
                    continue
                if ep["scans"] == 0:
                    due.append((a, "first check"))
                elif any(t > ep["scan_t"] and now - t >= SCAN_STREAM_DELAY for t in starts):
                    due.append((a, "audio stream started"))
                elif now - ep["scan_t"] >= SCAN_REPEAT and ep["periodic"] < SCAN_PERIODIC:
                    due.append((a, "periodic"))
            if not due or now - last_scan < SCAN_GAP:
                continue
            if args.no_apply or n_adapters != 1:
                if not noscan_logged:
                    noscan_logged = True
                    log("no scan for missing devices: %s" % ("--no-apply" if args.no_apply else
                        "more than one adapter (bluetoothctl scans on its default one)"))
                continue
            t0, seen = probe_scan([a for a, _why in due])
            last_scan = time.monotonic()
            with lock:
                links = {a for a, s in kernel_links.items() if s == 1}
            for a, why in due:
                ep = miss[a]
                ep["scans"] += 1; ep["scan_t"] = t0
                if why == "periodic":
                    ep["periodic"] += 1
                rssi = seen[a]
                if rssi:
                    ep["seen"] += 1
                    log("%s: scan (%s): seen, %d reports, RSSI %d to %d dBm" % (lbl(a), why, len(rssi), min(rssi), max(rssi)))
                    if a not in links:
                        ep["verdict"] = time.monotonic() + SCAN_WAIT
                else:
                    log("%s: scan (%s): not seen (switched off, out of range or connected elsewhere): nothing to do"
                        % (lbl(a), why))
        except Exception as e:                   # keep watching; log each new error once
            if repr(e) != last_err:
                last_err = repr(e)
                log("stuck-reconnection observer: %r" % e)


def handle_event(d):
    global create_since, conn_activity, upd_cmd_h, n_fail_all
    code = d[0]
    if code == 0x13 and len(d) >= 3:                        # Number of Completed Packets
        for i in range(d[2]):
            h, c = struct.unpack("<HH", d[3 + 4 * i:7 + 4 * i])
            ok[h & 0x0fff] += c; acl_done[h & 0x0fff] += c
            if scanning:
                scan_ok[h & 0x0fff] += c
    elif code == 0x05 and len(d) >= 6:                      # Disconnection Complete
        h = struct.unpack("<H", d[3:5])[0] & 0x0fff
        log("%s(%d): disconnected, reason 0x%02x (%s)"
            % (names.get(h, "?"), h, d[5], DISC_REASONS.get(d[5], "see Bluetooth Core spec, Vol 1 Part F")))
        params.pop(h, None); last_tx.pop(h, None); stream_start.pop(h, None); applied.discard(h)
        waiting.discard(h); pending.pop(h, None); last_seq.pop(h, None)
        ours_now.discard(h); pre_due.pop(h, None); pre_hist.pop(h, None); sup_tries.pop(h, None)
        # the handle can be reused by the next connection: forget this link
        last_cmd.pop(h, None); asha.discard(h); others.discard(h)
        coc.pop(h, None); conn_time.pop(h, None); starve.pop(h, None); acl_out.pop(h, None); acl_done.pop(h, None)
        for k in [k for k in coc_req if k[0] == h]:
            del coc_req[k]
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
            if d[3] != 0:
                n_fail_all += 1
            if d[3] == 0:
                h = struct.unpack("<H", d[4:6])[0] & 0x0fff
                o = 14 if sub == 0x01 else 26
                conn_time[h] = time.monotonic(); coc.pop(h, None)
                acl_out.pop(h, None); acl_done.pop(h, None)      # packet counts start with the link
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
for fn in ((refresh_names, applier, watchdog) + (() if args.quiet else (printer,))
           + ((observer,) if args.unstick else ()) + (() if args.no_flags else (flags_keeper,))):
    threading.Thread(target=fn, daemon=True).start()
log("started: %s%s" % ("monitor only" if args.no_apply else
    "applying %.2f ms, latency %d, timeout %d ms, CE %.2f ms at stream start (fallback %.1f s)"
    % (args.interval, args.latency, args.timeout, args.ce, args.delay),
    "; watching for stuck reconnections (observe only)" if args.unstick else "")
    + ("; keeping Address Resolution on paired ASHA devices" if not args.no_flags and not args.no_apply else "")
    + ("; reconnecting devices short of LE credits" if not args.no_credit_fix and not args.no_apply else ""))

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
                    acl_out[h] += 1                               # every HCI packet: completions count them
                    c = coc.get(h)
                    if c is not None and pb != 1 and cid == c[0]:
                        c[1] -= 1                                 # a K-frame spends one LE credit
                    if pb != 1 and cid == 0x0005 and len(d) >= 14:
                        if d[8] == 0x14:                          # LE Credit Based Connection Request
                            coc_req[(h, d[9])] = now
                        elif d[8] == 0x06 and c is not None \
                                and struct.unpack("<H", d[12:14])[0] == c[0]:
                            coc.pop(h, None)                      # we close the audio channel
                    if pb != 1 and cid >= 0x40 and ilen >= 100:
                        tx[h] += 1; rate_cnt[h] += 1
                        if scanning:
                            scan_tx[h] += 1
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
                        o = 6 if opc == 0x2043 else 9             # Peer_Address
                        if len(d) >= o + 6:
                            create_addr = fmt_addr(d[o:o + 6])
                            n_creates[create_addr] += 1; n_create_all += 1
                    elif opc == 0x200b and len(d) >= 4:           # LE Set Scan Parameters: LE_Scan_Type
                        scan_active_cfg = d[3] == 0x01
                    elif opc == 0x2041 and len(d) >= 7:           # LE Set Extended Scan Parameters: first PHY's type
                        scan_active_cfg = d[6] == 0x01
                    elif opc in (0x200c, 0x2042) and len(d) >= 4:  # LE Set (Extended) Scan Enable
                        scan_on = (d[3], now)
                        if d[3] and scan_active_cfg:
                            active_scan = True
                        elif active_scan:
                            active_scan = False; active_scan_end = now
                    elif opc == 0x0c03:                           # HCI Reset: the channel map is lost
                        create_since = None
                        if CHMAP is not None and not args.no_apply:
                            chmap_due = True; chmap_at = now + RESET_SETTLE
                        if active_scan:
                            active_scan = False; active_scan_end = now
                        coc.clear(); coc_req.clear()
                        flags_at = now + FLAGS_SETTLE             # adapter powered on: check the device flags
                elif op == 5 and len(d) >= 16:                    # ACL RX: credits
                    h = struct.unpack("<H", d[0:2])[0] & 0x0fff
                    cid = struct.unpack("<H", d[6:8])[0]
                    c = coc.get(h)
                    if cid == 0x0005 and d[8] == 0x16:
                        n = struct.unpack("<H", d[14:16])[0]
                        cr[h] += n
                        if c is not None and struct.unpack("<H", d[12:14])[0] == c[0]:
                            c[1] += n; c[2] = max(c[2], c[1])
                    elif cid == 0x0005 and d[8] == 0x15 and len(d) >= 22 \
                            and coc_req.pop((h, d[9]), None) is not None:
                        # LE Credit Based Connection Response: Destination CID, MTU, MPS, credits, result
                        dcid, _mtu, _mps, credits, result = struct.unpack("<HHHHH", d[12:22])
                        if result == 0:
                            coc[h] = [dcid, credits, credits]
                    elif cid == 0x0005 and d[8] == 0x06 and c is not None \
                            and struct.unpack("<H", d[14:16])[0] == c[0]:
                        coc.pop(h, None)                          # the device closes the audio channel
                elif op == 17 and scanning and len(d) >= 14 \
                        and struct.unpack("<H", d[4:6])[0] == 0x0012:
                    # MGMT Device Found (cookie, event code, address, type, RSSI...):
                    # the identity address once the kernel resolved the device's RPA
                    found[fmt_addr(d[6:12])].append(struct.unpack("b", d[13:14])[0])
except (KeyboardInterrupt, EOFError):
    pass
finally:
    p.terminate()
    try:
        os.unlink(fifo); os.rmdir(tmpdir)
    except OSError:
        pass
