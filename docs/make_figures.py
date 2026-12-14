"""Draw the front-page pictures in docs/: the overview strip and one card per pipeline step.

The pictures are drawn illustrations (made-up signals), never recorded data: this repository is public.
python3 docs/make_figures.py      (standard library only)
"""
import math
import random
from html import escape
from pathlib import Path

OUT = Path(__file__).resolve().parent
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "SFMono-Regular, Menlo, Consolas, monospace"
INK, INK2, MUTED, GRID = "#191919", "#5f5f5f", "#9a9a9a", "#e6e6e6"
BLUE, ORANGE, AQUA, RED = "#257de0", "#f47230", "#00b894", "#c0392b"
CW, CH = 440, 250


# ---------- drawing helpers ----------
def text(x, y, s, size=12, fill=INK, anchor="start", weight=400, mono=False):
    fam = f' font-family="{MONO}"' if mono else ""
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" '
            f'font-weight="{weight}"{fam}>{escape(s)}</text>')


def line(x1, y1, x2, y2, stroke=INK, width=1.2, extra=""):
    return f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{stroke}" stroke-width="{width}"{extra}/>'


def rect(x, y, w, h, fill="#fff", stroke="none", rx=4, width=1, extra=""):
    return (f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{rx}" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="{width}"{extra}/>')


def poly(pts, stroke, width=1.5, opacity=1.0):
    p = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    return f'<polyline points="{p}" fill="none" stroke="{stroke}" stroke-width="{width}" stroke-linejoin="round" opacity="{opacity}"/>'


def arrow(x1, y1, x2, y2, stroke=INK):
    return line(x1, y1, x2, y2, stroke, 1.3, ' marker-end="url(#arr)"')


DEFS = ('<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
        f'<path d="M1 1L9 5L1 9" fill="none" stroke="{INK}" stroke-width="1.6"/></marker></defs>')


def card(body, label, illustration=True):
    tag = text(CW - 12, CH - 10, "illustration", 10, MUTED, "end") if illustration else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{CW}" height="{CH}" viewBox="0 0 {CW} {CH}" '
            f'font-family="{FONT}" role="img" aria-label="{escape(label)}">{DEFS}'
            f'<rect x="0.5" y="0.5" width="{CW - 1}" height="{CH - 1}" rx="10" fill="#ffffff" stroke="#e0e0e0"/>'
            + "".join(body) + tag + "</svg>\n")


def spike(t, kind="a"):
    """Spike shape at t ms (trough near 0, about -1 for kind a)."""
    g = lambda c, w: math.exp(-((t - c) / w) ** 2)
    if kind == "a":
        return -g(0, 0.17) + 0.32 * g(0.55, 0.32)
    if kind == "b":
        return -0.72 * g(0, 0.24) + 0.55 * g(0.5, 0.28)
    if kind == "c":
        return -0.5 * g(0, 0.2) + 0.12 * g(0.65, 0.4)
    if kind == "ring":
        return -0.8 * math.exp(-abs(t) / 0.9) * math.cos(2 * math.pi * t / 0.8) if t > -0.2 else 0.0
    raise ValueError(kind)


def trace(x0, w, y0, dur, spikes, sd, seed, color=INK, width=1.1, step=0.06):
    """A noisy trace; spikes = [(time ms, kind, amplitude px)]."""
    rng = random.Random(seed)
    pts, n = [], int(dur / step)
    for i in range(n + 1):
        t = i * step
        v = rng.gauss(0, sd)
        for ts, kind, amp in spikes:
            if -1.2 < t - ts < 2.5:
                v -= amp * spike(t - ts, kind)  # SVG y grows downwards: a trough goes down
        pts.append((x0 + w * t / dur, y0 + v))
    return poly(pts, color, width)


def wave_panel(x, y, w, h, kind, color, n=8, jitter=0.06, scale=1.0, seed=1, frame=True):
    """Overlay of n spike shapes of one unit in a box (x, y, w, h)."""
    rng = random.Random(seed)
    out = [rect(x, y, w, h, "#ffffff", "#e3e3e3", 6)] if frame else []
    mid, amp = y + h * 0.42, h * 0.42 * scale
    for k in range(n):
        s, d = 1 + rng.gauss(0, jitter), rng.gauss(0, jitter * 0.6)
        pts = [(x + 8 + (w - 16) * (i / 60), mid - amp * s * spike(-1 + 3 * i / 60 + d, kind) + rng.gauss(0, 0.6))
               for i in range(61)]
        out.append(poly(pts, color, 1.1, 0.55 if n > 1 else 1))
    return "".join(out)


def isi_hist(x, y, w, h, counts, color):
    """Histogram of time between spikes, bars from the bottom edge y + h."""
    out = [line(x, y + h, x + w, y + h, MUTED, 1)]
    bw, top = w / len(counts), max(counts)
    for i, c in enumerate(counts):
        bh = h * c / top
        if bh > 0:
            out.append(rect(x + i * bw + 0.8, y + h - bh, bw - 1.6, bh, color, rx=1))
    return "".join(out)


def marker(shape, x, y, color, r=5):
    if shape == "circle":
        return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{color}"/>'
    if shape == "triangle":
        return f'<polygon points="{x:.1f},{y - r:.1f} {x + r:.1f},{y + r * 0.8:.1f} {x - r:.1f},{y + r * 0.8:.1f}" fill="{color}"/>'
    return rect(x - r * 0.85, y - r * 0.85, r * 1.7, r * 1.7, color, rx=1)


# ---------- one card per step ----------
def card_record():
    b = [rect(30, 26, 124, 20, INK, rx=3), text(92, 40, "G-chip", 11, "#ffffff", "middle", 600)]
    for s in range(4):
        x = 36 + s * 30
        b.append(f'<polygon points="{x},46 {x + 20},46 {x + 20},196 {x + 10},214 {x},196" fill="#f4f4f4" stroke="{INK}" stroke-width="1"/>')
        for r in range(12):
            for c in range(3):
                b.append(f'<circle cx="{x + 4 + c * 6}" cy="{112 + r * 7}" r="1.5" fill="#777"/>')
    b.append(text(92, 234, "4 shanks × 128 contacts", 11, INK2, "middle"))
    b.append(text(186, 34, "6 of 512 channels · 25 ms", 11, INK2))
    n1 = [(4, "a", 20), (13.5, "a", 20), (21, "a", 20)]
    n2 = [(8.2, "b", 18), (17.3, "b", 18)]
    n3 = [(6, "c", 14), (19, "c", 14)]
    rows = [[(t, k, a * 0.35) for t, k, a in n1], [(t, k, a) for t, k, a in n1], [(t, k, a * 0.55) for t, k, a in n1],
            [(t, k, a) for t, k, a in n2], [(t, k, a * 0.5) for t, k, a in n2] + [(t, k, a * 0.4) for t, k, a in n3], n3]
    for i, sp in enumerate(rows):
        b.append(trace(186, 236, 60 + i * 30, 25, sp, 1.4, 10 + i))
    return card(b, "Record: the probe and a few channels with spikes")


def card_upload():
    b = [rect(20, 20, 214, 26, "#f4f4f4", "#cfcfcf", 5), text(30, 38, "hsdata_20261202_170643.dat", 12, INK2, mono=True),
         text(244, 38, "as recorded", 11, INK2), arrow(127, 48, 127, 70)]
    segs = [[("20261016-152411", "start time"), ("v2-b3-1", "animal (or chip)"), ("nostim", "stimulation")],
            [("none", "other experiments"), ("trodes", "system"), ("r01", "run"), (".nwb", "lossless NWB")]]
    for r, row in enumerate(segs):
        x, y = 20, 76 + r * 66
        for k, (seg, lab) in enumerate(row):
            if (k or r) and seg != ".nwb":
                b.append(text(x + 1, y + 17, "_", 13, MUTED, mono=True))
                x += 12
            pw, cw = len(seg) * 7.9 + 14, max(len(seg) * 7.9 + 14, len(lab) * 6.2 + 4)
            b.append(rect(x, y, pw, 24, "#eef4fc", BLUE, 5, 1))
            b.append(text(x + pw / 2, y + 17, seg, 13, INK, "middle", 600, mono=True))
            b.append(text(x, y + 40, lab, 10.5, INK2))
            x += cw + 4
    b.append(text(20, 228, "✓ copied byte for byte   ✓ SHA-256 checked   ✓ one catalog row", 11.5, INK))
    return card(b, "Upload and name: a recording gets the lab's name and a lossless NWB copy", illustration=False)


def card_bad_channels():
    b = [text(20, 28, "one shank (part)", 11, INK2)]
    pos = {(c, r): (34 + c * 26, 48 + r * 22) for c in range(3) for r in range(8)}
    dead, short = (1, 2), [(0, 5), (2, 6)]
    x1, y1 = pos[short[0]]
    x2, y2 = pos[short[1]]
    b.append(f'<path d="M{x1},{y1} Q{(x1 + x2) / 2},{y1 + 30} {x2},{y2}" fill="none" stroke="{ORANGE}" stroke-width="2.5"/>')
    for key, (x, y) in pos.items():
        if key == dead:
            b.append(f'<circle cx="{x}" cy="{y}" r="8" fill="#fff" stroke="{RED}" stroke-width="1.6"/>'
                     + line(x - 5, y - 5, x + 5, y + 5, RED, 1.8) + line(x - 5, y + 5, x + 5, y - 5, RED, 1.8))
        elif key in short:
            b.append(f'<circle cx="{x}" cy="{y}" r="8" fill="{ORANGE}"/>')
        else:
            b.append(f'<circle cx="{x}" cy="{y}" r="8" fill="#f4f4f4" stroke="#8a8a8a" stroke-width="1"/>')
    lx, ly = 20, 232
    b.append(f'<circle cx="{lx + 6}" cy="{ly - 4}" r="5" fill="#f4f4f4" stroke="#8a8a8a"/>' + text(lx + 15, ly, "ok", 11, INK2))
    b.append(f'<circle cx="{lx + 46}" cy="{ly - 4}" r="5" fill="#fff" stroke="{RED}"/>' + line(lx + 43, ly - 7, lx + 49, ly - 1, RED, 1.4)
             + line(lx + 43, ly - 1, lx + 49, ly - 7, RED, 1.4) + text(lx + 55, ly, "dead", 11, INK2))
    b.append(f'<circle cx="{lx + 98}" cy="{ly - 4}" r="5" fill="{ORANGE}"/>' + text(lx + 107, ly, "shorted", 11, INK2))
    sp = [(5, "a", 16), (16, "b", 12)]
    b.append(text(150, 40, "ok: its own spikes", 11.5, INK))
    b.append(trace(150, 270, 66, 22, sp, 1.4, 21))
    b.append(text(150, 104, "shorted pair: one signal on two contacts", 11.5, INK))
    short_sp = [(3, "a", 14), (12, "c", 12), (18, "a", 14)]
    b.append(trace(150, 270, 126, 22, short_sp, 1.4, 22, ORANGE, 1.3))
    b.append(trace(150, 270, 150, 22, short_sp, 1.4, 22, ORANGE, 1.3))
    b.append(text(150, 184, "dead: no signal", 11.5, INK))
    b.append(trace(150, 270, 206, 22, [], 0.35, 23, RED, 1.3))
    return card(b, "Bad-channel check: ok, dead and shorted channels")


def card_sort():
    units = [("a", BLUE, "circle", 24, [3, 11, 19.5, 27]), ("b", ORANGE, "triangle", 19, [7, 15.2, 23.5]),
             ("c", AQUA, "square", 12, [13.2, 25])]
    b = [text(20, 28, "filtered signal, one channel", 11, INK2)]
    sp = [(t, k, a) for k, _, _, a, ts in units for t in ts]
    b.append(trace(20, 400, 62, 30, sp, 1.3, 31))
    for k, col, shape, a, ts in units:
        for t in ts:
            b.append(marker(shape, 20 + 400 * t / 30, 104, col, 4.5))
    b.append(text(20, 132, "each spike goes to the unit it looks like", 11, INK2))
    for i, (k, col, shape, a, ts) in enumerate(units):
        x = 20 + i * 136
        b.append(wave_panel(x, 142, 124, 66, k, col, 9, 0.07, a / 24, seed=40 + i))
        b.append(marker(shape, x + 6, 226, col, 4.5) + text(x + 16, 230, f"unit {'ABC'[i]}", 11.5, INK))
    return card(b, "Sort: spikes grouped into units by shape")


def card_merge():
    b = [text(20, 28, "Join: same shape, same place, spikes never clash", 11.5, INK, weight=600)]
    b.append(wave_panel(20, 40, 92, 70, "a", BLUE, 6, 0.05, seed=51))
    b.append(text(66, 124, "unit 1", 11, INK2, "middle"))
    b.append(text(124, 82, "+", 18, INK, "middle"))
    b.append(wave_panel(136, 40, 92, 70, "a", ORANGE, 6, 0.05, 0.92, seed=52))
    b.append(text(182, 124, "unit 2", 11, INK2, "middle"))
    b.append(arrow(240, 75, 272, 75))
    b.append(wave_panel(282, 40, 138, 70, "a", BLUE, 6, 0.05, seed=51))
    b.append(wave_panel(282, 40, 138, 70, "a", ORANGE, 6, 0.05, 0.92, seed=52, frame=False))
    b.append(text(351, 124, "one neuron", 11, INK, "middle", 600))
    b.append(text(20, 152, "Keep apart: different shapes", 11.5, INK, weight=600))
    b.append(wave_panel(20, 162, 92, 60, "a", BLUE, 6, 0.05, seed=53))
    b.append(text(66, 236, "unit 3", 11, INK2, "middle"))
    b.append(text(124, 198, "≠", 18, INK, "middle"))
    b.append(wave_panel(136, 162, 92, 60, "b", ORANGE, 6, 0.05, 0.8, seed=54))
    b.append(text(182, 236, "unit 4", 11, INK2, "middle"))
    b.append(text(282, 190, "two neurons,", 11.5, INK))
    b.append(text(282, 206, "kept as two units", 11.5, INK))
    return card(b, "Merge split units: same shape joins, different shapes stay apart")


def card_label():
    b = []
    sua = [0, 0, 1, 4, 8, 11, 12, 11, 10, 9, 8, 7, 6, 5, 5, 4, 4, 3, 3, 3]
    mua = [5, 7, 8, 9, 10, 10, 10, 9, 9, 8, 8, 7, 7, 6, 6, 5, 5, 5, 4, 4]
    noise = [0, 1, 14, 6, 2, 1, 1, 1, 1, 1, 1, 0, 1, 0, 0, 1, 0, 0, 1, 0]
    cols = [("SUA", "one clean neuron", "a", 0.05, sua, BLUE), ("MUA", "several neurons mixed", "mua", 0.0, mua, ORANGE),
            ("Noise", "not a neuron", "ring", 0.04, noise, MUTED)]
    for i, (name, what, kind, jit, counts, col) in enumerate(cols):
        x = 20 + i * 136
        if kind == "mua":
            b.append(wave_panel(x, 22, 124, 74, "a", col, 5, 0.18, 0.9, seed=61))
            b.append(wave_panel(x, 22, 124, 74, "c", col, 5, 0.18, 1.0, seed=62, frame=False))
        else:
            b.append(wave_panel(x, 22, 124, 74, kind, col, 8, jit, seed=60 + i))
        b.append(isi_hist(x + 6, 120, 112, 46, counts, col))
        b.append(text(x + 6, 182, "0", 10, MUTED) + text(x + 118, 182, "20 ms", 10, MUTED, "end"))
        b.append(text(x, 208, name, 13, INK, weight=600) + text(x, 224, what, 11, INK2))
    b.append(text(20, 112, "time between one spike and the next:", 10.5, INK2))
    return card(b, "Label each unit: SUA, MUA or Noise from shape and spike timing")


def card_ai():
    b = [text(20, 24, "unit card", 11, INK2), rect(20, 32, 170, 150, "#ffffff", "#cfcfcf", 8)]
    b.append(wave_panel(28, 40, 74, 62, "a", BLUE, 6, 0.05, seed=71, frame=False))
    b.append(isi_hist(110, 48, 72, 48, [0, 0, 2, 6, 9, 10, 9, 8, 6, 5, 4, 4, 3, 3], BLUE))
    rng = random.Random(72)
    for k in range(60):
        b.append(f'<circle cx="{30 + k * 1.2:.1f}" cy="{150 + rng.gauss(0, 6):.1f}" r="1.3" fill="{BLUE}" opacity="0.7"/>')
    b.append(poly([(110 + k * 6, 152 - 10 * math.sin(k / 2.2) - rng.gauss(0, 2)) for k in range(13)], BLUE, 1.3))
    b.append(text(28, 176, "size over time", 9.5, MUTED) + text(110, 176, "firing rate", 9.5, MUTED))
    b.append(text(20, 202, "+ the written rules", 11, INK2))
    b.append(arrow(196, 100, 224, 100))
    b.append(rect(230, 36, 192, 112, "#f6f6f6", "#d6d6d6", 8))
    for i, s in enumerate(['{"label": "SUA",', ' "confidence": 0.8,', ' "reason": "clean trough,', '   refractory gap"}']):
        b.append(text(240, 62 + i * 20, s, 11.5, INK, mono=True))
    b.append(rect(230, 162, 192, 24, "#eef4fc", BLUE, 12) + text(326, 178, "agrees with the rules → done", 11, INK, "middle"))
    b.append(rect(230, 194, 192, 24, "#fff4ee", ORANGE, 12) + text(326, 210, "unsure → a person looks", 11, INK, "middle"))
    return card(b, "AI check: reads an unclear unit's card and agrees or asks a person")


def card_signoff():
    b = [rect(24, 18, 196, 214, "#ffffff", "#cfcfcf", 6), text(36, 40, "Recording report", 13, INK, weight=600),
         text(36, 56, "one page per recording", 10.5, INK2)]
    bars = [(9, 5), (12, 4), (4, 6), (0, 1)]
    for i, (s, m) in enumerate(bars):
        y = 78 + i * 22
        b.append(text(36, y + 9, f"shank {i + 1}", 10.5, INK2))
        b.append(rect(86, y, s * 6, 10, BLUE, rx=2) if s else "")
        b.append(rect(86 + s * 6 + 2, y, m * 6, 10, ORANGE, rx=2))
    b.append(rect(86, 170, 9, 9, BLUE, rx=2) + text(99, 178, "SUA", 10, INK2) + rect(128, 170, 9, 9, ORANGE, rx=2) + text(141, 178, "MUA", 10, INK2))
    for i, s in enumerate(["signed off by a person", "5 % of units re-checked"]):
        y = 194 + i * 20
        b.append(rect(36, y - 10, 12, 12, "#ffffff", INK, 2) + f'<path d="M38.5 {y - 4} L41.5 {y - 1} L46 {y - 8}" fill="none" stroke="{INK}" stroke-width="1.6"/>')
        b.append(text(54, y, s, 11, INK))
    b.append(arrow(228, 120, 256, 120))
    for i, f in enumerate(["units.nwb", "labels.csv", "report.html"]):
        y = 70 + i * 40
        b.append(rect(264, y, 150, 28, "#f4f4f4", "#cfcfcf", 5) + text(276, y + 19, f, 12.5, INK, mono=True))
    b.append(text(264, 206, "saved on the lab server", 11, INK2) + text(264, 222, "next to the recording", 11, INK2))
    return card(b, "Sign off: one page per recording, results saved on the server")


# ---------- overview strip ----------
def overview():
    W, H, X0, BW, GAP, BY, BH = 940, 160, 21, 100, 14, 52, 54
    steps = [("Record", "512 channels"), ("Upload", "name + NWB"), ("Bad channels", "find and drop"), ("Sort", "spikes → units"),
             ("Merge", "join split units"), ("Label", "SUA / MUA / Noise"), ("AI check", "unclear units"), ("Sign off", "one page")]
    groups = [(0, 1, "Store", "working", "#ffffff", INK, INK), (2, 3, "Clean and sort", "Xiaorong's code, preprocessing/", "#ececec", "#333333", "#ececec"),
              (4, 7, "Curate", "proposal, tested 14 Dec 2026", BLUE, "#ffffff", BLUE)]
    b = []
    for i, (name, sub) in enumerate(steps):
        x = X0 + i * (BW + GAP)
        b.append(rect(x, BY, BW, BH, "#ffffff", INK, 8, 1.2))
        b.append(text(x + BW / 2, BY + 23, name, 13.5, INK, "middle", 600))
        b.append(text(x + BW / 2, BY + 41, sub, 10.5, INK2, "middle"))
        if i < len(steps) - 1:
            b.append(arrow(x + BW + 1, BY + BH / 2, x + BW + GAP - 2, BY + BH / 2))
    for a, z, name, status, fill, ink, stroke in groups:
        x1, x2 = X0 + a * (BW + GAP), X0 + z * (BW + GAP) + BW
        b.append(line(x1, 36, x2, 36, INK, 1.2) + line(x1, 36, x1, 42, INK, 1.2) + line(x2, 36, x2, 42, INK, 1.2))
        b.append(text((x1 + x2) / 2, 28, name, 13, INK, "middle", 600))
        tw = 14 + 6.3 * len(status)
        b.append(rect((x1 + x2) / 2 - tw / 2, 122, tw, 22, fill, stroke, 11, 1))
        b.append(text((x1 + x2) / 2, 137, status, 11, ink, "middle", 600))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="{FONT}" '
            f'role="img" aria-label="G-chip pipeline: record, upload, bad channels, sort, merge, label, AI check, sign off">{DEFS}'
            f'<rect width="{W}" height="{H}" rx="10" fill="#ffffff"/>' + "".join(b) + "</svg>\n")


CARDS = {"step_record": card_record, "step_upload": card_upload, "step_bad_channels": card_bad_channels,
         "step_sort": card_sort, "step_merge": card_merge, "step_label": card_label, "step_ai_check": card_ai,
         "step_sign_off": card_signoff}

if __name__ == "__main__":
    (OUT / "overview.svg").write_text(overview(), encoding="utf-8")
    for name, fn in CARDS.items():
        (OUT / f"{name}.svg").write_text(fn(), encoding="utf-8")
    print("wrote", OUT)
