"""Draw the figures of README.md from results/run_*.json (the 8 repeats of current_pipeline_test.py).

python3 analysis/accuracy_test_2026-12-14/make_figures.py
"""
import glob
import json
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIG = HERE / "figures"
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"
BLUE, ORANGE, AQUA, GREY, INK, INK2, GRID = "#257de0", "#f47230", "#00b894", "#9a9a9a", "#191919", "#555555", "#e6e6e6"

runs = [json.load(open(f)) for f in sorted(glob.glob(str(HERE / "results" / "run_*.json")))]
good = next(r for r in runs if r["scores"][1]["overmerged"] == 0)
bad = next((r for r in runs if r["scores"][1]["overmerged"] > 0), None)


def svg(w, h, body, label):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
            f'font-family="{FONT}" role="img" aria-label="{escape(label)}"><rect width="{w}" height="{h}" rx="10" fill="#ffffff"/>'
            + body + "</svg>\n")


def text(x, y, s, size=12, fill=INK, anchor="start", weight=400):
    return f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" font-weight="{weight}">{escape(s)}</text>'


def accuracy_per_neuron():
    """One row per made-up neuron: accuracy after the sort, after the lab's clean-up, and in a run with the wrong merge."""
    s0, s1 = good["scores"][0]["per_unit"], good["scores"][1]["per_unit"]
    b1 = bad["scores"][1]["per_unit"] if bad else {}
    rows = sorted(s0, key=lambda g: -s0[g]["peak_uv"])
    W, L, R, RH, T = 820, 150, 30, 22, 92
    H = T + RH * len(rows) + 46
    x = lambda a: L + a * (W - L - R)
    out = [text(20, 28, "Each made-up neuron: accuracy after the sort and after the lab's clean-up", 15, INK, weight=600)]
    lx = 20
    for col, name, shape in ((GREY, "after the sort", "c"), (BLUE, "after the lab's clean-up (6 of 8 runs)", "c"),
                             (ORANGE, "after clean-up, run with the wrong merge (2 of 8)", "d")):
        mark = (f'<circle cx="{lx + 5}" cy="47" r="5" fill="{col}"/>' if shape == "c" else
                f'<rect x="{lx}" y="42" width="9" height="9" fill="{col}" transform="rotate(45 {lx + 4.5} 46.5)"/>')
        out.append(mark + text(lx + 15, 51, name, 12, INK2))
        lx += 15 + 6.6 * len(name) + 24
    for a in (0, 0.2, 0.4, 0.6, 0.8, 1.0):
        out.append(f'<line x1="{x(a):.1f}" y1="{T - 8}" x2="{x(a):.1f}" y2="{H - 40}" stroke="{GRID}"/>'
                   + text(x(a), H - 26, f"{a:.1f}", 11, INK2, "middle"))
    out.append(f'<line x1="{x(0.8):.1f}" y1="{T - 12}" x2="{x(0.8):.1f}" y2="{H - 40}" stroke="{INK}" stroke-dasharray="3 3"/>'
               + text(x(0.8) + 4, T - 14, "found (0.8 or more)", 11, INK2)
               + text((L + W - R) / 2, H - 8, "accuracy: share of the neuron's spikes found, minus missed and extra spikes", 11, INK2, "middle"))
    for i, g in enumerate(rows):
        y = T + i * RH + RH / 2
        a0, a1 = s0[g]["accuracy"], s1[g]["accuracy"]
        out.append(text(L - 10, y + 4, f"#{g} · {int(s0[g]['peak_uv'])} µV", 12, INK, "end"))
        out.append(f'<line x1="{x(min(a0, a1)):.1f}" y1="{y}" x2="{x(max(a0, a1)):.1f}" y2="{y}" stroke="#c8c8c8" stroke-width="2"/>')
        out.append(f'<circle cx="{x(a0):.1f}" cy="{y}" r="5" fill="{GREY}" stroke="#fff" stroke-width="2"><title>#{g}: {a0:.2f} after the sort</title></circle>')
        out.append(f'<circle cx="{x(a1):.1f}" cy="{y}" r="5" fill="{BLUE}" stroke="#fff" stroke-width="2"><title>#{g}: {a1:.2f} after clean-up</title></circle>')
        if b1 and abs(b1[g]["accuracy"] - a1) > 0.02:
            ab = b1[g]["accuracy"]
            out.append(f'<rect x="{x(ab) - 5:.1f}" y="{y - 5}" width="10" height="10" fill="{ORANGE}" stroke="#fff" stroke-width="1.5" '
                       f'transform="rotate(45 {x(ab):.1f} {y})"><title>#{g}: {ab:.2f} in a run with the wrong merge</title></rect>')
    return svg(W, H, "".join(out), "Accuracy of each made-up neuron")


def merges():
    """Average spike shape of the units each merge joined, on the contact where the spike is largest."""
    panels, seen = [], set()
    for r, kind in ((good, "right"), (bad, "wrong")):
        for m in (r or {}).get("figure_merges", []):
            key = tuple(p["unit"] for p in m["pieces"])
            wrong = len({p["known"] for p in m["pieces"]}) > 1
            if key in seen or (kind == "wrong" and not wrong):
                continue
            seen.add(key)
            panels.append((m, wrong))
    PW, PH, COLS, GAPX, TOP = 284, 190, 3, 14, 44
    rows = (len(panels) + COLS - 1) // COLS
    W, H = 20 + COLS * PW + (COLS - 1) * GAPX + 20, TOP + rows * (PH + 14) + 6
    out = [text(20, 28, "The merges the lab's clean-up made: average spike shape of each joined unit", 15, INK, weight=600)]
    for n, (m, wrong) in enumerate(panels):
        ox, oy = 20 + (n % COLS) * (PW + GAPX), TOP + (n // COLS) * (PH + 14)
        out.append(f'<rect x="{ox}" y="{oy}" width="{PW}" height="{PH}" rx="8" fill="#fff" stroke="{"#c0392b" if wrong else "#e0e0e0"}"/>')
        allv = [v for p in m["pieces"] for v in p["wave_uv"]]
        lo, hi, ms = min(allv), max(allv), m["ms"]
        P, PLOT = 12, 104
        x = lambda t: ox + P + (t - ms[0]) / (ms[-1] - ms[0]) * (PW - 2 * P)
        y = lambda v: oy + P + (hi - v) / (hi - lo or 1) * PLOT
        out.append(f'<line x1="{ox + P}" y1="{y(0):.1f}" x2="{ox + PW - P}" y2="{y(0):.1f}" stroke="{GRID}"/>')
        for p, col in zip(m["pieces"], (BLUE, ORANGE, AQUA)):
            pts = " ".join(f"{x(t):.1f},{y(v):.1f}" for t, v in zip(ms, p["wave_uv"]))
            out.append(f'<polyline points="{pts}" fill="none" stroke="{col}" stroke-width="2"/>')
        yt = oy + P + PLOT + 18
        out.append(text(ox + P, yt, f"{ms[0]:.0f} to {ms[-1]:.0f} ms · {int(round(hi - lo))} µV tall", 11, INK2))
        pcs = m["pieces"]
        if wrong:
            head = "Wrong: two different neurons"
            ks = sorted({p["known"] for p in pcs}, key=lambda k: [p["known"] for p in pcs].index(k))
            sub = " and ".join(f"#{k}" for k in ks) + f" became one unit ({len(pcs)} pieces)"
        else:
            head = f"Right: two pieces of neuron #{m['known']}"
            sub = f"accuracy {m['acc_sort']:.2f} → {m['acc_clean']:.2f}"
        out.append(text(ox + P, yt + 18, head, 12.5, "#c0392b" if wrong else INK, weight=600))
        out.append(text(ox + P, yt + 34, sub, 12, INK2))
        lx = ox + P
        for p, col in zip(pcs, (BLUE, ORANGE, AQUA)):
            lab = f"{p['spikes']} spikes"
            out.append(f'<rect x="{lx}" y="{yt + 42}" width="10" height="10" rx="2" fill="{col}"/>' + text(lx + 14, yt + 51, lab, 11, INK2))
            lx += 14 + 6.2 * len(lab) + 12
    return svg(W, H, "".join(out), "Spike shapes of the merged units")


if __name__ == "__main__":
    FIG.mkdir(exist_ok=True)
    (FIG / "accuracy_per_neuron.svg").write_text(accuracy_per_neuron(), encoding="utf-8")
    (FIG / "merges.svg").write_text(merges(), encoding="utf-8")
    print("wrote", FIG)
