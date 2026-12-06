#!/usr/bin/env python3
"""Add RFCx real-forest clips (Hugging Face rfcx/frugalai, CC BY-NC 4.0) to the
SylvaEcho dataset.

  label 0 = chainsaw     -> SylvaEcho class `chainsaw`
  label 1 = environment  -> SylvaEcho class `background` (forest sound, no saw)

Environment clips go into background on purpose: then both a positive and a
negative class contain RFCx audio, so the model cannot learn "RFCx recording
style / 6 kHz band limit = chainsaw". The Edge Impulse MFE block is also capped
at 5.5 kHz for the same reason.

Honest split: training clips come from the RFCx train file, test clips from the
RFCx test file, and any recording that appears anywhere in the test file is
removed from training (the Hugging Face split shares 332 recordings).

Each 3 s clip -> three 1 s, 16 kHz, mono, 16-bit WAV clips (no overlap).

Usage: .venv/bin/python -I prepare_rfcx.py <train.parquet> <test.parquet> <out_dir>
       [n_train_per_label=300] [n_test_per_label=100]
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
MIN_DB = -60.0
NAME = {0: "chainsaw", 1: "background"}
REC_RE = re.compile(r"(.+?)_([0-9a-f-]{36})_(\d+)-(\d+)\.wav")


def load(path):
    t = pq.read_table(path, columns=["audio", "label"])
    rows = []
    for a, lab in zip(t.column("audio").to_pylist(), t.column("label").to_pylist()):
        m = REC_RE.match(a["path"])
        site, rec, start = (m.group(1), m.group(2), m.group(3)) if m else ("unknown", a["path"], "0")
        rows.append({"bytes": a["bytes"], "label": lab, "site": site, "rec": rec, "start": start})
    return rows


def pick(rows, n, rng):
    """Random sample spread across sites: round-robin over shuffled site lists."""
    by_site = collections.defaultdict(list)
    for r in rows:
        by_site[r["site"]].append(r)
    for v in by_site.values():
        rng.shuffle(v)
    sites = sorted(by_site, key=lambda s: -len(by_site[s]))
    out = []
    while len(out) < n and any(by_site.values()):
        for s in sites:
            if by_site[s] and len(out) < n:
                out.append(by_site[s].pop())
    return out


def to_pcm16k(wav_bytes):
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", "pipe:0", "-ac", "1", "-ar", str(SR),
         "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"],
        input=wav_bytes, check=True, capture_output=True).stdout
    a = array.array("h")
    a.frombytes(raw)
    return a


def rms_db(a):
    s = sum(x * x for x in a) / max(len(a), 1)
    return 10 * math.log10(s / 32768.0 ** 2 + 1e-12)


def write(path, pcm):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main():
    train_p, test_p, out_dir = sys.argv[1:4]
    n_tr = int(sys.argv[4]) if len(sys.argv) > 4 else 300
    n_te = int(sys.argv[5]) if len(sys.argv) > 5 else 100
    rng = random.Random(2026)

    train_rows, test_rows = load(train_p), load(test_p)
    test_recs = {r["rec"] for r in test_rows}
    clean_train = [r for r in train_rows if r["rec"] not in test_recs]
    print(f"train rows {len(train_rows)}, after removing recordings that are also in test: {len(clean_train)}")

    manifest = []
    for split, rows, n in (("training", clean_train, n_tr), ("testing", test_rows, n_te)):
        d = os.path.join(out_dir, split)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        for lab in (0, 1):
            chosen = pick([r for r in rows if r["label"] == lab], n, rng)
            for r in chosen:
                pcm = to_pcm16k(r["bytes"])
                for i in range(len(pcm) // SEG):
                    seg = pcm[i * SEG:(i + 1) * SEG]
                    if rms_db(seg) < MIN_DB:
                        continue
                    name = f"{NAME[lab]}.rfcx_{r['site']}_{r['rec'][:8]}_{r['start']}_s{i}"
                    write(os.path.join(d, name + ".wav"), seg)
                    manifest.append((split, NAME[lab], r["site"], r["rec"], name))

    with open(os.path.join(out_dir, "manifest_rfcx.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["split", "label", "site", "recording", "file"])
        w.writerows(manifest)

    c = collections.Counter((s, l) for s, l, *_ in manifest)
    recs = collections.Counter((s, l) for s, l, _, rec, _ in {(m[0], m[1], m[2], m[3], "") for m in manifest})
    for s in ("training", "testing"):
        for l in ("chainsaw", "background"):
            print(f"{s:9} {l:11} clips(1 s) {c[(s, l)]:5}  recordings {recs[(s, l)]:4}")
    sites = collections.Counter((m[0], m[2]) for m in manifest)
    print("sites:", dict(sorted(sites.items())))
    tr_recs = {m[3] for m in manifest if m[0] == "training"}
    te_recs = {m[3] for m in manifest if m[0] == "testing"}
    print("recordings in both training and testing:", len(tr_recs & te_recs))


if __name__ == "__main__":
    main()
