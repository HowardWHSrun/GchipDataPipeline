"""Draw every sorted unit's waveform on the probe, at true scale: one PNG per session.

    python analysis/plot_units_on_probe.py SESSION_FOLDER [SESSION_FOLDER ...] --out FOLDER

SESSION_FOLDER is what MsSorting.py writes: shank0/, shank1/, ... each with
sorting_results_*/sorting_analyzer. The latest sorting_results_* of each shank is used.
Sorting results are only read. FOLDER must be outside this repository, which is public.

Options:
    --units CSV       draw only these units (columns: shank, unit; one session at a time)
    --title TEXT      figure title (one session at a time; default: the session folder's name)
    --probe-map JSON  probeinterface file (default: the GCv2 map in tools/probe_maps)

Each unit is its average template on its peak channel (largest peak-to-peak), drawn on that
contact. Without --units, every unit is drawn, noise included. x and y share one µm scale,
and contacts have the size given in the probe map. The shank outline is only a sketch: the
map does not give the shank width.
All shanks of a session share one µV scale, but two sessions do not: read each 100 µV bar.

Needs numpy, matplotlib and spikeinterface (the sorting environment has them).
"""
import argparse
import csv
import json
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import spikeinterface as si
from matplotlib.collections import PatchCollection
from matplotlib.patches import Circle, Polygon

REPO = Path(__file__).resolve().parents[1]
PROBE_MAP = REPO / "tools" / "probe_maps" / "NET-EBL-4-512_GCv2.probeinterface.json"

# Look of the figure: change these. Lengths are µm on the probe.
WAVE_WIDTH = 40        # width of one waveform
WAVE_HEIGHT = 120      # height given to the largest waveform of the session
EDGE = 22              # drawn shank edge to the outermost contact centres (not the real shank width)
FIG_HEIGHT = 13        # inches
DPI = 150
COLORS = plt.get_cmap("tab20").colors


def read_probe_map(path):
    """{shank number: contact positions in µm}, and the contact radius in µm"""
    probe = json.loads(Path(path).read_text(encoding="utf-8"))["probes"][0]
    positions = np.array(probe["contact_positions"], float)
    shanks = np.array(probe["shank_ids"]).astype(int)
    radii = {params.get("radius") for params in probe["contact_shape_params"]}
    if set(probe["contact_shapes"]) != {"circle"} or len(radii) != 1:
        sys.exit(f"STOP: this script draws circular contacts of one size only: {path}")
    return {int(s): positions[shanks == s] for s in np.unique(shanks)}, radii.pop()


def read_units(path):
    """{shank number: set of unit ids, as text}"""
    units = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            units.setdefault(int(row["shank"]), set()).add(row["unit"].strip())
    return units


def load_shank(session, shank, wanted):
    """Contacts recorded on this shank, and (contact position, waveform) of each unit.
    None when the shank has no sorting."""
    runs = sorted((session / f"shank{shank}").glob("sorting_results_*/sorting_analyzer"))
    if not runs:
        return None
    analyzer = si.load_sorting_analyzer(runs[-1], load_extensions=False)
    in_uv = getattr(analyzer, "return_in_uV", getattr(analyzer, "return_scaled", None))
    if in_uv is False:
        sys.exit(f"STOP: templates are not in µV: {runs[-1]}")
    extension = analyzer.get_extension("templates")
    if extension is None:
        sys.exit(f"STOP: no templates in {runs[-1]}")
    ids = [str(u) for u in analyzer.unit_ids]
    if wanted is not None:
        unknown = wanted - set(ids)
        if unknown:
            sys.exit(f"STOP: shank {shank} has no unit {', '.join(sorted(unknown))} in {runs[-1].parent.name}")
    contacts = analyzer.get_channel_locations()[:, :2]
    units = []
    for unit, template in zip(ids, extension.get_templates()):   # samples x channels
        if wanted is None or unit in wanted:
            peak = int(np.argmax(np.ptp(template, axis=0)))
            units.append((contacts[peak], template[:, peak]))
    print(f"  shank {shank}: {len(units)} of {len(ids)} units, {runs[-1].parent.name}")
    return contacts, units


def draw(session, title, probe, radius, wanted, out):
    print(session.name)
    data = {s: load_shank(session, s, None if wanted is None else wanted.get(s, set())) for s in probe}
    if not any(data.values()):
        sys.exit(f"STOP: no shank*/sorting_results_*/sorting_analyzer in {session}")
    peaks = [np.abs(w).max() for d in data.values() if d for _, w in d[1]]
    um_per_uv = WAVE_HEIGHT / max(peaks) if peaks else 1.0

    everything = np.vstack(list(probe.values()))
    (x0, y0), (x1, y1) = everything.min(0), everything.max(0)
    left, right, bottom, top = x0 - 110, x1 + 170, y0 - 130, y1 + 140
    fig, ax = plt.subplots(figsize=(FIG_HEIGHT * (right - left) / (top - bottom), FIG_HEIGHT))

    for shank, contacts in probe.items():
        a, b = contacts[:, 0].min() - EDGE, contacts[:, 0].max() + EDGE
        low, high, mid = y0 - 15, y1 + 20, (a + b) / 2
        ax.add_patch(Polygon([(a, high), (b, high), (b, low), (mid, low - (b - a) * 0.6), (a, low)],
                             fill=False, ec="black", lw=1.3))
        ax.text(mid, high + 30, f"Shank {shank}" + ("" if data[shank] else "\n(not sorted)"),
                ha="center", va="bottom", fontsize=11)
        recorded, units = data[shank] or (np.empty((0, 2)), [])
        # distance from each recorded contact to each contact of the map
        apart = np.linalg.norm(recorded[:, None] - contacts[None], axis=2)
        if len(recorded) and apart.min(1).max() > 1:
            sys.exit(f"STOP: shank {shank} was sorted with other contact positions than the probe map. "
                     "Pass the right --probe-map.")
        on = (apart < 1).any(0) if len(recorded) else np.zeros(len(contacts), bool)
        for mask, color in ((~on, "#c4c9d2"), (on, "black")):
            ax.add_collection(PatchCollection([Circle(c, radius) for c in contacts[mask]],
                                              facecolors="none", edgecolors=color, lw=0.5, zorder=2))
        for i, ((x, y), wave) in enumerate(units):
            ax.plot(x + np.linspace(-WAVE_WIDTH / 2, WAVE_WIDTH / 2, len(wave)), y + wave * um_per_uv,
                    color=COLORS[i % len(COLORS)], lw=1, zorder=3)

    if peaks:
        x, y = x1 + EDGE + 60, y1 - 130
        ax.plot([x, x], [y, y + 100 * um_per_uv], color="black", lw=2)
        ax.text(x, y - 15, "100 µV", ha="center", va="top", fontsize=8)
    ax.plot([x1 - 200, x1], [y0 - 95] * 2, color="black", lw=2)
    ax.text(x1 - 100, y0 - 105, "200 µm", ha="center", va="top", fontsize=8)
    ax.set(xlim=(left, right), ylim=(bottom, top), aspect="equal")
    ax.axis("off")
    ax.set_title(f"{title}\nunits on their peak channel (black circle = sorted, grey = not sorted)", fontsize=12)

    out.mkdir(parents=True, exist_ok=True)
    path = out / f"units_on_probe_{session.name}.png"
    fig.savefig(path, dpi=DPI, bbox_inches="tight")
    plt.close(fig)
    print(f"  saved {path}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("sessions", nargs="+", type=Path, metavar="SESSION_FOLDER")
    p.add_argument("--out", required=True, type=Path, metavar="FOLDER")
    p.add_argument("--units", type=Path, metavar="CSV")
    p.add_argument("--title")
    p.add_argument("--probe-map", type=Path, default=PROBE_MAP, metavar="JSON")
    args = p.parse_args()
    if len(args.sessions) > 1 and (args.units or args.title):
        p.error("--units and --title take one session at a time")
    if args.out.resolve().is_relative_to(REPO):
        p.error("--out must be outside this repository: results are never committed (AGENTS.md rule 9)")
    probe, radius = read_probe_map(args.probe_map)
    wanted = read_units(args.units) if args.units else None
    for session in args.sessions:
        draw(session, args.title or session.name, probe, radius, wanted, args.out)


if __name__ == "__main__":
    main()
