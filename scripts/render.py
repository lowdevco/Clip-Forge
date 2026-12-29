#!/usr/bin/env python3
"""Render approved clips as edited 1080x1920 vertical Shorts.

Usage:
  python render.py VIDEO --clips WORKDIR/clips.json --out OUTDIR
                   [--transcript WORKDIR/transcript.json] [--only 1,3]
                   [--edit premium|hype|story|clean|raw]
                   [--style bold|clean|neon|fire] [--watermark "@handle"]
                   [--captions highlight|box|word|build]
                   [--outro "FOLLOW FOR MORE"] [--progress] [--preview]

Command-line options set the default for every clip; a clip can override each
with its own key. --preview renders small, fast drafts (540x960,
*_preview.mp4) for checking framing and timing before the full render.

clips.json:
{"clips": [{
   "id": 1, "start": 754.2, "end": 791.0,     # seconds in the source video
   "hook": "He quit a *40 lakh* job",  # headline; *stars* mark the accent words
   "hook_hold": false,    # true keeps the headline up for the whole clip
   "hook_y": 340,         # headline height (px from top) if the default
                          #   spot covers something that matters
   "slug": "quit-job",    # optional file-name part
   "layout": "auto",      # auto | speaker | center | blur | split | stack
   "focus_x": 0.5,        # center: 0 = left edge, 1 = right edge
   "focus_path": [[754.2, 0.3], [760.0, 0.7]],  # speaker/center: follow a
   "focus_mode": "cut",   #   subject over time; "cut" jumps, "pan" glides;
                          #   a point [t, x, "glide"] glides on its own
   "zoom": 1.4,           # blur: enlarge the sharp picture, trimming sides
   "facecam": [1500, 20, 400, 300],   # split: x,y,w,h in source pixels
   "faces": [[0.27, 0.4], [0.74, 0.42]],  # stack: centre of each face (0-1)
   "snap": true,          # false = cut at exactly "start" and "end". Otherwise
                          #   the edges move (under half a second) so they
                          #   never land inside a word or beside a camera cut
   "tighten": true,       # cut silences > 0.7 s (talk clips)
   "zoomcuts": false,     # turn off story's zoom cuts when the source
                          #   already cuts between cameras every few seconds
   "captions": "box",     # false = none; true or "highlight" = the spoken word
                          #   lights up; "box" = a box jumps from word to word;
                          #   "word" = one big word at a time; "build" = the
                          #   phrase fills in as it is said
   "emphasis": ["crazy"], # words to make bigger, on top of amounts and the
                          #   hook's *starred* words; false = none at all
   "caption_y": 1150,     # caption height; left out, they keep off faces
   "edit": "premium",     # the editing treatment, see below
   "beats": [             # key moments; "auto" finds them from the sound
     "auto",              #   (in a list: the found ones plus your own)
     {"t": 771.5, "fx": ["punch", "shake"], "text": "SQUAD WIPE"},
     {"t": 780.0, "fx": "slowmo", "len": 1.2}],
   "grade": "punchy",     # soft | punchy | vivid | none
   "style": "bold",       # caption look: bold | clean | neon | fire
   "outro": "FOLLOW FOR MORE",   # tag over the last 1.6 s
   "watermark": "@handle",
   "progress": true
}]}

Edits (what an editor would do by hand, as one word)
  premium  colour grade, slow push-in, punch-in zoom with a soft thump on the
           loudest moments, animated headline and captions  (default)
  hype     gameplay and sports: stronger grade, punch + shake + flash on the
           beats, big condensed headline, progress bar
  story    talk: zoom cuts on sentence changes, soft grade, animated captions
  clean    soft grade and animated text, no zooms or sound effects
  raw      no treatment: plain cut, boxed headline, static captions

Beat effects: punch (zoom hit), shake, flash, slowmo (half speed for "len"
seconds). "text" adds a callout word that pops on screen at that moment.

Text stays inside the area the Shorts, Reels and TikTok buttons leave free:
roughly x 60-890 and y 290-1250 of the 1080x1920 frame.
"""
import argparse
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import traceback
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import captions as caplib                                        # noqa: E402
from captions import ass_time, clean, is_malayalam               # noqa: E402
try:
    import cuts as cutlib
except ImportError:            # no numpy: cut at the times given
    cutlib = None
FONTS = os.path.join(HERE, "..", "assets", "fonts")
OUT_W, OUT_H = 1080, 1920
SPLIT_TOP = 608            # facecam band height in the split layout
STACK_H = OUT_H // 2       # each speaker's cell in the stack layout
HOOK_Y, CALL_Y, OUTRO_Y, MARK_Y = 340, 660, 980, 1242
HOOK_SECONDS = 3.5
NOT_SPEECH = re.compile(r"^(>+|\[[^\]]*\]?|[^\[\]]*\]|[\W_]*)$")

# Caption looks. Colours are ASS order (&HBBGGRR&); "bar" is the same accent
# as RRGGBB for the progress bar.
STYLES = {
    "bold":  {"size": 80, "upper": True,  "hi": "&H00E6FF&", "bar": "FFE600",
              "outline": 7, "shadow": 3, "outline_col": "&H00000000", "y": 1150},
    "clean": {"size": 62, "upper": False, "hi": "&HFFD28C&", "bar": "8CD2FF",
              "outline": 4, "shadow": 1, "outline_col": "&H00000000", "y": 1180},
    "neon":  {"size": 78, "upper": True,  "hi": "&H14FF39&", "bar": "39FF14",
              "outline": 8, "shadow": 0, "outline_col": "&H003D0A2B", "y": 1150},
    "fire":  {"size": 86, "upper": True,  "hi": "&H007AFF&", "bar": "FF7A00",
              "outline": 8, "shadow": 4, "outline_col": "&H00000000", "y": 1150},
}

# One lookup table does both colour jobs, which is several times faster than
# separate filters: an S-curve on brightness (deeper shadows, no blown
# highlights) and a colour boost that fades out on colours already strong, so
# skin and neon do not turn garish.
# Dark footage gets its shadows lifted instead: deeper ones would turn a dim
# room into a black screen on a phone.
def _grade(contrast, colour, extra="", dark=False):
    y = "(clip(val,16,235)-16)/219"
    if dark:
        contrast, extra = f"if(lt({y},0.5),{-contrast / 2},{contrast})", ""
    c = f"128+(val-128)*(1+{colour}*(1-abs(val-128)/112))"
    return (f"format=yuv420p,lutyuv=y='16+219*({y}-{contrast}*sin(2*PI*{y})/(2*PI))'"
            f":u='{c}':v='{c}'{extra}")


GRADES = {
    "soft":   (0.07, 0.14),
    "punchy": (0.15, 0.28),
    "vivid":  (0.22, 0.42, ",vignette=PI/6"),
}
SHARPEN = {"soft": 0.3, "punchy": 0.45, "vivid": 0.6}

# title: box = plain white label, bold = big outlined text, impact = condensed caps
EDITS = {
    "raw":     {"grade": None, "push": 0.0, "beats": None, "fx": (),
                "sfx": 0.0, "anim": False, "title": "box", "zoomcuts": False,
                "punch": 0.0, "progress": False},
    "clean":   {"grade": "soft", "push": 0.0, "beats": None, "fx": (),
                "sfx": 0.0, "anim": True, "title": "bold", "zoomcuts": False,
                "punch": 0.0, "progress": False},
    "premium": {"grade": "punchy", "push": 0.05, "beats": "auto",
                "fx": ("punch",), "sfx": 0.40, "anim": True, "title": "bold",
                "zoomcuts": False, "punch": 0.11, "progress": False},
    "hype":    {"grade": "vivid", "push": 0.06, "beats": "auto",
                "fx": ("punch", "shake", "flash"), "sfx": 0.65, "anim": True,
                "title": "impact", "zoomcuts": False, "punch": 0.16,
                "progress": True},
    "story":   {"grade": "soft", "push": 0.0, "beats": None, "fx": ("punch",),
                "sfx": 0.30, "anim": True, "title": "bold", "zoomcuts": True,
                "punch": 0.10, "progress": False},
}
TITLES = {  # font, size, characters per line, upper case
    "box":    ("Poppins ExtraBold", 64, 24, False),
    "bold":   ("Poppins ExtraBold", 82, 17, False),
    "impact": ("Anton", 122, 18, True),
}


def run(cmd, **kw):
    # ffmpeg writes UTF-8 (file names, titles) whatever Windows is set to.
    return subprocess.run(cmd, capture_output=True, encoding="utf-8",
                          errors="replace", **kw)


def probe(video):
    data = json.loads(run(["ffprobe", "-v", "error", "-show_streams",
                           "-show_format", "-of", "json", video]).stdout)
    st = next(x for x in data["streams"] if x.get("codec_type") == "video")
    w, h = int(st["width"]), int(st["height"])
    # Phones store upright video sideways plus a "rotate me" note; ffmpeg turns
    # the picture before our filters see it.
    turn = next((d["rotation"] for d in st.get("side_data_list", [])
                 if "rotation" in d), (st.get("tags") or {}).get("rotate", 0))
    if round(abs(float(turn))) % 180 == 90:
        w, h = h, w
    fps = Fraction(0)
    for key in ("avg_frame_rate", "r_frame_rate"):   # avg: phones vary theirs
        num, den = (st.get(key) or "0/1").split("/")
        if int(num) and int(den):
            fps = Fraction(int(num), int(den))
            break
    if not 10 <= fps <= 61:
        fps = Fraction(60 if fps > 61 else 30)
    for std in (Fraction(24000, 1001), Fraction(24), Fraction(25),
                Fraction(30000, 1001), Fraction(30), Fraction(50),
                Fraction(60000, 1001), Fraction(60)):
        if abs(fps - std) < 0.012:
            fps = std
            break
    else:
        fps = Fraction(round(fps))
    return {"w": w, "h": h, "fps": fps,
            "duration": float(data["format"]["duration"]),
            "audio": any(x.get("codec_type") == "audio" for x in data["streams"]),
            "hdr": st.get("color_transfer") in ("arib-std-b67", "smpte2084")}


def even(x):
    return int(x) // 2 * 2


def clamp(v, lo, hi):
    return min(max(v, lo), hi)


# ---------- framing ----------------------------------------------------------
def find_faces(video, start, end, n=14):
    """Sample frames; return the faces seen in at least a third of them, each
    as {cx, cy, h, rate} in 0-1 fractions, most prominent first."""
    try:
        import cv2
        import numpy as np
        import faces as facelib
    except ImportError:
        return []
    cap = cv2.VideoCapture(video)
    tracks = []
    for i in range(n):
        cap.set(cv2.CAP_PROP_POS_MSEC, (start + (end - start) * (i + 0.5) / n) * 1000)
        ok, frame = cap.read()
        if not ok:
            continue
        H, W = frame.shape[:2]
        for f in facelib.detect(frame)[:4]:
            if f["h"] / H < 0.07:
                continue
            cx, cy = (f["x"] + f["w"] / 2) / W, (f["y"] + f["h"] / 2) / H
            for tr in tracks:
                if abs(np.median(tr["cx"]) - cx) < 0.12:
                    break
            else:
                tr = {"cx": [], "cy": [], "h": []}
                tracks.append(tr)
            tr["cx"].append(cx)
            tr["cy"].append(cy)
            tr["h"].append(f["h"] / H)
    cap.release()
    out = [{"cx": float(np.median(t["cx"])), "cy": float(np.median(t["cy"])),
            "h": float(np.median(t["h"])), "rate": len(t["cx"]) / n}
           for t in tracks if len(t["cx"]) / n >= 0.33]
    out.sort(key=lambda t: -t["rate"] * t["h"])
    return out


def facecam_away(video, info, start, dur, box):
    """Creators cut from the small facecam to a full-screen face or to the game
    alone. Returns those stretches of a split clip, exact to the frame, as
    [(from, to, centre x of the face, look() of it)]."""
    W, H, fps = info["w"], info["h"], info["fps"]
    seen = caplib.look(video, W, H, start, dur, 4)
    if not seen:
        return []
    import numpy as np
    x, y, w, h = box
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
         "-i", video, "-an", "-vf", f"fps={fps}:start_time=0,crop={w}:{h}:{x}:{y},"
         "scale=48:36:flags=area,format=gray", "-f", "rawvideo", "-"],
        capture_output=True).stdout
    pic = np.frombuffer(raw, dtype=np.uint8)
    pic = pic[:len(pic) // 1728 * 1728].reshape(-1, 1728).astype(np.float32)

    def inside(f):
        return (f[0] * W > x - 0.08 * w and f[2] * W < x + 1.08 * w
                and f[1] * H > y - 0.08 * h and f[3] * H < y + 1.08 * h)

    # What the box looks like with the facecam in it. The room behind the
    # person stays the same, so this holds when a hand covers the face.
    here = [int(t * fps) for t, found in seen
            if any(map(inside, found)) and int(t * fps) < len(pic)]
    if len(here) < 4:
        return []
    pic -= pic.mean(axis=1, keepdims=True)
    pic /= pic.std(axis=1, keepdims=True) + 1e-3
    ref = np.median(pic[here], axis=0)
    like = pic @ ref / (np.linalg.norm(ref) * np.linalg.norm(pic, axis=1) + 1e-6)
    if np.median(like[here]) < 0.75:     # a cut-out over the game: cannot tell
        return []
    on, least = like > 0.65, max(int(fps * 0.2), 1)
    for value in (True, False):          # a flash is not a change of layout
        edges = [0, *(np.flatnonzero(np.diff(on)) + 1), len(on)]
        for a, b in zip(edges, edges[1:]):
            if on[a] == value and b - a < least:
                on[a:b] = not value
    edges = [0, *(np.flatnonzero(np.diff(on)) + 1), len(on)]
    out = []
    for a, b in zip(edges, edges[1:]):
        if on[a]:
            continue
        shot = [(t, found) for t, found in seen if a <= t * fps < b]
        big = [f[0][0] + f[0][2] for _, f in shot if f and f[0][3] - f[0][1] > 0.15]
        out.append((float(a / fps), float(b / fps),
                    float(np.median(big)) / 2 if big else 0.5, shot))
    return out


def choose_layout(clip, video, start, end):
    """Return (layout, centre x fraction or None, two face centres or None)."""
    layout = clip.get("layout", "auto")
    if layout == "split" and not clip.get("facecam"):
        layout = "blur"
    cx, pair = None, None
    if layout == "stack":
        pair = clip.get("faces")
        if not pair or len(pair) < 2:
            found = sorted(find_faces(video, start, end)[:2], key=lambda f: f["cx"])
            pair = [[f["cx"], f["cy"]] for f in found]
        if len(pair) < 2:
            layout, pair = "blur", None
    if layout in ("auto", "speaker"):
        found = find_faces(video, start, end)
        best = found[0] if found else None
        if layout == "auto":
            layout = "speaker" if (best and best["rate"] >= 0.5
                                   and best["h"] >= 0.12) else "blur"
        cx = best["cx"] if best else 0.5
    if layout == "center" and clip.get("focus_x") is not None:
        cx = clamp(float(clip["focus_x"]), 0.0, 1.0)
    return layout, cx, pair


def path_expr(points, mode, W, cw, tol=0.0):
    """ffmpeg expression for the crop's left edge following [[t, cx], ...]
    (t in output seconds). "cut" holds each position until the next point,
    "pan" eases between them; a point [t, cx, "glide"] is reached by a steady
    move from the one before. tol (half a frame) makes a jump land on the
    frame of the camera cut and not one late."""
    pts = [(max(float(p[0]) - tol, 0.0), clamp(float(p[1]) * W - cw / 2, 0, W - cw),
            mode == "pan" or len(p) > 2) for p in points][:300]
    if not pts:
        return None
    if len(pts) == 1:
        return str(even(pts[0][1]))
    terms = []
    for i, (t, x, _) in enumerate(pts):
        a = 0.0 if i == 0 else t
        if i + 1 == len(pts):
            terms.append(f"gte(t,{a:.3f})*{x:.1f}")
            continue
        b, x1, glide = pts[i + 1]
        gate = f"gte(t,{a:.3f})*lt(t,{b:.3f})"
        if glide:
            u = f"((t-{a:.3f})/{max(b - a, 0.05):.3f})"
            if mode == "pan":
                u = f"({u}*{u}*(3-2*{u}))"
            terms.append(f"{gate}*({x:.1f}+({x1 - x:.1f})*{u})")
        else:
            terms.append(f"{gate}*{x:.1f}")
    # ffmpeg refuses 100 terms added in a row, so add them up in groups.
    return "+".join("(" + "+".join(terms[i:i + 20]) + ")" for i in range(0, len(terms), 20))


def crop_box(cx, W, H):
    """9:16 crop of a W x H frame centred on cx: (width, left edge)."""
    cw = min(even(H * 9 / 16), W)
    return cw, even(clamp((cx if cx is not None else 0.5) * W - cw / 2, 0, W - cw))


def viewer(layout, cx, clip, info, follow, pieces):
    """Function (t, x, y) -> output pixels, for a point of the source given in
    fractions at t seconds into the uncut clip. Matches video_chain."""
    W, H = info["w"], info["h"]
    if layout == "blur":
        zw = OUT_W * clamp(float(clip.get("zoom", 1.0)), 1.0, 2.5)
        return lambda t, x, y: (OUT_W / 2 + (x - 0.5) * zw,
                                OUT_H / 2 + (y - 0.5) * zw * H / W)

    def look(t, x, y):
        c = cx
        if follow:
            now = remap(t, pieces)
            c = ([p[1] for p in follow if p[0] <= now] or [follow[0][1]])[-1]
        cw, left = crop_box(c, W, H)
        k = max(OUT_W / cw, OUT_H / H)
        return (OUT_W / 2 + (x * W - left - cw / 2) * k, OUT_H / 2 + (y - 0.5) * H * k)
    return look


def facecam_box(clip, W, H):
    x, y, w, h = [even(v) for v in clip["facecam"]]
    return x, y, min(w, W - x), min(h, H - y)


def video_chain(layout, cx, pair, clip, W, H, xpath=None, move="", away=(), tol=0.0):
    """Return filter text turning [v0] into [vl] at 1080x1920. move is the
    camera move; it runs before the enlarging, on fewer pixels. away: the
    stretches (from, to, centre x) of a split clip to show full screen."""
    if layout in ("speaker", "center"):
        cw, x = crop_box(cx, W, H)
        xe = f"2*floor(({xpath})/2)" if xpath else x
        return (f"[v0]crop={cw}:{H}:'{xe}':0{move},scale={OUT_W}:{OUT_H}:"
                f"force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={OUT_W}:{OUT_H}[vl]")
    if layout == "split":
        fx, fy, fw, fh = facecam_box(clip, W, H)
        bot_h = OUT_H - SPLIT_TOP
        gw = min(even(H * OUT_W / bot_h), W)
        full = ""
        if away:
            cw, _ = crop_box(0.5, W, H)
            xe = path_expr([[a, c] for a, _, c in away], "cut", W, cw, tol)
            when = "+".join(f"gte(t,{a - tol:.3f})*lt(t,{b - tol:.3f})" for a, b, _ in away)
            full = (f"[c]crop={cw}:{H}:'2*floor(({xe})/2)':0,scale={OUT_W}:{OUT_H}:"
                    f"force_original_aspect_ratio=increase:flags=lanczos,"
                    f"crop={OUT_W}:{OUT_H}[full];[two][full]overlay=enable='{when}'[vl]")
        return (f"[v0]split={'3[a][b][c]' if away else '2[a][b]'};"
                f"[a]crop={fw}:{fh}:{fx}:{fy},scale={OUT_W}:{SPLIT_TOP}:"
                f"force_original_aspect_ratio=increase:flags=lanczos,crop={OUT_W}:{SPLIT_TOP}[top];"
                f"[b]crop={gw}:{H}:{even((W - gw) / 2)}:0,"
                f"scale={OUT_W}:{bot_h}:flags=lanczos[bot];[top][bot]vstack"
                + (f"[two];{full}" if away else "[vl]"))
    if layout == "stack":
        # Two speakers, one above the other, each in a 1080x960 cell.
        ch = even(H * clamp(float(clip.get("stack_crop", 0.8)), 0.3, 1.0))
        cw = min(even(ch * OUT_W / STACK_H), W)
        ch = even(cw * STACK_H / OUT_W)
        cells = []
        for (fx, fy), tag in zip(pair[:2], ("p", "q")):
            x = even(clamp(float(fx) * W - cw / 2, 0, W - cw))
            y = even(clamp(float(fy) * H - ch * 0.42, 0, H - ch))
            cells.append(f"[{tag}]crop={cw}:{ch}:{x}:{y},"
                         f"scale={OUT_W}:{STACK_H}:flags=lanczos[{tag}o]")
        return (f"[v0]split[p][q];{cells[0]};{cells[1]};"
                f"[po][qo]vstack,drawbox=x=0:y={STACK_H - 3}:w={OUT_W}:h=6:"
                f"color=white@0.9:t=fill[vl]")
    # blur: "zoom" > 1 enlarges the sharp picture and trims its sides
    zw = even(OUT_W * clamp(float(clip.get("zoom", 1.0)), 1.0, 2.5))
    return (f"[v0]split[a][b];"
            f"[a]scale=270:480:force_original_aspect_ratio=increase,"
            f"crop=270:480,boxblur=12:3,scale={OUT_W}:{OUT_H},"
            f"eq=brightness=-0.20:saturation=1.15[bg];"
            f"[b]scale={zw}:-2:flags=lanczos,crop={OUT_W}:ih,"
            f"pad=iw:ih+8:0:4:color=white[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2{move}[vl]")


# ---------- timing -----------------------------------------------------------
def keep_segments(words, dur, tighten, max_gap=0.7, pad=0.15):
    """Parts of the clip (clip-relative seconds) to keep, going by the words
    alone. Used when the sound has no clear silences (see cuts.keep)."""
    if not tighten or len(words) < 4:
        return [(0.0, dur)]
    segs, a = [], 0.0
    prev_end = words[0]["s"]
    for w in words:
        if w["s"] - prev_end > max_gap:
            segs.append((a, min(prev_end + pad, dur)))
            a = max(w["s"] - pad, 0)
        prev_end = max(prev_end, w["e"])
    segs.append((a, dur))
    segs = [(round(s, 3), round(e, 3)) for s, e in segs if e - s > 0.2]
    return segs or [(0.0, dur)]


def build_pieces(segs, slow):
    """Kept segments plus slow-motion spans -> [(start, end, speed)]."""
    out = []
    for s, e in segs:
        cur = s
        for a, b, sp in sorted(slow):
            a2, b2 = max(a, s), min(b, e)
            if b2 - a2 < 0.1 or a2 < cur:
                continue
            if a2 - cur > 0.02:
                out.append((cur, a2, 1.0))
            out.append((a2, b2, sp))
            cur = b2
        if e - cur > 0.02:
            out.append((cur, e, 1.0))
    return out


def on_frames(pieces, fps):
    """Move every join onto a frame of the output, so picture and sound pieces
    are exactly as long as each other and never drift apart."""
    out, t = [], None
    for s, e, sp in pieces:
        a, b = round(s * fps), round(e * fps)
        a = a if t is None else max(a, t)
        if b - a >= 2:
            out.append((float(a / fps), float(b / fps), sp))
            t = b
    return out


def remap(t, pieces):
    """Clip-relative source time -> time in the rendered clip."""
    acc = 0.0
    for s, e, sp in pieces:
        if t < s:
            return acc
        if t <= e:
            return acc + (t - s) / sp
        acc += (e - s) / sp
    return acc


def auto_beats(video, start, dur):
    """The moments where the sound jumps hardest (a shot, a shout, a laugh),
    as clip-relative seconds. At most one per ~7 s, none under the headline."""
    if not cutlib:
        return []
    np = cutlib.np
    fine = cutlib.loudness(cutlib.read_pcm(video, start, dur))     # 10 ms steps
    if len(fine) < 300:
        return []
    db = 10 * np.log10((10 ** (fine[:len(fine) // 10 * 10] / 10))
                       .reshape(-1, 10).mean(axis=1))              # 0.1 s steps
    rise = np.array([db[i] - db[max(0, i - 10):i].mean() if i else 0.0
                     for i in range(len(db))])
    picked = []
    for i in np.argsort(-rise):
        t = i * 0.1
        if rise[i] < 6 or len(picked) >= min(4, int(dur / 7) + 1):
            break
        if t < 3.0 or t > dur - 1.2 or any(abs(t - p) < 5 for p in picked):
            continue
        # Land on the attack itself: the steepest 30 ms around the window.
        k = np.arange(i * 10 - 10, min(i * 10 + 15, len(fine) - 3))
        t = (k[np.argmax(fine[k + 3] - fine[k])] + 2) * 0.01
        picked.append(round(float(t), 2))
    return sorted(picked)


def sentence_cuts(words, total, min_len=2.6, joins=()):
    """Spans (output seconds) to show slightly zoomed in, alternating with
    normal framing at sentence changes: the classic talking-head zoom cut.
    joins are the times where a silence was taken out. The picture jumps
    there anyway, so the zoom changes on that exact frame and hides it."""
    marks = [(j, True) for j in joins]
    for prev, w in zip(words, words[1:]):
        ended = prev["w"].rstrip().endswith((".", "?", "!"))
        if (ended or w["s"] - prev["e"] > 0.45) and \
                all(abs(w["s"] - j) > 0.6 for j in joins):
            marks.append((w["s"], False))
    starts = [0.0]
    for t, join in sorted(marks):
        if t - starts[-1] >= (0.9 if join else min_len) and total - t > 0.5:
            starts.append(t)
    if len(starts) < 2:
        return []
    starts.append(total)
    return [(round(a, 3), round(b, 3))
            for i, (a, b) in enumerate(zip(starts, starts[1:])) if i % 2 == 1]


# ---------- text -------------------------------------------------------------
def balanced_wrap(text, width, max_lines=3):
    """Wrap like textwrap, then narrow the width until the lines are even, so
    a headline never ends with one short word alone on the last line."""
    kw = {"break_long_words": False, "break_on_hyphens": False}
    lines = textwrap.wrap(text, width=width, **kw)
    if len(lines) < 2:
        return lines
    n = len(lines)
    for w in range(max(len(text) // n, 6), width + 1):
        trial = textwrap.wrap(text, width=w, **kw)
        if len(trial) <= n:
            return trial[:max_lines]
    return lines[:max_lines]


def hook_lines(hook, width, upper):
    """Headline -> lines of (word, is_accent). *Stars* mark accent words."""
    toks = []
    for i, seg in enumerate(clean(hook).split("*")):
        for w in seg.split():
            toks.append((w.upper() if upper else w, i % 2 == 1))
    lines, k = [], 0
    for ln in balanced_wrap(" ".join(w for w, _ in toks), width):
        n = len(ln.split())
        lines.append(toks[k:k + n])
        k += n
    return lines


POP = (r"\fscx72\fscy72\t(0,150,\fscx108\fscy108)"
       r"\t(150,240,\fscx100\fscy100)")


def build_ass(path, words, hook, layout, total, style, edit, watermark=None,
              beats=(), outro=None, hook_hold=False, hook_pos=None,
              mode="highlight", emphasis=(), cap_pos=None, faces=(), away=()):
    """Write the subtitle file. Returns {"chunks", "mode", "y"}."""
    st = STYLES.get(style, STYLES["bold"])
    text_all = " ".join(w["w"] for w in words) + " " + (hook or "")
    ml = is_malayalam(text_all)
    cap_font = "Noto Sans Malayalam" if ml else "Poppins ExtraBold"
    size = round(st["size"] * 0.81) if ml else st["size"]
    cap_y = {"split": SPLIT_TOP, "stack": STACK_H}.get(layout, st["y"])
    half = caplib.half_height(mode, size)

    seam = layout == "split"

    def by_shot(usual, full):
        """[(from, to, height)]: the usual height, or full[i] during the
        full-screen shot i of a split clip."""
        spans, t = [], 0.0
        for (a, b, _), y in zip(away, full):
            spans += [(t, a, usual), (a, b, y)]
            t = b
        return [s for s in spans + [(t, total, usual)] if s[1] - s[0] > 0.01]

    t_font, t_size, t_width, t_upper = TITLES[edit["title"]]
    if ml:
        t_font, t_size, t_width, t_upper = "Noto Sans Malayalam", 62, 18, False
    accent = "&H00" + st["hi"][2:-1]             # style colour form
    bold = -1 if ml else 0
    boxed = edit["title"] == "box"
    if boxed:
        hook_style = (f"Style: Hook,{t_font},{58 if ml else 64},&H00101010,"
                      f"&H00101010,&H00FFFFFF,&H00FFFFFF,{bold},0,0,0,100,100,"
                      f"0,0,3,16,0,5,60,60,60,1")
    else:
        hook_style = (f"Style: Hook,{t_font},{t_size},&H00FFFFFF,&H00FFFFFF,"
                      f"&H00000000,&H78000000,{bold},0,0,0,100,100,"
                      f"{1 if edit['title'] == 'impact' else 0},0,1,9,5,5,"
                      f"60,60,60,1")
    cap_style = (f"Style: Cap,{cap_font},{size},&H00FFFFFF,&H00FFFFFF,"
                 f"{st['outline_col']},&H96000000,{bold},0,0,0,100,100,0,0,1,"
                 f"{st['outline']},{st['shadow']},5,60,60,60,1")
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {OUT_W}
PlayResY: {OUT_H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{cap_style}
{hook_style}
Style: Call,{t_font},{round(t_size * 1.12)},{accent},{accent},&H00000000,&H78000000,{bold},0,0,0,100,100,1,-4,1,9,5,5,60,60,60,1
Style: Outro,{t_font},{round(t_size * 0.8)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H78000000,{bold},0,0,0,100,100,1,0,1,8,4,5,60,60,60,1
Style: Mark,Poppins ExtraBold,38,&H59FFFFFF,&H59FFFFFF,&H59000000,&H96000000,0,0,0,0,100,100,1,0,1,3,0,5,60,60,60,1
Style: Flash,Arial,20,&H00FFFFFF,&H00FFFFFF,&H00FFFFFF,&H00FFFFFF,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    cx = OUT_W // 2
    anim = edit["anim"]
    taken = []                       # (top, bottom, share of the clip) of other text

    if hook:
        hold = total if hook_hold else min(HOOK_SECONDS, total)
        rows = hook_lines(hook, 20 if (ml and boxed) else t_width, t_upper)
        if boxed:
            step = 112 if ml else 104
        else:
            step = round(t_size * (1.6 if ml else 1.22))
        # On a split clip the headline goes under the seam, not over the face.
        hook_at = by_shot(SPLIT_TOP + half + 30 + step // 2 if seam else HOOK_Y,
                          [HOOK_Y] * len(away))
        if hook_pos is not None:
            hook_at = [(0.0, total, int(clamp(float(hook_pos), 100, 1500)))]
        taken.append((hook_at[0][2] - step // 2,
                      hook_at[0][2] + (len(rows) - 0.5) * step, hold / total))
        for (i, row), (t0, t1, y) in itertools.product(enumerate(rows), hook_at):
            if t0 >= hold:
                continue
            y, t1 = y + i * step, min(t1, hold)
            if boxed:
                text = " ".join(w for w, _ in row)
                tags = f"\\pos({cx},{y})"
            else:
                text = " ".join(f"{{\\c{st['hi']}}}{w}{{\\c&HFFFFFF&}}" if em else w
                                for w, em in row)
                tags = f"\\pos({cx},{y})" + ("\\fad(0,220)" if t1 == hold else "") \
                    + (POP if anim and t0 == 0 else "")
            s = t0 + (i * 0.07 if anim and t0 == 0 else 0)
            lines.append(f"Dialogue: 2,{ass_time(s)},{ass_time(t1)},Hook,,"
                         f"0,0,0,,{{{tags}}}{text}")

    call_at = by_shot(SPLIT_TOP + half + 100 if seam else CALL_Y, [CALL_Y] * len(away))
    for b in beats:
        t = b["out"]
        if "flash" in b["fx"]:
            lines.append(f"Dialogue: 5,{ass_time(t)},{ass_time(t + 0.26)},Flash,,"
                         f"0,0,0,,{{\\pos(0,0)\\1a&H78&\\fad(0,230)\\p1}}"
                         f"m 0 0 l {OUT_W} 0 {OUT_W} {OUT_H} 0 {OUT_H}{{\\p0}}")
        if b.get("text"):
            call_y = next((y for a, b, y in call_at if a <= t < b), CALL_Y)
            taken.append((call_y - 90, call_y + 90, 1.2 / total))
            word = clean(b["text"])
            word = word if ml else word.upper()
            lines.append(f"Dialogue: 3,{ass_time(t)},{ass_time(min(t + 1.2, total))},"
                         f"Call,,0,0,0,,{{\\pos({cx},{call_y})\\fad(0,200){POP}}}{word}")

    if outro and total > 6:
        taken.append((OUTRO_Y - 60, OUTRO_Y + 60, 1.6 / total))
        lines.append(f"Dialogue: 3,{ass_time(total - 1.6)},{ass_time(total)},Outro,,"
                     f"0,0,0,,{{\\pos({cx},{OUTRO_Y}){POP}}}"
                     f"{clean(outro) if ml else clean(outro).upper()}")

    if watermark:
        taken.append((MARK_Y - 25, MARK_Y + 25, 1.0))

    toks = [{**w, "w": clean(w["w"])} for w in words]
    toks = [{**w, "w": w["w"].upper() if st["upper"] and not ml else w["w"]}
            for w in toks if w["w"]]
    if emphasis is False:
        toks = [{**w, "em": False} for w in toks]
    else:
        starred = str(hook or "").split("*")[1::2]
        toks = caplib.emphasise(toks, [*starred, *(emphasis or ())])
    spot = None
    if cap_pos is not None:
        cap_y = int(clamp(float(cap_pos), 100, 1800))
    elif away:
        spot = by_shot(cap_y, [caplib.place(min(st["y"], MARK_Y - 25 - half), half, s, taken)
                               for _, _, s in away])
    elif layout not in ("split", "stack"):       # there the seam is the clear spot
        cap_y = caplib.place(min(cap_y, MARK_Y - 25 - half), half, faces, taken)
    caps, chunks, mode = caplib.events(os.path.dirname(os.path.abspath(path)), cap_style,
                                       toks, mode, st, size, spot or cap_y, total, ml, anim, cx)
    if watermark:
        mark_y = caplib.place(MARK_Y, 25, faces, [b for b in taken if b[2] < 1.0]
                              + [(cap_y - half, cap_y + half, 1.0)], top=290)
        lines.append(f"Dialogue: 0,{ass_time(0)},{ass_time(total)},Mark,,0,0,0,,"
                     f"{{\\pos({cx},{mark_y})}}{clean(watermark)}")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(head + "\n".join(lines + caps) + "\n")
    return {"chunks": len(chunks), "mode": mode, "y": cap_y}


# ---------- render one clip --------------------------------------------------
def filter_options(graph, workdir, name):
    """The ways to hand ffmpeg a filter, to try in order. Windows refuses a
    command over 32k characters, which a crop path that follows someone can
    reach, so a long filter goes in a file: new ffmpeg first, then old."""
    if len(graph) < 20000:
        return [["-filter_complex", graph]]
    with open(os.path.join(workdir, name), "w", encoding="utf-8") as fh:
        fh.write(graph)
    return [["-/filter_complex", name], ["-filter_complex_script", name]]


def normalise_beats(spec, edit, video, start, dur):
    """-> [{"t": clip-relative source seconds, "fx": [...], "text", "len"}]."""
    if spec == "auto":
        return [{"t": t, "fx": list(edit["fx"]), "len": 1.0}
                for t in auto_beats(video, start, dur)]
    out = []
    spec = list(spec or [])
    want_auto = "auto" in spec
    for b in [b for b in spec if isinstance(b, dict)]:
        t = float(b.get("t", 0))
        if start <= t <= start + dur:               # given in source time
            t -= start
        if not 0 <= t < dur:
            continue
        fx = b.get("fx") or list(edit["fx"]) or ["punch"]
        fx = [fx] if isinstance(fx, str) else list(fx)
        out.append({"t": t, "fx": fx, "text": b.get("text"),
                    "len": float(b.get("len", 1.0))})
    if want_auto:                       # ["auto", {...}]: found beats plus yours
        for t in auto_beats(video, start, dur):
            if all(abs(t - b["t"]) > 1.5 for b in out):
                out.append({"t": t, "fx": list(edit["fx"]), "len": 1.0})
    return sorted(out, key=lambda b: b["t"])


def plan_cuts(video, info, clip, words, exact):
    """Work out the clean edges and what to keep between them. Returns
    (start, end, [(s, e) clip-relative] or None, [notes])."""
    start = max(float(clip["start"]), 0)
    end = min(float(clip["end"]), info["duration"])
    if not cutlib or end - start < 3:
        return start, end, None, []
    timed = [w for w in words if start - 2 < w["s"] < end + 2] if exact else []
    t0 = max(start - 1, 0)
    db = cutlib.loudness(cutlib.read_pcm(video, t0, end - t0 + 1))
    notes, shots = [], []
    tighten = clip.get("tighten", False)
    if tighten:
        shots = cutlib.camera_cuts(video, max(start - 0.6, 0), end + 0.6)
    elif clip.get("snap", True):
        shots = cutlib.camera_cuts(video, max(start - 0.6, 0), start + 0.7) \
            + cutlib.camera_cuts(video, end - 0.8, end + 0.6)
    if clip.get("snap", True) and len(db):
        start, end, notes = cutlib.snap(start, end, timed, db, t0, shots,
                                        info["duration"])
    segs = None
    if tighten:
        inside = db[int((start - t0) / cutlib.HOP):int((end - t0) / cutlib.HOP)]
        segs = cutlib.keep(inside, end - start,
                           [{**w, "s": w["s"] - start, "e": w["e"] - start}
                            for w in timed], [c - start for c in shots])
    return start, end, segs, notes


def audio_pieces(pieces, src, fade=0.03):
    """Filter text joining the kept sound into [a0]. Each join is a short
    crossfade built from sound just outside the cut, so there is no click and
    the length still matches the picture exactly."""
    n = len(pieces)
    parts = [f"{src}asplit={n}" + "".join(f"[as{i}]" for i in range(n))]
    for i, (s, e, sp) in enumerate(pieces):
        a = s - (fade / 2 * sp if i else 0)
        b = e + (fade / 2 * sp if i + 1 < n else 0)
        want = (b - a) / sp
        parts.append(f"[as{i}]atrim=start={max(a, 0):.4f}:end={b:.4f},asetpts=PTS-STARTPTS"
                     + (f",atempo={sp}" if sp != 1.0 else "")
                     + f",apad,atrim=end={want:.4f}[ap{i}]")
    last = "[ap0]"
    for i in range(1, n):
        out = "[a0]" if i + 1 == n else f"[ax{i}]"
        parts.append(f"{last}[ap{i}]acrossfade=d={fade}:c1=qsin:c2=qsin{out}")
        last = out
    return parts


def is_dark(video, start, dur):
    """True when the clip is dim on the whole, judged from its key frames."""
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-skip_frame", "nokey", "-ss", f"{start:.3f}",
         "-t", f"{dur:.3f}", "-i", video, "-an", "-vf", "scale=1:1:flags=area,format=gray",
         "-fps_mode", "passthrough", "-f", "rawvideo", "-"], capture_output=True).stdout
    return bool(raw) and sorted(raw)[len(raw) // 2] < 75


def level_gain(video, start, dur, parts, has_audio):
    """dB to add so the clip plays at -14 LUFS, the level the apps use. One
    fixed gain, so quiet parts are not pumped up and down."""
    if not has_audio:
        return 0.0
    res = run(["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{start:.3f}",
               "-t", f"{dur:.3f}", "-i", os.path.abspath(video), "-vn",
               "-filter_complex", ";".join(parts + ["[a0]ebur128=framelog=quiet[m]"]),
               "-map", "[m]", "-f", "null", "-"])
    found = re.findall(r"I:\s+(-?[\d.]+) LUFS", res.stderr)
    if not found or float(found[-1]) < -50:                  # silence: leave it
        return 0.0
    return round(clamp(-14 - float(found[-1]), -24, 24), 2)


def zoom_chain(z, sx, sy, ay, T):
    """Camera move with sub-pixel steps. (zoompan moves in whole pixels, which
    makes a slow push-in stutter.)"""
    zoom = "(" + "+".join(z) + ")"
    left = f"(W-W/{zoom})/2+{'+'.join(sx) or 0}"
    top = f"(H-H/{zoom})*{ay}+{'+'.join(sy) or 0}"
    right, low = f"{left}+W/{zoom}", f"{top}+H/{zoom}"
    moving = zoom.replace(T, "t")           # frames with no zoom pass straight through
    return (f",format=yuv420p,perspective=eval=frame:interpolation=cubic:enable='gt({moving},1.0002)'"
            f":x0='{left}':y0='{top}':x1='{right}':y1='{top}'"
            f":x2='{left}':y2='{low}':x3='{right}':y3='{low}'")


def render_clip(video, info, clip, all_words, outdir, workdir, opts=None, sfx=None):
    opts = opts or {}
    start, end, segs, notes = plan_cuts(video, info, clip, all_words,
                                        opts.get("exact_words", False))
    dur = end - start
    if dur < 3:
        return {"id": clip.get("id"), "ok": False, "error": "clip shorter than 3 s"}

    edit_name = clip.get("edit") or opts.get("edit") or "premium"
    if edit_name not in EDITS:
        edit_name = "premium"
    edit = EDITS[edit_name]
    style = clip.get("style") or opts.get("style") or "bold"
    if style not in STYLES:
        style = "bold"
    watermark = clip.get("watermark", opts.get("watermark"))
    outro = clip.get("outro", opts.get("outro"))
    progress = clip.get("progress", opts.get("progress") or edit["progress"])
    preview = bool(opts.get("preview"))
    grade = clip.get("grade", edit["grade"])
    grade = None if grade in (None, "none") else grade

    # YouTube subtitles carry speaker-change marks (>>) and sound tags
    # ([laughter], [music]); neither belongs in a caption.
    words = [{"s": w["s"] - start, "e": min(w["e"], end) - start, "w": w["w"]}
             for w in all_words if w["s"] >= start - 0.05 and w["s"] < end - 0.1
             and not NOT_SPEECH.match(w["w"].strip())]
    beats = normalise_beats(clip.get("beats", edit["beats"]), edit, video, start, dur)
    slow = [(max(b["t"] - 0.1, 0),
             min(b["t"] - 0.1 + clamp(b["len"], 0.3, 3), dur), 0.5)
            for b in beats if "slowmo" in b["fx"]]
    fps = info["fps"]
    if segs is None:
        segs = keep_segments(words, dur, clip.get("tighten", False))
    pieces = on_frames(build_pieces(segs, slow), fps)
    joins = [round(remap(b[0], pieces), 3) for a, b in zip(pieces, pieces[1:])
             if b[0] - a[1] > 0.02]
    total = sum((e - s) / sp for s, e, sp in pieces)
    words = [{"s": remap(w["s"], pieces), "e": remap(w["e"], pieces), "w": w["w"]}
             for w in words]
    for b in beats:
        b["out"] = round(remap(b["t"], pieces), 3)

    layout, cx, pair = choose_layout(clip, video, start, end)
    follow = None
    if clip.get("focus_path") and layout in ("speaker", "center"):
        follow = [[remap(clamp(float(p[0]) - start, 0, dur), pieces), *p[1:]]
                  for p in clip["focus_path"] if float(p[0]) <= end]
    cid = int(clip.get("id", 0))
    slug = re.sub(r"[^a-z0-9]+", "-", str(clip.get("slug") or clip.get("hook")
                                           or "clip").lower()).strip("-")[:40]
    out_name = (f"short_{cid:02d}_{slug or 'clip'}"
                f"{'_preview' if preview else ''}.mp4")
    out_path = os.path.abspath(os.path.join(outdir, out_name))

    # ffmpeg runs inside workdir with relative names, so Windows drive letters
    # never appear inside the filter string (the ':' would break it).
    ass_name = f"clip_{cid:02d}.ass"
    mode = clip.get("captions", True)
    show_caps = bool(mode) and bool(words)
    if mode not in caplib.MODES:
        mode = opts.get("captions") or "highlight"
    seen, away = [], []
    if show_caps and clip.get("caption_y") is None and layout in ("speaker", "center", "blur"):
        seen = caplib.faces_in_view(
            caplib.look(video, info["w"], info["h"], start, dur, min(1.0, 40 / dur)),
            viewer(layout, cx, clip, info, follow, pieces))
    if layout == "split" and cutlib:
        for a, b, c, shot in facecam_away(video, info, start, dur,
                                          facecam_box(clip, info["w"], info["h"])):
            a, b = remap(a, pieces), remap(b, pieces)
            if b - a > 0.02:
                away.append((a, b, c, caplib.faces_in_view(
                    shot, viewer("center", c, clip, info, None, pieces))))
    caps = build_ass(os.path.join(workdir, ass_name),
                     words if show_caps else [], clip.get("hook"), layout,
                     total, style, edit, watermark, beats, outro,
                     bool(clip.get("hook_hold")), clip.get("hook_y"), mode,
                     clip.get("emphasis", ()), clip.get("caption_y"), seen,
                     [(a, b, s) for a, b, _, s in away])

    # Picture. Everything runs on one steady frame grid from here on, so a cut
    # is always between two frames.
    W, H = info["w"], info["h"]
    src_v = f"[0:v]fps={fps}:start_time=0,setpts=PTS-STARTPTS"
    if info.get("hdr"):               # phone HDR would come out grey and flat
        src_v += (",zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,"
                  "tonemap=mobius:desat=0,zscale=t=bt709:m=bt709:r=tv,"
                  "format=yuv420p")
    xpath, glides = None, False
    if layout in ("speaker", "center"):
        cw, left = crop_box(cx, W, H)
        if follow and len(follow) > 1:
            mode = clip.get("focus_mode", "cut")
            xpath = path_expr(follow, mode, W, cw, float(0.5 / fps))
            glides = mode == "pan" or any(len(p) > 2 for p in follow)
        else:                         # crop first: less picture to work on
            if follow:
                cw, left = crop_box(follow[0][1], W, H)
            src_v += f",crop={cw}:{H}:{left}:0"
            W, cx = cw, 0.5
    parts = []
    n = len(pieces)
    parts.append(f"{src_v},split={n}" + "".join(f"[vs{i}]" for i in range(n)))
    for i, (s, e, sp) in enumerate(pieces):
        f0, f1 = round(s * fps), round(e * fps)
        step = f"[vs{i}]trim=start_frame={f0}:end_frame={f1},setpts=(PTS-STARTPTS)/{sp}"
        if sp != 1.0:
            # Real in-between frames, not each frame shown twice.
            mid = "" if preview else ("minterpolate=mi_mode=mci:mc_mode=aobmc:"
                                      f"vsbmc=1:fps={fps},")
            step += (f",{mid}fps={fps},tpad=stop_mode=clone:stop=-1,"
                     f"trim=end_frame={round((f1 - f0) / sp)},setpts=PTS-STARTPTS")
        parts.append(f"{step}[vp{i}]")
    parts.append("".join(f"[vp{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v0]")

    # Camera moves. Skipped on split/stack, where moving the whole frame would
    # slide the seam between the two pictures.
    T = f"((on-1)/{float(fps):.5f})"
    z, sx, sy = ["1"], [], []
    if layout not in ("split", "stack"):
        push = float(clip.get("push", edit["push"]))
        if push > 0:
            z.append(f"{push:.3f}*{T}/{total:.2f}")
        for b in beats:
            hit = f"max({T}-{b['out']},0))*gte({T},{b['out']})"
            if "punch" in b["fx"]:     # in over ~3 frames, then settle
                z.append(f"{edit['punch'] or 0.11}*(1-exp(-45*{hit})*exp(-5*{hit}")
            if "shake" in b["fx"]:
                z.append(f"0.04*exp(-6*{hit}")
                sx.append(f"W*0.015*sin({T}*75)*exp(-7*{hit}")
                sy.append(f"W*0.011*cos({T}*61)*exp(-7*{hit}")
        if clip.get("zoomcuts", edit["zoomcuts"]) and layout in ("speaker", "center"):
            half = float(0.5 / fps)
            for a, b in sentence_cuts(words, total, joins=joins):
                z.append(f"0.10*gte({T},{a - half:.3f})*lt({T},{b - half:.3f})")
    if glides:
        # The crop can only move in steps of 2 source pixels; the rest of the
        # move is done here, below pixel level.
        z.append("0.006")
        at = "(" + xpath.replace("(t-", f"({T}-").replace("(t,", f"({T},") + ")"
        sx.append(f"mod({at},2)")
    move = zoom_chain(z, sx, sy, 0.42 if layout == "speaker" else 0.5, T) \
        if len(z) > 1 else ""
    look = _grade(*GRADES[grade], dark=is_dark(video, start, dur)) if grade in GRADES else "null"
    chain = f"[vl]{look}"
    if grade in SHARPEN:
        if xpath or W < OUT_W:       # before enlarging: same look, less work
            move += f",unsharp=3:3:{SHARPEN[grade]}"
        else:
            chain += f",unsharp=5:5:{SHARPEN[grade]}"
    parts.append(video_chain(layout, cx, pair, clip, W, H, xpath, move,
                             [s[:3] for s in away], float(0.5 / fps)))
    chain += f",ass={ass_name}:fontsdir=fonts"
    tail = "format=yuv420p"
    if preview:
        tail = f"scale={OUT_W // 2}:{OUT_H // 2}," + tail
    if progress:
        # A bar as wide as the frame slides in from the left edge.
        parts.append(chain + "[vc]")
        parts.append(f"color=c=0x{STYLES[style]['bar']}:s={OUT_W}x12:r={fps}:"
                     f"d={total + 1:.2f}[bar]")
        parts.append(f"[vc][bar]overlay=x='-w+w*t/{total:.3f}':y=0:shortest=1,"
                     f"{tail}[vout]")
    else:
        parts.append(f"{chain},{tail}[vout]")

    # Sound: join the pieces, level the clip, then lay the effects on top.
    src_a = "[0:a]asetpts=PTS-STARTPTS," if info.get("audio", True) else \
        f"anullsrc=r=48000:cl=stereo,atrim=end={dur:.3f},"
    if n == 1:
        s, e, sp = pieces[0]
        joined = [f"{src_a}atrim=start={s:.4f}:end={e:.4f},asetpts=PTS-STARTPTS"
                  + (f",atempo={sp}" if sp != 1.0 else "") + "[a0]"]
    else:
        joined = audio_pieces(pieces, src_a)
    gain = level_gain(video, start, dur, joined, info.get("audio", True))
    parts += joined
    events = []
    vol = edit["sfx"] if sfx else 0
    if vol:
        if clip.get("hook") and edit["anim"]:
            events.append(("whoosh", 0.0, vol * 0.8))
        for b in beats:
            if "punch" in b["fx"] or "shake" in b["fx"]:
                events.append(("boom", max(b["out"] - 0.03, 0), vol))
            elif b.get("text"):
                events.append(("pop", b["out"], vol))
    fmt = "aformat=sample_rates=48000:channel_layouts=stereo"
    # A hair of fade at both ends: starting or stopping mid-wave is a click.
    tidy = (f"aresample=48000,{fmt},volume={gain}dB,afade=t=in:d=0.02,"
            f"afade=t=out:st={max(total - 0.15, 0):.3f}:d=0.15,"
            f"apad,atrim=end={total:.4f}")
    extra_inputs = []
    if events:
        used = sorted({n for n, _, _ in events})
        parts.append(f"[a0]{tidy}[an]")
        for k, name in enumerate(used):
            extra_inputs += ["-i", os.path.relpath(sfx[name], workdir)]
            mine = [e for e in events if e[0] == name]
            parts.append(f"[{k + 1}:a]asplit={len(mine)}"
                         + "".join(f"[{name}{j}]" for j in range(len(mine))))
            for j, (_, t, v) in enumerate(mine):
                parts.append(f"[{name}{j}]adelay={int(t * 1000)}:all=1,"
                             f"volume={v:.2f},{fmt}[fx{name}{j}]")
        labels = "".join(f"[fx{n}{j}]" for n in used
                         for j in range(sum(1 for e in events if e[0] == n)))
        parts.append(f"[an]{labels}amix=inputs={len(events) + 1}:normalize=0:"
                     f"duration=first,alimiter=limit=0.84:level=0[aout]")
    else:
        parts.append(f"[a0]{tidy},alimiter=limit=0.84:level=0[aout]")

    for option in filter_options(";".join(parts), workdir, f"clip_{cid:02d}.filter"):
        res = run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{start:.3f}",
                   "-t", f"{dur:.3f}", "-i", os.path.abspath(video)] + extra_inputs + option
                  + ["-map", "[vout]", "-map", "[aout]", "-t", f"{total:.3f}",
                     "-c:v", "libx264", "-preset", "ultrafast" if preview else "veryfast",
                     "-crf", "28" if preview else "19",
                     "-maxrate", "14M", "-bufsize", "28M",
                     "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out_path],
                  cwd=workdir)
        if "Unrecognized option" not in res.stderr:
            break
    ok = res.returncode == 0 and os.path.exists(out_path)
    return {"id": cid, "ok": ok, "file": out_path if ok else None,
            "layout": layout, "edit": edit_name, "style": style,
            "seconds": round(total, 1),
            "start": round(start, 2), "end": round(end, 2), "edges": notes,
            "silence_cut": abs(round(dur - sum(e - s for s, e, _ in pieces), 1)),
            **({"full_screen": [[round(a, 2), round(b, 2)] for a, b, _, _ in away]}
               if away else {}),
            "captions": caps["mode"] if show_caps else None,
            "caption_chunks": caps["chunks"], "caption_y": caps["y"],
            "beats": [{"at": b["out"], "fx": b["fx"]} for b in beats],
            "error": None if ok else res.stderr[-900:]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--clips", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--transcript")
    ap.add_argument("--only", help="comma-separated clip ids")
    ap.add_argument("--edit", choices=sorted(EDITS), default="premium")
    ap.add_argument("--style", choices=sorted(STYLES), default="bold")
    ap.add_argument("--captions", choices=caplib.MODES, default="highlight",
                    help="how the caption words move")
    ap.add_argument("--watermark", help='channel tag on every clip, e.g. "@name"')
    ap.add_argument("--outro", help='tag over the last 1.6 s, e.g. "FOLLOW FOR MORE"')
    ap.add_argument("--progress", action="store_true",
                    help="thin progress bar along the top edge")
    ap.add_argument("--preview", action="store_true",
                    help="fast 540x960 drafts (*_preview.mp4)")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    opts = {"edit": args.edit, "style": args.style, "watermark": args.watermark,
            "outro": args.outro, "progress": args.progress, "captions": args.captions,
            "preview": args.preview}

    with open(args.clips, encoding="utf-8") as fh:
        clips = json.load(fh)["clips"]
    if args.only:
        wanted = {int(x) for x in args.only.split(",")}
        clips = [c for c in clips if int(c.get("id", 0)) in wanted]
    words = []
    tpath = args.transcript or os.path.join(os.path.dirname(args.clips),
                                            "transcript.json")
    if os.path.exists(tpath):
        with open(tpath, encoding="utf-8") as fh:
            data = json.load(fh)
        words = data["words"]
        opts["exact_words"] = bool(data.get("exact"))

    os.makedirs(args.out, exist_ok=True)
    workdir = os.path.abspath(os.path.join(args.out, "_work"))
    os.makedirs(os.path.join(workdir, "fonts"), exist_ok=True)
    for f in os.listdir(FONTS):
        if f.lower().endswith((".ttf", ".otf")):
            shutil.copy(os.path.join(FONTS, f), os.path.join(workdir, "fonts", f))
    try:
        import sfx as sfxlib
        sfx = sfxlib.write_all(os.path.join(workdir, "sfx"))
    except Exception:  # noqa: BLE001  (no numpy: render without sound effects)
        sfx = None

    info = probe(args.video)
    results = []
    for clip in clips:
        try:
            r = render_clip(args.video, info, clip, words, args.out, workdir, opts, sfx)
        except Exception:  # noqa: BLE001  (one bad clip must not stop the rest)
            r = {"id": clip.get("id"), "ok": False, "error": traceback.format_exc()[-900:]}
        results.append(r)
        print(json.dumps(r, ensure_ascii=False), flush=True)
    with open(os.path.join(args.out, "render_report.json"), "w",
              encoding="utf-8") as fh:
        json.dump(results, fh, indent=1, ensure_ascii=False)
    sys.exit(0 if all(r["ok"] for r in results) else 1)


if __name__ == "__main__":
    main()
