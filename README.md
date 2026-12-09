# voxel

Self-hosted hold-to-talk dictation for Linux (KDE Plasma on Wayland). Speech-to-text happens while you are still talking.

![voxel's pill in a few of its styles: idle, recording, transcribing](docs/preview.gif)

Hold **Ctrl+Meta** and talk. Each time you pause for half a second, voxel sends that phrase to your speech-to-text
server and transcribes it in the background. When you let go, only the last phrase is left to do. The joined text,
in lowercase, is pasted wherever your cursor is.

Measured on a Raspberry Pi 5 running Parakeet TDT 0.6B v2 (int8), the text lands **about 0.7s after you let go**,
however long you spoke:

| Approach | Typical time to text after release | Slowest 10% | Worst |
|---|---|---|---|
| Send whole recording on release | 1.00s | 3.09s | 9.75s |
| voxel (500ms pause cuts) | **0.68s** | **0.95s** | **1.36s** |

These were measured with `bench.py` on 126 real dictations. A 53s paragraph took 0.88s with voxel against 9.6s whole.

## Keys
| Do this | What happens |
|---|---|
| Hold **Ctrl+Meta**, talk, let go | Dictate; the text is pasted when you let go |
| Tap Ctrl+Meta twice quickly | Hands-free: keeps recording with no keys held. Tap once more to stop and paste |
| **Esc** while recording | Cancel; nothing is pasted. Hands-free also stops by itself (and pastes) after 60s without speech |
| **Ctrl+Meta+V** | Paste the last dictation again (e.g. it landed in the wrong window) |
| Right-click the pill | Menu with the options below |

**Every key is configurable:** right-click → *Keys*, pick one, press the new key(s).
They are saved under `"keys"` in `~/.config/voxel/settings.json`:
`{"hold": "ctrl+meta", "hold2": "", "repaste": "v", "cancel": "esc"}`.
- Any key works: a chord (`ctrl+alt`), a single key (`rightalt`, `capslock`, `f13`) or a mouse button (`side`, `extra`).
- `hold2` is an optional second dictation key that works alongside the first, e.g. a mouse side button.
  voxel only listens and never blocks keys, so the button still does its usual job (e.g. browser "back").
  To avoid that, remap it to an unused key such as `f13` with keyd and use that key instead.

KDE binds Ctrl+Meta+Esc to "Kill Window"; move that shortcut (we use Ctrl+Meta+Shift+Esc) so Esc can cancel.

## Text clean-up (no extra delay; all local)
- **Word list:** `~/.config/voxel/words.txt` (created on first run, with instructions; menu → *Edit word list…*).
  - A line like `wrong phrase => right phrase` replaces that phrase.
  - A plain word like `tailscale` is the correct spelling. It also fixes the word when it comes out split up, e.g. "tail scale" or "tail-scale".
  - Changes apply on the next dictation, without a restart.
- **Filler words** (uh, um, er, hmm, ...) are kept by default. Turn *Keep filler words* off in the menu to drop them.
- **Times:** "at 430" becomes "at 4:30", and "1015 am" becomes "10:15 am". This only happens after at/by/around/until/before/after,
  or before am/pm/o'clock, so "room 430" and "430 rupees" are left alone. Menu → *Format times* turns it off.

## Voice commands
Say them as their own phrase, with a pause before and after, so normal sentences never trigger them. Menu → *Voice commands* turns them off.
- **"new line"** / **"new paragraph"**: a line break or a blank line.
- **"send it"** or **"press enter"** at the end: pastes, then presses Enter.
- **"scratch that"**: deletes the phrase before it.

## Per-app rules
*Press Enter after pasting* in the menu is the master switch: off means voxel never presses Enter
(except when you say "send it"), on means it presses Enter everywhere, terminals included.
`"apps"` in `~/.config/voxel/settings.json` fine-tunes this per window class (first match wins):
```json
"apps": {"thunderbird": {"case": "sentence"}, "konsole": {"enter": false}}
```
- `enter: false`: never press Enter in that app, even with the switch on.
- `case`: `lower` (default), `sentence` (capital after . ? !) or `as-is` (the model's own casing).
- `space`: add the trailing space (default true).

**Terminals:** text is always pasted as one line, and "send it" never presses Enter there. Text from the server
can't contain line breaks or escape codes, so it can't run anything by itself.

## Fix and learn
Right-click → *Fix last dictation…* (or double-click the hover note) opens a small editor with the last text.
- **Saving:** puts the corrected text on the clipboard (Ctrl+Meta+V pastes it) and corrects the history.
- **Learning:** adds each changed word or short phrase to your word list as `wrong => right`, so the same mistake is fixed from then on.

## Stats
The menu's first line shows today's words and time saved compared with typing at 40 wpm.
*Open stats…* opens a private dashboard (a local file, never uploaded) for today, 7 days, 30 days or everything:
time saved, words, daily streak, words per day, a weekday × hour heat map, which apps you dictate into,
wait-time spread and speaking speed, your most-used words, word-list fixes, and a searchable list of every dictation.
The page is `stats_page.html` filled with your history.

## Experimental: only my voice
Menu → *Experimental → Only my voice* (off by default) drops phrases that aren't you, before they're transcribed:
- **Voice match:** each phrase (1s or longer) is compared with your voice print. `speaker.py`, WeSpeaker CAM++ model, about 40 ms per phrase, run alongside transcription so it adds no wait.
- **Loudness gate:** phrases far quieter than your usual level (someone across the room) are dropped.
- **Setup:** build your voice print once with `uv run speaker.py enroll <your recordings…>`; it's saved privately in `~/.config/voxel/voiceprint.npz`.
- **Short phrases:** 0.4–1s phrases need only a 0.25 match; anything shorter is always kept.
- **Safety net:** when the filter dropped something, menu → *Paste last without voice filter* pastes the full dictation.
  If a whole dictation was dropped the pill says "only other voices heard".
- **Tuning:** `voice_match` (0.38) and `voice_quieter` (18 dB) in settings.json. `voice_samples: true` saves each phrase (even with the filter off: shadow mode scores but never drops)
  with its score (privately, `~/.local/share/voxel/voice-samples/`) for tuning.

## How it behaves
- **Cuts happen only at pauses.** Speak 60s without a gap and it is sent as one piece. That is slower, but no words get cut mid-way.
- **Silence is never sent.** Trailing silence is dropped, and taps shorter than 0.3s are ignored.
- **Other shortcuts still work.** Pressing another key within 1s of starting (e.g. Ctrl+Meta+arrow) cancels the recording,
  so that shortcut goes through.
- **Pasting:** Ctrl+Shift+V in terminals, Ctrl+V elsewhere. Copies are marked sensitive, so they stay out of KDE's clipboard history. Menu → *Press Enter after pasting* sends it too
  (handy for chat boxes and terminals; off by default).
  - The text stays on the clipboard, so you can paste it again by hand.
  - Back-to-back dictations paste in order, each followed by a space.
- **Two servers:** a primary and an optional fallback.
  - A dead server is detected within 3s, and the fallback is then preferred for 60s.
  - If both fail, you get a notification and the audio is saved to `~/.local/share/voxel/failed-*.wav`.
- **Privacy:** history, settings and word list are readable only by you; server replies are stripped of control characters before pasting.
- **History:** every dictation (time, length, wait, app, text; no audio) is logged to `~/.local/share/voxel/history.log` and kept for
  30 days. Menu → *History* opens it, changes how long it's kept (1 day, 7 days, 30 days, forever) or clears it.
- **Connection:** opened the moment you press the keys, and reused for every phrase of that dictation.
- **Music:** anything playing (Spotify, browsers, VLC: any MPRIS player) pauses while you dictate and resumes when you
  let go. Taps shorter than 0.35s don't touch it. Menu → *Pause music while dictating* turns it off.
- **Mic check:** if the mic sent only silence the pill says "mic muted?"; if it clipped, "mic too loud".
- **Sounds:** a soft tick when recording starts and when the text lands (menu → *Play start/stop sounds*, off by default).

### Overlay
A small pill on the right edge of the screen, halfway down and standing vertically. It never takes keyboard focus.

- **Move it:** drag it anywhere. Near the left or right edge it turns vertical and snaps to the edge;
  near the top or bottom it docks there horizontally; elsewhere it floats. A docked pill grows out of its edge.
  Along an edge it also snaps to the centre, quarters and eighths (ticks show while you drag).
  The spot is saved in `~/.config/voxel/overlay.json`.
- **Reset it:** double-click the pill (or menu → *Reset position*) to send it back to the right edge.
- **Styles:** 21 looks, from the full-size pill to tiny ones. Right-click → *Style*, or scroll on the pill to step
  through them; each plays a 2-second preview. They live in `styles.py`.

  ![all 21 styles, recording](docs/styles.png)
- **Size:** Small, Medium or Large, for every style. **Accent:** red, amber, white, blue or green for the recording colour.
- **Idle visibility:** Full, Soft (60%, default), Faint or Ghost; it fades after 4s and comes back when you hover it.
  **Hide when idle** (off): nothing shows until you dictate; move the mouse to the pill's spot on the edge to reveal it.
- **Live text:** while you talk, a small bubble beside the pill shows the words transcribed so far (menu → *Show live text*).
- **Hover** the pill to see your last dictation.
- **Hides** while the active window is full-screen (video, presentations).
- **Right-click menu:** pause dictation (amber; pausing always ends when voxel restarts), filler words, times,
  pause music, sounds, Enter after pasting (all saved in `~/.config/voxel/settings.json`), paste last dictation,
  keys, style, size, accent, fade/hide, edit word list, history (open, keep for, clear), reset position.

States: **idle** a dim lozenge · **recording** your voice as bars/dots plus a small accent dot (pulsing in hands-free) ·
**transcribing** pulsing dots · **heard nothing** a quick red blip · **paused** amber · **notes** short messages
such as "copied to clipboard" or "servers unreachable".

Preview every state with `uv run overlay.py --demo` (or `--demo "Ember Dot"`).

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
   git clone https://github.com/themid6t/voxel ~/voxel && cd ~/voxel && uv sync
   # edit VOXEL_PRIMARY in voxel.service, then:
   cp voxel.service ~/.config/systemd/user/ && systemctl --user enable --now voxel
   ```

## Settings
Keys and toggles live in the pill's menu (see above). Server settings are environment variables in the service file. Run `systemctl --user restart voxel` after changing them.

| Variable | Default | What it does |
|---|---|---|
| `VOXEL_PRIMARY` | `http://localhost:8000/v1` | Main STT server |
| `VOXEL_FALLBACK` | none | Server used when the main one fails |
| `VOXEL_PAUSE_MS` | `500` | Pause length that cuts a phrase. `700` gives fewer stray full stops but a slower worst case |
| `VOXEL_OVERLAY` | `1` | Set to `0` to hide the pill |

Live log: `journalctl --user -u voxel -f`

## Known trade-offs
- **Stray full stops.** The model adds a full stop at some pauses, e.g. "his dog. and two kids", at about half of the cuts.
  voxel removes the full stop when the next phrase starts lowercase or with a joining word ("and", "or", "like", ...).
  On 207 real cuts, this removed 69 of 114 stray full stops and wrongly dropped 13 of 93 real ones.
- **Small word differences.** About 6% of words differ from transcribing the whole recording at once. They are mostly fillers ("uh", "like"), and the difference goes both ways.

## Files
- `voxel.py`: the service (keys, mic, pause segmentation, transcription queue, paste).
- `core.py`: Silero VAD pause segmenter and keep-alive HTTP client. `uv run core.py file.wav` runs a self-check.
- `text.py`: word list, filler words, times. `uv run text.py` runs its self-check.
- `overlay.py`: the pill (PyQt6, runs as a child process). `styles.py`: its 21 looks.
- Tests:
  - `bench.py`: replays recordings to tune `VOXEL_PAUSE_MS`.
  - `test_session.py`: plays a file as the mic.
  - `test_paste.py`: checks pasting into konsole and kate.
  - `test_e2e.py`: drives the live service through a virtual mic and keyboard (`E2E_LOCK=1` for hands-free).
  - `test_features.py`: per-app rules, terminal safety, live text, fix/learn, stats, settings validation.
  - `test_keys.py`: every hotkey case (hold, tap, lock, Ctrl+Meta+V, Esc, other shortcuts, custom and second keys).
- `docs/make_preview.py`: renders the README images from the real overlay code.

`silero_vad.onnx` is [Silero VAD](https://github.com/snakers4/silero-vad) v5 (MIT).
