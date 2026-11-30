"""Shared pieces: streaming pause segmenter (Silero VAD) and the transcription client."""
import io, json, os, re, threading, time, uuid, wave, http.client, urllib.parse
import numpy as np
import onnxruntime as ort

SR = 16000
FRAME = 512                      # 32 ms at 16 kHz (Silero v5 frame size)
FRAME_MS = FRAME * 1000 // SR
HERE = os.path.dirname(os.path.abspath(__file__))


_SESSION = None


class Vad:
    """Silero VAD v5, one 512-sample frame at a time. Model loads once per process (not per dictation)."""
    def __init__(self):
        global _SESSION
        if _SESSION is None:
            o = ort.SessionOptions(); o.intra_op_num_threads = 1; o.inter_op_num_threads = 1
            _SESSION = ort.InferenceSession(os.path.join(HERE, "silero_vad.onnx"), o, providers=["CPUExecutionProvider"])
        self.s = _SESSION
        self.reset()

    def reset(self):
        self.state = np.zeros((2, 1, 128), np.float32)
        self.ctx = np.zeros((1, 64), np.float32)

    def __call__(self, frame_f32):
        x = np.concatenate([self.ctx, frame_f32[None, :]], axis=1)
        out, self.state = self.s.run(None, {"input": x, "state": self.state, "sr": np.array(SR, np.int64)})
        self.ctx = x[:, -64:]
        return float(out[0][0])


class Segmenter:
    """Feed int16 PCM; emits segments cut ONLY in the middle of pauses >= pause_ms. No length cap."""
    def __init__(self, pause_ms=500, on=0.5, off=0.35):
        self.vad, self.pause_frames = Vad(), max(1, pause_ms // FRAME_MS)
        self.on, self.off = on, off
        self.buf, self.n = np.zeros(SR * 30, np.int16), 0   # everything recorded so far (grows by doubling)
        self.pending = np.zeros(0, np.int16)
        self.seg_start = 0                 # sample index where the current segment begins
        self.speaking = False
        self.speech_in_seg = 0             # speech frames in current segment
        self.silence_run = 0               # consecutive non-speech frames
        self.last_speech_end = 0           # sample index after the last speech frame

    def feed(self, data):
        """Add PCM; returns list of (start_sample, end_sample, int16 array) completed segments."""
        out = []
        self.pending = np.concatenate([self.pending, np.frombuffer(data, np.int16) if isinstance(data, bytes) else data])
        while len(self.pending) >= FRAME:
            fr, self.pending = self.pending[:FRAME], self.pending[FRAME:]
            pos = self.n
            if self.n + FRAME > len(self.buf):
                self.buf = np.concatenate([self.buf, np.zeros(len(self.buf), np.int16)])
            self.buf[pos:pos + FRAME] = fr; self.n += FRAME
            p = self.vad(fr.astype(np.float32) / 32768)
            self.speaking = p >= self.on or (self.speaking and p >= self.off)
            if self.speaking:
                self.speech_in_seg += 1; self.silence_run = 0; self.last_speech_end = pos + FRAME
            else:
                self.silence_run += 1
                if self.speech_in_seg and self.silence_run == self.pause_frames:
                    # Cut now (pause confirmed) at the middle of the silence so far; keeps padding both sides.
                    cut = self.last_speech_end + (pos + FRAME - self.last_speech_end) // 2
                    out.append((self.seg_start, cut, self.buf[self.seg_start:cut].copy()))
                    self.seg_start, self.speech_in_seg = cut, 0
        return out

    def finish(self, tail_pad_ms=300):
        """Final segment on key release; None if it holds no speech (trailing silence is never sent)."""
        if not self.speech_in_seg:
            return None
        end = min(self.n, self.last_speech_end + SR * tail_pad_ms // 1000)
        return (self.seg_start, end, self.buf[self.seg_start:end].copy())

    @property
    def pcm(self):
        return self.buf[:self.n]

    def silent_for(self):
        """Seconds since the last speech (or since the start, if none yet)."""
        return (self.n - self.last_speech_end) / SR


def wav_bytes(pcm):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm.tobytes())
    return b.getvalue()


_BAD = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")   # control/escape chars, lone surrogates


def safe_text(t):
    """The server's reply is untrusted: it gets pasted. Strip control and escape characters (so no newlines, carriage
    returns or terminal escapes can come from it), cap the length, never fail on a non-string."""
    return " ".join(_BAD.sub(" ", t if isinstance(t, str) else "")[:20000].split())


class Conn:
    """Keep-alive HTTP connection to one OpenAI-compatible server, reused for every phrase of a dictation.
    warm() connects ahead of the first phrase. A reused socket the server already closed (uvicorn drops idle
    keep-alives after ~5 s) is retried once on a fresh connection, so it never counts as the server failing.
    Dead/unreachable server: fails within connect_timeout. Stalled upload/response: within a timeout scaled to
    the audio length (a healthy Pi needs ~0.2 s per second of audio)."""
    def __init__(self, base_url, model="parakeet", connect_timeout=3):
        self.u = urllib.parse.urlsplit(base_url.rstrip("/") + "/audio/transcriptions")
        self.model, self.connect_timeout, self.c, self.lock = model, connect_timeout, None, threading.Lock()

    def _open(self):
        cls = http.client.HTTPSConnection if self.u.scheme == "https" else http.client.HTTPConnection
        c = cls(self.u.hostname, self.u.port, timeout=self.connect_timeout); c.connect()
        return c

    def warm(self):
        """Connect now. Returns False if the server can't be reached."""
        with self.lock:
            if self.c is None:
                try: self.c = self._open()
                except OSError: return False
            return True

    def close(self):
        with self.lock:
            if self.c: self.c.close(); self.c = None

    def transcribe(self, pcm, timeout=None):
        timeout = timeout or 3 + len(pcm) / SR * 0.6
        bnd = uuid.uuid4().hex
        body = b"".join([
            f"--{bnd}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n{self.model}\r\n".encode(),
            f"--{bnd}\r\nContent-Disposition: form-data; name=\"response_format\"\r\n\r\njson\r\n".encode(),
            f"--{bnd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.wav\"\r\nContent-Type: audio/wav\r\n\r\n".encode(),
            wav_bytes(pcm), f"\r\n--{bnd}--\r\n".encode()])
        with self.lock:
            for attempt in (0, 1):
                reused = self.c is not None
                try:
                    if self.c is None: self.c = self._open()
                    self.c.sock.settimeout(timeout)
                    self.c.request("POST", self.u.path, body, {"Content-Type": f"multipart/form-data; boundary={bnd}"})
                    r = self.c.getresponse(); data = r.read(1_000_000)
                    if r.status != 200:
                        raise RuntimeError(f"HTTP {r.status}: {data[:200]!r}")
                    if r.will_close: self.c.close(); self.c = None
                    return safe_text(json.loads(data).get("text", ""))
                except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError,
                        http.client.CannotSendRequest, http.client.ResponseNotReady) as ex:
                    if self.c: self.c.close()
                    self.c = None
                    if not reused or attempt: raise                    # a fresh connection failed: real failure
                except Exception:
                    if self.c: self.c.close()
                    self.c = None
                    raise


def transcribe(base_url, pcm, model="parakeet", timeout=None, connect_timeout=3):
    """One-off request (bench/tests)."""
    c = Conn(base_url, model, connect_timeout)
    try: return c.transcribe(pcm, timeout)
    finally: c.close()


# A phrase cut at a pause often comes back ending in "." even mid-sentence. Drop it when the next phrase
# starts lowercase or with a joining word. Measured on 207 real cuts: removes 69/114 stray, 13/93 real ones.
GLUE = {"and", "or", "uh", "um", "like", "to", "in", "from", "of", "with"}


def join(texts):
    out = [t for t in texts if t]
    for i in range(len(out) - 1):
        nxt = out[i + 1].split()[0].strip(",.?!").lower()
        if out[i].endswith(".") and not out[i].endswith("..") and (out[i + 1][0].islower() or nxt in GLUE):
            out[i] = out[i][:-1]
    return " ".join(out).strip()


if __name__ == "__main__":  # self-check: join rules, then segmenter cuts only at pauses, never mid-speech
    assert join(["his dog.", "And two kids.", "", "So we left."]) == "his dog And two kids. So we left."
    assert join(["wait...", "and"]) == "wait... and"
    import subprocess, sys
    f = sys.argv[1]
    pcm = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", f, "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                                       capture_output=True, check=True).stdout, np.int16)
    s = Segmenter(500); segs = []
    for i in range(0, len(pcm), 1600):
        segs += s.feed(pcm[i:i + 1600])
    last = s.finish()
    segs += [last] if last else []
    assert all(a < b for a, b, _ in segs) and all(segs[i][1] == segs[i + 1][0] for i in range(len(segs) - 1))
    print(len(pcm) / SR, "s ->", [(round(a / SR, 2), round(b / SR, 2)) for a, b, _ in segs])
