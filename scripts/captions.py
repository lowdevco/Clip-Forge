#!/usr/bin/env python3
"""Word-by-word captions. Used by render.py, which owns the colours and fonts.

Modes (how the words move; the style decides colour and font size):
  highlight  up to three words, the spoken one lights up  (default)
  box        the same, with a coloured box that jumps from word to word
  word       one big word at a time, for fast clips
  build      a whole phrase that fills in as it is said, for calm talk

Emphasis: numbers, money and the words the caller names are larger and keep
the accent colour. Placement: place() moves the captions off faces.
"""
import itertools
import os
import re
import subprocess
import unicodedata

try:
    import numpy as np
except ImportError:                 # no numpy: no measuring, so no box
    np = None

MODES = ("highlight", "box", "word", "build")
MAX_W = 880                         # widest line that clears the app buttons
BIG = 118                           # emphasised words, percent
WHITE, DARK = "&HFFFFFF&", "&H101010&"
AMOUNT = re.compile(r"\d|[$€£₹%]|^(hundred|thousand|million|billion|trillion|"
                    r"lakh|crore|percent|dollar|rupee|euro)s?\W*$|^(ലക്ഷ|കോടി|രൂപ)",
                    re.I)


def ass_time(t):
    t = max(t, 0)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def clean(text):
    return re.sub(r"[{}\\\r\n]", " ", str(text)).strip()


def is_malayalam(text):
    return any("ഀ" <= ch <= "ൿ" for ch in text)


def _norm(text):
    # Not \w: that drops Malayalam vowel signs, which are part of the word.
    return "".join(c for c in text.lower() if unicodedata.category(c)[0] in "LMN")


def emphasise(words, wanted):
    """Mark the words to stand out: amounts, plus the longer words of wanted
    (a phrase like "never saw it" must not light up every "it")."""
    keys = {_norm(t) for phrase in wanted for t in str(phrase).split()}
    keys = {k for k in keys if len(k) > 3}
    return [{**w, "em": bool(AMOUNT.search(w["w"])) or _norm(w["w"]) in keys}
            for w in words]


def group(words, mode, ml=False):
    """Split the words into the pieces shown together. Never across a
    sentence end or a pause."""
    most, limit = {"word": (3, 12), "build": (7, 30)}.get(mode, (3, 12 if ml else 13))
    out, cur = [], []
    for w in words:
        if cur:
            length = sum(len(x["w"]) + 1 for x in cur) + len(w["w"])
            if len(cur) >= most or length > limit or w["s"] - cur[-1]["e"] > 0.6 \
                    or cur[-1]["w"][-1] in ".?!" \
                    or (mode == "word" and w["s"] - cur[0]["s"] >= 0.22):
                out.append(cur)          # "word" joins only words too short to read
                cur = []
        cur.append(w)
    return out + [cur] if cur else out


def _break_at(chunk):
    """Index of the word that starts a second line, for two even lines."""
    size = [len(w["w"]) + 1 for w in chunk]
    if sum(size) <= 17 or len(chunk) < 2:
        return None
    return min(range(1, len(chunk)), key=lambda i: max(sum(size[:i]), sum(size[i:])))


def _line(chunk, tags, base="", brk=None, gap=" "):
    """The words of a chunk with their own tags. Every word is its own run in
    every version of the line, so words never shift between versions."""
    text = ""
    for j, w in enumerate(chunk):
        text += ("" if j == 0 else r"\N" if j == brk else gap) \
            + f"{{{tags(j, w)}}}{w['w']}{{\\r{base}}}"
    return text


def _scale(w):
    return f"\\fscx{BIG}\\fscy{BIG}" if w["em"] else ""


def measure(folder, style, chunks, breaks, sample, gap=" "):
    """Draw every chunk once, each word in its own pure colour, and read back
    where the letters really are. Returns ([(x0, x1, [word (x0, x1)])], (top,
    bottom) of the sample text), relative to the text's centre, or None."""
    if np is None or not chunks:
        return None
    w, h, k = 1080, 400, 2           # drawn at half size, so wide lines still fit
    paint = ("&H0000FF&", "&H00FF00&", "&HFF0000&")
    rows = [f"{{\\bord0\\shad0}}{sample}"] + [
        _line(c, lambda j, x: f"\\c{paint[j % 3]}\\bord0\\shad0{_scale(x)}", "", b, gap)
        for c, b in zip(chunks, breaks)]
    path = os.path.join(folder, "measure.ass")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"[Script Info]\nScriptType: v4.00+\nPlayResX: {w * k}\nPlayResY: {h * k}\n"
                 "WrapStyle: 2\nScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
                 "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
                 "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
                 "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
                 f"Alignment, MarginL, MarginR, MarginV, Encoding\n{style}\n\n[Events]\n"
                 "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
                 "Effect, Text\n"
                 + "".join(f"Dialogue: 0,{ass_time(i / 10)},{ass_time((i + 1) / 10)},Cap,,"
                           f"0,0,0,,{{\\pos({w * k // 2},{h * k // 2})}}{t}\n"
                           for i, t in enumerate(rows)))
    proc = subprocess.Popen(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
         f"color=black:s={w}x{h}:r=10:d={len(rows) / 10},format=rgb24",
         "-vf", "ass=measure.ass:fontsdir=fonts", "-frames:v", str(len(rows)),
         "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
        cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def span(hit, mid):
        i = np.flatnonzero(hit)
        return ((int(i[0]) - mid) * k, (int(i[-1]) + 1 - mid) * k) if len(i) else (0, 0)

    lines, tall = [], None
    for n in range(len(rows)):
        buf = proc.stdout.read(w * h * 3)
        if len(buf) < w * h * 3:
            break
        ink = np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 3) > 100
        if n == 0:
            tall = span(ink.any(axis=(1, 2)), h // 2)
            continue
        cols = ink.any(axis=0)
        lines.append((*span(cols.any(axis=1), w // 2),
                      [span(cols[:, j], w // 2) for j in range(min(len(chunks[n - 1]), 3))]))
    proc.stdout.close()
    proc.wait()
    return (lines, tall) if len(lines) == len(chunks) else None


def _rounded(w, h, r):
    """ASS drawing of a rounded rectangle."""
    r = min(r, w // 2, h // 2)
    q = round(r * 0.45)              # control points of a near-circular corner
    return (f"m {r} 0 l {w - r} 0 b {w - q} 0 {w} {q} {w} {r} l {w} {h - r} "
            f"b {w} {h - q} {w - q} {h} {w - r} {h} l {r} {h} "
            f"b {q} {h} 0 {h - q} 0 {h - r} l 0 {r} b 0 {q} {q} 0 {r} 0")


def half_height(mode, size):
    """Half the height a caption can take up."""
    return round(size * {"word": 1.0, "build": 1.3}.get(mode, 0.6))


def events(folder, style, words, mode, st, size, y, total, ml=False, anim=True, cx=540):
    """Dialogue lines for the captions. y is a height, or [(from, to, height)]
    when it changes with the picture. Returns (lines, chunks, mode used)."""
    big = round(size * 1.6)
    if mode == "word":
        style = style.replace(f",{size},", f",{big},", 1)
        words = [{**w, "em2": w["em"], "em": False} for w in words]
    chunks = group(words, mode, ml)
    breaks = [_break_at(c) if mode == "build" else None for c in chunks]
    gap = "  " if mode == "box" else " "         # room for the box between words
    got = measure(folder, style, chunks, breaks, "HAM" if st["upper"] else "Hdpg", gap)
    if got is None and mode == "box":
        mode = "highlight"
    hi, out = st["hi"], []
    spans = y if isinstance(y, list) else [(0.0, total, y)]

    def add(layer, a, b, text):
        a, b = max(a, since), min(b, until)
        if b - a >= 0.02:
            out.append(f"Dialogue: {layer},{ass_time(a)},{ass_time(b)},"
                       f"{'Flash' if layer == 1 else 'Cap'},,0,0,0,,{text}")

    for (ci, chunk), (since, until, y) in itertools.product(enumerate(chunks), spans):
        following = chunks[ci + 1][0]["s"] if ci + 1 < len(chunks) else total
        end = min(chunk[-1]["e"] + 0.25, following, total)
        if chunk[0]["s"] >= until or end <= since:
            continue
        full = big if mode == "word" else size
        if got:
            wide = max(got[0][ci][1] - got[0][ci][0], 1)
        else:                        # no measuring: a cautious guess
            wide = max(len(" ".join(w["w"] for w in chunk)) * full * 0.68, 1)
            wide = wide / 2 if breaks[ci] else wide
        fit = min(MAX_W / wide, 1.0)
        base = f"\\fs{int(full * fit)}" if fit < 1 or mode == "word" else ""
        fit = int(full * fit) / full if fit < 1 else 1.0
        at = f"{{\\pos({cx},{y}){base}}}"

        if mode == "word":
            pop = (r"\fscx70\fscy70\t(0,80,\fscx106\fscy106)\t(80,140,\fscx100\fscy100)"
                   if anim else "")
            text = _line(chunk, lambda j, w: (f"\\c{hi}" if w["em2"] else "") + pop, base)
            add(2, chunk[0]["s"], end, at + text)
            continue
        for i, now in enumerate(chunk):
            a, b = now["s"], chunk[i + 1]["s"] if i + 1 < len(chunk) else end

            def tags(j, w):
                own = (f"\\c{hi}" if w["em"] else "") + _scale(w)
                if mode == "build":
                    if j > i:
                        return own + r"\alpha&HFF&"
                    return own + (r"\alpha&HFF&\t(0,90,\alpha&H00&)" if j == i and anim else "")
                if j != i:
                    return own
                if mode == "box":
                    return f"\\c{DARK}\\bord0\\shad0" + _scale(w)
                to = BIG if w["em"] else 100
                grow = (f"\\fscx{to + 14}\\fscy{to + 14}\\t(0,110,\\fscx{to}\\fscy{to})"
                        if anim else _scale(w))
                return f"\\c{hi}{grow}"
            if mode == "box" and b - a >= 0.02:
                x0, x1 = got[0][ci][2][i]
                tall = [v * fit * (BIG / 100 if now["em"] else 1) for v in got[1]]
                px, py = size * 0.2, size * 0.16
                bw, bh = round((x1 - x0) * fit + 2 * px), round(tall[1] - tall[0] + 2 * py)
                mx, my = round(cx + (x0 + x1) / 2 * fit), round(y + sum(tall) / 2)
                pop = r"\fscx88\fscy88\t(0,80,\fscx100\fscy100)" if anim else ""
                add(1, a, b, f"{{\\an5\\pos({mx},{my})\\bord0\\shad0\\1c{hi}{pop}\\p1}}"
                             f"{_rounded(bw, bh, round(size * 0.2))}{{\\p0}}")
            add(2, a, b, at + _line(chunk, tags, base, breaks[ci], gap))
    return out, chunks, mode


# ---------- placement --------------------------------------------------------
def look(video, W, H, start, dur, rate):
    """Find the faces in rate frames per second of a W x H video:
    [(t, [(x0, y0, x1, y1), ...])], largest first, in fractions of the frame."""
    try:
        import faces as facelib
        if np is None or facelib.kind() == "none":
            return []
    except ImportError:
        return []
    w, h = (int(v * 640 / max(W, H)) // 2 * 2 for v in (W, H))
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
         "-i", video, "-an", "-vf", f"fps={rate:.4f},scale={w}:{h}",
         "-pix_fmt", "bgr24", "-f", "rawvideo", "-"], capture_output=True).stdout
    frames = np.frombuffer(raw, dtype=np.uint8)
    frames = frames[:len(frames) // (w * h * 3) * w * h * 3].reshape(-1, h, w, 3)
    return [((n + 0.5) / rate, [(f["x"] / w, f["y"] / h, (f["x"] + f["w"]) / w,
                                 (f["y"] + f["h"]) / h)
                                for f in facelib.detect(frame.copy(), max_w=w)[:6]])
            for n, frame in enumerate(frames)]


def faces_in_view(seen, view):
    """The (top, bottom) of the faces behind the caption column, one list per
    frame of look(). view(t, x, y) turns a point of the source into output
    pixels."""
    out = []
    for t, found in seen:
        out.append([])
        for f in found:
            (x0, y0), (x1, y1) = view(t, *f[:2]), view(t, *f[2:])
            if x1 > 140 and x0 < 940 and y1 > 0 and y0 < 1920:
                tall = y1 - y0           # the detector leaves out hair and chin
                out[-1].append((y0 - 0.25 * tall, y1 + 0.06 * tall))
    return out


def place(y, half, faces, taken=(), top=560):
    """Best height for the captions. They stay at y unless that covers a face
    in more than a tenth of the clip; then the nearest clear height is used.
    One height for the whole clip: captions that hop about are hard to read.
    taken: [(top, bottom, share of the clip)] for other text. top: the highest
    the text may reach."""
    def over(c, a, b):
        return max(min(c + half, b) - max(c - half, a), 0) / (2 * half)

    def on_face(c):
        return sum(max([over(c, a, b) for a, b in f], default=0) for f in faces) / len(faces)

    if not faces or on_face(y) <= 0.1:
        return y
    spots = [y] + list(range(top + half, 1250 - half + 1, 10))
    return min(spots, key=lambda c: 3 * on_face(c) + abs(c - y) / 1500
               + sum(over(c, a, b) * share for a, b, share in taken))
