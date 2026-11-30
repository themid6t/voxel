# dictd

Self-hosted hold-to-talk dictation for Linux (KDE Plasma on Wayland). Speech-to-text happens while you are still talking.

Hold **Ctrl+Meta** and talk. Each time you pause for half a second, dictd sends that phrase to your speech-to-text
server and transcribes it in the background. When you let go, only the last phrase is left to do. The joined text,
in lowercase, is pasted wherever your cursor is.

Measured on a Raspberry Pi 5 running Parakeet TDT 0.6B v2 (int8), the text lands **about 0.7s after you let go**,
however long you spoke:

| Approach | Typical time to text after release | Slowest 10% | Worst |
|---|---|---|---|
| Send whole recording on release | 1.00s | 3.09s | 9.75s |
| dictd (500ms pause cuts) | **0.68s** | **0.95s** | **1.36s** |

These were measured with `bench.py` on 126 real dictations. A 53s paragraph took 0.88s with dictd against 9.6s whole.

## Keys
| Do this | What happens |
|---|---|
| Hold **Ctrl+Meta**, talk, let go | Dictate; the text is pasted when you let go |
| Tap Ctrl+Meta twice quickly | Hands-free: keeps recording with no keys held. Tap once more to stop and paste |
| **Esc** while hands-free | Cancel; nothing is pasted. Hands-free also stops by itself (and pastes) after 60s without speech |
| **Ctrl+Meta+V** | Paste the last dictation again (e.g. it landed in the wrong window) |
| Right-click the pill | Menu with the options below |

Esc doesn't cancel while you're holding Ctrl+Meta, because Ctrl+Meta+Esc is KDE's "Kill Window" shortcut.

## Text clean-up (no extra delay; all local)
- **Word list:** `~/.config/dictd/words.txt` (created on first run, with instructions; menu → *Edit word list…*).
  - A line like `wrong phrase => right phrase` replaces that phrase.
  - A plain word like `tailscale` is the correct spelling. It also fixes the word when it comes out split up, e.g. "tail scale" or "tail-scale".
  - Changes apply on the next dictation, without a restart.
- **Filler words** (uh, um, er, hmm, ...) are kept by default. Turn *Keep filler words* off in the menu to drop them.
- **Times:** "at 430" becomes "at 4:30", and "1015 am" becomes "10:15 am". This only happens after at/by/around/until/before/after,
  or before am/pm/o'clock, so "room 430" and "430 rupees" are left alone. Menu → *Format times* turns it off.

## How it behaves
- **Cuts happen only at pauses.** Speak 60s without a gap and it is sent as one piece. That is slower, but no words get cut mid-way.
- **Silence is never sent.** Trailing silence is dropped, and taps shorter than 0.3s are ignored.
- **Other shortcuts still work.** Pressing another key within 1s of starting (e.g. Ctrl+Meta+arrow) cancels the recording,
  so that shortcut goes through.
- **Pasting:** Ctrl+Shift+V in terminals, Ctrl+V elsewhere. It never presses Enter.
  - The text stays on the clipboard, so you can paste it again by hand.
  - Back-to-back dictations paste in order, each followed by a space.
- **Two servers:** a primary and an optional fallback.
  - A dead server is detected within 3s, and the fallback is then preferred for 60s.
  - If both fail, you get a notification and the audio is saved to `~/.local/share/dictd/failed-*.wav`.
- **History:** every dictation is logged to `~/.local/share/dictd/history.log`, which keeps the last 5000 lines.
- **Connection:** opened the moment you press the keys, and reused for every phrase of that dictation.

### Overlay
A small pill on the right edge of the screen, halfway down and standing vertically. It never takes keyboard focus.

- **Move it:** drag it anywhere. Near the left or right edge it turns vertical and snaps to the edge;
  near the top or bottom it docks there horizontally; elsewhere it floats. A docked pill grows out of its edge.
  The spot is saved in `~/.config/dictd/overlay.json`.
- **Reset it:** double-click the pill (or menu → *Reset position*) to send it back to the right edge.
- **Styles:** 21 looks, from the full-size pill to tiny ones (Ember Dot, LED Square, a glowing Ember Line on the edge).
  Right-click → *Style* to switch; it plays a 2-second preview and remembers your choice (`overlay.json`).
  `uv run overlay.py --demo "Ember Dot"` shows one cycling through every state. They live in `styles.py`.
- **Right-click menu:**
  - pause dictation (the pill turns amber; pausing always ends when dictd restarts);
  - filler words, times, and pause music while dictating (Spotify, browsers, VLC...; on by default), saved in `~/.config/dictd/settings.json`;
  - paste last dictation, edit the word list, open history, reset position.
- **Hides while idle** when the active window is full-screen (video, presentations).

- **Idle:** a dim lozenge. **Paused:** amber. **Recording:** a tiny red dot at the top; in hands-free it slowly pulses.
- **Recording:** a black pill whose white bars follow your voice.
- **Processing:** pulsing dots.
- **Heard nothing:** a quick red blip, then back to idle.
- **Notes:** short messages such as "copied to clipboard" or "servers unreachable".

Preview every state with `uv run overlay.py --demo`.

## Setup
1. **Speech-to-text server.** Use any OpenAI-compatible `/v1/audio/transcriptions` server.
   We use [speaches](https://github.com/speaches-ai/speaches) with `istupakov/parakeet-tdt-0.6b-v2-onnx`
   (int8), aliased as model `parakeet`. A Raspberry Pi 5 handles it with about 2 GB of RAM.
2. **Laptop requirements:**
   - your user in the `input` group (to read the hotkey and type the paste);
   - `parec` (PipeWire/PulseAudio), `wl-copy`, [`kdotool`](https://github.com/jinliu/kdotool) (detects terminals),
     and [`uv`](https://docs.astral.sh/uv/).
3. **Install:**
   ```
   git clone https://github.com/themid6t/dictd ~/dictd && cd ~/dictd && uv sync
   # edit DICTD_PRIMARY in dictd.service, then:
   cp dictd.service ~/.config/systemd/user/ && systemctl --user enable --now dictd
   ```

## Settings
Settings are environment variables in the service file. Run `systemctl --user restart dictd` after changing them.

| Variable | Default | What it does |
|---|---|---|
| `DICTD_PRIMARY` | `http://localhost:8000/v1` | Main STT server |
| `DICTD_FALLBACK` | none | Server used when the main one fails |
| `DICTD_HOTKEY` | `ctrl+meta` | Any of `ctrl`, `meta`, `alt`, `shift` joined by `+` |
| `DICTD_PAUSE_MS` | `500` | Pause length that cuts a phrase. `700` gives fewer stray full stops but a slower worst case |
| `DICTD_OVERLAY` | `1` | Set to `0` to hide the pill |

Live log: `journalctl --user -u dictd -f`

## Known trade-offs
- **Stray full stops.** The model adds a full stop at some pauses, e.g. "his dog. and two kids", at about half of the cuts.
  dictd removes the full stop when the next phrase starts lowercase or with a joining word ("and", "or", "like", ...).
  On 207 real cuts, this removed 69 of 114 stray full stops and wrongly dropped 13 of 93 real ones.
- **Small word differences.** About 6% of words differ from transcribing the whole recording at once. They are mostly fillers ("uh", "like"), and the difference goes both ways.

## Files
- `dictd.py`: the service (keys, mic, pause segmentation, transcription queue, paste).
- `core.py`: Silero VAD pause segmenter and keep-alive HTTP client. `uv run core.py file.wav` runs a self-check.
- `text.py`: word list, filler words, times. `uv run text.py` runs its self-check.
- `overlay.py`: the pill (PyQt6, runs as a child process). `styles.py`: its 21 looks.
- Tests:
  - `bench.py`: replays recordings to tune `DICTD_PAUSE_MS`.
  - `test_session.py`: plays a file as the mic.
  - `test_paste.py`: checks pasting into konsole and kate.
  - `test_e2e.py`: drives the live service through a virtual mic and keyboard (`E2E_LOCK=1` for hands-free).
  - `test_keys.py`: every hotkey case (hold, tap, lock, Ctrl+Meta+V, Esc, other shortcuts).

`silero_vad.onnx` is [Silero VAD](https://github.com/snakers4/silero-vad) v5 (MIT).
