#!/usr/bin/env python3
"""Build the SylvaEcho *chainsaw detector* dataset: two labels, `chainsaw` and `other`.

Sources
  RFCx (rfcx/frugalai, CC BY-NC 4.0): label 0 chainsaw -> chainsaw, label 1 environment -> other
  ESC-50: chainsaw -> chainsaw; forest, village and machine sounds that are NOT a chainsaw -> other
          (engines, helicopters, aeroplanes and hand saws are the hard negatives)
  Mendeley bees -> other

Honest split
  RFCx: training from the RFCx train file, minus every recording that also appears in
        the RFCx test file; testing from the RFCx test file.
  ESC-50: folds 1-4 training, fold 5 testing (ESC-50 keeps one source recording per fold).
  Bees: every 5th individual is test.

All audio -> 1 s, 16 kHz, mono, 16-bit WAV, no overlap. Label = text before the first dot.

Usage: .venv/bin/python -I prepare_chainsaw_binary.py <esc50_dir> <bees_dir> <rfcx_train.parquet> <rfcx_test.parquet> <out_dir>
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
RFCX_TRAIN = {0: 900, 1: 700}   # clips per RFCx label for training (each clip = 3 x 1 s)
RFCX_TEST = {0: 300, 1: 300}
ESC_OTHER = ["engine", "helicopter", "airplane", "hand_saw", "wind", "rain", "thunderstorm",
             "crickets", "chirping_birds", "crow", "insects", "frog", "footsteps", "dog",
             "rooster", "hen", "cow", "crackling_fire", "water_drops", "pouring_water"]
ESC_CAP_TRAIN, ESC_CAP_TEST = 80, 25   # 1 s clips per ESC-50 "other" category
REC_RE = re.compile(r"(.+?)_([0-9a-f-]{36})_(\d+)-(\d+)\.wav")


def pcm16k(src, data=None):
    cmd = ["ffmpeg", "-v", "error", "-i", "pipe:0" if data else src, "-ac", "1", "-ar", str(SR),
           "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"]
    raw = subprocess.run(cmd, input=data, check=True, capture_output=True).stdout
    a = array.array("h")
    a.frombytes(raw)
    return a


def rms_db(a):
    return 10 * math.log10(sum(x * x for x in a) / max(len(a), 1) / 32768.0 ** 2 + 1e-12)


def segs(pcm):
    return [pcm[i * SEG:(i + 1) * SEG] for i in range(len(pcm) // SEG)]


def keep_loud(ss, rel=-15.0, floor=-50.0):
    if not ss:
        return []
    d = [rms_db(s) for s in ss]
    top = max(d)
    return [s for s, x in zip(ss, d) if x >= max(top + rel, floor)]


def loop_1s(pcm):
    if len(pcm) >= SEG:
        return [pcm[:SEG]]
    out = array.array("h", pcm)
    while len(out) < SEG:
        out.extend(pcm)
    return [out[:SEG]]


def write(path, pcm):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def load_rfcx(path):
    t = pq.read_table(path, columns=["audio", "label"])
    rows = []
    for a, lab in zip(t.column("audio").to_pylist(), t.column("label").to_pylist()):
        m = REC_RE.match(a["path"])
        rows.append({"bytes": a["bytes"], "label": lab,
                     "site": m.group(1) if m else "unknown", "rec": m.group(2) if m else a["path"],
                     "start": m.group(3) if m else "0"})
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
    esc_dir, bees_dir, rtrain, rtest, out_dir = sys.argv[1:6]
    rng = random.Random(2027)
    for sp in ("training", "testing"):
        shutil.rmtree(os.path.join(out_dir, sp), ignore_errors=True)
        os.makedirs(os.path.join(out_dir, sp))
    man = []

    def emit(split, label, source, group, name, pcm):
        write(os.path.join(out_dir, split, f"{label}.{name}.wav"), pcm)
        man.append((split, label, source, group, f"{label}.{name}"))

    # ---- RFCx ----
    tr, te = load_rfcx(rtrain), load_rfcx(rtest)
    te_recs = {r["rec"] for r in te}
    tr = [r for r in tr if r["rec"] not in te_recs]
    for split, rows, want in (("training", tr, RFCX_TRAIN), ("testing", te, RFCX_TEST)):
        for lab, n in want.items():
            for r in pick_by_site([x for x in rows if x["label"] == lab], n, rng):
                for i, s in enumerate(segs(pcm16k(None, r["bytes"]))):
                    if rms_db(s) < -60:
                        continue
                    emit(split, "chainsaw" if lab == 0 else "other", "rfcx", r["rec"],
                         f"rfcx_{r['site']}_{r['rec'][:8]}_{r['start']}_s{i}", s)

    # ---- ESC-50 ----
    other_pool = collections.defaultdict(list)
    for r in csv.DictReader(open(os.path.join(esc_dir, "meta", "esc50.csv"))):
        cat = r["category"]
        if cat != "chainsaw" and cat not in ESC_OTHER:
            continue
        split = "testing" if r["fold"] == "5" else "training"
        base = r["filename"][:-4]
        ss = keep_loud(segs(pcm16k(os.path.join(esc_dir, "audio", r["filename"]))))
        for i, s in enumerate(ss):
            item = (f"esc_{cat}_{base}_s{i}", s, base)
            if cat == "chainsaw":
                emit(split, "chainsaw", "esc50", base, item[0], s)
            else:
                other_pool[(split, cat)].append(item)
    for (split, cat), items in sorted(other_pool.items()):
        rng.shuffle(items)
        for name, s, base in items[:ESC_CAP_TRAIN if split == "training" else ESC_CAP_TEST]:
            emit(split, "other", "esc50", base, name, s)

    # ---- bees ----
    for fn in sorted(os.listdir(bees_dir)):
        if not fn.endswith(".wav"):
            continue
        m = re.match(r"[BV]_([A-Za-z]+)_([A-Za-z]+)_(\d+)_(\d+)_(\d+)\.wav", fn)
        split = "testing" if m and int(m.group(3)) % 5 == 0 else "training"
        pcm = pcm16k(os.path.join(bees_dir, fn))
        ss = keep_loud(segs(pcm)) if len(pcm) >= SEG else loop_1s(pcm)
        for i, s in enumerate(ss):
            emit(split, "other", "bees", fn, f"bee_{fn[:-4]}_s{i}", s)

    with open(os.path.join(out_dir, "manifest.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["split", "label", "source", "recording", "file"])
        w.writerows(man)
    c = collections.Counter((m[0], m[1], m[2]) for m in man)
    for sp in ("training", "testing"):
        for lab in ("chainsaw", "other"):
            parts = {src: c[(sp, lab, src)] for src in ("rfcx", "esc50", "bees") if c[(sp, lab, src)]}
            print(f"{sp:9} {lab:9} total {sum(parts.values()):5}  {parts}")
    trg = {m[3] for m in man if m[0] == "training"}
    teg = {m[3] for m in man if m[0] == "testing"}
    print("recordings in both training and testing:", len(trg & teg))


if __name__ == "__main__":
    main()
