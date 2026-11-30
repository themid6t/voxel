"""Post-process a Parakeet transcript before it is pasted: fillers, word list, spoken times, voice commands,
casing; and learn word-list rules from a corrected dictation."""
import difflib
import os
import re

WORDS_PATH = os.path.expanduser("~/.config/voxel/words.txt")

FILLERS = re.compile(r"(?i)(?<![\w-])(?:uhh?|umm?|erm?|ah|hmm|mm)(?![\w-]),?")


def drop_fillers(text: str) -> str:
    text = FILLERS.sub("", text)
    text = re.sub(r"([.!?])\s+[.,;:]", r"\1", text)  # "ok. um. so" -> "ok. so"
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)      # no space before punctuation
    text = re.sub(r"([,;])(?:\s*[,;])+", r"\1", text)  # ", ," -> ","
    text = re.sub(r"[,;]\s*([.!?])", r"\1", text)      # ", ." -> "."
    text = re.sub(r"^[\s,;.]+|[\s,;]+$", "", text)       # orphan comma at either end
    text = re.sub(r"\s{2,}", " ", text)
    return text if re.search(r"\w", text) else ""  # "uh." alone -> nothing to paste


def template() -> str:
    return """\
# voxel word list: fixes applied to every transcript. '#' lines and blank lines are ignored.
#
# 1) wrong phrase => right phrase
#    case-insensitive whole-word replacement; the right side is pasted exactly as written.
# k eights => k8s
#
# 2) a plain word: its canonical spelling. it also catches the same letters split
#    into 2-3 pieces by spaces or hyphens ("kuber netes", "kuber-ne tes").
# kubernetes
"""


def _rule(line: str):
    """Return (sort_key, compiled_pattern, replacement_fn) for one words.txt line."""
    if "=>" in line:
        wrong, right = (s.strip() for s in line.split("=>", 1))
        if not wrong:
            return None
        pat = r"\s+".join(map(re.escape, wrong.split()))
        return len(wrong), re.compile(rf"(?i)(?<!\w){pat}(?!\w)"), lambda m: right
    own = len(re.findall(r"[ -]", line))
    pat = r"[ -]?".join(map(re.escape, line))
    # ponytail: regex allows a separator between every letter; the callback caps it at 2 extra
    fix = lambda m: line if len(re.findall(r"[ -]", m.group())) - own <= 2 else m.group()
    return len(line), re.compile(rf"(?i)(?<!\w){pat}(?!\w)"), fix


_cache = {}  # path -> (mtime, rules)


def load_rules(path: str):
    try:
        mtime = os.stat(path).st_mtime_ns
    except OSError:
        return []
    if path not in _cache or _cache[path][0] != mtime:
        with open(path, encoding="utf-8") as f:
            lines = [l.strip() for l in f]
        rules = [r for l in lines if l and not l.startswith("#") and (r := _rule(l))]
        _cache[path] = (mtime, sorted(rules, key=lambda r: -r[0]))
    return _cache[path][1]


# Times: Parakeet writes "four thirty" as 430. Convert HMM/HHMM (hour 1-12, min 00-59) only
# after at/by/around/till/until/before/after with minutes != 00 and no unit/count word next,
# or before am/pm/o'clock ("4.30 pm" too). Not "to"/"from": "from 200 to 430" is usually a count.
_NUM = r"(?<![\d.,:#\w])(1[0-2]|0?[1-9])({dot})([0-5]\d)(?!\w|[.,:]\d)"
# ponytail: blocklist of following units, extend when a real false positive shows up
_UNITS = (r"rupees|rs|dollars|bucks|euros|people|persons|users|times|days|weeks|months|years|"
          r"hours|hrs|minutes|mins|seconds|secs|items|words|lines|pages|steps|rows|km|kms|"
          r"meters|miles|kg|mb|gb|ms|rpm|percent|degrees|calories")
_TRIGGER = re.compile(rf"(?i)(?<!\w)(at|by|around|till|until|before|after)\s+{_NUM.format(dot='')}"
                      rf"(?!\s+(?:{_UNITS})\b)")
_SUFFIX = re.compile(rf"(?i){_NUM.format(dot='[.]?')}(\s*(?:a\.?m\.?|p\.?m\.?|o'?clock)(?!\w))")


def fix_times(text: str) -> str:
    text = _SUFFIX.sub(lambda m: f"{int(m[1])}:{m[3]}{m[4]}", text)
    return _TRIGGER.sub(lambda m: m[0] if m[4] == "00" else f"{m[1]} {int(m[2])}:{m[4]}", text)


def clean(text: str, fillers: bool = True, numbers: bool = True, words_path: str = None) -> str:
    if not text:
        return text or ""
    try:
        if not fillers:
            text = drop_fillers(text)
        for _, pat, fix in load_rules(words_path or WORDS_PATH):
            text = pat.sub(fix, text)
        if numbers:
            text = fix_times(text)
    except Exception:  # never break a paste over post-processing
        pass
    return text


# Voice commands. A command counts only when it is a phrase of its own: at the start of the text or right after
# punctuation / a newline, AND followed by punctuation, a newline or the end. With a short pause around a command,
# Parakeet writes "Hello. New line. How are you?", so this catches real commands, while "a new line of products",
# "please review and send it" or "don't scratch that." (no boundary before) stay plain text.
# ponytail: said without any pause ("hello new line how are you") it is not a command; loosen only if that bites.
_B = r"(?<![^.,!?;:\n])[ \t]*"                       # preceded by start, punctuation or newline (+ spaces)
_E = r"(?:[.,!?;:]+|(?=[ \t]*(?:\n|$)))"              # followed by punctuation, or newline / end of text
_SCRATCH = re.compile(rf"(?i){_B}scratch that{_E}")
_NEWLINE = re.compile(rf"(?i){_B}new (line|paragraph){_E}")
_ENTER = re.compile(rf"(?i){_B}(?:send it|press enter)[.,!?;:]*\s*$")


def commands(text: str):
    """-> (text, enter). "scratch that" deletes the sentence/phrase before it; "new line"/"new paragraph" insert
    newlines; "send it"/"press enter" at the very end are removed and ask for Enter after the paste."""
    while m := _SCRATCH.search(text):
        head = text[:m.start()].rstrip().rstrip(".,!?;:")
        head = head[:max(head.rfind(c) for c in ".!?\n") + 1]  # back to the previous sentence end / newline / start
        rest = text[m.end():].lstrip(" \t")
        text = head + (" " if head and rest and not head.endswith("\n") else "") + rest
    text, enter = _ENTER.subn("", text)
    text = _NEWLINE.sub(lambda m: "\n" if m[1].lower() == "line" else "\n\n", text)
    return re.sub(r"[ \t]*\n[ \t]*", "\n", text).strip(" "), bool(enter)


def sentence_case(text: str) -> str:
    """Capitalise the first letter, and the first after . ? ! or a newline."""
    return re.sub(r"(^|[.!?]\s+|\n\s*)([a-z])", lambda m: m[1] + m[2].upper(), text)


def render(raw: str, case="lower", fillers=True, numbers=True, cmds=True, words_path=None):
    """Raw model text -> (text to paste, enter requested by voice). case: lower | sentence | as-is."""
    text = clean(raw if case == "as-is" else raw.lower(), fillers, numbers, words_path)
    text, enter = commands(text) if cmds else (text, False)
    return (sentence_case(text) if case == "sentence" else text), enter


def _bare(s):
    return re.sub(r"[^\w\s]", "", s).lower().split()


def learn(old: str, new: str):
    """Word-level diff of a corrected dictation -> [(wrong, right)] for each 1-3 word span replaced by 1-3 words.
    Pure insertions/deletions and case/punctuation-only changes teach nothing."""
    a, b, rules = old.split(), new.split(), []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "replace" or not (1 <= i2 - i1 <= 3 and 1 <= j2 - j1 <= 3):
            continue
        wrong, right = (" ".join(w).strip(".,!?;:\"'()") for w in (a[i1:i2], b[j1:j2]))
        if wrong and right and not re.search("=>|⏎", wrong + right) and _bare(wrong) != _bare(right):
            rules.append((wrong.lower(), right))
    return rules


def add_rules(rules, words_path=None):
    """Append the rules not already in the word list; returns those added."""
    path = words_path or WORDS_PATH
    try:
        have = {(w.strip().lower(), r.strip()) for w, _, r in (l.partition("=>") for l in open(path, encoding="utf-8")
                                                                  if "=>" in l and not l.lstrip().startswith("#"))}
    except FileNotFoundError:
        have = set()
    new = [r for r in dict.fromkeys(rules) if r not in have]
    if new:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a+", encoding="utf-8") as f:
            f.seek(0); end_nl = f.read().endswith("\n") or f.tell() == 0
            f.write(("" if end_nl else "\n") + "".join(f"{w} => {r}\n" for w, r in new))
    return new


if __name__ == "__main__":
    import tempfile
    import time

    none = "/nonexistent/words.txt"
    c = lambda t, **k: clean(t, words_path=k.pop("words_path", none), **k)
    # fillers
    assert c("uh, so i think um we should go") == "uh, so i think um we should go"
    assert c("uh, so i think um we should go", fillers=False) == "so i think we should go"
    assert c("well, um, that works, uh.", fillers=False) == "well, that works."
    assert c("i like hmm the umbrella", fillers=False) == "i like the umbrella"
    assert c("ok. um. so uh-huh, mm-hmm.", fillers=False) == "ok. so uh-huh, mm-hmm."
    assert c("", fillers=False) == "" and c("um.", fillers=False) == ""
    # word list
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "words.txt")
        open(p, "w").write(template() + "k eights => k8s\nOpenWhispr\nwhispr => whisper\ntailscale\n"
                                     "=> junk\nnew york => NY\nnew york city => NYC\n")
        w = lambda t: c(t, words_path=p)
        assert w("deploy on k eights now") == "deploy on k8s now"
        assert w("open whis pr and tail-scale") == "OpenWhispr and tailscale"
        assert w("tail scale and t a i l scale") == "tailscale and t a i l scale"
        assert w("openwhispr uses whispr") == "OpenWhispr uses whisper"
        assert w("new york city, new york") == "NYC, NY"  # longest first; "=> junk" ignored
        time.sleep(0.01)
        open(p, "w").write("foo => bar\n")
        os.utime(p, ns=(time.time_ns(), time.time_ns() + 10**9))
        assert w("foo k eights") == "bar k eights"  # reloaded
    # times
    assert c("meet at 430 tomorrow") == "meet at 4:30 tomorrow"
    assert c("call me by 1015.") == "call me by 10:15."
    assert c("done until 4.30 pm, ok") == "done until 4:30 pm, ok"
    assert c("see you after 945, ok") == "see you after 9:45, ok"
    assert c("wake up 630 am") == "wake up 6:30 am"
    assert c("starts 1200 pm") == "starts 12:00 pm"
    assert c("meet at 4 pm") == "meet at 4 pm"
    assert c("at 430", numbers=False) == "at 430"
    for same in ["back in 2024", "after 2024", "room 430", "430 rupees", "at 12345",
                 "ticket 1145 is open", "around 500 people", "at 1990", "by 4.305", "at 1.430",
                 "bought it at 430 rupees", "around 430 people", "after 345 days", "at 720p",
                 "at 144hz", "at 3.11 now", "until 4.30, ok"]:
        assert c(same) == same, (same, c(same))
    # voice commands
    cm = commands
    assert cm("Hello. New line. How are you?") == ("Hello.\nHow are you?", False)
    assert cm("dear john, new paragraph, thanks.") == ("dear john,\n\nthanks.", False)
    assert cm("one. new line. new line. two") == ("one.\n\ntwo", False)
    assert cm("New line. hi") == ("\nhi", False) and cm("list. new line") == ("list.\n", False)
    assert cm("We should go. Actually no, scratch that. Let's stay.") == ("We should go. Let's stay.", False)
    assert cm("I think we should go. Scratch that. We stay.") == ("We stay.", False)
    assert cm("one.\ntwo three. scratch that.") == ("one.\n", False)
    assert cm("foo. send it. scratch that.") == ("foo.", False)
    assert cm("ok sounds good. Send it.") == ("ok sounds good.", True)
    assert cm("ok. press enter") == ("ok.", True) and cm("Send it.") == ("", True)
    for same in ["we launched a new line of products.", "please review and send it.", "don't scratch that.",
                 "the new line character", "send it to bob. thanks", "print new line, then exit"]:
        assert cm(same) == (same, False), (same, cm(same))
    assert render("Hello. New line. How are you?", words_path=none) == ("hello.\nhow are you?", False)
    assert render("Hello. New line. How are you?", cmds=False, words_path=none)[0] == "hello. new line. how are you?"
    assert render("hello there. how are you? new line. fine!", "sentence", words_path=none)[0] == \
        "Hello there. How are you?\nFine!"
    assert render("Meet Bob at 430. Send it.", "as-is", words_path=none) == ("Meet Bob at 4:30.", True)
    # learning from a fix
    assert learn("deploy on k eights now.", "deploy on k8s now.") == [("k eights", "k8s")]
    assert learn("ask john about cube control", "ask Jon about kubectl") == [("john", "Jon"), ("cube control", "kubectl")]
    assert learn("hello world", "Hello, world!") == []                    # case / punctuation only
    assert learn("we go now", "we go right now") == [] and learn("we go right now", "we go now") == []
    assert learn("a b c d e f", "x y z w v u") == []                      # 6 words: too long to be a word fix
    assert learn("send the open whisper repo.", "send the OpenWhispr repo.") == [("open whisper", "OpenWhispr")]
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "words.txt")
        open(p, "w").write("# comment => no\nk eights => k8s")
        assert add_rules([("k eights", "k8s"), ("john", "Jon")], p) == [("john", "Jon")]
        assert add_rules([("john", "Jon")], p) == []
        assert open(p).read() == "# comment => no\nk eights => k8s\njohn => Jon\n"
        assert clean("ask john", words_path=p) == "ask Jon"
    print("text.py ok")
