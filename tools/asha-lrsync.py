#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 the asha-binaural-linux contributors
#
# asha-lrsync.py - measure the real left/right audio offset of a binaural ASHA
# stream from a btmon capture: decodes the G.722 payload of both sides (ffmpeg),
# aligns the packets by sequence number and cross-correlates the audio.
# A lag of 0 means that packets with the same seqnum carry the same audio, which
# is what the devices need to play in sync. Needs speech/music (not silence)
# that is similar on both channels.
#
# Usage: python3 asha-lrsync.py capture.btsnoop [window_seconds]
import struct, sys, datetime, subprocess, numpy as np
EPOCH = 0x00dcddb30f2f8000
data = open(sys.argv[1], "rb").read(); off = 16
pk = {}
while off + 24 <= len(data):
    _ol, il, fl, _dr, ts = struct.unpack(">IIIIq", data[off:off+24]); off += 24
    d = data[off:off+il]; off += il
    if (fl & 0xffff) == 4 and len(d) >= 171:
        h = struct.unpack("<H", d[0:2])[0] & 0xfff
        if (d[1] >> 4) & 3 != 1 and struct.unpack("<H", d[6:8])[0] >= 0x40:
            pk.setdefault(h, []).append(((ts-EPOCH)/1e6, d[10], d[11:171]))
hs = sorted(pk)
if len(hs) != 2:
    sys.exit("need exactly two ASHA handles, found %s" % hs)
GAP = 0.5        # s without packets on a handle = the stream stopped (restart: seqnums reset)
def decode(b):
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "g722", "-i", "-", "-f", "s16le", "-ac", "1", "-"], input=b, capture_output=True)
    return np.frombuffer(r.stdout, dtype=np.int16).astype(np.float64)
def streams(lst):
    """Split one handle's packets into streams; decode each and unwrap its seqnums."""
    out = []; cur = []
    for p in lst:
        if cur and p[0] - cur[-1][0] > GAP:
            out.append(cur); cur = []
        cur.append(p)
    if cur: out.append(cur)
    res = []
    for seg in out:
        pcm = decode(b"".join(p[2] for p in seg))
        n = len(pcm) // len(seg)
        u = []; c = None
        for t, sq, _ in seg:
            if c is None: c = sq
            else:
                dlt = (sq - c) % 256
                c += dlt if dlt < 128 else dlt - 256
            u.append(c)
        res.append((seg, pcm, n, u))
    return res
SA, SB = streams(pk[hs[0]]), streams(pk[hs[1]])
win = int(float(sys.argv[2]) * 50) if len(sys.argv) > 2 else 100   # packets per window
print("window %d packets; lag > 0 means h%d (2nd) audio is LATER than h%d for the same seqnum" % (win, hs[1], hs[0]))
for (lA, pA, n, uA) in SA:
    for (lB, pB, nB, uB) in SB:
        t0 = max(lA[0][0], lB[0][0]); t1 = min(lA[-1][0], lB[-1][0])
        if t1 - t0 < 1.0:
            continue                      # these two streams do not overlap
        print("-- stream %s-%s" % (datetime.datetime.fromtimestamp(t0).strftime("%H:%M:%S"),
                                    datetime.datetime.fromtimestamp(t1).strftime("%H:%M:%S")))
        # align the unwrapped seq bases: at the first common time, seqs must be within 128
        iA = next(i for i, p in enumerate(lA) if p[0] >= t0); iB = next(i for i, p in enumerate(lB) if p[0] >= t0)
        k = round((uA[iA] - uB[iB]) / 256)
        uBk = [x + 256 * k for x in uB]
        mA = {uA[i]: (p[0], pA[i*n:(i+1)*n]) for i, p in enumerate(lA)}
        mB = {uBk[i]: (p[0], pB[i*nB:(i+1)*nB]) for i, p in enumerate(lB)}
        common = sorted(set(mA) & set(mB))
        maxlag = 25 * n   # +-500 ms
        i = 0
        while i + win <= len(common):
            seqs = common[i:i+win]
            if seqs[-1] - seqs[0] != win - 1:
                i += 1; continue
            a = np.concatenate([mA[s][1] for s in seqs]); b = np.concatenate([mB[s][1] for s in seqs])
            if a.std() < 50 or b.std() < 50:
                i += win; continue
            a = (a - a.mean()) / a.std(); b = (b - b.mean()) / b.std()
            c = np.correlate(np.pad(b, maxlag), a, mode="valid") / len(a)
            lag = np.argmax(c) - maxlag
            t = datetime.datetime.fromtimestamp(mA[seqs[0]][0]).strftime("%H:%M:%S")
            print("%s seq %d  lag %+6.1f ms (%+.2f pkt)  corr %.2f" % (t, seqs[0], lag / 16.0, lag / n, c.max()))
            i += win
