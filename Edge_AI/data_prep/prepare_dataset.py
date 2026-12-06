#!/usr/bin/env python3
"""Build the SylvaEcho sound dataset for Edge Impulse.

Turns ESC-50 clips and the Mendeley bee-buzz recordings into 1 s, 16 kHz,
mono, 16-bit WAV clips, the same format the node's PDM mic produces.
The label is the part of each file name before the first dot, so Edge Impulse
can read it with "Infer from filename".

Honest split: ESC-50 fold 5 and every fifth bee individual go to testing/,
so no recording is ever in both training and testing.

Usage: python3 -I prepare_dataset.py <esc50_dir> <bees_dir> <out_dir>
Needs ffmpeg on PATH. Standard library only.
"""
import array
import csv
import math
import os
import random
import re
import shutil
import subprocess
import sys
import wave

SR = 16000          # node sample rate
SEG = SR            # 1 s clips, the node's clip length
REL_DB = -15.0      # keep a segment if within 15 dB of the clip's loudest one
ABS_DB = -50.0      # ...and louder than -50 dBFS (drops ESC-50 zero padding)
TEST_FOLD = 5

# ESC-50 category -> SylvaEcho class
ESC_MAP = {
    "chainsaw": "chainsaw",
    "insects": "buzz",
    "chirping_birds": "bird",
    "crow": "bird",
    "rain": "rain",
    # background: forest ambience plus machines that are NOT chainsaws
    "wind": "background",
    "crickets": "background",
    "frog": "background",
    "engine": "background",
    "helicopter": "background",
    "footsteps": "background",
}
# training hop: 0.5 s overlap for the small classes, 1 s for background
HOP_TRAIN = {"chainsaw": SR // 2, "buzz": SR // 2, "bird": SR // 2,
             "rain": SR // 2, "background": SR}
BG_CAP_PER_SOURCE = 90   # keep background from swamping the other classes


def load_pcm(path):
    """Decode any audio file to 16 kHz mono int16 samples with ffmpeg."""
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(SR),
         "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"],
        check=True, capture_output=True).stdout
    a = array.array("h")
    a.frombytes(raw)
    return a


def rms_db(a):
    if not a:
        return -120.0
    s = sum(x * x for x in a) / len(a)
    return 10 * math.log10(s / 32768.0 ** 2 + 1e-12)


def segments(pcm, hop):
    out = []
    for start in range(0, len(pcm) - SEG + 1, hop):
        out.append(pcm[start:start + SEG])
    return out


def keep_loud(segs):
    if not segs:
        return []
    dbs = [rms_db(s) for s in segs]
    top = max(dbs)
    return [s for s, d in zip(segs, dbs) if d >= max(top + REL_DB, ABS_DB)]


def loop_to_1s(pcm):
    """Short bee events (0.2-1 s): repeat the buzz with a 10 ms crossfade."""
    if len(pcm) >= SEG:
        return [pcm[:SEG]]
    fade = min(160, len(pcm) // 4)
    out = array.array("h", pcm)
    while len(out) < SEG:
        nxt = pcm
        for i in range(fade):          # crossfade the joint
            w = i / fade
            out[-fade + i] = int(out[-fade + i] * (1 - w) + nxt[i] * w)
        out.extend(nxt[fade:])
    return [out[:SEG]]


def write_wav(path, pcm):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main():
    esc_dir, bees_dir, out_dir = sys.argv[1:4]
    random.seed(2026)
    for split in ("training", "testing"):
        d = os.path.join(out_dir, split)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
    manifest = []

    # ---- ESC-50 ----
    meta = os.path.join(esc_dir, "meta", "esc50.csv")
    bg_pool = {}   # (split, category) -> list of (name, pcm)
    for r in csv.DictReader(open(meta)):
        cat = r["category"]
        if cat not in ESC_MAP:
            continue
        label = ESC_MAP[cat]
        split = "testing" if int(r["fold"]) == TEST_FOLD else "training"
        hop = SEG if split == "testing" else HOP_TRAIN[label]
        pcm = load_pcm(os.path.join(esc_dir, "audio", r["filename"]))
        segs = keep_loud(segments(pcm, hop))
        base = os.path.splitext(r["filename"])[0]
        named = [(f"{label}.esc_{cat}_{base}_s{i}", s)
                 for i, s in enumerate(segs)]
        if label == "background":
            bg_pool.setdefault((split, cat), []).extend(named)
        else:
            for name, s in named:
                write_wav(os.path.join(out_dir, split, name + ".wav"), s)
                manifest.append((split, label, "esc50", cat, name))

    for (split, cat), items in sorted(bg_pool.items()):
        cap = BG_CAP_PER_SOURCE if split == "training" else BG_CAP_PER_SOURCE // 3
        random.shuffle(items)
        for name, s in items[:cap]:
            write_wav(os.path.join(out_dir, split, name + ".wav"), s)
            manifest.append((split, "background", "esc50", cat, name))

    # ---- Mendeley bee buzzes (flight + floral) ----
    for fn in sorted(os.listdir(bees_dir)):
        if not fn.endswith(".wav"):
            continue
        # B_ = floral buzz, V_ = flight ("voo"); then species, individual, event
        m = re.match(r"[BV]_([A-Za-z]+)_([A-Za-z]+)_(\d+)_(\d+)_(\d+)\.wav", fn)
        indiv = int(m.group(3)) if m else 1
        split = "testing" if indiv % 5 == 0 else "training"
        pcm = load_pcm(os.path.join(bees_dir, fn))
        if len(pcm) >= SEG:
            hop = SEG if split == "testing" else SEG // 2
            segs = keep_loud(segments(pcm, hop))
        else:
            segs = loop_to_1s(pcm)
        base = os.path.splitext(fn)[0]
        for i, s in enumerate(segs):
            name = f"buzz.bee_{base}_s{i}"
            write_wav(os.path.join(out_dir, split, name + ".wav"), s)
            manifest.append((split, "buzz", "mendeley_bees", "bee", name))

    with open(os.path.join(out_dir, "manifest.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["split", "label", "dataset", "source_class", "file"])
        w.writerows(manifest)

    # ---- summary ----
    from collections import Counter
    c = Counter((s, l) for s, l, *_ in manifest)
    labels = sorted({l for _, l in c})
    print(f"{'label':<12}{'training':>10}{'testing':>10}")
    for l in labels:
        print(f"{l:<12}{c[('training', l)]:>10}{c[('testing', l)]:>10}")
    print(f"{'TOTAL':<12}{sum(v for (s, _), v in c.items() if s == 'training'):>10}"
          f"{sum(v for (s, _), v in c.items() if s == 'testing'):>10}")


if __name__ == "__main__":
    main()
