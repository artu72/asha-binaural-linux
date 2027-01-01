# asha-binaural-linux

Binaural ASHA streaming on Linux.

Stream audio from a Linux PC **directly** to a pair of hearing devices —
cochlear implant sound processors or hearing aids — using Google's ASHA
protocol (Audio Streaming for Hearing Aids), with no streamer, dongle or phone
in between.

Linux already has ASHA support (BlueZ + PipeWire). With **one** device it works
well once a few PipeWire fixes are in place. With **two** devices (left + right)
it did not work in practice: one side received only half of the audio packets,
a side could stall for good, and even when both sides received everything, left
and right drifted out of sync. This repository documents why, and provides the
fixes (three kernel patches, seven PipeWire patches) and a small helper service that
make binaural streaming work.

> **Status: experimental.** Tested on one setup (see below), by a bilateral
> cochlear implant user, with listening tests and Bluetooth captures. Reports
> from other devices and adapters are very welcome — see
> [Reporting results](#reporting-results).

> **Testers wanted.** If you use a hearing device that supports direct
> streaming from Android (ASHA) and are comfortable with the Linux command line,
> your results would help get these fixes upstream, especially with devices and
> adapters other than ours: two Nucleus 8, Kanso 2, other brands, a single device,
> other Bluetooth adapters. Start with `asha-check.py` (below), then see
> [Reporting results](#reporting-results).

> **Safety:** everything here runs on the PC side only (kernel, BlueZ settings,
> PipeWire). The hearing devices are never modified: they receive audio exactly
> as they would from an Android phone, over standard Bluetooth Low Energy and
> the published ASHA specification. The worst case is that audio from the PC
> does not work.

> **AI disclosure:** this project was developed with the help of an AI
> assistant (Claude, by Anthropic), which helped analyse the captures and write
> the scripts, patches and documentation. Every change was tested on real
> devices (Nucleus 7 + Nucleus 8), by listening and with Bluetooth captures,
> before being published. The patches sent upstream went through the
> maintainers' normal review. Commits carry a `Co-Authored-By: Claude` trailer.

---

## Tested setup

| Component | Version / model |
|---|---|
| Devices | Cochlear Nucleus 7 (left) + Cochlear Nucleus 8 (right), same HiSyncId |
| OS | Fedora 45, kernel 7.3.11, Secure Boot enabled. We have used every 7.3 update from 7.3.6 to 7.3.11, rebuilding the module each time: the patches applied unchanged (only line offsets) and we have seen no regressions so far |
| Kernel Bluetooth | `bluetooth.ko` rebuilt with the three patches in `patches/` (signed for Secure Boot); the third, mainline commit [a2de9855e7e0](https://git.kernel.org/torvalds/c/a2de9855e7e084af700dfe0bd21e2d265ab7d014) (the fix for stuck reconnections, see Upstream status), since 31 Dec 2026 |
| BlueZ | 5.88, `Experimental = true`. The results below were measured with the unmodified Fedora package. Since 10 Dec 2026 we run it with our crash fix (see Upstream status), which does not touch streaming, and since 12 Dec with the ASHA code of BlueZ master backported, to test cochcoder's RFC. Neither is required |
| PipeWire | 1.6.12 + the seven patches in `patches/` (backport, ASHA code of master, MR !3234, MR !3249, MR !3254, hardware volume, MR !3281) |
| Bluetooth adapter | Intel AX210 (PCIe/M.2, USB `8087:0032`) |

Result: both sides at the full 50 packets/s, no stalls, both sides start
together, left/right audio offset within ±0.5 ms (measured on the captured audio
with `tools/asha-lrsync.py`), quick recovery after the radio fades caused by
turning the head. What remains are short glitches during real radio fades.

## Which devices use ASHA?

ASHA is used by many hearing aids and cochlear implant processors that support
direct streaming from Android, for example Cochlear (Nucleus 7, Kanso 2,
Nucleus 8), MED-EL (SONNET series via AudioStream), Oticon and Philips
(Demant), ReSound (GN), Starkey and Signia. Devices from the Sonova group
(Phonak, Unitron) use Bluetooth Classic instead and already work on Linux as
ordinary Bluetooth headsets.

Bimodal users (an implant on one side and a hearing aid on the other, both
ASHA) are exactly the "two devices" case this project is about. One caveat:
PipeWire joins two devices into one synchronized output only if they report
the same HiSyncId. A tester's Nucleus 8 + ReSound pair reported different
ones, so the two show up as separate outputs, not kept in sync. Whether this
holds for every bimodal pair is not known yet.

## Bluetooth adapter: this matters

ASHA sends a 161-byte audio packet every 20 ms per device. The adapter must be
able to carry that over LE.

| Adapter | LE ACL buffer | USB ID | Result | Notes |
|---|---|---|---|---|
| Intel AX200 | 251 × 3 | `8087:0029` | **Suitable** (`asha-check.py`) | Tester report (Nobara); not tried with devices. 3 LE buffers, like the AX201 |
| Intel AX201 | 251 × 3 | `8087:0026` | **Suitable** (`asha-check.py`) | Tester report (Intel NUC10i7FNH); not tried with devices. It has 3 LE buffers, the AX210 has 6 |
| Intel AX210 | 251 × 6 | `8087:0032` | **Works** | Our setup, Nucleus 7 + Nucleus 8 (see [Tested setup](#tested-setup)) |
| Intel AX211 | 251 × ? | `8087:0033` | **Suitable** (`asha-check.py`) | Tester report (Ubuntu 26.04): one Nucleus 7 plays, then breaks up after about 30 s because that kernel lacks the identifier-0 fix ([section 2](#2-the-kernel-drops-le-credits-with-identifier-0-stalls)), not because of the adapter. Not tried yet with the fix |
| Intel Wireless-AC (Bluetooth 4.2) | 27 × 7 | `8087:0a2a` | **Unsuitable** (`asha-check.py`) | Two tester reports; no Data Length Extension. Not tried with devices |
| Intel Wireless-AC 9560 | ? | `8087:0aaa` | **Unreliable** | Older notebook: drops the link when connection parameters are updated while the device uses peripheral latency |
| MediaTek MT7921K (AMD RZ608) | 251 × 32 | `0e8d:0608` | **Works, unstable with two devices** | Tester report: two Oticon More 1, Fedora 45 with our kernel and PipeWire patches. Each device alone is stable; both reach 50 packets/s each, best when the second connects after the first is already streaming, but one side often falls to ~20 packets/s, links drop and reconnecting is unreliable. No explicit LE Set Data Length request needed (251 bytes negotiated) |
| Realtek RTL8822CE | 135 × 8 | `0bda:c123` | **Untested** (`asha-check.py`: usable with caveats) | Tester report (ThinkPad E14 Gen 3 AMD). Each packet is split into 2 fragments, a case nobody has tried with devices yet |
| Realtek RTL8852BE | 251 × 8 | `0489:e123` | **Suitable** (`asha-check.py`) | Tester report (ASUS Vivobook 16); not tried with devices. Not the same chip as the RTL8852BE-VT below, which has a problem with two devices; whether this one has it too is not known |
| Realtek RTL8852BE-VT | 251 × 8 | `0bda:b86a` | **One device works, two do not** | Tester report (HP Laptop 14): kernel with the identifier-0 patch, CE length set from user space, the tester's own streaming tool instead of PipeWire. One device streamed for 449 s without losing a packet; with two devices (Nucleus 8 + ReSound) the controller serves each 20 ms link only every other connection event (two packets every 40 ms), whatever the CE length, and the implant side breaks up. `asha-check.py` says "suitable" |
| TP-Link UB500 (Realtek RTL8761BU) | 27 × 8 | `2357:0604` | **With a pending kernel patch** | Patch [v6](https://lore.kernel.org/linux-bluetooth/20261220002447.835582-1-cochcoder@proton.me/) by Kyle Pepper: LE MTU raised to 251 on firmware 0xdfc6d922 and 0x09a98a6b. One Nucleus 7 **clean**; Nucleus 7 + Nucleus 8 **work with dropouts** (about 3% and 10% of the packets lost); the author reports clean audio with two Nucleus 8. Reading the buffer size (e.g. with `asha-check.py`) undoes the patch until the adapter is powered off and on. Without the patch: no audio (each packet is split into 7 fragments) |

The LE ACL buffer is bytes per packet × number of packets, the `LE ACL buffer:`
line printed by `asha-check.py` (`?`: not reported). An ASHA packet takes 167
bytes, so with a smaller buffer it is split into fragments. Every adapter that
reported its features has Data Length Extension and 2M PHY, except the Intel
Wireless-AC (Bluetooth 4.2), which has neither. The chip names come from the
kernel's btusb table where the report did not give them.

The USB ID is the `ID:` line printed by `asha-check.py` (also shown by `lsusb`);
the Bluetooth part of an M.2 or PCIe Wi-Fi card is a USB device too.

**Start here:** check your adapter before anything else (no devices needed).
The script works on its own, so there is no need to clone the repository, and
it needs nothing but Python (it talks to the adapter through Python's
Bluetooth socket; only if your Python lacks Bluetooth support does it fall
back to `hcitool`):

```bash
wget https://raw.githubusercontent.com/artu72/asha-binaural-linux/main/asha-check.py
sudo python3 asha-check.py          # or: asha-check.py hci1 for a second adapter
```

It only sends read commands and changes nothing on the adapter. It reads the
LE buffer size, Data Length Extension and 2M PHY support and prints a verdict.
Run it with nothing connected to that adapter (hearing devices or headphones
switched off): when the buffer sizes are read, the kernel resets its count of
free controller buffers, which can disturb audio that is playing. The script
stops if a device is connected; if only a mouse or keyboard is connected and
nothing is playing, add `--force`.

**Only Windows on that PC?** Boot it from a Linux live USB stick (for example
Ubuntu, "Try Ubuntu"), connect to the internet and run the same two commands.
Nothing is installed on the PC, and the result is valid for the adapter under
Windows too: it is the same hardware.

Example on real hardware:

```
Adapter hci1
  ID:                 usb 2357:0604
  Manufacturer:       Realtek (93)
  LE ACL buffer:      27 bytes x 8 packets
Verdict: NOT SUITABLE
  - LE buffer of 27 bytes: each ASHA packet (167 bytes) is split in 7 fragments.
```

An LE buffer of 251 bytes is good; 27 is not. Between 84 and 166 bytes each
packet is split into 2 fragments: not tested with devices yet, so the script
says "usable with caveats". The script also shows whether
the controller supports LE Audio (CIS Central) and Auracast (Isochronous
Broadcaster, Synchronized Receiver); those lines are not part of the verdict.

**You can help without hearing devices:** paste the output of `asha-check.py`
in [issue #1](https://github.com/artu72/asha-binaural-linux/issues/1), with the laptop model or the
name of the card or dongle. The adapter table above grows from these reports.

---

## What was wrong, and what fixes it

### 1. PipeWire 1.6.x lacks upstream ASHA fixes (single device)

With PipeWire 1.6.12 a single device played for ~90 s, then became distorted
and finally silent. Upstream PipeWire (master) already contains fixes that pace
ASHA packets from the controller's completion feedback and hold the sequence
number while the socket is busy. `patches/pipewire-1.6.12-asha-backport.patch`
backports them to 1.6.12.

### 2. The kernel drops LE credits with identifier 0 (stalls)

ASHA audio flows over an LE credit-based L2CAP channel: the device returns
credits with *LE Flow Control Credit* signalling packets. The Cochlear
processors increment the signalling identifier of these packets and, after
`0xff`, wrap to `0x00`. Identifier 0 is not valid, and `l2cap_le_sig_channel()`
(`net/bluetooth/l2cap_core.c`) silently drops any LE signalling command with
identifier 0. So once every 256 credit packets (about every 10 s) two credits
are lost. With fewer credits the PC sends in pairs and the sides drift apart;
when the credits reach 0 the channel is suspended for good and `send()` returns
`EAGAIN` forever: the stream stalls.

Evidence: in a capture, every credit packet the kernel did not apply had
identifier `0x00` (17 of 17 on one side, 19 of 19 on the other); with the patch,
the credits applied by the kernel (traced with `tools/asha-l2cap-trace.bt`)
equal the credit packets received, identifier-0 ones included (e.g. 8049/8049
and 8063/8063 in a 5-minute test), and there are no stalls.

`patches/linux-7.3-l2cap-le-credits-ident0.patch` accepts identifier 0 for
*LE Flow Control Credit* only, which has no response and does not need the
identifier. It is in mainline as
[215f422f72f0](https://git.kernel.org/torvalds/c/215f422f72f00342ff8c2339553d13f6ae189078)
(merged on 22 Dec 2026, so it will be in Linux 7.5; it has a `Fixes:` tag,
so it is a candidate for the stable kernels too);
the file in this repository is the same change rebased on Linux 7.3.

### 3. Overlapping connection events (two devices)

ASHA requires a 20 ms connection interval (the device derives its audio timing
from the link-layer timing, and one audio frame must match one interval — we
verified that a 10 ms interval makes the device consume audio ~3% too fast).

With two links at the same 20 ms interval, the controller may schedule their
connection events on top of each other and then serve one of them only every
other event: that side gets ~25 packets/s instead of 50.

The kernel sends `LE Connection Update` with **Minimum/Maximum CE Length = 0**,
i.e. it gives the controller no hint of how long each event needs. Re-issuing
the update with a CE length of 3.75 ms (`0x0006`) makes the controller place the
two links apart: both sides then run at 50 packets/s. This was reproducible on
every attempt, while the same update with CE length 0 left one side at
~25 packets/s.

Two ways to get there:

* **`patches/linux-7.3-le-conn-update-ce-len.patch`** adds a module parameter,
  `bluetooth.le_conn_ce_len` (units of 0.625 ms, default 0 = unchanged
  behaviour), used for every LE Connection Update the kernel sends (the one
  BlueZ requests at stream start and the ones the devices request). With
  `le_conn_ce_len=6` the update at stream start already has the right CE
  length. Without it, the update with CE length 0 at every stream start made one
  side run at half rate, with ~200 ms of extra delay, for 0.6–2 s until the
  corrected update took effect.
* **`asha-auto.py`** (below) re-issues the update from user space with a raw HCI
  command right after BlueZ's. It works with an unpatched kernel, apart from
  that short transient at stream start; with the patched kernel it sees that
  the update already has the CE length and does nothing.

### 4. Left/right synchronisation (PipeWire)

The two devices of a pair play left and right in sync using the ASHA sequence
number: packets with the same sequence number must carry the same audio on both
sides. In our listening tests an offset of 3 packets (60 ms) was clearly out of
sync, and an offset of 5–7 ms was sometimes heard as a slight echo.

PipeWire master now derives the sequence number of each packet from the
position of its audio in the graph (by cochcoder,
[MR !3213](https://gitlab.freedesktop.org/pipewire/pipewire/-/merge_requests/3213)):
both sides give the same audio the same number by construction.
`patches/pipewire-1.6.12-asha-upstream-ae08e4b.patch` brings the ASHA code of
master (up to commit ae08e4b) to 1.6.12, on top of the backport.

With a Nucleus 7 + Nucleus 8 pair, master still had two problems. Both are fixed
by `patches/pipewire-1.6.12-asha-set-sync.patch`, which contains the two commits of
[MR !3234](https://gitlab.freedesktop.org/pipewire/pipewire/-/merge_requests/3234),
merged into master on 11 Dec 2026
([9c2bc7f](https://gitlab.freedesktop.org/pipewire/pipewire/-/commit/9c2bc7fba28676a1d22299699641d6820858e52e),
[75c0495](https://gitlab.freedesktop.org/pipewire/pipewire/-/commit/75c0495c30e684c4a702a1c39a8a59fd0c6cc0e3)):

* **Start:** when the two transports start in different graph cycles, the
  side that joins second waited until the position reached a multiple of 256
  packets, so that its first packet carried sequence number 0. One ear stayed
  silent for up to 5.12 s at a stream start (5 of 8 starts in our tests). Now
  the joining side starts at once, with the sequence number of the current
  position (Nucleus 7 and 8 accept a first sequence number other than 0).
* **Drift:** each side corrected its rate from the completion timing of its
  own link, and the sequence number counts the output of that side's
  resampler. So the two sides' labels drifted apart, up to +14 ms in 3 minutes,
  heard as echo. Now the two sides share one rate correction.

In a blind A/B test against master (four 4-minute runs, Nucleus 7 + 8, AX210),
both sides always started together with the MR. With master the second side
was 5.1 s late in 3 of 4 starts. The left/right offset stayed within ±0.4 ms
with the MR; with master it drifted to about 5 ms.

One more offset was left, in the first stream after the devices reconnect.
When both sides start in the same graph cycle, the joining side's first buffer
could miss its alignment to the packet grid. Its packets then carried audio
18.25 ms later than the other side's packets with the same sequence number,
for the whole stream, and the two sides sounded out of step. With the adapter
power-cycled before each stream this hit 6 of 20 streams.
`patches/pipewire-1.6.12-asha-first-align.patch`
([MR !3281](https://gitlab.freedesktop.org/pipewire/pipewire/-/merge_requests/3281),
merged into master on 21 Dec 2026 as
[fcc1708de](https://gitlab.freedesktop.org/pipewire/pipewire/-/commit/fcc1708de))
forces that alignment once per start: 0 of 33 streams were offset with it.

`patches/pipewire-1.6.12-asha-set-sync-trim.patch` (optional, a third commit
that is not in the MR) also trims a remaining offset by adjusting the two
resamplers. In all our tests the shared rate correction kept the offset below
0.5 ms and the trim never engaged.

`patches/legacy/pipewire-1.6.12-asha-seq-sync-v10.patch` is our earlier
approach, for the 1.6.12 backport alone: it compared and renumbered the two
sides' sequence numbers, padding or dropping audio. It worked (±3 ms), but the
approach above replaces it.

When one side disconnects, the other one used to stall after a few seconds if
the lost side was the set leader, and both stayed silent even after it came
back. `patches/pipewire-1.6.12-asha-leader-loss.patch` (cochcoder's
[MR !3254](https://gitlab.freedesktop.org/pipewire/pipewire/-/merge_requests/3254),
merged into master on 12 Dec 2026 as
[b253443](https://gitlab.freedesktop.org/pipewire/pipewire/-/commit/b25344354)
and [7a6955a](https://gitlab.freedesktop.org/pipewire/pipewire/-/commit/7a6955a25))
keeps the surviving side running, and the returning side rejoins on the same
timeline. In our tests, losing the follower was seamless. Losing the leader
still left a gap of about 2.4 s on the other side, and after the rejoin the two
sides could sound out of step even though their packets were aligned.

In `journalctl --user -u wireplumber`, "ASHA staged packet expired" means a
packet was dropped after a radio fade. With
`WIREPLUMBER_DEBUG=spa.bluez5.sink.media:3` (info) the log also shows
"ASHA … joined the running set at seqnum N". Avoid debug level 4 during tests:
it logs so much that it changes the timing.

### 5. Reported latency (lip sync)

Players use the latency reported by the audio sink to keep audio and video in
sync. For an ASHA node it should be one connection interval (20 ms) plus the
device's *RenderDelay*, the time from receiving a frame to playing it, which
BlueZ exposes as the `Delay` property of the transport. PipeWire never read
that property for ASHA transports and used a 125 ms default instead. With
Nucleus 7 and 8 (RenderDelay 100 ms) every ASHA node reported 145 ms instead of
120 ms, so players moved the audio 25 ms too early. That is below what is
usually noticed, but devices with a different RenderDelay can be further off.

`patches/pipewire-1.6.12-asha-render-delay.patch`
([MR !3249](https://gitlab.freedesktop.org/pipewire/pipewire/-/merge_requests/3249),
merged into master on 11 Dec 2026 as
[ad6efbe](https://gitlab.freedesktop.org/pipewire/pipewire/-/commit/ad6efbe2525c327ec6bfa277cd7c40641d96971e))
reads `Delay` when the transport appears.

Check with
`pw-dump | grep '"minNs"' | sort | uniq -c` while the devices are connected: the
ASHA nodes should report 20 ms plus the RenderDelay, in nanoseconds
(120000000 for a RenderDelay of 100 ms; 145000000 without the patch). To see the
RenderDelay, look at the `Delay`
of the transport (in 1/10 ms), e.g. `busctl --system introspect org.bluez
/org/bluez/hci0/dev_<address>/asha/fd0 org.bluez.MediaTransport1` (the `fd`
number varies).

### 6. Volume

In PipeWire 1.6.12 the desktop volume of an ASHA sink only scales the audio in
software: the devices' own ASHA Volume stays at its maximum (127). WirePlumber
also saves no volume for ASHA, because the ASHA device has no output route, so
every reconnection starts at 100%.

`patches/pipewire-1.6.12-asha-hw-volume.patch` backports three commits by
cochcoder that are in master (ddafa2f78 hardware volume, 244d368ba output
routes, 3fde1c214 profile index). With them the volume slider sets the ASHA
Volume of both devices (0–127, the same value on both sides, 0 mutes), with no
extra software attenuation, and the volume is restored after a reconnection. In
our use since 12 Dec 2026, moving the slider during playback caused no
glitches.

One limitation: the volume is saved under the card of the set leader (the
device that connected first). Each leader has its own saved value, so after a
change with one side as leader, the old value comes back the next time the
other side connects first.

PipeWire master from 21 Dec 2026 on (commit fcc1708de or later) contains all
the PipeWire changes in sections 4–6; the patches in `patches/` are only needed
for the 1.6.x releases (the optional trim is not upstream).

### 7. Helper service: `asha-auto`

`asha-auto.py` watches the HCI traffic (through `btmon`) and:

* applies the ASHA radio parameters (20 ms, peripheral latency 10, supervision
  timeout 1000 ms, CE length 3.75 ms) at stream start, unless the kernel already
  did (see 3);
* brings the devices back to those parameters while audio is stopped (they ask
  for 30 ms / latency 5), so the next stream starts with them in place. Turn
  this off with `--no-pre` if you use the rebuilt kernel module (see below);
* *rate watchdog*: if one side stays at a steady 22–31 packets/s while the
  other runs at ~50/s, the links' events are colliding: it re-applies the
  parameters to the slow side only. Other rates are radio fades and are left
  alone (an update during a fade can drop the link). It also waits while an
  active LE scan runs (`bluetoothctl scan`, the desktop's Bluetooth settings
  open): the scan keeps the radio busy and slows one side down by itself;
* *device flags* (`--no-flags` disables): when `bluetoothd` starts while the
  adapter is still off, it logs `Failed to add device ... Failed (0x03)` for
  every paired device and never sets their device flags. Without the
  *Address Resolution* flag the kernel does not give the controller the
  device's identity key, so a device that advertises with a private address
  (Nucleus 8) is filtered out and never reconnects by itself, until an active
  scan or `systemctl restart bluetooth` with the adapter on. At start, after
  every adapter power-on and every 5 minutes, the script checks the paired
  ASHA devices (`btmgmt get-flags`) and sets Device Privacy and Address
  Resolution where missing, as `bluetoothd` does when it can: the device
  connects about a second later;
* *credit starvation* (`--no-credit-fix` disables): the devices hand out LE
  credits (8 when the audio channel opens) and return them as they consume
  packets, so the host normally keeps a reserve of 4–8. Once, just after the
  second processor joined, both kept the reserve at 0–2 for 11 minutes: each
  side got ~25 packets/s, half the audio was dropped (noise on one side,
  silence on the other), and only a new audio channel cleared it. The script
  counts the credits of each audio channel it saw open; if, while streaming,
  a side's reserve stays at most 3 with at most 2 packets waiting in the
  controller (so neither the radio nor colliding links) and below 40 packets/s
  for 5 s, it disconnects that device (`btmgmt disconnect`: it stays in the
  kernel's auto-connect list and comes back in 1–2 s). With both sides starved,
  the one that connected last goes first, the other 20 s later if it still
  needs it; at most 4 times in 10 minutes;
* optionally (`--channels`, see below) restricts the controller's channel map;
* logs disconnections with their reason.

It only changes ASHA devices: a connection counts as one if BlueZ lists the ASHA
service (UUID `0xFDF0`) for it, or once audio has been sent on it. Other LE
devices on the same adapter (a mouse, a keyboard) keep the parameters they asked
for (log: "not an ASHA device, its parameters are left alone"). Raw HCI commands
are held back while the kernel is setting up an LE connection.

Most of what `asha-auto` does works around something that is missing upstream,
and becomes unnecessary once that is fixed:

| Function | Compensates for | Unnecessary once |
|---|---|---|
| Update with CE length at stream start | kernel sends the update with CE length 0 (see 3) | the kernel uses a CE length (our module parameter already does; the CE length series on linux-bluetooth) |
| Parameters re-applied while idle (`--no-pre` disables) | devices ask for 30 ms / latency 5 when idle, so every stream starts with an update | already now with the rebuilt kernel module (`le_conn_ce_len`): use `--no-pre`. Without the module: once the update at stream start carries the CE length, or BlueZ sets the ASHA parameters at connection, as Android does |
| Rate watchdog | controller placing the two links on top of each other, also when one side reconnects during a stream | the CE length is used when connections are created, and the running link is re-placed when the other side rejoins |
| Device flags (`--no-flags` disables) | `bluetoothd` not setting the device flags when its Add Device fails at start (adapter still off), and the kernel then filtering a device with a private address out of the passive scan | `bluetoothd` adds the devices again (with their flags) when the adapter powers on, or the kernel does not use the accept list for a device whose key is not in the controller's resolving list (reported on 31 Dec 2026, see Upstream status). BlueZ master already sets the flag on the stored devices (66f54eda3), which should be enough (not tested) |
| Credit starvation (`--no-credit-fix` disables) | devices keeping the host's credit reserve near zero (seen once, both processors at once) | the cause is found (the kernel's credit count was verified correct) |
| Channel map (`--channels`) | crowded 2.4 GHz band | nothing upstream: an optional local setting |
| Stuck reconnection watch (`--unstick observe`, experimental: logs only) | a device that does not come back although it is on and in range, or BlueZ reporting a link the kernel no longer has (see Troubleshooting) | the kernel and BlueZ reconnect reliably (the cmd_sync bug in Upstream status, now fixed in mainline, is one known cause) |
| Monitor, disconnection reasons, `--no-apply` | — | never: diagnostics |

**With the rebuilt kernel module, use `--no-pre`.** The module puts the CE
length in the update at stream start, so the idle re-application no longer
helps. It also does harm: the devices are already at 20 ms, but BlueZ and the
kernel still send the update when the stream starts, and while it completes
one side gets only every other packet. In a blind test, 2 of 3 starts with the
idle re-application lost 13–19 packets in the first second, against 0–1 with
`--no-pre`. In two days of daily use with `--no-pre` (85 stream starts), 81
starts lost at most one packet in the first second. Without the module, keep
the default: we measured the difference only with the module.

### 8. Optional: channel map near busy 2.4 GHz Wi-Fi

The AX210 always used 15 of the 37 BLE data channels and changed the set about
every 2 seconds, avoiding the middle of the band where the Wi-Fi networks were.
Every change is a link-layer procedure that both devices must catch. With
`asha-auto.py --channels 0-6,30-36` the controller is restricted to the two band
edges (2404–2416 and 2466–2478 MHz): the channel map then stayed fixed. This
only helps if your own 2.4 GHz Wi-Fi is off or on channel 6 (the middle);
measure first with `sudo tools/asha-rssi.sh -m` (channels in use, live). It is
off by default and not needed for the fixes above: without it the controller
picks the channels on its own. In any case, keep the Bluetooth adapter and its
antennas away from the Wi-Fi router.

---

## Installation (Fedora)

### 1. Enable experimental features in BlueZ

ASHA support in BlueZ currently requires experimental mode. In
`/etc/bluetooth/main.conf`, section `[General]`:

```ini
Experimental = true
```

then `sudo systemctl restart bluetooth`.

### 2. Build PipeWire with the patches

```bash
sudo dnf install rpm-build rpmdevtools dnf-plugins-core
rpmdev-setuptree
cd ~/rpmbuild/SRPMS && dnf download --source pipewire
rpm -i pipewire-1.6.12-*.src.rpm
cd /path/to/asha-binaural-linux
cp patches/pipewire-1.6.12-asha-backport.patch \
   patches/pipewire-1.6.12-asha-upstream-ae08e4b.patch \
   patches/pipewire-1.6.12-asha-set-sync.patch \
   patches/pipewire-1.6.12-asha-render-delay.patch \
   patches/pipewire-1.6.12-asha-leader-loss.patch \
   patches/pipewire-1.6.12-asha-hw-volume.patch \
   patches/pipewire-1.6.12-asha-first-align.patch ~/rpmbuild/SOURCES/

cd ~/rpmbuild/SPECS
# add the patches after each Source0 line (the spec has two branches)
sed -i '/^Source0:/a Patch9001:      pipewire-1.6.12-asha-backport.patch\nPatch9002:      pipewire-1.6.12-asha-upstream-ae08e4b.patch\nPatch9003:      pipewire-1.6.12-asha-set-sync.patch\nPatch9004:      pipewire-1.6.12-asha-render-delay.patch\nPatch9005:      pipewire-1.6.12-asha-leader-loss.patch\nPatch9006:      pipewire-1.6.12-asha-hw-volume.patch\nPatch9007:      pipewire-1.6.12-asha-first-align.patch' pipewire.spec
# mark the release so the packages are recognisable
sed -i 's/^Release:\(\s*\)%{baserelease}/Release:\1%{baserelease}.99.asha/' pipewire.spec

sudo dnf builddep pipewire.spec
rpmbuild -bb pipewire.spec

# upgrade only the PipeWire packages already installed
sudo dnf upgrade $(for p in $(rpm -qa 'pipewire*' --qf '%{name}\n'); do \
  ls ~/rpmbuild/RPMS/*/${p}-1.6.12-*.99.asha*.rpm 2>/dev/null; done)
systemctl --user restart pipewire pipewire-pulse wireplumber
sudo systemctl restart bluetooth
```

If `dnf` answers "has inferior architecture" and "cannot install both", the
32-bit (i686) PipeWire packages are installed too (Steam and Wine pull them
in), and `dnf` upgrades the two architectures only together. All the ASHA
changes are in the 64-bit Bluetooth plugin, `libspa-bluez5.so` in
`pipewire-libs`, so you can put just that file in place instead:

```bash
mkdir -p ~/asha-plugin && cd ~/asha-plugin
rpm2cpio ~/rpmbuild/RPMS/x86_64/pipewire-libs-1.6.12-*.99.asha*.x86_64.rpm | \
  cpio -idm ./usr/lib64/spa-0.2/bluez5/libspa-bluez5.so
sudo cp usr/lib64/spa-0.2/bluez5/libspa-bluez5.so /usr/lib64/spa-0.2/bluez5/
grep -ac 'joined the running set' /usr/lib64/spa-0.2/bluez5/libspa-bluez5.so  # 1 = patched
systemctl --user restart pipewire pipewire-pulse wireplumber
sudo systemctl restart bluetooth
```

`rpm -q pipewire` then still shows the distribution version (`rpm -V
pipewire-libs` lists the replaced file), any PipeWire update puts the original
back, and so does `sudo dnf reinstall pipewire-libs`.

The optional trim (see 4) goes in the same way, as `Patch9008:` after the
others (it applies on top of the other seven, but we tested it only without the
leader-loss, volume and first-align patches). To go back to the distribution packages: `sudo dnf distro-sync 'pipewire*'`.

Note: a Fedora update of PipeWire replaces the patched packages; rebuild with
the same steps (the patches may need refreshing for a newer version).

### 3. Rebuild the kernel Bluetooth module (recommended)

Only `bluetooth.ko` is rebuilt, from the source of the running kernel; with
Secure Boot it must be signed with a key enrolled in MOK. `tools/bt-module.sh`
signs it with the akmods key (`/etc/pki/akmods/`, created by `akmods` and
enrolled with `mokutil --import`), installs it in `/lib/modules/$(uname -r)/updates/`
and reloads the Bluetooth stack.

```bash
V=$(uname -r); V=${V%.*}                      # e.g. 7.3.11-300.fc45
sudo dnf install kernel-devel-$(uname -r)
mkdir -p ~/kernel-bt && cd ~/kernel-bt
dnf download --source --enablerepo='fedora-source,updates-source' kernel-$V
rpm2cpio kernel-$V.src.rpm | cpio -idm --quiet 'linux-*.tar.xz'
tar xf linux-${V%%-*}.tar.xz linux-${V%%-*}/net/bluetooth
cd linux-${V%%-*}
patch -p1 < /path/to/asha-binaural-linux/patches/linux-7.3-l2cap-le-credits-ident0.patch
patch -p1 < /path/to/asha-binaural-linux/patches/linux-7.3-le-conn-update-ce-len.patch
patch -p1 < /path/to/asha-binaural-linux/patches/linux-7.3-hci-event-unrelated-replies.patch  # until your kernel has a2de9855e7e0
make -C /lib/modules/$(uname -r)/build M=$PWD/net/bluetooth modules -j$(nproc)
```

Fedora does not modify `net/bluetooth`, so the upstream tarball is enough
(check with `grep '^diff --git a/net/bluetooth' patch-*-redhat.patch` in the
source RPM).

The out-of-tree build skips BTF (no `vmlinux` in kernel-devel). BTF is only
needed for `tools/asha-l2cap-trace.bt`; to add it (`sudo dnf install pahole`),
with the flags of the kernel's `scripts/Makefile.btf`:

```bash
B=/usr/src/kernels/$(uname -r)
PAHOLE=pahole PAHOLE_FLAGS="-j$(nproc) --btf_features=encode_force,var,float,enum64,decl_tag,type_tag,optimized_func,consistent_func --btf_features=layout --lang_exclude=rust" \
  RESOLVE_BTFIDS=$B/tools/bpf/resolve_btfids/resolve_btfids RESOLVE_BTFIDS_FLAGS=--distill_base OBJCOPY=objcopy objtree=$B \
  sh $B/scripts/gen-btf.sh --btf_base /sys/kernel/btf/vmlinux net/bluetooth/bluetooth.ko
```

Install, set the CE length and reload (stop audio and `btmon` first):

```bash
echo 'options bluetooth le_conn_ce_len=6' | sudo tee /etc/modprobe.d/asha-bluetooth.conf
systemctl --user stop wireplumber pipewire-pulse pipewire pipewire.socket pipewire-pulse.socket
sudo /path/to/asha-binaural-linux/tools/bt-module.sh install net/bluetooth/bluetooth.ko
sudo /path/to/asha-binaural-linux/tools/bt-module.sh reload
cat /sys/module/bluetooth/parameters/le_conn_ce_len      # 6
systemctl --user start pipewire.socket pipewire-pulse.socket wireplumber
```

`sudo tools/bt-module.sh status` shows which module is installed and loaded,
`rollback` goes back to the distribution module. The rebuilt module is valid for
that kernel only: after a kernel update, rebuild it.

### 4. Install the helper service

`asha-auto.py` needs `btmon`, `btmgmt` (package `bluez`) and `hcitool`
(`sudo dnf install bluez-deprecated`).

```bash
sudo install -m 755 asha-auto.py /usr/local/sbin/asha-auto.py
sudo install -m 644 asha-auto.service /etc/systemd/system/asha-auto.service
sudo systemctl daemon-reload
sudo systemctl enable --now asha-auto.service
journalctl -u asha-auto -f      # watch what it does
```

To add options, use a drop-in. With the rebuilt kernel module (step 3) add
`--no-pre` (see "Helper service" above); `--channels` is optional:

```bash
sudo systemctl edit asha-auto
# [Service]
# ExecStart=
# ExecStart=/usr/bin/python3 /usr/local/sbin/asha-auto.py --quiet --no-pre --channels 0-6,30-36
```

Disable with `sudo systemctl disable --now asha-auto`.

### 5. Pair the devices

Put the devices in pairing mode (see the manufacturer's instructions) and turn
off Bluetooth on your phone, so they do not reconnect to it.

```bash
bluetoothctl
scan on                    # wait until the devices appear
pair  <address>
trust <address>
connect <address>          # repeat for the second device
scan off
```

When both devices of a pair are connected, WirePlumber creates a combined sink
(under *Filters* in `wpctl status`). Make it the default output:

```bash
wpctl status
wpctl set-default <id of bluez_output....>
```

## Usage and diagnostics

Normal use: connect the devices, play audio.

To see what is happening, run the monitor in observe-only mode (the service
keeps doing the work):

```bash
sudo python3 asha-auto.py --no-apply
```

```
21:58:33 left  (2048) 20.00ms L10 TX  50 OK  50 CR  50 | right (2049) 20.00ms L10 TX  50 OK  50 CR  50 | dSEQ +1
```

* `TX` audio packets sent per second, `OK` packets completed by the controller,
  `CR` LE credits returned by the device — all should be ~50.
* `20.00ms L10` current connection interval and peripheral latency.
* `dSEQ` difference between the two sides' sequence numbers. It should stay
  small (|dSEQ| ≤ 2). The two sides send at slightly different moments within
  each 20 ms slot, so perfect alignment can read as 0 or ±1.

Devices are shown by the last digits of their address; give them labels with
`--name ADDR=LABEL` (repeatable), e.g.
`--name AA:BB:CC:DD:EE:01=left --name AA:BB:CC:DD:EE:02=right`.

Other options: `--ce 0` (comparison test without the CE length),
`--no-pre` (do not touch the parameters while audio is stopped), `--timeout MS`,
`--channels LIST`, `--quiet` (events only; used by the service), `--hci N`
(with more than one adapter: the one to follow; default, the first adapter
that is up, as `hcitool` does), `--no-flags` and `--no-credit-fix` (turn off
the two fixes above), `--unstick observe` (experimental: logs when
one device of a pair stays away for a minute while the other is connected,
or when BlueZ and the kernel disagree about a link, and checks with a 10 s
LE scan whether the missing device is advertising; it only reports what a
reset would do and never resets anything).

### Tools

| Tool | Purpose |
|---|---|
| `tools/asha-rssi.sh [-m]` | live RSSI of each LE link (to place the adapter's antennas); `-m` (root) adds the channel map |
| `tools/asha-snoop.py` | offline analysis of a btmon capture: parameter updates with CE length, PHY updates, disconnections, per-second TX/completions/credits and sequence numbers |
| `tools/asha-lrsync.py` | measures the real left/right audio offset in a capture: decodes the G.722 audio of both sides (ffmpeg) and cross-correlates packets with the same sequence number |
| `tools/asha-l2cap-trace.bt` | bpftrace: suspend/resume of the ASHA L2CAP channels with their credits, and `EAGAIN` with the socket state (needs BTF in `bluetooth.ko`) |
| `tools/bt-module.sh` | install/sign, reload, status and rollback of a rebuilt `bluetooth.ko` (or `btusb.ko`, e.g. to test a driver patch) |
| `asha-param.sh` | changes the parameters (or PHY) of one link by hand, e.g. `sudo ./asha-param.sh conn 2048 20 10 1000 3.75` |

A test session that worked well for us: `sudo btmon -w test.btsnoop`, the
monitor above, `sudo tools/asha-rssi.sh -m`, five minutes of speech with a few
head turns, then `tools/asha-snoop.py` and `tools/asha-lrsync.py` on the capture
and `journalctl --user -u wireplumber` for the corrections.

## Troubleshooting

* **`bluetoothctl connect` says "Connection successful" but `hcitool con` shows
  nothing**: BlueZ kept a stale state (e.g. after a device's battery died or
  after restarting PipeWire). Run `sudo systemctl restart bluetooth`.
* **The adapter does not power on** and the kernel logs
  `Opcode 0x0c03 failed: -110` (HCI Reset timeout, firmware stuck):
  `sudo systemctl stop bluetooth; sudo modprobe -r btusb && sudo modprobe btusb;
  sudo systemctl start bluetooth`.
* **A device does not reconnect**: `connect` may need an active scan
  (`scan on` first), and the phone's Bluetooth must be off. If BlueZ shows it
  as connected but `hcitool con` does not, or `hcitool con` shows it stuck in
  `state 5`, reset the adapter: `bluetoothctl power off && bluetoothctl power on`.
  If one device of a pair stays away although it is on and in range (switching
  it off and on does not help) and `journalctl -u bluetooth` shows
  `Failed to add device ... Failed (0x03)` at the start of `bluetoothd`, its
  device flags are missing (see 7: `asha-auto` sets them). By hand:
  `sudo btmgmt --index 0 get-flags -t 1 ADDR` shows `Current Flags: 0x00000000`;
  `sudo btmgmt --index 0 set-flags -f 0x06 -t 1 ADDR` brings the device back
  within a second (`-t 2` for a random address). A short active scan
  (`bluetoothctl --timeout 15 scan le`) or `sudo systemctl restart bluetooth`
  with the adapter on also works.
  Older versions of `asha-auto.py` could cause this by sending a raw HCI
  command while the kernel was connecting the second device (fixed: it now
  waits for the connection setup to finish). It also happens without
  `asha-auto.py`, because of a kernel bug that is fixed in mainline but not
  yet in a released kernel (see Upstream status; the fix is the third patch
  of step 3 in Installation).
* **`asha-auto.py` shows `TX 0` and the link is stable**: the device is
  connected, but no audio is being sent to it (the script only watches, it does
  not play anything). Check that `Experimental = true` is set in
  `/etc/bluetooth/main.conf` (then `sudo systemctl restart bluetooth`):
  `busctl tree org.bluez | grep asha` must print a line ending in `/asha` for
  each connected device. Then select the device as the sound output (desktop
  sound settings or `wpctl set-default`) and play something: `TX` should go to
  about 50.
* **One side at ~25 packets/s**: check that the CE length is applied
  (`le_conn_ce_len`, or `asha-auto` logging "requested ... CE 3.75 ms"). Also
  check for other LE devices on the same adapter (`hcitool con`), see below.
* **Noise on one or both sides with a Bluetooth mouse or keyboard connected**:
  other LE links whose interval is not a multiple of 20 ms collide with the
  ASHA links. In our test a keyboard at 22.5 ms left the two processors at about
  24 and 37 packets/s (50 is the full rate), with or without the CE length; with
  the keyboard moved to 20 or 40 ms both were back at 50, until the keyboard
  asked for its own interval again about 30 s later. Connect the mouse and the
  keyboard through their own USB receiver (e.g. Logitech Bolt), not through the
  Bluetooth adapter used for ASHA.
* **The stream stalls after a while** (one side silent, `send()` busy):
  identifier-0 credits being dropped — see 2.
* **Disconnections**: the service logs every disconnection with its HCI
  reason (`journalctl -u asha-auto | grep disconnected`). `0x08` (connection
  timeout) means the radio link was lost; `0x13` means the device itself closed
  the link. Compare with what happens with your phone before blaming the PC.
* **Low RSSI**: values around −70 dBm are still fine. Turning the head lowers
  the far ear by ~6 dB. Keep the antennas away from the monitor and cables.
* **Do not force 1M PHY on a Nucleus 8**: it negotiates 2M; restricted to 1M it
  stayed connected while idle but dropped the link as soon as audio started.
* **The first stream after connecting stops at once** (both sides disconnect
  with `0x08`; with later streams it works): the Nucleus 8 is still on LE 1M
  when the connection parameters change at stream start. Seen with a MediaTek
  adapter and two Nucleus 8; the AX210 moves the device to 2M by itself about
  1 s after connecting. Workaround: before playing, request 2M on each link,
  `sudo ./asha-param.sh phy <handle> 2m` (handles from `hcitool con`).

## Known limitations and open points

* During real radio fades a side loses packets: short glitches, then the
  alignment recovers within about a second.
* BlueZ changes the connection parameters at every stream start, and BlueZ
  master requests 2M only after the audio channel is open. Android does both
  when the device connects. See the first-stream issue in Troubleshooting.
* When a stream stops, BlueZ closes the audio channel before it sends STOP, and
  the devices answer with an error (`bluetoothd`: "Failed to send
  AudioControlPoint command: 4"). Harmless, the audio is already stopped.
* If the set leader's link is lost, the other side has a gap of about 2.4 s
  before it continues alone, and after the leader rejoins the two sides can
  sound out of step (see 4). Losing the other side is seamless.
* The volume is saved per set leader: with a different side connecting first,
  a different saved value is restored (see 6).
* With only one device connected, it plays only its own channel of a stereo
  stream (left or right), not a mix of both: sounds panned to the other side
  are missing. Android mixes both channels into the remaining side. This comes
  from upstream PipeWire master, so the patches here have it too (plain 1.6.12
  mixes correctly). Seen with one of our two devices connected; from the code,
  a single device without a partner is affected too. Reported as PipeWire
  issue [#5660](https://gitlab.freedesktop.org/pipewire/pipewire/-/issues/5660);
  cochcoder's merge request
  [!3279](https://gitlab.freedesktop.org/pipewire/pipewire/-/merge_requests/3279)
  (open, together with WirePlumber
  [!1009](https://gitlab.freedesktop.org/pipewire/wireplumber/-/merge_requests/1009))
  fixes it.
* The rebuilt kernel module must be rebuilt for every kernel update.
* The channel map for `--channels` is chosen by hand; `asha-auto` could pick the
  cleanest channels itself by watching the controller's own map for a while.

## Upstream status

In short, on 31 Dec 2026: the PipeWire patches in `patches/` are all in
PipeWire master (except the optional trim), but no 1.6.x release has them yet;
still open there is cochcoder's !3279 (one device: mix both channels), with
WirePlumber !1009. The kernel fix for the credit stalls is in mainline
(Linux 7.5), and so is a fix for the stuck reconnections we reported; the CE
length is still under discussion. Our BlueZ crash fix is in BlueZ master, not
yet in a release. Newly reported: a device with a private address does not
reconnect after `bluetoothd` starts with the adapter off (`asha-auto.py`
works around it).

| Component | Issue | Where |
|---|---|---|
| Linux kernel | LE Flow Control Credit with identifier 0 dropped (stalls) | **in mainline** as [215f422f72f0](https://git.kernel.org/torvalds/c/215f422f72f00342ff8c2339553d13f6ae189078) ([PATCH v2](https://lore.kernel.org/linux-bluetooth/20261208-l2cap-le-credits-ident0-v2-1-780a8b035007@gmail.com/); bluetooth-next 8 Dec 2026, net-next 9 Dec, mainline 22 Dec): it will be in Linux 7.5. It has a `Fixes:` tag, so it is a candidate for the stable kernels. Until your distribution kernel has it, rebuild the module |
| Linux kernel | CE length 0 in LE Connection Update; no way for BlueZ to request a CE length, or a connection interval for a link that is already up | our [PATCH RFC v2](https://lore.kernel.org/linux-bluetooth/20261210-le-conn-ce-len-v2-1-a15b9d02a44d@gmail.com/) (10 Dec 2026) is withdrawn in favour of cochcoder's two series: [RFC v8](https://lore.kernel.org/linux-bluetooth/20261218232240.784882-1-cochcoder@proton.me/) (18 Dec 2026: per-device CE length and a temporary interval preference, both through mgmt; no BlueZ user yet) and "Live LE interval requests" [RFC v3](https://lore.kernel.org/linux-bluetooth/20261220003017.853093-1-cochcoder@proton.me/) (20 Dec 2026: an mgmt command that changes the interval of a live link), which worked here with cochcoder's BlueZ RFC v4 on Nucleus 7 + 8 ([results](https://lore.kernel.org/linux-bluetooth/6b217b3eabf3f2f15a00d9d0bd570cdcf1caf926.camel@gmail.com/)). Under discussion: the maintainer is concerned about other devices sharing the controller; our keyboard/mouse test (see Troubleshooting) is in the thread, and the interval preference is meant for the case it found (a keyboard at an interval that does not fit 20 ms) |
| Linux kernel | BlueZ shows a device as connected while the kernel has no link, or the adapter stops reporting new connections (`state 5`): the Command Complete of another command ends the wait of a running synchronous HCI command | reported on linux-bluetooth on 11 Dec 2026 ([BUG](https://lore.kernel.org/linux-bluetooth/6530efe818eb4ebbd3b50ef77615373e73862a3c.camel@gmail.com/)); **fixed in mainline** by Pavel Shpakovskiy's [a2de9855e7e0](https://git.kernel.org/torvalds/c/a2de9855e7e084af700dfe0bd21e2d265ab7d014) ("Bluetooth: hci_event: keep unrelated replies from waking event waiters", bluetooth-next 17 Dec 2026, written for a similar case), which has a `Fixes:` tag. Tested here on 7.3.11 (31 Dec 2026), with the reproducer of the report: 10 connections dropped in 8 power cycles without it, none in 20 with it; [results posted in the thread](https://lore.kernel.org/linux-bluetooth/faad1c65cdc1e8b2f1bd64a1c86de683a4f8556a.camel@gmail.com/). Until your kernel has it, add it to the rebuilt module (`patches/linux-7.3-hci-event-unrelated-replies.patch`, Installation step 3), or use the workaround in Troubleshooting ("A device does not reconnect") |
| Linux kernel, BlueZ | when `bluetoothd` starts with the adapter off (Bluetooth switched off in the desktop at boot), MGMT Add Device fails for every paired device, the device flags are never set, and a device that advertises with a private address (Nucleus 8) does not reconnect | reported on linux-bluetooth on 31 Dec 2026 ([BUG](https://lore.kernel.org/linux-bluetooth/0c570526581f8ad7fdf2b0623fbfd1476765821f.camel@gmail.com/) "MGMT Add Device fails while the controller is off"), with three possible fixes: Add Device on a powered-off controller as documented, no accept list for a device whose key is missing from the resolving list, or the flags set by `bluetoothd` regardless of Add Device, which BlueZ master already does (66f54eda3, not tested here). Meanwhile `asha-auto.py` sets the flags (see 7) |
| Linux kernel | TP-Link UB500 (RTL8761BU): 27-byte LE packets, no ASHA audio | cochcoder's [PATCH v6](https://lore.kernel.org/linux-bluetooth/20261220002447.835582-1-cochcoder@proton.me/) (20 Dec 2026), tested here ([results](https://lore.kernel.org/linux-bluetooth/76561475b84a2791eceb2bc7110f674f28a5ec8f.camel@gmail.com/)): one Nucleus 7 clean, Nucleus 7 + 8 with dropouts (see the adapter table) |
| BlueZ | `bluetoothd` crashes (use-after-free) when a connected ASHA device is blocked or removed | [PATCH BlueZ](https://lore.kernel.org/linux-bluetooth/20261210-asha-endpoint-unregister-v1-1-8245d288c045@gmail.com/) "asha: Unregister endpoint when removing device" (10 Dec 2026), **applied** to BlueZ master on 11 Dec 2026 as [4292e8c5b41b](https://git.kernel.org/pub/scm/bluetooth/bluez.git/commit/?id=4292e8c5b41b); expected in the next BlueZ release after 5.88 |
| BlueZ | ASHA connection parameters requested only at stream start; in BlueZ master, 2M only after the audio channel opens (the first stream can fail on 1M); STOP sent after closing the audio channel; a pair needs a CE length | first-stream issue reported in the [!3234](https://gitlab.freedesktop.org/pipewire/pipewire/-/merge_requests/3234) thread (10 Dec 2026). cochcoder's RFC, now [v4](https://lore.kernel.org/linux-bluetooth/20261219072337.459312-1-cochcoder@proton.me/) (19 Dec 2026), requests the 20 ms interval on the live link (with the kernel's live-interval command) after discovery and again at stream start, without storing it for the next connection; the 2M request is gone, as the maintainer wants the kernel, not the profile, to choose the PHY. Tested here: v2 ([results](https://lore.kernel.org/linux-bluetooth/c8445e62b121825ce8b051378453b14d4ecf90af.camel@gmail.com/)) stored a 1 s timeout that made reconnections fragile near the edge of range; v4 ([results](https://lore.kernel.org/linux-bluetooth/6b217b3eabf3f2f15a00d9d0bd570cdcf1caf926.camel@gmail.com/)) works, but after a drop during a stream the first reconnection attempt always fails, so the device comes back after about 8 s instead of 1.5-2 s. The STOP order is still to be proposed; the CE length depends on the kernel series |
| PipeWire | binaural start and left/right drift on master (which replaced our `seq-sync` approach with position-based sequence numbers) | **merged** into master on 11 Dec 2026: merge request [!3234](https://gitlab.freedesktop.org/pipewire/pipewire/-/merge_requests/3234) (issue [#5644](https://gitlab.freedesktop.org/pipewire/pipewire/-/issues/5644)) |
| PipeWire | ASHA RenderDelay (`Delay` of the transport) ignored: latency reported with a 125 ms default | **merged** into master on 11 Dec 2026: merge request [!3249](https://gitlab.freedesktop.org/pipewire/pipewire/-/merge_requests/3249) |
| PipeWire | 18.25 ms left/right offset in the first stream after a reconnection, when both sides start in the same graph cycle | our merge request [!3281](https://gitlab.freedesktop.org/pipewire/pipewire/-/merge_requests/3281) (19 Dec 2026), **merged** into master on 21 Dec 2026 as fcc1708de |
| PipeWire | losing the set leader silences both sides | cochcoder's merge request [!3254](https://gitlab.freedesktop.org/pipewire/pipewire/-/merge_requests/3254), tested here, **merged** into master on 12 Dec 2026; the remaining 2.4 s gap is addressed by WirePlumber [!1009](https://gitlab.freedesktop.org/pipewire/wireplumber/-/merge_requests/1009) (open, needs WirePlumber master) |
| PipeWire | desktop volume only in software, never remembered for ASHA | cochcoder's commits ddafa2f78, 244d368ba, 3fde1c214, in master; only the 1.6.x releases lack them (backported and tested on 1.6.12, see 6). Not reported yet: the saved volume depends on which side connected first (WirePlumber [!1009](https://gitlab.freedesktop.org/pipewire/wireplumber/-/merge_requests/1009), which moves the volume to the set, may change this; not tested) |
| PipeWire | with only one device connected, only its own channel of a stereo stream is played (master since 31895fac3; plain 1.6.12 mixes correctly) | issue [#5660](https://gitlab.freedesktop.org/pipewire/pipewire/-/issues/5660) (16 Dec 2026); fixed by cochcoder's merge request [!3279](https://gitlab.freedesktop.org/pipewire/pipewire/-/merge_requests/3279) (open, needs WirePlumber [!1009](https://gitlab.freedesktop.org/pipewire/wireplumber/-/merge_requests/1009)), tested here on 1.6.12 |
| Fedora | backport of upstream ASHA fixes to the 1.6.x package | [Red Hat Bugzilla 2597016](https://bugzilla.redhat.com/show_bug.cgi?id=2597016) (11 Dec 2026), assigned to the package maintainer |

## Reporting results

Adapter only (no hearing devices): paste the `asha-check.py` output in
[issue #1](https://github.com/artu72/asha-binaural-linux/issues/1).

With hearing devices, please open an issue with:

* device make/model (left and right), one or two devices;
* Bluetooth adapter (`lsusb`/`lspci`) and the output of `asha-check.py`;
* distribution, kernel, BlueZ and PipeWire versions, and which patches you use;
* a few lines of `sudo python3 asha-auto.py --no-apply` while playing audio;
* what you hear (clean / distorted / one side missing / left-right out of sync).

## Files

| File | Purpose |
|---|---|
| `asha-check.py` | adapter suitability check (run first); also shows LE Audio support |
| `asha-auto.py` | monitor + automatic radio parameters (service and diagnostics) |
| `asha-auto.service` | systemd unit |
| `asha-param.sh` | manual change of connection parameters / PHY |
| `tools/` | diagnostics, see [Tools](#tools) |
| `patches/pipewire-1.6.12-asha-backport.patch` | upstream ASHA fixes backported to 1.6.12 |
| `patches/pipewire-1.6.12-asha-upstream-ae08e4b.patch` | ASHA code of PipeWire master (ae08e4b) for 1.6.12 |
| `patches/pipewire-1.6.12-asha-set-sync.patch` | binaural start and shared rate correction (MR !3234) |
| `patches/pipewire-1.6.12-asha-render-delay.patch` | use the device's RenderDelay for the reported latency (MR !3249) |
| `patches/pipewire-1.6.12-asha-leader-loss.patch` | keep the surviving side running when the set leader is lost (MR !3254) |
| `patches/pipewire-1.6.12-asha-hw-volume.patch` | desktop volume sets the devices' ASHA Volume and is remembered (master ddafa2f78, 244d368ba, 3fde1c214) |
| `patches/pipewire-1.6.12-asha-first-align.patch` | line up the first buffer with the packet grid, fixes an 18.25 ms offset after a reconnection (MR !3281) |
| `patches/pipewire-1.6.12-asha-set-sync-trim.patch` | optional: trim of the remaining left/right offset |
| `patches/legacy/pipewire-1.6.12-asha-seq-sync-v10.patch` | earlier left/right synchronisation (superseded) |
| `patches/linux-7.3-l2cap-le-credits-ident0.patch` | accept LE credits with identifier 0 |
| `patches/linux-7.3-le-conn-update-ce-len.patch` | `bluetooth.le_conn_ce_len` module parameter |
| `patches/linux-7.3-hci-event-unrelated-replies.patch` | keep the Command Complete of an unrelated command from ending the wait of a synchronous HCI command (stuck reconnections); mainline commit a2de9855e7e0 by Pavel Shpakovskiy, unchanged |

## License

The scripts and the service file are released under the GNU General Public
License v2.0 or later (see `LICENSE`). The PipeWire patches are offered under
PipeWire's own license (MIT) and the kernel patches under the kernel's license
(GPL-2.0), so that they can be merged upstream.

## References

* ASHA specification: <https://source.android.com/docs/core/connect/bluetooth/asha>
* Bluetooth Core Specification: HCI LE Connection Update (CE Length),
  LE Set Host Channel Classification, L2CAP LE Flow Control Credit
