#!/usr/bin/env python3
"""Extra training data for the SylvaEcho chainsaw detector (round 4). Training only;
the test set from prepare_chainsaw_binary.py stays exactly the same so results compare.

1. More RFCx: clips from RFCx train files 1 and 2, minus every recording that appears
   in the RFCx test file used for testing.
2. Close-up chainsaw in forest: ESC-50 chainsaw clips (folds 1-4 only) mixed into RFCx
   environment audio (training recordings only) at a random 0-20 dB SNR.
3. Same mixing for the hard negatives (ESC-50 engine, helicopter, airplane, hand saw,
   folds 1-4) -> `other`, so "mixed audio" cannot become a chainsaw clue.
4. ESC-50 chainsaw (folds 1-4) cut at a 0.5 s offset: new 1 s windows between the existing ones.

Usage: .venv/bin/python -I prepare_chainsaw_add.py <esc50_dir> <rfcx_test.parquet> <out_dir> <rfcx_train.parquet>...
"""
import array
import collections
import csv
import math
import os
import random
import re
import shutil
import subprocess
import sys
import wave

import pyarrow.parquet as pq

SR = 16000
SEG = SR
N_RFCX = {0: 600, 1: 400}        # chainsaw / environment clips (3 s each)
MIXES = {"chainsaw": 3, "neg": 1}   # balanced: ~800 chainsaw mixes vs ~600 negative mixes
HARD_NEG = ["engine", "helicopter", "airplane", "hand_saw"]
REC_RE = re.compile(r"(.+?)_([0-9a-f-]{36})_(\d+)-(\d+)\.wav")


def pcm16k(src=None, data=None):
    cmd = ["ffmpeg", "-v", "error", "-i", "pipe:0" if data else src, "-ac", "1", "-ar", str(SR),
           "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"]
    raw = subprocess.run(cmd, input=data, check=True, capture_output=True).stdout
    a = array.array("h")
    a.frombytes(raw)
    return a


def rms(a):
    return math.sqrt(sum(x * x for x in a) / max(len(a), 1))


def db(a):
    return 20 * math.log10(rms(a) / 32768.0 + 1e-9)


def segs(pcm, offset=0):
    return [pcm[offset + i * SEG: offset + (i + 1) * SEG] for i in range((len(pcm) - offset) // SEG)]


def keep_loud(ss, rel=-15.0, floor=-50.0):
    if not ss:
        return []
    d = [db(s) for s in ss]
    top = max(d)
    return [s for s, x in zip(ss, d) if x >= max(top + rel, floor)]


def mix(fg, bg, snr_db):
    """Scale fg so its RMS is snr_db above bg, add, and avoid clipping."""
    rf, rb = rms(fg), rms(bg)
    g = (rb * 10 ** (snr_db / 20) / rf) if rf > 0 and rb > 0 else 1.0
    out = [f * g + b for f, b in zip(fg, bg)]
    peak = max(1.0, max(abs(x) for x in out) / 30000.0)
    return array.array("h", (int(x / peak) for x in out))


def write(path, pcm):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def load_rfcx(paths):
    rows = []
    for p in paths:
        t = pq.read_table(p, columns=["audio", "label"])
        for a, lab in zip(t.column("audio").to_pylist(), t.column("label").to_pylist()):
            m = REC_RE.match(a["path"])
            rows.append({"bytes": a["bytes"], "label": lab, "site": m.group(1) if m else "unknown",
                         "rec": m.group(2) if m else a["path"], "start": m.group(3) if m else "0"})
    return rows


def pick_by_site(rows, n, rng):
    by = collections.defaultdict(list)
    for r in rows:
        by[r["site"]].append(r)
    for v in by.values():
        rng.shuffle(v)
    order = sorted(by, key=lambda s: -len(by[s]))
    out = []
    while len(out) < n and any(by.values()):
        for s in order:
            if by[s] and len(out) < n:
                out.append(by[s].pop())
    return out


def main():
    esc_dir, rtest, out_dir = sys.argv[1:4]
    rtrains = sys.argv[4:]
    rng = random.Random(2028)
    d = os.path.join(out_dir, "training")
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    man = []

    def emit(label, source, group, name, pcm):
        write(os.path.join(d, f"{label}.{name}.wav"), pcm)
        man.append(("training", label, source, group, f"{label}.{name}"))

    test_recs = {r["rec"] for r in load_rfcx([rtest])}
    rows = [r for r in load_rfcx(rtrains) if r["rec"] not in test_recs]
    print(f"RFCx rows in extra train files after removing test recordings: {len(rows)}")

    # 1. more RFCx, and a pool of forest backgrounds for mixing
    bg_pool = []
    for lab, n in N_RFCX.items():
        for r in pick_by_site([x for x in rows if x["label"] == lab], n, rng):
            for i, s in enumerate(segs(pcm16k(data=r["bytes"]))):
                if db(s) < -60:
                    continue
                emit("chainsaw" if lab == 0 else "other", "rfcx", r["rec"],
                     f"rfcx2_{r['site']}_{r['rec'][:8]}_{r['start']}_s{i}", s)
                if lab == 1:
                    bg_pool.append((r["rec"][:8], s))
    rng.shuffle(bg_pool)

    # 2-4. ESC-50 folds 1-4 only
    meta = list(csv.DictReader(open(os.path.join(esc_dir, "meta", "esc50.csv"))))
    fg = {"chainsaw": [], "neg": []}
    for r in meta:
        if r["fold"] == "5" or (r["category"] != "chainsaw" and r["category"] not in HARD_NEG):
            continue
        pcm = pcm16k(os.path.join(esc_dir, "audio", r["filename"]))
        base = r["filename"][:-4]
        whole = keep_loud(segs(pcm))
        if r["category"] == "chainsaw":
            fg["chainsaw"] += [(base, s) for s in whole]
            for i, s in enumerate(keep_loud(segs(pcm, SEG // 2))):   # 0.5 s offset windows
                emit("chainsaw", "esc50", base, f"esc_chainsaw_{base}_o{i}", s)
                fg["chainsaw"].append((base, s))
        else:
            fg["neg"] += [(f"{r['category']}_{base}", s) for s in whole]

    k = 0
    for kind, label in (("chainsaw", "chainsaw"), ("neg", "other")):
        for j, (base, s) in enumerate(fg[kind]):
            for m in range(MIXES[kind]):
                bid, bg = bg_pool[k % len(bg_pool)]
                k += 1
                snr = rng.uniform(0, 20)
                emit(label, "mix", base, f"mix_{kind}_{base}_{j}_{m}_bg{bid}_snr{snr:.0f}", mix(s, bg, snr))

    with open(os.path.join(out_dir, "manifest_add.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["split", "label", "source", "group", "file"])
        w.writerows(man)
    c = collections.Counter((m[1], m[2]) for m in man)
    for lab in ("chainsaw", "other"):
        parts = {src: c[(lab, src)] for src in ("rfcx", "esc50", "mix") if c[(lab, src)]}
        print(f"added {lab:9} total {sum(parts.values()):5} {parts}")
    print(f"total added {len(man)} clips = {len(man) / 60:.0f} min")


if __name__ == "__main__":
    main()
