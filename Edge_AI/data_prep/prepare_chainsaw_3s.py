#!/usr/bin/env python3
"""3-second version of the SylvaEcho chainsaw dataset (round 5: longer window).

Same recordings as the 1 s chainsaw detector (runs C1/C2), cut into 3 s clips instead
of 1 s ones, so a 3 s (or 2 s) window model can be compared with the 1 s model on
exactly the same audio.

  RFCx   the exact 3 s clips used for C1/C2, found from the two manifests
         (recording UUID + start second); same training/testing split.
  ESC-50 folds 1-4 training, fold 5 testing (one source recording per fold).
         3 s windows at 0 s and 2 s (chainsaw training also at 1 s).
  Bees   every 5th individual is test; files shorter than 3 s are looped.
  Mixes  ESC-50 chainsaw and hard-negative windows (folds 1-4) mixed into RFCx
         environment clips from the training split at a random 0-20 dB SNR.

All clips: 3 s, 16 kHz, mono, 16-bit WAV. Label = text before the first dot.

Usage: .venv/bin/python -I prepare_chainsaw_3s.py <esc50_dir> <bees_dir> <manifest.csv>
       <manifest_add.csv> <out_dir> <rfcx.parquet>...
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
WIN = 3 * SR
ESC_OTHER = ["engine", "helicopter", "airplane", "hand_saw", "wind", "rain", "thunderstorm",
             "crickets", "chirping_birds", "crow", "insects", "frog", "footsteps", "dog",
             "rooster", "hen", "cow", "crackling_fire", "water_drops", "pouring_water"]
HARD_NEG = ["engine", "helicopter", "airplane", "hand_saw"]
ESC_CAP_TRAIN, ESC_CAP_TEST = 22, 9    # 3 s windows per ESC-50 "other" category
MIX_CHAINSAW, MIX_NEG_MAX = 2, 150     # mixes per chainsaw window / total negative mixes
REC_RE = re.compile(r"(.+?)_([0-9a-f-]{36})_(\d+)-(\d+)\.wav")
START_RE = re.compile(r"_(\d+)_s\d+$")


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


def fit(pcm, n=WIN):
    """Exactly n samples: cut, zero-pad a nearly full clip, loop a short one."""
    if len(pcm) >= n:
        return pcm[:n]
    out = array.array("h", pcm)
    if len(pcm) >= 0.8 * n or len(pcm) == 0:
        out.extend([0] * (n - len(out)))
        return out
    while len(out) < n:
        out.extend(pcm)
    return out[:n]


def windows(pcm, offsets_s):
    return [pcm[o * SR:o * SR + WIN] for o in offsets_s if o * SR + WIN <= len(pcm)]


def keep_loud(ss, rel=-15.0, floor=-50.0):
    if not ss:
        return []
    d = [db(s) for s in ss]
    top = max(d)
    return [s for s, x in zip(ss, d) if x >= max(top + rel, floor)]


def mix(fg, bg, snr_db):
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


def wanted_rfcx(manifests):
    """(recording UUID, start) -> (split, label) for every RFCx clip used by C1/C2."""
    want = {}
    for path in manifests:
        for row in csv.DictReader(open(path)):
            if row["source"] != "rfcx":
                continue
            rec = row.get("recording") or row.get("group")
            m = START_RE.search(row["file"])
            key = (rec, m.group(1))
            val = (row["split"], row["label"])
            if want.setdefault(key, val) != val:
                sys.exit(f"clip {key} has two splits/labels")
    return want


def main():
    esc_dir, bees_dir, man1, man2, out_dir = sys.argv[1:6]
    parquets = sys.argv[6:]
    rng = random.Random(2029)
    for sp in ("training", "testing"):
        shutil.rmtree(os.path.join(out_dir, sp), ignore_errors=True)
        os.makedirs(os.path.join(out_dir, sp))
    man = []

    def emit(split, label, source, group, name, pcm):
        assert len(pcm) == WIN
        write(os.path.join(out_dir, split, f"{label}.{name}.wav"), pcm)
        man.append((split, label, source, group, f"{label}.{name}"))

    # ---- RFCx: the same 3 s clips as the 1 s dataset ----
    want = wanted_rfcx([man1, man2])
    print(f"RFCx clips wanted: {len(want)}")
    done, bg_pool = set(), []
    for p in parquets:
        t = pq.read_table(p, columns=["audio", "label"])
        for a, lab in zip(t.column("audio").to_pylist(), t.column("label").to_pylist()):
            m = REC_RE.match(a["path"])
            if not m:
                continue
            key = (m.group(2), m.group(3))
            if key not in want or key in done:
                continue
            split, label = want[key]
            if label != ("chainsaw" if lab == 0 else "other"):
                sys.exit(f"label mismatch for {key}")
            done.add(key)
            pcm = fit(pcm16k(data=a["bytes"]))
            emit(split, label, "rfcx", key[0], f"rfcx3_{m.group(1)}_{key[0][:8]}_{key[1]}", pcm)
            if split == "training" and label == "other":
                bg_pool.append((key[0][:8], pcm))
        del t
    missing = set(want) - done
    print(f"RFCx clips written: {len(done)}, missing: {len(missing)}")
    rng.shuffle(bg_pool)

    # ---- ESC-50 ----
    other_pool = collections.defaultdict(list)
    fg = {"chainsaw": [], "neg": []}
    for r in csv.DictReader(open(os.path.join(esc_dir, "meta", "esc50.csv"))):
        cat = r["category"]
        if cat != "chainsaw" and cat not in ESC_OTHER:
            continue
        split = "testing" if r["fold"] == "5" else "training"
        base = r["filename"][:-4]
        pcm = pcm16k(os.path.join(esc_dir, "audio", r["filename"]))
        offs = [0, 1, 2] if (cat == "chainsaw" and split == "training") else [0, 2]
        ws = keep_loud(windows(fit(pcm, 5 * SR), offs))
        for i, s in enumerate(ws):
            name = f"esc3_{cat}_{base}_w{i}"
            if cat == "chainsaw":
                emit(split, "chainsaw", "esc50", base, name, s)
                if split == "training":
                    fg["chainsaw"].append((base, s))
            else:
                other_pool[(split, cat)].append((name, s, base))
                if split == "training" and cat in HARD_NEG:
                    fg["neg"].append((f"{cat}_{base}", s))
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
        ws = keep_loud([pcm[i:i + WIN] for i in range(0, len(pcm) - WIN + 1, WIN)]) \
            if len(pcm) >= WIN else [fit(pcm)]
        for i, s in enumerate(ws):
            emit(split, "other", "bees", fn, f"bee3_{fn[:-4]}_w{i}", s)

    # ---- mixes into forest background (training only) ----
    rng.shuffle(fg["neg"])
    k = 0
    for kind, label, reps, items in (("chainsaw", "chainsaw", MIX_CHAINSAW, fg["chainsaw"]),
                                     ("neg", "other", 1, fg["neg"][:MIX_NEG_MAX])):
        for j, (base, s) in enumerate(items):
            for rep in range(reps):
                bid, bg = bg_pool[k % len(bg_pool)]
                k += 1
                snr = rng.uniform(0, 20)
                emit("training", label, "mix", base,
                     f"mix3_{kind}_{base}_{j}_{rep}_bg{bid}_snr{snr:.0f}", mix(s, bg, snr))

    with open(os.path.join(out_dir, "manifest_3s.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["split", "label", "source", "group", "file"])
        w.writerows(man)
    c = collections.Counter((m[0], m[1], m[2]) for m in man)
    for sp in ("training", "testing"):
        for lab in ("chainsaw", "other"):
            parts = {s: c[(sp, lab, s)] for s in ("rfcx", "esc50", "bees", "mix") if c[(sp, lab, s)]}
            print(f"{sp:9} {lab:9} total {sum(parts.values()):5}  {parts}")
    trg = {m[3] for m in man if m[0] == "training"}
    teg = {m[3] for m in man if m[0] == "testing"}
    print("recordings in both training and testing:", len(trg & teg))
    print(f"total clips {len(man)} = {len(man) * 3 / 3600:.2f} h of audio")


if __name__ == "__main__":
    main()
