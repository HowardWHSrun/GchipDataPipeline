"""Draw analysis/pipeline.svg: the sorting and curation pipeline V1, one box per step.

Edit STEPS below and run:  python3 analysis/make_pipeline_graph.py
"""
from html import escape
from pathlib import Path

OUT = Path(__file__).resolve().parent / "pipeline.svg"
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"

# (title, what it does, tag, 14 Dec test result: up to two lines)
STEPS = [
    ("Record and upload", "Lab Tools or Trodes; lossless NWB on the server", "ready",
     ["tools/gchip.py: names, NWB copy, checks, catalog"]),
    ("1  Bad-channel check", "Dead, shorted, noisy channels; shank in the brain", "new",
     ["Found all 9 known shorted pairs and the", "broken converter channels on its own"]),
    ("2  Sort", "Xiaorong's MsSorting as it is, with a fixed seed", "keep",
     ["18 of 24 made-up neurons found", "Other detection radii were no better"]),
    ("3  Merge split units", "SpikeInterface x_contaminations, not the lab's merge", "change",
     ["20 of 24 found, the same in 8 of 8 runs", "The lab's merge joined 2 neurons in 2 of 8"]),
    ("4  Label each unit", "SUA / MUA / Noise: curation_lazy rules + 4 fixes", "change",
     ["All 20 found neurons labelled SUA"]),
    ("5  AI check", "Unclear units only; doubts go to a person", "new",
     ["30 units in 11 min, 5 of 5 known units right,", "0 sent to a person"]),
    ("6  Person signs off", "One page per recording + 5 % random audit", "new",
     ["Instead of checking every unit by hand"]),
    ("Results", "units.nwb and a one-page report in derived/", "new", []),
]
TAGS = {  # fill, text, stroke: each tag also says its name, so colour is never the only cue
    "ready": ("#ffffff", "#191919", "#191919"),
    "keep": ("#ececec", "#333333", "#ececec"),
    "change": ("#191919", "#ffffff", "#191919"),
    "new": ("#257de0", "#ffffff", "#257de0"),
}
LEGEND = [("ready", "working in this repo"), ("keep", "lab code, unchanged"),
          ("change", "lab step replaced or edited"), ("new", "to build")]

W, X0, BW, BH, GAP, TOP = 900, 30, 410, 62, 22, 64
XR = X0 + BW + 36


def text(x, y, s, size=13, weight=400, fill="#191919", anchor="start"):
    return (f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{fill}" '
            f'text-anchor="{anchor}">{escape(s)}</text>')


def tag(x_right, y, name):
    fill, ink, stroke = TAGS[name]
    w = 12 + 7.2 * len(name)
    return (f'<rect x="{x_right - w:.1f}" y="{y}" width="{w:.1f}" height="20" rx="10" fill="{fill}" stroke="{stroke}" stroke-width="1"/>'
            + text(x_right - w / 2, y + 14, name, 11.5, 600, ink, "middle"))


def main():
    parts = []
    y = TOP
    cx = X0 + BW / 2
    for i, (title, what, tg, result) in enumerate(STEPS):
        dashed = ' stroke-dasharray="5 4"' if tg == "new" else ""
        parts.append(f'<rect x="{X0}" y="{y}" width="{BW}" height="{BH}" rx="8" fill="#ffffff" stroke="#191919" stroke-width="1.2"{dashed}/>')
        parts.append(text(X0 + 16, y + 25, title, 15, 600))
        parts.append(text(X0 + 16, y + 46, what, 12.5, 400, "#555555"))
        parts.append(tag(X0 + BW - 12, y + 12, tg))
        for k, line in enumerate(result):
            parts.append(text(XR, y + 26 + 18 * k - 9 * (len(result) - 1) + 6, line, 13, 400, "#191919"))
        if i < len(STEPS) - 1:
            y2 = y + BH + GAP
            parts.append(f'<line x1="{cx}" y1="{y + BH}" x2="{cx}" y2="{y2 - 3}" stroke="#191919" stroke-width="1.2" marker-end="url(#a)"/>')
        y += BH + GAP
    # accuracy test: scores steps 2-4 and every later change
    yb = y + 4
    parts.append(f'<rect x="{X0}" y="{yb}" width="{W - 2 * X0}" height="58" rx="8" fill="#f6f6f6" stroke="#9a9a9a" stroke-width="1" stroke-dasharray="3 3"/>')
    parts.append(text(X0 + 16, yb + 24, "Accuracy test", 15, 600))
    parts.append(text(X0 + 16, yb + 44, "24 made-up neurons with known spike times, added to a real G-chip recording. "
                      "Scores steps 2-4; rerun after any setting change.", 12.5, 400, "#555555"))
    # legend
    yl = yb + 92
    x = X0
    for name, meaning in LEGEND:
        w = 12 + 7.2 * len(name)
        parts.append(tag(x + w, yl - 14, name))
        parts.append(text(x + w + 8, yl + 1, meaning, 12, 400, "#555555"))
        x += w + 8 + 7 * len(meaning) + 26
    H = yl + 22
    head = (text(X0, 34, "Sorting and curation pipeline V1", 17, 600)
            + text(XR, 34, "What the 14 Dec test showed", 13, 600, "#555555"))
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
           f'font-family="{FONT}" role="img" aria-label="G-chip sorting and curation pipeline V1">'
           '<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
           '<path d="M1 1L9 5L1 9" fill="none" stroke="#191919" stroke-width="1.6"/></marker></defs>'
           f'<rect width="{W}" height="{H}" rx="10" fill="#ffffff"/>' + head + "".join(parts) + "</svg>\n")
    OUT.write_text(svg, encoding="utf-8")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
