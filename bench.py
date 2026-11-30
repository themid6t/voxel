"""Step 1: replay saved OpenWhispr recordings through the live segmenter and measure what voxel would do.
uv run bench.py [pause_ms ...]   -> per pause: release-to-text, cut rate, word diff vs whole-file, stray full stops."""
import glob, os, re, subprocess, sys, time, json, difflib
import numpy as np
from core import SR, Segmenter, transcribe, join

PI = os.environ.get("VOXEL_PRIMARY", "http://localhost:8000/v1")
AUDIO = os.path.expanduser("~/.config/open-whispr/audio")
CACHE = os.path.join(os.path.dirname(__file__), ".bench_cache.json")
cache = json.load(open(CACHE)) if os.path.exists(CACHE) else {}


def load(f):
    return np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", f, "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                                        capture_output=True, check=True).stdout, np.int16)


def tx(key, pcm):
    """Transcribe with timing, cached so pause sweeps reuse identical segments."""
    if key not in cache:
        t = time.time(); text = transcribe(PI, pcm, timeout=300); cache[key] = [text, time.time() - t]
    return cache[key]


def words(t):
    return re.sub(r"[^\w' ]", " ", t.lower()).split()


def recordings():
    out = []
    for f in sorted(glob.glob(f"{AUDIO}/*.webm"), key=lambda p: int(p.rsplit("-", 1)[1][:-5])):
        if int(f.rsplit("-", 1)[1][:-5]) < 20:   # before the mic-gain fix: clipped audio
            continue
        pcm = load(f)
        if len(pcm) < 1.5 * SR:
            continue
        out.append((os.path.basename(f), pcm))
    return out


def run(pause_ms, recs):
    rel, cut_recs, wer_n, wer_d, stray, joins = [], 0, 0, 0, 0, 0
    for name, pcm in recs:
        full, _ = tx(f"{name}|full", pcm)
        s, segs = Segmenter(pause_ms), []
        for i in range(0, len(pcm), 1600):             # 100 ms chunks, like the live mic
            segs += s.feed(pcm[i:i + 1600])
        last = s.finish()
        segs += [last] if last else []
        if not segs:
            continue
        cut_recs += len(segs) > 1
        # Replay in time: a segment is ready when its pause was confirmed (end + pause) or at release (last one).
        dur, done, texts = len(pcm) / SR, 0.0, []
        for k, (a, b, seg) in enumerate(segs):
            text, took = tx(f"{name}|{a}|{b}", seg)
            ready = dur if k == len(segs) - 1 else min(dur, b / SR + pause_ms / 2000)
            done = max(done, ready) + took
            texts.append(text)
        rel.append(done - dur)
        joined = join(texts)
        sm = difflib.SequenceMatcher(None, words(full), words(joined))
        wer_n += sum(max(i2 - i1, j2 - j1) for op, i1, i2, j1, j2 in sm.get_opcodes() if op != "equal")
        wer_d += len(words(full))
        for t in texts[:-1]:
            joins += 1; stray += t.endswith(".")
        json.dump(cache, open(CACHE, "w"))
    rel.sort()
    p = lambda q: rel[min(len(rel) - 1, int(q * len(rel)))]
    return dict(pause_ms=pause_ms, recordings=len(rel), with_cuts=cut_recs,
                release_median=round(p(.5), 2), release_p90=round(p(.9), 2), release_max=round(rel[-1], 2),
                word_diff_vs_whole=f"{100 * wer_n / max(1, wer_d):.1f}%", joins=joins, joins_ending_in_period=stray)


if __name__ == "__main__":
    recs = recordings()
    base = sorted((tx(f"{n}|full", p)[1] for n, p in recs))
    print(f"{len(recs)} clean recordings; today's release-to-text (whole file) median {base[len(base)//2]:.2f}s, "
          f"p90 {base[int(.9*len(base))]:.2f}s, max {base[-1]:.2f}s")
    for pm in [int(a) for a in sys.argv[1:]] or [300, 500, 700]:
        print(run(pm, recs))
