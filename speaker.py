"""Experimental "only my voice" filter: voice match (speaker embedding vs. your voice print) + a loudness gate.
Each phrase voxel cuts at a pause is checked before it is transcribed; phrases that aren't you are dropped.
  voice print:  ~/.config/voxel/voiceprint.npz (private), built by `uv run speaker.py enroll <your recordings...>`
  model:        WeSpeaker CAM++ (VoxCeleb, ONNX), downloaded once to ~/.cache/voxel/models/
uv run speaker.py enroll a.webm b.webm ...   build the voice print
uv run speaker.py score file ...             print match score and loudness for each file's phrases"""
import os, subprocess, sys, threading, urllib.request
import numpy as np

SR = 16000
MODEL = os.path.expanduser("~/.cache/voxel/models/wespeaker_en_voxceleb_CAM++.onnx")
MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
             "wespeaker_en_voxceleb_CAM%2B%2B.onnx")
PRINT = os.path.expanduser("~/.config/voxel/voiceprint.npz")
MIN_SECONDS = 0.4        # shorter snippets carry too little voice to judge: always kept
SHORT_SECONDS = 1.0      # 0.4-1 s phrases are judged with the lenient SHORT_MATCH (their scores are noisier)
SHORT_MATCH = 0.25       # tuned 2026-12-09: your shortest quiet phrase scored 0.42, a 0.5 s leak of another voice 0.03
_ext, _lock = None, threading.Lock()


def extractor():
    global _ext
    with _lock:
        if _ext is None:
            import sherpa_onnx
            if not os.path.exists(MODEL):
                os.makedirs(os.path.dirname(MODEL), exist_ok=True)
                urllib.request.urlretrieve(MODEL_URL, MODEL + ".part"); os.replace(MODEL + ".part", MODEL)
            _ext = sherpa_onnx.SpeakerEmbeddingExtractor(
                sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=MODEL, num_threads=1))
    return _ext


def embed(pcm):
    """int16 16 kHz mono -> unit-length voice embedding."""
    ext = extractor(); s = ext.create_stream()
    s.accept_waveform(SR, (pcm.astype(np.float32) / 32768).tolist()); s.input_finished()
    v = np.array(ext.compute(s), np.float32)
    return v / (np.linalg.norm(v) + 1e-9)


def level_db(pcm):
    """Loudness of the speech in a phrase: dBFS of its loudest 30% of 20 ms frames (ignores the gaps)."""
    a = pcm.astype(np.float32) / 32768; n = len(a) // 320
    if n == 0: return -100.0
    rms = np.sqrt(np.mean(a[:n * 320].reshape(n, 320) ** 2, axis=1) + 1e-12)
    return float(20 * np.log10(np.mean(np.sort(rms)[-max(1, int(n * 0.3)):])))


def load_print():
    try:
        d = np.load(PRINT); return d["v"], float(d["level"])
    except (OSError, KeyError, ValueError):
        return None, None


class Filter:
    """keep(pcm) -> (keep?, score, level dB). Thresholds: `match` (cosine) and `quieter` (dB below your usual level)."""
    def __init__(self, match=0.38, quieter=18.0):
        self.v, self.level = load_print()
        self.match, self.quieter = match, quieter

    def ready(self): return self.v is not None

    def keep(self, pcm):
        lv = level_db(pcm)
        if self.v is None: return True, None, lv
        if lv < self.level - self.quieter: return False, None, lv        # far quieter than you: someone across the room
        if len(pcm) < MIN_SECONDS * SR: return True, None, lv
        score = float(embed(pcm) @ self.v)
        return score >= (min(self.match, SHORT_MATCH) if len(pcm) < SHORT_SECONDS * SR else self.match), score, lv


def load_audio(path):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.int16)


def phrases(pcm, pause_ms=500):
    """Split a recording into phrases the way voxel does (Silero VAD pauses)."""
    from core import Segmenter
    seg = Segmenter(pause_ms); out = []
    for i in range(0, len(pcm), 1600): out += seg.feed(pcm[i:i + 1600].tobytes())
    last = seg.finish()
    return [seg[2] for seg in out + ([last] if last else [])]               # (start, end, int16 pcm)


def enroll(paths):
    """Voice print = mean embedding of your phrases (outliers, e.g. a phrase with someone else in it, dropped)."""
    vs, levels = [], []
    for p in paths:
        for ph in phrases(load_audio(p)):
            if len(ph) >= 1.5 * SR: vs.append(embed(ph)); levels.append(level_db(ph))
    if len(vs) < 5: sys.exit(f"only {len(vs)} usable phrases; give more recordings")
    V = np.array(vs); c = V.mean(0); c /= np.linalg.norm(c)
    sims = V @ c; keep = sims >= np.percentile(sims, 10)                   # drop the 10% least like the rest
    c = V[keep].mean(0); c /= np.linalg.norm(c)
    os.makedirs(os.path.dirname(PRINT), exist_ok=True)
    np.savez(PRINT + ".tmp.npz", v=c, level=np.median(np.array(levels)[keep]), n=int(keep.sum()))
    os.chmod(PRINT + ".tmp.npz", 0o600); os.replace(PRINT + ".tmp.npz", PRINT)
    print(f"voice print from {int(keep.sum())} phrases, usual level {np.median(np.array(levels)[keep]):.1f} dBFS -> {PRINT}")


if __name__ == "__main__":
    cmd, files = sys.argv[1], sys.argv[2:]
    if cmd == "enroll": enroll(files)
    elif cmd == "score":
        f = Filter()
        for p in files:
            for ph in phrases(load_audio(p)):
                k, s, lv = f.keep(ph)
                print(f"{'keep' if k else 'DROP'}  score {'  -  ' if s is None else f'{s:.2f}'}  level {lv:6.1f} dB  "
                      f"{len(ph) / SR:4.1f}s  {os.path.basename(p)}")
