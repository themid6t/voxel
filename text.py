"""Post-process a Parakeet transcript before it is pasted: fillers, word list, spoken times."""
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


def clean(text: str, fillers: bool = True, numbers: bool = True, words_path: str = WORDS_PATH) -> str:
    if not text:
        return text or ""
    try:
        if not fillers:
            text = drop_fillers(text)
        for _, pat, fix in load_rules(words_path):
            text = pat.sub(fix, text)
        if numbers:
            text = fix_times(text)
    except Exception:  # never break a paste over post-processing
        pass
    return text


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
    print("text.py ok")
