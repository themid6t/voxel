"""Per-app rules, live text ownership, fix + learning, stats (no devices, servers or clipboard): uv run test_features.py"""
import datetime, json, os, queue, tempfile, time
os.environ["VOXEL_OVERLAY"] = "0"
import voxel, text as textfx

d = tempfile.mkdtemp()
voxel.LOG, textfx.WORDS_PATH, voxel.SETTINGS = f"{d}/history.log", f"{d}/words.txt", f"{d}/settings.json"
voxel.settings.update(fillers=True, numbers=True, enter=False, commands=True, apps=dict(voxel.APPS))
sent, clip = [], []
voxel.overlay = sent.append
voxel.subprocess.run = lambda cmd, **k: clip.append((cmd, k.get("input")))   # wl-copy: never the real clipboard
R = voxel.render

# per-app rules + commands at paste time
assert R("Hello. New line. How are you?", "kate") == ("hello.\nhow are you?", False)
assert R("Hello there. how are you?", "org.mozilla.thunderbird") == ("Hello there. How are you?", False)
assert R("Sounds good.", "Slack") == ("sounds good.", False)              # switch off: no Enter anywhere
assert R("Hello. New line. ls", "konsole") == ("hello. ls", False)               # terminal: newline -> space
assert R("echo  hi. New line. Send it.", "konsole") == ("echo hi.", False)       # terminal: never "send it" Enter
assert R("Hello. Scratch that.", "kate") == ("", False)
voxel.settings["apps"] = {"kate": {"case": "as-is", "enter": False, "space": False}}
assert R("Meet Bob.", "org.kde.kate") == ("Meet Bob.", False)
voxel.settings["enter"] = True
assert R("Meet Bob.", "org.kde.kate")[1] is False and R("hi", "firefox")[1] is True  # app opts out of the switch
assert R("Kept As Is. New line. x", "konsole", verbatim=True) == ("Kept As Is. New line. x", True)  # switch on: terminals too
voxel.settings["apps"]["konsole"] = {"enter": False}
assert R("a.\tb", "konsole") == ("a. b", False)                      # a terminal can opt out
voxel.settings.update(enter=False, commands=False, apps=dict(voxel.APPS))
assert R("Hello. New line.", "kate") == ("hello. new line.", False)
voxel.settings["commands"] = True
print("render ok")

# live text: only the recording session may send it, in one line
class Fake(voxel.Session):
    def __init__(self, phrases):
        self.texts, self.q, self.live, self.backend, self.conns = [], queue.Queue(), True, "", {}
        self.phrases = iter(phrases)
    def _conn(self, url): return type("C", (), {"warm": lambda s: True})()
    def _tx(self, pcm): return next(self.phrases)
s = Fake(["Hello.", "New line.", "How are you?", "Scratch that."])
for i in range(4): s.q.put((0, 0, None))
s.q.put(None); s._work()
assert sent == ["partial hello.", "partial hello. ⏎", "partial hello. ⏎ how are you?", "partial hello. ⏎"], sent
sent.clear(); s = Fake(["Too late."]); s.media = None; s.released(); s.q.put((0, 0, None)); s.q.put(None); s._work()
assert sent == [], sent                                          # released (a new recording owns the pill)
print("partial ok")

# fix: history line replaced, clipboard + last text set, rules learned once
now = datetime.datetime(2026, 12, 1, 15, 0)
open(voxel.LOG, "w").write(
    "2026-11-20T10:00:00\t6.0s\t0.50s\task john about cube control\n"
    "2026-11-30T10:00:00\t3.0s\t0.40s\t\n"                       # heard nothing: not counted
    "2026-12-01T09:00:00\t30.0s\t0.60s\task john about cube control ⏎ thanks\n"
    "2026-12-01T14:00:00\t12.0s\t0.70s\tdeploy it on k eights now\n")
learned = voxel.fix("ask john about cube control ⏎  thanks", "ask Jon about kubectl ⏎ thanks")
assert learned == [("john", "Jon"), ("cube control", "kubectl")], learned
assert voxel.last_text == "ask Jon about kubectl\nthanks" and voxel.last_raw == "" and clip[-1] == (["wl-copy", "--sensitive"], voxel.last_text.encode())
assert R(voxel.last_text, "konsole", verbatim=True) == ("ask Jon about kubectl thanks", False)  # re-paste after a fix
lines = open(voxel.LOG).read().splitlines()
assert lines[0].endswith("\task john about cube control") and lines[2].endswith("\task Jon about kubectl ⏎ thanks")
assert sent[-2:] == ["msg fixed · learned: john => Jon, cube control => kubectl", "last ask Jon about kubectl ⏎ thanks"]
assert voxel.fix("deploy it on k eights now", "Deploy it on k eights now!") == [] and sent[-2] == "msg fixed"
assert voxel.fix("ask john about cube control", "ask Jon about kubectl") == []    # already learned
assert open(textfx.WORDS_PATH).read() == "john => Jon\ncube control => kubectl\n"
assert R("Ask John about cube control.", "kate")[0] == "ask Jon about kubectl."
print("fix ok")

# stats
st = voxel.stats(now=now)
assert st == {"words_today": 5 + 6, "words_week": 11, "words_all": 4 + 5 + 6, "dictations_today": 2,
              "minutes_saved_today": 0.0,                         # 11 words typed = 0.3 min < 43 s of talking: never negative
              "history_days": voxel.settings["history_days"]}, st
rows = [(now, 6.0, 0.5, "word " * 200)]                           # 200 words in 6.5 s: 5 min - 0.11 min
assert voxel.stats(rows, now)["minutes_saved_today"] == 4.9
json.dumps(st)
page = open(voxel.stats_page(now)).read()
import json as _j, re as _re
assert page.startswith("<!doctype html>") and "http" not in page and "src=" not in page and "__DATA__" not in page
blob = _j.loads(_re.search(r'<script type="application/json" id="data">(.*?)</script>', page, _re.S).group(1))
assert blob["rows"] and blob["history_days"] == 30 and any("kubectl" in f[1] for f in blob["fixes"])
with open(voxel.LOG, "a") as f: f.write("2026-12-01T09:00:00\t1.0s\t0.5s\tkitty\ttry </script><b>x</b>\n")
page = open(voxel.stats_page(now)).read()
assert page.count("</script>") == 2 and "<\\/script>" in page                           # dictated text can't break out
assert ["kitty", "try </script><b>x</b>"] in [r[3:5] for r in _j.loads(_re.search(r'id="data">(.*?)</script>', page, _re.S).group(1))["rows"]]

# paste_worker end to end with a fake paster: per-app paste, Enter, space, re-paste
class Paster:
    def __init__(self): self.cls, self.did = "", []
    def window(self): return self.cls
    def paste(self, text, cls=None): self.did.append(("paste", text, cls)); return cls
    def enter(self): self.did.append(("enter",))
class Sess:
    def __init__(self, raw): self.raw, self.release_at, self.t0, self.failed = raw, time.time(), time.time() - 1, False
    def stop(self): return self.raw
    def mic_problem(self): return None
class Jobs:
    def __init__(self, items): self.items = items
    def get(self):
        if not self.items: raise StopIteration
        return self.items.pop(0)
def run(cls, *jobs):
    pa = Paster(); pa.cls = cls
    try: voxel.paste_worker(Jobs(list(jobs)), pa, set(), {"sess": None})
    except StopIteration: pass
    return pa.did
voxel.settings.update(sounds=False, enter=False, apps=dict(voxel.APPS, kate={"space": False}))
voxel.notify = lambda m: None
assert run("firefox", Sess("Hello there.")) == [("paste", "hello there. ", "firefox")]
assert run("slack", Sess("Hello there.")) == [("paste", "hello there. ", "slack")]          # switch off: no Enter
assert run("org.kde.kate", Sess("Hello.")) == [("paste", "hello.", "org.kde.kate")]
assert run("konsole", Sess("ls. New line. pwd")) == [("paste", "ls. pwd ", "konsole")]
assert run("firefox", Sess("Dear Bob. New line.")) == [("paste", "dear bob.\n", "firefox")]   # no space after a newline
assert run("firefox", Sess("Send it.")) == [("enter",)] and run("firefox", Sess("Scratch that.")) == []
assert run("firefox", Sess("Hi Bob. New line. ok")) and voxel.last_raw == "Hi Bob. New line. ok"
assert run("org.mozilla.thunderbird", "repaste") == [("paste", "Hi bob.\nOk ", "org.mozilla.thunderbird")]
assert run("konsole", "repaste") == [("paste", "hi bob. ok ", "konsole")] and run("slack", "repaste")[-1][0] == "paste"
voxel.settings["enter"] = True                                    # global Enter: not on re-paste, yes on dictation
assert run("", "repaste") == [("paste", "hi bob.\nok ", "")] and run("", Sess("x"))[-1] == ("enter",)
voxel.fix("hi bob. ⏎ ok", "Hi Bob ⏎ OK")
assert run("firefox", "repaste") == [("paste", "Hi Bob\nOK ", "firefox")]   # verbatim after a fix
class Boom(Sess):
    def stop(self): raise RuntimeError("bad job")
sent.clear(); voxel.settings["enter"] = False
assert run("firefox", Boom("x"), Sess("Still alive.")) == [("paste", "still alive. ", "firefox")]  # thread survived
assert "nope" in sent
print("paste_worker ok")

# settings: wrong types fall back per key; saved atomically
assert all(voxel._valid(k, v) for k, v in voxel.DEFAULTS.items())
for k, v in [("keys", {"hold": 1}), ("keys", []), ("history_days", -1), ("history_days", True), ("history_days", "30"),
             ("apps", {"slack": True}), ("apps", []), ("enter", "yes"), ("commands", 1)]:
    assert not voxel._valid(k, v), (k, v)
voxel.save_settings(); assert json.load(open(voxel.SETTINGS))["apps"] and not os.path.exists(voxel.SETTINGS + ".tmp")
print("settings ok")
import shutil; shutil.rmtree(d)
print("stats ok")
