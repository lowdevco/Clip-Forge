#!/usr/bin/env python3
"""Decide exactly where a clip is cut. Used by render.py.

Transcript times are off by 50-300 ms, and a transcript says nothing about a
laugh or a breath. So the words say roughly where to cut, the sound says
exactly where, and the picture is checked for a camera change next to the
cut, which would show as a flash of the wrong shot.

All times are seconds. "db" is loudness per 10 ms, starting at time t0.
"""
import subprocess

import numpy as np

SR, HOP = 16000, 0.01
AIR_IN, AIR_OUT = 0.12, 0.20       # breathing room kept before / after speech


def read_pcm(video, start, dur, sr=SR):
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
         "-i", video, "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
        capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768


def loudness(pcm, sr=SR):
    n = int(sr * HOP)
    fr = pcm[:len(pcm) // n * n].reshape(-1, n)
    return 20 * np.log10(np.sqrt((fr ** 2).mean(axis=1)) + 1e-5)


def quiet_level(db):
    """dB below which nobody is speaking, or None when the sound never drops
    clearly (music bed, crowd, gunfire) and silence cannot be told apart."""
    if len(db) < 50:
        return None
    lo, hi = np.percentile(db, 5), np.percentile(db, 90)
    return float(lo + 0.35 * (hi - lo)) if hi - lo >= 15 else None


def quiet_runs(db, level, min_len, t0=0.0):
    """Silences of at least min_len seconds, as (start, end). A click shorter
    than 50 ms does not end a silence."""
    loud = np.flatnonzero(db >= level)
    if not len(loud):
        return []
    groups = np.split(loud, np.flatnonzero(np.diff(loud) > 5) + 1)
    groups = [g for g in groups if g[-1] - g[0] >= 4]
    edges = [0] + [v for g in groups for v in (int(g[0]), int(g[-1]) + 1)] + [len(db)]
    return [(t0 + a * HOP, t0 + b * HOP) for a, b in zip(edges[::2], edges[1::2])
            if (b - a) * HOP >= min_len]


def camera_cuts(video, start, end):
    """Times in start..end where the source switches to another shot."""
    w, h, fps = 64, 36, 30
    lead = min(start, 0.2)
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", f"{start - lead:.3f}",
         "-t", f"{end - start + lead + 0.2:.3f}", "-i", video, "-an",
         "-vf", f"fps={fps}:start_time=0,scale={w}:{h}:flags=area,format=gray",
         "-f", "rawvideo", "-"], capture_output=True).stdout
    f = np.frombuffer(raw, dtype=np.uint8)
    f = f[:len(f) // (w * h) * w * h].reshape(-1, w * h).astype(np.float32)
    if len(f) < 4:
        return []
    step = np.abs(np.diff(f, axis=0)).mean(axis=1)
    out = []
    for i in np.flatnonzero(step > 9):
        near = np.delete(step[max(i - 6, 0):i + 7], min(i, 6))
        # A flash or an explosion comes back to the same picture; a cut stays.
        stays = np.abs(f[min(i + 3, len(f) - 1)] - f[max(i - 1, 0)]).mean() > 9
        if stays and step[i] > 4 * max(float(np.median(near)), 0.8):
            t = start - lead + (i + 1) / fps
            if start <= t <= end:
                out.append(round(float(t), 3))
    return out


def snap(start, end, words, db, t0, cuts=(), limit=None):
    """Move a rough (start, end) to clean edges. words must have exact times
    ([] when they do not). Returns (start, end, [what was changed])."""
    s, e, why = start, end, []
    level = quiet_level(db)

    def at(t):
        return int(np.clip(round((t - t0) / HOP), 0, len(db) - 1))

    def quiet_near(t, back, ahead):
        """Closest quiet moment to t, or None."""
        if level is None or not len(db):
            return None
        i = np.arange(at(t - back), at(t + ahead) + 1)
        i = i[db[i] < level]
        return t0 + HOP * float(i[np.argmin(np.abs(i - at(t)))]) if len(i) else None

    def said_by(w):
        """When a word has really been said. Whisper ends words early and
        YouTube captions end them late, so wait for 0.1 s of quiet."""
        if level is None:
            return w["e"]
        a, b = at(w["s"] + 0.08), at(w["e"] + 0.35)
        for i in range(a, b - 9):
            if (db[i:i + 10] < level).all():
                return t0 + i * HOP
        return w["e"]

    def dip(t):
        """In speech with no pause, the softest point near t: that is where
        one word hands over to the next."""
        if not len(db) or (level is not None and db[at(t)] < level):
            return t
        a, b = at(t - 0.07), at(t + 0.07) + 1
        soft = np.convolve(db, np.ones(3) / 3, mode="same")[a:b]
        return t0 + (a + int(np.argmin(soft + 80 * np.abs(np.arange(a, b) - at(t)) * HOP))) * HOP

    # Start: keep a word that is mostly still to come, drop one mostly gone.
    first = None
    for w in words:
        if w["e"] > s + 0.02:
            done = min(said_by(w), w["e"])
            if (s - w["s"]) / max(done - w["s"], 0.01) < 0.7:
                first = w["s"]
                break
            s = max(s, done)
    if first is not None and first - s < AIR_IN:
        before = max([w["e"] for w in words if w["e"] <= first + 0.01], default=0.0)
        s = dip(max(first - AIR_IN, min(before, first)))
    elif first is None:
        q = quiet_near(s, 0.4, 0.25)
        s = s if q is None else q
    # End: finish the word being said, then let it ring out.
    last = None
    for w in reversed(words):
        if w["s"] < e - 0.02 and w["s"] >= s - 0.01:
            if (e - w["s"]) / max(w["e"] - w["s"], 0.01) >= 0.3:
                last = said_by(w)
                break
            e = w["s"]
    if last is not None:
        after = min([w["s"] for w in words if w["s"] >= last - 0.05], default=1e9)
        if e < last + AIR_OUT:
            e = max(min(last + AIR_OUT, after - 0.02), last)
            e = dip(e)
        elif e > after - 0.05:
            e = dip(max(after - 0.05, last))     # not a scrap of the next word
    elif not words:
        q = quiet_near(e, 0.25, 0.5)
        e = e if q is None else q
    if abs(s - start) > 0.02:
        why.append("start moved to a word edge")
    if abs(e - end) > 0.02:
        why.append("end moved to a word edge")

    # A camera change just inside an edge shows as a flash of another shot.
    for c in cuts:
        if s < c <= s + 0.4 and (first is None or c <= first + 0.03):
            s = c
            why.append("start moved past a camera cut")
    for c in cuts:
        if e - 0.4 <= c < e and (last is None or c >= last - 0.03):
            e = c - 0.03                           # a frame short, never one over
            why.append("end moved before a camera cut")
            break
    e = min(e, limit) if limit else e
    return max(s, 0.0), e, why


def keep(db, dur, words=(), cuts=(), max_gap=0.7):
    """Parts of a clip to keep once its long silences are gone, or None when
    the sound has no clear silences. Clip-relative. words must have exact
    times ([] when they do not): a word spoken very softly is never cut."""
    level = quiet_level(db)
    if level is None:
        return None
    gone = []
    for a, b in quiet_runs(db, level, 0.3):
        if a > 0.01 and b < dur - 0.02 and b - a <= max_gap:
            continue                               # a natural pause
        a = 0.0 if a <= 0.01 else a + AIR_OUT
        b = dur if b >= dur - 0.02 else b - AIR_IN
        for c in cuts:                             # no sliver of another shot
            if a - AIR_OUT <= c < a:
                a = c - 0.03
            if b < c <= b + AIR_IN:
                b = c + 0.02
        if b - a > 0.1 and not any(a < (w["s"] + w["e"]) / 2 < b for w in words):
            gone.append((a, b))
    out, t = [], 0.0
    for a, b in gone:
        if a - t > 0.2:
            out.append((round(t, 3), round(a, 3)))
        t = b
    if dur - t > 0.2:
        out.append((round(t, 3), round(dur, 3)))
    return out or None
