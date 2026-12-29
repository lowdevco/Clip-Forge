"""Overall check of the skill, with one short test render.

Usage: python tools/selftest.py
"""
import glob, importlib.util, json, os, re, shutil, subprocess, sys, tempfile, zipfile

ROOT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = os.path.join(ROOT, "scripts")
sys.path.insert(0, S)
sys.stdout.reconfigure(encoding="utf-8")
ok = fail = 0
missing = [m for m in ("numpy", "cv2") if not importlib.util.find_spec(m)] \
    + [p for p in ("ffmpeg", "ffprobe") if not shutil.which(p)]
if missing:
    sys.exit(f"The self-test needs {', '.join(missing)}. To see how to install them, run: python scripts/check_setup.py")


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
    else:
        fail += 1
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


# 1. every script compiles and answers --help
for f in sorted(glob.glob(os.path.join(S, "*.py"))) + [os.path.join(ROOT, "tools", "build.py")]:
    r = subprocess.run([sys.executable, "-m", "py_compile", f], capture_output=True, text=True)
    check("compile " + os.path.basename(f), r.returncode == 0, r.stderr[-200:])
for name in ("fetch", "transcribe", "analyze_audio", "scout", "peek", "track", "render"):
    r = subprocess.run([sys.executable, os.path.join(S, name + ".py"), "--help"],
                       capture_output=True, text=True, cwd=S)
    check(f"--help {name}", r.returncode == 0 and "usage" in r.stdout.lower(), r.stderr[-200:])

# 2. setup check gives valid JSON with the expected keys
r = subprocess.run([sys.executable, os.path.join(S, "check_setup.py")], capture_output=True, text=True)
try:
    info = json.loads(r.stdout)
except Exception:
    info = {}
check("check_setup JSON", all(k in info for k in ("mode", "todo", "speech_to_text", "face_detector")))
check("check_setup: ffmpeg + ass filter", info.get("ffmpeg") and "ass" in info.get("ffmpeg_filters", []))
check("check_setup: face detector is yunet", info.get("face_detector") == "yunet", str(info.get("face_detector")))

# 3. renderer logic
import render as R
check("balanced_wrap no orphan", R.balanced_wrap("Last circle. One squad left.", 24) == ["Last circle.", "One squad left."])
rows = R.hook_lines("He quit a *40 lakh* job", 17, False)
flat = [t for row in rows for t in row]
check("hook accent words", [w for w, em in flat if em] == ["40", "lakh"] and len(flat) == 6)
pieces = R.build_pieces([(0.0, 10.0)], [(4.0, 5.0, 0.5)])
check("slow-motion pieces", pieces == [(0.0, 4.0, 1.0), (4.0, 5.0, 0.5), (5.0, 10.0, 1.0)], str(pieces))
check("remap through slow motion", abs(R.remap(6.0, pieces) - 7.0) < 1e-6 and abs(R.remap(4.5, pieces) - 5.0) < 1e-6)
segs = R.keep_segments([{"s": 0.2, "e": 1.0, "w": "a"}, {"s": 1.1, "e": 2.0, "w": "b"},
                        {"s": 4.0, "e": 4.5, "w": "c"}, {"s": 4.6, "e": 5.0, "w": "d"}], 6.0, True)
check("silence trimming", len(segs) == 2 and segs[0][1] < 2.3 and segs[1][0] > 3.7, str(segs))
check("caption filter", all(R.NOT_SPEECH.match(t) for t in (">>", "[laughter]", "[snorts", "sighs]"))
      and not any(R.NOT_SPEECH.match(t) for t in ("hat.", "I", "OH,", "Mm-")))
check("path expr cut", R.path_expr([[0, 0.2], [5, 0.8]], "cut", 1920, 606).count("gte") == 2)
check("path expr single", R.path_expr([[0, 0.5]], "cut", 1920, 606) == "656")
cuts = R.sentence_cuts([{"s": 0.0, "e": 1.0, "w": "One."}, {"s": 3.0, "e": 4.0, "w": "Two."},
                        {"s": 6.5, "e": 7.0, "w": "Three."}], 10.0)
check("zoom cuts on sentences", cuts == [(3.0, 6.5)], str(cuts))
check("zoom cut sits on the join", R.sentence_cuts([{"s": 0.0, "e": 1.0, "w": "One."}, {"s": 3.12, "e": 4.0, "w": "Two."}],
                                               6.0, joins=[3.0]) == [(3.0, 6.0)])
check("path expr glide", "(t-0.000)" in R.path_expr([[0, 0.2], [5, 0.8, "glide"]], "cut", 1920, 606))
walk = R.path_expr([[i / 5, i / 300, "glide"] for i in range(300)], "cut", 1920, 0)
at = lambda t: eval(walk, {"t": t, "gte": lambda a, b: a >= b, "lt": lambda a, b: a < b})
check("path expr: 300 points give the right place", all(abs(at(t) - t * 5 / 300 * 1920) < 0.2 for t in (0.1, 3.9, 4.1, 33.3, 59.7)))
F = R.Fraction(30000, 1001)
fr = R.on_frames([(0.0, 1.234, 1.0), (2.0, 3.456, 0.5)], F)
check("joins on whole frames", all(abs(v * F - round(v * F)) < 1e-6 for p in fr for v in p[:2]), str(fr))

# 3a. download and transcript, with a stand-in for yt-dlp
import transcribe as T
FAKE = r'''
import json, sys
a = sys.argv
if "bad" in a[-1]:
    sys.exit(1)
stem = a[a.index("-o") + 1].replace("%(id)s", "new").replace(".%(ext)s", "")
open(stem + ".mp4", "w").close()
json.dump({"title": "\U0001F525 \u0d15\u0d3e\u0d34\u0d4d\u0d1a", "section_start": 600}, open(stem + ".info.json", "w"))
print(stem + ".mp4", file=open(a[a.index("after_move:filepath") + 1], "a", encoding="utf-8"))
'''
with tempfile.TemporaryDirectory() as td:
    def put(name, text=""):
        with open(os.path.join(td, name), "w", encoding="utf-8") as fh:
            fh.write(text if isinstance(text, str) else json.dumps(text))
        return os.path.join(td, name)

    def fetch(*args):
        r = subprocess.run([sys.executable, "-c", "import sys, fetch; fake = sys.argv.pop(); fetch.ytdlp_cmd = lambda: [sys.executable, fake]; fetch.main()",
                            *args, "--out", td, put("fake.py", FAKE)], cwd=S, capture_output=True, env={**os.environ, "PYTHONIOENCODING": "cp1252"})
        return json.loads(r.stdout.decode("utf-8")) if r.returncode == 0 else {}

    check("download: title with emoji and Malayalam", fetch("ok").get("title") == "\U0001F525 കാഴ്ച")
    video = fetch("ok", "--section", "600-900").get("video", "")
    check("download: each section is its own file", video.endswith("new_600-900.mp4"), video)
    check("download: a failure never returns an older video", fetch("bad") == {})

    line = {"tStartMs": 601000, "dDurationMs": 2000, "segs": [{"utf8": "two "}, {"utf8": "words"}]}
    words, _, exact = T.from_subs(put("new_600-900.en.json3", {"events": [{**line, "tStartMs": 1000}, line]}), video)
    check("hand-made subtitles: times are estimates", not exact and T.spread_words("two words", 1.0, 3.0) == words, str(words))
    timed = {**line, "segs": [{"utf8": "two"}, {"utf8": " words", "tOffsetMs": 500}]}
    words, _, exact = T.from_subs(put("a.en.json3", {"events": [timed]}), os.path.join(td, "a.mp4"))
    check("auto captions: times are exact", exact and [w["s"] for w in words] == [601.0, 601.5], str(words))
    cue = lambda a, b, *lines: f"00:00:0{a} --> 00:00:0{b}\n" + "\n".join(lines) + "\n\n"
    vtt = "WEBVTT\n\n" + cue("0.000", "2.000", " ", "one<00:00:01.000><c> two</c>") + cue("2.000", "2.010", "one two", " ") \
        + cue("2.010", "4.000", "one two", "three<00:00:03.000><c> four</c>") + cue("4.000", "4.010", "three four", " ") \
        + cue("4.010", "6.000", "three four", "five")
    words = T.parse_vtt_srt(put("roll.vtt", vtt))
    check("rolling captions are not repeated", [w["w"] for w in words] == "one two three four five".split() and words[0]["s"] == 0, str(words))
    srt = "1\n" + cue("1,000", "2,000", "Hi there") + "2\n" + cue("2,500", "3,000", "you", "two")
    check("plain .srt", all([w["w"] for w in T.parse_vtt_srt(put("p.srt", t))] == "Hi there you two".split() for t in (srt, srt.replace("\n\n", "\n \n"))))
    sub = put("Talk [abc123].en.vtt", vtt)
    talk = os.path.join(td, "Talk [abc123].mp4")
    check("subtitles found beside a name with [ ]", T.find_subs(talk, "auto") == sub and T.find_subs(talk, "en") == sub)
    check("asked for Malayalam: English subtitles will not do", T.find_subs(talk, "ml") is None)

    def killed(cmd, **kw):
        put(os.path.basename(cmd[-1]), "half")
        raise KeyboardInterrupt
    real, subprocess.run = subprocess.run, killed
    try:
        T.extract_wav("x.mp4", td)
    except KeyboardInterrupt:
        pass
    finally:
        subprocess.run = real
    check("half-extracted sound is not kept", not os.path.exists(os.path.join(td, "audio16k.wav")))

# 3b. cutting: 0.2 s steps of tone (word) and near-silence
import numpy as np
import cuts as C


def sound(plan):
    """[(seconds, loud?)] -> dB per 10 ms"""
    rng = np.random.default_rng(3)
    return C.loudness(np.concatenate([rng.normal(0, 0.1 if on else 0.0005, int(s * C.SR)) for s, on in plan]))


db = sound([(1, 1), (2, 0), (1, 1), (0.5, 0), (1, 1)])
got = C.keep(db, 5.5)
check("long silence cut, short pause kept", got and len(got) == 2 and abs(got[0][1] - 1.2) < 0.03
      and abs(got[1][0] - 2.88) < 0.03 and got[1][1] == 5.5, str(got))
check("softly spoken word is never cut", C.keep(db, 5.5, [{"s": 1.8, "e": 2.2, "w": "hm"}]) == [(0.0, 5.5)])
check("constant noise: no guess", C.keep(sound([(6, 1)]), 6.0) is None)
W = [{"s": 1.0, "e": 1.5, "w": "one"}, {"s": 1.5, "e": 2.0, "w": "two"}, {"s": 3.0, "e": 3.4, "w": "three."}, {"s": 4.0, "e": 4.5, "w": "four"}]
db = sound([(1, 0), (1, 1), (1, 0), (0.6, 1), (0.4, 0), (0.5, 1), (1, 0)])
s, e, why = C.snap(1.2, 3.3, W, db, 0.0)
check("edges leave words whole", abs(s - 0.88) < 0.02 and abs(e - 3.8) < 0.03, f"{s} {e}")
s, e, _ = C.snap(1.45, 3.05, W, db, 0.0)
check("words barely touched are dropped", 1.38 <= s <= 1.5 and 2.0 <= e <= 2.96, f"{s} {e}")
s, e, why = C.snap(2.5, 3.4, W, db, 0.0, cuts=[2.7, 3.7])
check("no flash of another camera", abs(s - 2.7) < 0.01 and 3.6 <= e < 3.7 and len(why) >= 2, f"{s} {e} {why}")

import track as K
rows = [(j / 6, [{"cx": 0.2 + 0.6 * j / 60, "cy": 0.4, "h": 0.2, "motion": 5.0}]) for j in range(60)]
people, who = K.track_shot(rows, [True] * 60)
check("someone walking stays one person", len(people) == 1 and set(who) == {0}, str(len(people)))
path = K.follow([r[0] for r in rows], people[0]["at"])
check("the crop follows them", len(path) > 10 and path[0][1] < 0.3 and path[-1][1] > 0.7 and path[1][2] == "glide")
check("the crop rests on someone still", len(K.follow([r[0] for r in rows], {j: 0.5 + 0.01 * (j % 2) for j in range(60)})) == 1)

for layout, clip, pair in (("center", {}, None), ("speaker", {}, None), ("blur", {"zoom": 1.6}, None),
                           ("split", {"facecam": [1480, 30, 420, 320]}, None),
                           ("stack", {}, [[0.25, 0.4], [0.75, 0.4]])):
    chain = R.video_chain(layout, 0.5, pair, clip, 1920, 1080)
    check(f"filter chain {layout}", chain.startswith("[v0]") and chain.endswith("[vl]"))
with tempfile.TemporaryDirectory() as td:
    for edit in R.EDITS:
        p = os.path.join(td, edit + ".ass")
        n = R.build_ass(p, [{"s": 0.5, "e": 0.9, "w": "hello"}, {"s": 0.9, "e": 1.4, "w": "world"}],
                        "A *big* claim", "center", 12.0, "bold", R.EDITS[edit], "@x",
                        [{"out": 5.0, "fx": ["punch", "flash"], "text": "Goal"}], "Follow", False, None)
        txt = open(p, encoding="utf-8").read()
        check(f"subtitle file for edit {edit}", n["chunks"] == 1 and "Dialogue" in txt and "GOAL" in txt and "FOLLOW" in txt)
    p = os.path.join(td, "ml.ass")
    R.build_ass(p, [{"s": 0, "e": 1, "w": "നമസ്കാരം"}], "ഇത് *കാണൂ*", "center", 8.0, "bold", R.EDITS["story"])
    check("Malayalam uses Malayalam font", "Noto Sans Malayalam" in open(p, encoding="utf-8").read())
    import sfx
    paths = sfx.write_all(os.path.join(td, "sfx"))
    check("sound effects generated", all(os.path.getsize(v) > 4000 for v in paths.values()) and len(paths) == 3)

# 3c. captions
import captions as P
say = lambda t: [{"s": i * 0.3, "e": i * 0.3 + 0.28, "w": w, "em": False} for i, w in enumerate(t.split())]
em = [w["w"] for w in P.emphasise(say("It cost ₹40,000 and ten lakh. Never saw it"), ["never saw it"]) if w["em"]]
check("emphasis: amounts and named words", em == ["₹40,000", "lakh.", "Never"], str(em))
check("emphasis: Malayalam words", [w["em"] for w in P.emphasise(say("കാണൂ കണൂ"), ["കാണൂ"])] == [True, False])
check("captions never cross a sentence", [len(c) for c in P.group(say("a b. c d"), "highlight")] == [2, 2])
quick = [{"s": 0, "e": .06, "w": "A"}, {"s": .06, "e": .5, "w": "FORTY"}, {"s": .5, "e": 1, "w": "DOG"}]
check("word mode joins words too short to read", [len(c) for c in P.group(quick, "word")] == [2, 1])
low = [[(1000, 1300)]] * 10
check("captions stay put without a face there", P.place(1150, 48, [[(300, 900)]] * 10) == 1150 and P.place(1150, 48, []) == 1150)
check("captions move off a face", P.place(1150, 48, low) <= 952)
check("captions ignore a face that is there briefly", P.place(1150, 48, low[:1] + [[]] * 19) == 1150)
with tempfile.TemporaryDirectory() as td:
    shutil.copytree(R.FONTS, os.path.join(td, "fonts"))
    p = os.path.join(td, "c.ass")
    long = [{"s": 0, "e": 1, "w": "Internationalisation"}, {"s": 1, "e": 1.5, "w": "costs"}, {"s": 1.5, "e": 2, "w": "money."}]
    for mode in P.MODES:
        r = R.build_ass(p, long, "A *hook*", "center", 5.0, "fire", R.EDITS["story"], mode=mode)
        txt = open(p, encoding="utf-8").read()
        check(f"caption mode {mode}", r["mode"] == mode and "INTERNATIONALISATION" in txt
              and ("\\p1" in txt) == (mode == "box") and ("\\fs1" in txt or mode != "word"), str(r))
    got = P.measure(td, "Style: Cap,Poppins ExtraBold,80,&H00FFFFFF,&H00FFFFFF,&H0,&H0,0,0,0,0,100,100,0,0,1,7,3,5,60,60,60,1",
                    [P.emphasise(say("HI THERE"), [])], [None], "HAM")
    a, b = got[0][0][2] if got else ((0, 0), (0, 0))
    check("words are measured in order", got and a[0] < a[1] <= b[0] < b[1] and abs(got[0][0][0] + got[0][0][1]) < 16, str(got))

# 3d. one real render: a silence taken out, slow motion, every join on a frame
with tempfile.TemporaryDirectory() as td:
    src = os.path.join(td, "src.mp4")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30000/1001:d=7",
                    "-f", "lavfi", "-i", "aevalsrc=if(between(t\\,2\\,4)\\,0.0005\\,0.3)*sin(2*PI*300*t):d=7",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", src])
    with open(os.path.join(td, "clips.json"), "w") as fh:
        json.dump({"clips": [{"id": 1, "start": 0, "end": 6.5, "hook": "A *test*", "layout": "center", "edit": "hype",
                              "tighten": True, "beats": [{"t": 5, "fx": "slowmo", "len": 0.6}, {"t": 4.6, "fx": "punch"}]}]}, fh)
    r = subprocess.run([sys.executable, os.path.join(S, "render.py"), src, "--clips", os.path.join(td, "clips.json"),
                        "--out", td], capture_output=True, text=True)
    try:
        got = json.loads(r.stdout)
    except Exception:
        got = {"error": r.stderr[-300:]}
    check("test render", got.get("ok") and got["silence_cut"] > 1.4, str(got))
    if got.get("ok"):
        import cv2
        cap = cv2.VideoCapture(got["file"])
        n = 0
        while cap.grab():
            n += 1
        pcm = C.read_pcm(got["file"], 0, 60)
        check("picture and sound are the same length", abs(n * 1001 / 30000 - len(pcm) / C.SR) < 0.03, f"{n} frames, {len(pcm) / C.SR:.3f} s")
        cap.release()

    # The same with a Malayalam name, a crop path too long for a Windows
    # command line, and a broken clip before it.
    home = os.path.join(td, "കാഴ്ച")
    os.makedirs(home)
    src = shutil.copy(src, os.path.join(home, "കാഴ്ച.mp4"))
    path = [[i / 50, 0.5 + 0.3 * (i % 100) / 100, "glide"] for i in range(300)]
    with open(os.path.join(home, "clips.json"), "w") as fh:
        json.dump({"clips": [{"id": 1, "start": 0}, {"id": 2, "start": 0, "end": 6.5, "layout": "center", "focus_path": path}]}, fh)
    r = subprocess.run([sys.executable, os.path.join(S, "render.py"), src, "--clips", os.path.join(home, "clips.json"),
                        "--out", home, "--preview"], capture_output=True, encoding="utf-8")
    got = [json.loads(ln) for ln in r.stdout.splitlines()]
    check("a broken clip does not stop the next one", [g["ok"] for g in got] == [False, True], r.stdout[-600:] + r.stderr[-300:])
    long = os.path.join(home, "_work", "clip_02.filter")
    check("a long crop path goes in a file", os.path.exists(long) and os.path.getsize(long) > 32767)
    import peek
    sheet = peek.make_sheet(src, [1.0], os.path.join(home, "x.jpg"))
    check("contact sheet in a Malayalam folder", sheet and os.path.exists(sheet))

# 4. face detector loads (from a Malayalam folder too) and finds nothing in a blank frame
import faces
check("face detector kind", faces.kind() in ("yunet", "haar"))
with tempfile.TemporaryDirectory() as td:
    home = os.path.join(td, "കാഴ്ച")
    os.makedirs(home)
    faces.YUNET, faces.YUNET_2026 = shutil.copy(faces.YUNET, home), shutil.copy(faces.YUNET_2026, home)
    faces._state["kind"] = None
    check("face detector in a Malayalam folder", faces.kind() == "yunet", faces.kind())
check("blank frame -> no faces", faces.detect(np.full((360, 640, 3), 255, np.uint8)) == [])

# 5. docs: every reference and script named in SKILL.md exists; commands map to references
skill = open(os.path.join(ROOT, "SKILL.md"), encoding="utf-8").read()
check("SKILL.md front matter", skill.startswith("---\nname: clip-forge\n"))
versions = [re.findall(r"\bv\d+\.\d+\b", t) for t in (skill, open(os.path.join(ROOT, "README.md"), encoding="utf-8").read())]
check("SKILL.md and README name the same version", versions[0] == versions[1] and len(versions[0]) == 1, str(versions))
for ref in sorted(set(re.findall(r"references/[a-z]+\.md", skill))):
    check("exists " + ref, os.path.exists(os.path.join(ROOT, ref)))
allmd = skill + "".join(open(f, encoding="utf-8").read() for f in glob.glob(os.path.join(ROOT, "references", "*.md")))
for sc in sorted(set(re.findall(r"\b([a-z_]+\.py)\b", allmd))):
    check("exists scripts/" + sc, os.path.exists(os.path.join(S, sc)))
cmds = sorted(glob.glob(os.path.join(ROOT, "commands", "*.md")))
check("six commands", len(cmds) == 6, str(len(cmds)))
for c in cmds:
    txt = open(c, encoding="utf-8").read()
    name = os.path.basename(c)[:-3]
    refs = re.findall(r"references/[a-z]+\.md", txt)
    check(f"command {name}", f"name: {name}\n" in txt and refs and all(os.path.exists(os.path.join(ROOT, r)) for r in refs)
          and ("/" + name) in skill)
for font in ("Poppins-ExtraBold.ttf", "Anton-Regular.ttf", "NotoSansMalayalam-Bold.ttf"):
    check("font " + font, os.path.exists(os.path.join(ROOT, "assets", "fonts", font)))

# 6. build produces seven valid zips
r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "build.py")], capture_output=True, text=True)
zips = sorted(glob.glob(os.path.join(ROOT, "dist", "*.zip")))
check("build: seven zips", r.returncode == 0 and len(zips) == 7, str(len(zips)))
for z in zips:
    name = os.path.basename(z)[:-4]
    with zipfile.ZipFile(z) as zf:
        names = zf.namelist()
        head = zf.read(f"{name}/SKILL.md").decode("utf-8")
        bad = [n for n in names if "__pycache__" in n or n.endswith((".mp4", ".pyc")) or "/work/" in n]
        check(f"zip {name}", head.startswith(f"---\nname: {name}\n") and not bad
              and f"{name}/scripts/render.py" in names and f"{name}/references/editing.md" in names
              and zf.testzip() is None and len(head) < 40000)

print(f"\n{ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
