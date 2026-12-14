"""What the person running a conversion said about the session, and what the conversion did,
written into every shank NWB.

- The session questions are the upload interview's (tools/gchip.py): who, animal, device,
  system, stimulation, experiments, reference wiring, software, notes. The answers go to
  ``<recording folder>/<session>.session.json``; the upload reads the same file later.
- Filled samples: every gap that was PCHIP-filled is listed in conversion_list.txt (NWB sample
  numbers) and, read back from that file, in the NWB's ``invalid_times`` table.
- Trodes time: after gap filling, one NWB sample is one Trodes timestamp tick, so
  ``trodes_timestamp = first_trodes_timestamp + (sample - nwb_start_sample)`` within each file.
  The ``trodes_time/source_files`` table holds those anchors; the per-packet timestamps
  themselves are not needed.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO / "tools") not in sys.path:
    sys.path.insert(0, str(REPO / "tools"))
import gchip  # noqa: E402  (tools/gchip.py: the upload interview and names)

GAP_LINE = re.compile(r"^\s+gap:\s+nwb samples (\d+)-(\d+) filled \((\d+)\) after Trodes timestamp (\d+)")
FILE_LINE = re.compile(r"^\s*(\d+)\.\s+(.+?): (\d+) samples\s+\[nwb (\d+)-(\d+)\]")
INTERP_NOTE = "PCHIP over 10 recorded samples on each side, rounded to int16 counts"


# ---------------------------------------------------------------- the interview

def find_session_file(data_files: list) -> Path | None:
    for folder in dict.fromkeys(Path(f).parent for f in data_files):
        found = sorted(folder.glob("*.session.json"))
        if found:
            return found[0]
    return None


def interview(data_files: list, inp=input, out=print) -> Path | None:
    """The upload interview's questions, asked when a conversion starts. An existing session
    file next to the recordings is shown and kept if the person says so."""
    regs = gchip.load_registries()
    ask, yes, choose = gchip.make_prompts(gchip.REPO, regs, inp, out)
    old = find_session_file(data_files)
    if old is not None:
        s = json.loads(old.read_text(encoding="utf-8"))
        out(f"\nSession answers already in {old}:")
        for k in ("people", "animal", "device", "system", "experiments", "reference", "software",
                  "stimulation", "notes"):
            out(f"  {k}: {s.get(k)}")
        if yes("Use these answers?", True):
            return old
    out("\nSession questions (the same ones the upload asks; the answers go into every NWB):")
    found = [gchip.detect(Path(f)) for f in data_files]
    a = gchip.session_interview([Path(f) for f in data_files], found, gchip.REPO, regs,
                                ask, yes, choose, out)
    if a is None:
        return old
    out(f"Saved: {a['path']}")
    return a["path"]


def pipeline_stem(first_file: Path, session_file: Path) -> str:
    """The recording's name without extension, as the upload will give it (run assumed r01 for
    the first recording of the session)."""
    try:
        plans = gchip.ingest([first_file], session_file, None, dry_run=True, nwb=True)
        return plans[0]["stem"]
    except gchip.GchipError as e:
        for r in gchip.catalog_rows(gchip.REPO):  # converted again after its upload: keep its name
            if r["original_name"] == Path(first_file).name:
                return gchip.parse_name(r["name"])["stem"]
        raise


# ---------------------------------------------------------------- filled samples

def gap_lines(file_start: int, gaps: list, gap_ts: list) -> tuple[list, int]:
    """conversion_list.txt lines for one file's gaps, in NWB sample numbers.
    gaps: [(last good recorded frame, n missing)], gap_ts: the Trodes timestamp before each."""
    lines, before = [], 0
    for (idx, n), t in zip(gaps, gap_ts):
        s = file_start + idx + 1 + before
        lines.append(f"       gap: nwb samples {s}-{s + n - 1} filled ({n}) after Trodes timestamp {t}")
        before += n
    return lines, before


def read_conversion_list(path: Path) -> dict:
    """Files and filled samples, as conversion_list.txt states them."""
    files, gaps = [], []
    current = None
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = FILE_LINE.match(line)
        if m:
            current = m.group(2)
            files.append({"file": current, "n_samples": int(m.group(3)),
                          "nwb_start_sample": int(m.group(4))})
            continue
        g = GAP_LINE.match(line)
        if g:
            gaps.append({"file": current, "start_sample": int(g.group(1)),
                         "stop_sample": int(g.group(2)), "n_samples": int(g.group(3)),
                         "trodes_timestamp_before": int(g.group(4))})
    return {"files": files, "gaps": gaps}


def timestamp_offset(rec_file: Path) -> str:
    """Trodes' .timestampoffset value for this recording, as written ('' when absent)."""
    stem = Path(rec_file).name[: -len(".rec")] if Path(rec_file).name.endswith(".rec") else Path(rec_file).stem
    for p in Path(rec_file).parent.glob(f"{stem}.timestampoffset/*.txt"):
        return p.read_text(encoding="utf-8").strip()
    return ""


# ---------------------------------------------------------------- the NWB fields

def code_version() -> str:
    def git(*a):
        r = subprocess.run(["git", *a], cwd=REPO, capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else ""
    commit = git("rev-parse", "--short=7", "HEAD") or "unknown"
    dirty = git("status", "--porcelain", "--", "preprocessing", "tools")
    return commit + ("+uncommitted changes" if dirty else "")


def nwb_metadata(session_file: Path | None, stem: str | None, conversion: dict) -> dict:
    """Fields for make_nwbfile / add_electrodes_to_nwb / make_electrical_series.
    conversion: uv_per_count, uv_source, rate_hz, rate_source, files, gaps, first_timestamps,
    timestamp_offsets, bad_channels."""
    meta = {"lab": "XL Lab", "institution": "Rice University",
            "source_script": f"GchipDataPipeline preprocessing/rec2nwb/rec2nwb_interp.py ({code_version()})",
            "source_script_file_name": "preprocessing/rec2nwb/rec2nwb_interp.py",
            "filled_samples": conversion["gaps"], "source_files": conversion["files"]}
    total = sum(g["n_samples"] for g in conversion["gaps"])
    meta["series_description"] = (
        f"Raw counts; volts = counts x conversion ({conversion['uv_per_count']:g} uV/count: "
        f"{conversion['uv_source']}). Rate {conversion['rate_hz']:g} Hz ({conversion['rate_source']}). "
        f"{total} sample(s) over {len(conversion['gaps'])} gap(s) were filled ({INTERP_NOTE}); "
        "they are listed in invalid_times. Gaps filled, so this file cannot rebuild the .rec.")
    notes = {"pipeline_name": stem, "uv_per_count": conversion["uv_per_count"],
             "uv_source": conversion["uv_source"], "rate_hz": conversion["rate_hz"],
             "rate_source": conversion["rate_source"], "interpolation": INTERP_NOTE,
             "filled_samples_total": total, "filled_gaps": len(conversion["gaps"]),
             "source_files": [f["file"] for f in conversion["files"]],
             "bad_channels_excluded": conversion.get("bad_channels", [])}
    if session_file is None:
        meta["notes"] = json.dumps(notes)
        return meta
    s = json.loads(Path(session_file).read_text(encoding="utf-8"))
    regs = gchip.load_registries()
    stim = s.get("stimulation")
    stim_text = ("none" if stim is None else "not recorded" if stim == "unk"
                 else f"pattern {stim.get('pattern_file')}: {stim.get('description', '')}")
    exps = s.get("experiments", [])
    exp_text = "; ".join(f"{e}: {regs['experiments'].get(e, {}).get('meaning', '')}" for e in exps)
    chip_only = s["animal"] == s["device"]
    meta.update({
        "identifier_stem": stem,
        "session_id": gchip.session_folder(s),
        "experimenter": s.get("people", []),
        "experiment_description": exp_text or "none",
        "session_desc": (
            f"G-chip recording {stem}. Device {s['device']}, animal "
            f"{'none of its own (the chip ID stands in)' if chip_only else s['animal']}, "
            f"stimulation {stim_text}, experiments {'+'.join(exps)}, system {s['system']}. "
            f"Reference: {s.get('reference')}. Software: {s.get('software')}. {s.get('notes', '')}").strip(),
        "keywords": ["G-chip", s["device"], s["system"], *exps],
        "device_name": f"G-chip {s['device']}",
        "device_description": "; ".join(x for x in (
            regs["devices"].get(s["device"], {}).get("chip", ""),
            regs["devices"].get(s["device"], {}).get("probe", "")) if x and x != "unknown")
            or "G-chip recording ASIC with probe",
    })
    if not chip_only and s["animal"] not in ("none", "unk"):
        a = regs["animals"].get(s["animal"], {})
        meta["subject"] = {"subject_id": s["animal"],
                           "species": {"mouse": "Mus musculus", "rat": "Rattus norvegicus"}.get(
                               a.get("species", ""), a.get("species") or None),
                           "description": a.get("notes") or "not written down"}
    notes["session"] = s
    meta["notes"] = json.dumps(notes)
    return meta


def add_tables(nwbfile, meta: dict, rate: float) -> None:
    """invalid_times: every filled stretch. trodes_time/source_files: sample -> Trodes timestamp."""
    from hdmf.common import DynamicTable, VectorData
    nwbfile.add_invalid_times_column("start_sample", "first filled NWB sample (0-based)")
    nwbfile.add_invalid_times_column("n_samples", "filled samples in this gap")
    nwbfile.add_invalid_times_column("source_file", "recording the gap is in")
    nwbfile.add_invalid_times_column("trodes_timestamp_before",
                                     "Trodes timestamp of the last recorded sample before the gap")
    for g in meta.get("filled_samples", []):
        nwbfile.add_invalid_time_interval(
            start_time=g["start_sample"] / rate, stop_time=(g["stop_sample"] + 1) / rate,
            tags=["interpolated"], start_sample=g["start_sample"], n_samples=g["n_samples"],
            source_file=g["file"] or "", trodes_timestamp_before=g["trodes_timestamp_before"])
    files = meta.get("source_files", [])
    cols = [
        ("file", "recording file", [f["file"] for f in files]),
        ("nwb_start_sample", "its first NWB sample", [f["nwb_start_sample"] for f in files]),
        ("n_samples", "its NWB samples (recorded + filled)", [f["n_samples"] for f in files]),
        ("first_trodes_timestamp", "Trodes timestamp of its first NWB sample; within the file, "
         "timestamp = this + (sample - nwb_start_sample); -1 when not known",
         [f.get("first_trodes_timestamp", -1) for f in files]),
        ("timestamp_offset", "value in Trodes' .timestampoffset file ('' when absent)",
         [f.get("timestamp_offset", "") for f in files]),
    ]
    table = DynamicTable(name="source_files",
                         description="where each recording sits in this NWB and its Trodes time anchor",
                         columns=[VectorData(name=n, description=d, data=v) for n, d, v in cols])
    mod = nwbfile.create_processing_module(
        name="trodes_time", description="how NWB samples map to Trodes hardware timestamps")
    mod.add(table)
