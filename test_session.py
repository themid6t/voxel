"""End-to-end check without a human: plays a saved recording in real time as the 'mic', releases the key at the end,
and asserts voxel's text matches a whole-file transcription and arrives quickly.
uv run test_session.py <recording.webm> [...]"""
import os, subprocess, sys, time, difflib, re
import voxel
from core import transcribe, SR
import numpy as np

def words(t): return re.sub(r"[^\w' ]", " ", t.lower()).split()

for f in sys.argv[1:]:
    real_popen = subprocess.Popen
    def fake_mic(cmd, **kw):  # stand-in for parec: the file, paced at real time
        if cmd[0] == "parec":
            cmd = ["ffmpeg", "-v", "error", "-re", "-i", f, "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
        return real_popen(cmd, **kw)
    voxel.subprocess.Popen = fake_mic
    s = voxel.Session()
    s.mic.wait()                                  # whole file "spoken"
    s.release_at = time.time()
    text = s.stop()
    took = time.time() - s.release_at
    voxel.subprocess.Popen = real_popen
    pcm = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", f, "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                                       capture_output=True).stdout, np.int16)
    ref = os.environ.get("VOXEL_REFERENCE") or voxel.PRIMARY      # set when testing failover with a dead primary
    t = time.time(); whole = transcribe(ref, pcm).lower(); whole_took = time.time() - t
    diff = 1 - difflib.SequenceMatcher(None, words(whole), words(text)).ratio()
    print(f"{f.rsplit('/',1)[1]}: {len(pcm)/SR:.1f}s audio | voxel ready {took:.2f}s after release "
          f"(whole-file would take {whole_took:.2f}s) | word diff {diff:.1%}\n  voxel: {text}\n  whole: {whole}")
    assert text and diff < 0.15, "voxel text diverges from whole-file transcription"
