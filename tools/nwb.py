"""One NWB per G-chip recording (Trodes .rec, Lab Tools .dat): the pipeline's only conversion.

Since 20 Dec 2026 this replaces both the lossless copy this file used to make and the
per-shank NWBs of the old preprocessing/rec2nwb/rec2nwb_interp.py. One file holds:

- ``acquisition/ElectricalSeries``: int16 counts, (samples, 512). The columns are stored
  shank by shank (shank 0's 128 channels, then shank 1's, ...; within a shank by recording
  channel), so one shank is one block of neighbouring columns and reads about as fast as a
  per-shank file (chunks are 2048 samples x 128 columns, gzip + shuffle). Row i of the
  electrode table describes column i: its id and ``hw_channel`` are the recording channel
  (position in the packet, = the .rec header's hwChan), with position, shank, contact id
  and shape from the GCv2 probe map. SpikeInterface reads it with channel ids = recording
  channels and groups shank0..shank3 (``split_by("group")``).
- Dropped packets filled. A jump in the packet timestamps (Trodes: the uint32 at the end of
  the prefix; Lab Tools: the packet counter at bytes 10..13) means samples are missing.
  They are filled by PCHIP over up to 10 recorded samples on each side, rounded to int16,
  so every sample sits at its true time. Gaps between the .partN files of one recording
  are filled the same way. Every filled stretch is in ``invalid_times`` (tag "filled") and
  in ``scratch/filled_samples`` ([first NWB sample, count] rows).
- ``acquisition/packet_prefix``: the bytes in front of the samples, one row per NWB sample.
  A filled row repeats the packet before it with the timestamp counted on, so the Trodes
  timestamp of sample i is always ``prefix[i, -4:]`` read as little-endian uint32.
  The Trodes digital inputs (DIO) are in it too; ``load_dio`` gives a line's on/off times.
- The original files can still be rebuilt byte for byte: leave out the filled samples, put
  the columns back in recording order, and add each file's header and trailing bytes
  (``scratch/original_header``, ``scratch/original_trailing_bytes``; ``_1``, ``_2``, ...
  for later parts). ``verify`` does exactly that and compares SHA-1 and SHA-256.
- Volts = counts x conversion. Trodes: 0.4166 / gain uV per count, gain from the session
  answers; Lab Tools: 3 V / 4096 / 110 per count.

Sampling rate is 31,250 Hz unless told otherwise (Weinan's Oct 19 analysis: the Trodes
header's 20 kHz is wrong for G-chip recordings).

NWBs made before 20 Dec 2026 (columns in recording order, nothing filled) still verify.

Needs h5py, numpy and pynwb, and scipy when a recording has a gap to fill (kept out of
gchip.py, which uses only the standard library). Run it with the Python set as
``nwb_python`` in config.local.json.

    python tools/nwb.py convert REC [REC.part2 ...] OUT.nwb --name STEM --session S.json
    python tools/nwb.py verify OUT.nwb
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import h5py
import numpy as np

RATE_HZ = 31_250.0
NCH = 512
DAT_PREFIX = 14
DAT_COUNTER = 10  # Lab Tools: uint32 packet counter at bytes 10..13 of the prefix
DAT_UV_PER_COUNT = 1e6 * 3 / 4096 / 110  # Weinan, docs/data_layout.md
UV_PER_COUNT_GAIN1 = 0.4166  # Trodes .rec: uV per count = 0.4166 / session gain (XZ, 20 Dec 2026)
BLOCK = 65_536  # packets per read (about 68 MB)
CTX = 10  # recorded samples on each side of a gap for PCHIP
MAX_FILL_S = 1.0  # a longer gap stops the conversion: a person decides
CHUNK = (2048, 128)
TZ = "America/Chicago"
REPO = Path(__file__).resolve().parent.parent
PROBE_JSON = Path(__file__).resolve().parent / "probe_maps" / "NET-EBL-4-512_GCv2.probeinterface.json"
FORMAT = 2


class ConversionError(RuntimeError):
    pass


# ---------------------------------------------------------------- layout

def rec_layout(path: Path) -> dict:
    """Header length, packet size, prefix size, channel count and gain of a .rec."""
    lines = []
    with path.open("rb") as f:
        while True:
            line = f.readline()
            if not line:
                raise ConversionError(f"{path.name}: no </Configuration> in the header")
            lines.append(line)
            if b"</Configuration>" in line:
                header_len = f.tell()
                break
            if f.tell() > 8 * 2**20:
                raise ConversionError(f"{path.name}: header longer than 8 MB")
    root = ET.fromstring(b"".join(lines).decode("utf8"))
    hw = root.find("HardwareConfiguration")
    nch = int(hw.attrib["numChannels"])
    rate = float(hw.attrib.get("samplingRate", 0))
    dev_bytes = sum(int(d.attrib.get("numBytes", 0)) for d in hw.findall("Device"))
    packet = 1 + dev_bytes + 4 + 2 * nch
    sc = root.find("SpikeConfiguration")
    hwchan = [s.attrib.get("hwChan") for s in sc.iter("SpikeChannel")] if sc is not None else []
    if hwchan and hwchan != [str(n) for n in range(nch)]:
        raise ConversionError(f"{path.name}: the header lists the channels (hwChan) in another order "
                              f"than the file ({hwchan[:6]}...); tools/nwb.py assumes column n = hwChan n")
    gains = sorted({float(t.attrib["rawScalingToUv"])
                    for t in root.iter("SpikeNTrode") if "rawScalingToUv" in t.attrib})
    gv = root.find("GlobalConfiguration")
    prefix = packet - 2 * nch
    return {"kind": "rec", "header_len": header_len, "packet": packet,
            "prefix": prefix, "nch": nch, "header_rate": rate, "ts_at": prefix - 4,
            "uv_per_count": gains[0] if len(gains) == 1 else None, "gains": gains,
            "trodes_version": gv.attrib.get("trodesVersion", "") if gv is not None else ""}


def dat_layout(path: Path) -> dict:
    return {"kind": "dat", "header_len": 0, "packet": DAT_PREFIX + 2 * NCH,
            "prefix": DAT_PREFIX, "nch": NCH, "header_rate": None, "ts_at": DAT_COUNTER,
            "uv_per_count": DAT_UV_PER_COUNT, "gains": [DAT_UV_PER_COUNT]}


def layout(path: Path) -> dict:
    lay = rec_layout(path) if path.suffix == ".rec" else dat_layout(path)
    size = path.stat().st_size
    lay["size"] = size
    lay["frames"] = (size - lay["header_len"]) // lay["packet"]
    lay["trailing"] = (size - lay["header_len"]) % lay["packet"]
    if lay["nch"] != NCH:
        raise ConversionError(f"{path.name}: {lay['nch']} channels, expected {NCH}")
    return lay


def to_counts(lay: dict, raw: np.ndarray) -> np.ndarray:
    """(n, packet) uint8 rows -> (n, 512) int16 counts, recording order."""
    words = raw[:, lay["prefix"]:].copy().view("<u2" if lay["kind"] == "dat" else "<i2")
    if lay["kind"] == "rec":
        return words
    if np.any(words & 0xF):
        raise ConversionError("Lab Tools sample word with non-zero low 4 bits; not converted")
    return (((words >> 4) ^ 0x800).astype(np.int16) - 2048).astype(np.int16)


def from_counts(lay: dict, counts: np.ndarray) -> np.ndarray:
    """Inverse of to_counts: (n, channels) int16 -> file bytes. "dat16" = Lab Tools SG128 files,
    whose words Lab Tools stores as they are (same layout, written by Lab Tools nwb_file.py)."""
    if lay["kind"] in ("rec", "dat16"):
        return counts.astype("<i2").view(np.uint8)
    words = ((((counts.astype(np.int32) + 2048) & 0xFFF) ^ 0x800) << 4).astype("<u2")
    return words.view(np.uint8)


def timestamps(lay: dict, raw: np.ndarray) -> np.ndarray:
    """The packet timestamps (Trodes) or counters (Lab Tools) of (n, packet) rows, as int64."""
    at = lay["ts_at"]
    return raw[:, at:at + 4].copy().view("<u4").ravel().astype(np.int64)


# ---------------------------------------------------------------- channels

# The device is left out of the name when the chip ID stands in for an animal with no ID (NAMING.md).
NAME_RE = re.compile(r"^(?P<start>\d{8}-\d{6})_(?P<animal>[a-z0-9-]+)_(?:(?P<device>[a-z0-9-]+)_)?"
                     r"(?P<stim>nostim|stim-unk|stim-p[0-9a-f]{6})_(?P<exps>[a-z0-9+-]+)_(?P<system>[a-z0-9-]+)"
                     r"_r(?P<run>\d{2})$")


def electrodes(device: str) -> list[dict]:
    """One row per stored column, in stored order: shank by shank, then by recording channel.
    V2 chips get the GCv2 probe map; other chips keep recording order with no positions."""
    if not device.startswith("v2"):
        return [{"hw_channel": n, "shank": -1} for n in range(NCH)]
    probe = json.loads(PROBE_JSON.read_text(encoding="utf-8"))["probes"][0]
    rows = []
    for i, hw in enumerate(probe["device_channel_indices"]):
        if hw < 0:
            continue
        x, y = probe["contact_positions"][i]
        rows.append({"hw_channel": int(hw), "shank": int(probe["shank_ids"][i]), "x": float(x),
                     "y": float(y), "contact_id": str(probe["contact_ids"][i]),
                     "contact_shape": probe["contact_shapes"][i],
                     "contact_shape_params": json.dumps(probe["contact_shape_params"][i])})
    if sorted(r["hw_channel"] for r in rows) != list(range(NCH)):
        raise ConversionError(f"{PROBE_JSON.name}: does not wire channels 0..{NCH - 1} once each")
    return sorted(rows, key=lambda r: (r["shank"], r["hw_channel"]))


# ---------------------------------------------------------------- the NWB file

def code_version() -> str:
    def git(*a):
        try:
            r = subprocess.run(["git", *a], cwd=REPO, capture_output=True, text=True)
        except OSError:
            return ""
        return r.stdout.strip() if r.returncode == 0 else ""
    commit = git("rev-parse", "--short=7", "HEAD") or "unknown"
    return commit + ("+uncommitted changes" if git("status", "--porcelain", "--", "tools/nwb.py") else "")


def _growing(width: int, dtype, chunks):
    from hdmf.backends.hdf5.h5_utils import H5DataIO
    return H5DataIO(data=np.empty((0, width), dtype), maxshape=(None, width), chunks=chunks,
                    compression="gzip", compression_opts=4, shuffle=True)


def build_nwb(out: Path, lay: dict, name: str, session: dict, rows: list, rate: float, notes: dict):
    """An NWB with empty, growing ElectricalSeries and packet_prefix; filled afterwards with h5py."""
    from pynwb import NWBFile, NWBHDF5IO, TimeSeries
    from pynwb.ecephys import ElectricalSeries
    from pynwb.file import Subject
    from zoneinfo import ZoneInfo

    m = NAME_RE.match(name)
    if not m:
        raise ConversionError(f"not a pipeline name: {name}")
    f = m.groupdict()
    f["device"] = f["device"] or session.get("device") or f["animal"]
    start = dt.datetime.strptime(f["start"], "%Y%m%d-%H%M%S").replace(tzinfo=ZoneInfo(TZ))
    snotes = session.get("notes", "")
    people = [p for p in session.get("people", []) if p != "unk"]
    nwb = NWBFile(
        session_description=(f"G-chip recording {name}. Device {f['device']}, animal {f['animal']}, "
                             f"stimulation {f['stim']}, experiments {f['exps']}, system {f['system']}. "
                             f"Reference: {session.get('reference', 'unk')}. "
                             f"Software: {session.get('software', 'unk')}. {snotes}").strip(),
        identifier=name,
        session_start_time=start,
        session_id=session.get("session", ""),
        experimenter=people or None,
        lab="Xie Lab", institution="Rice University",
        notes=json.dumps(notes),
        source_script=f"GchipDataPipeline tools/nwb.py ({code_version()}); dropped packets filled, "
                      "original rebuildable byte for byte",
        source_script_file_name="tools/nwb.py",
        experiment_description=session.get("experiment_description", "G-chip 512-channel recording"),
        keywords=["G-chip", "512 channels", f["system"], f["device"]],
    )
    animal = f["animal"]
    species = {"mouse": "Mus musculus", "rat": "Rattus norvegicus"}.get(
        session.get("species", ""), session.get("species", ""))
    if animal == "unk" and "animal recording" in snotes.lower():
        species = species or "Mus musculus"  # Howard, 12 Dec 2026: the lab records lab mice
    if animal != "none" and (animal != "unk" or "animal recording" in snotes.lower()):
        sex = {"m": "M", "f": "F"}.get(session.get("sex", ""), "U")
        dob = None
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", session.get("dob", "")):
            dob = dt.datetime.fromisoformat(session["dob"]).replace(tzinfo=ZoneInfo(TZ))
        nwb.subject = Subject(subject_id=animal, species=species or None, sex=sex,
                              date_of_birth=dob,
                              description=session.get("animal_notes") or "not written down")
    chip = nwb.create_device(name=f"G-chip {f['device']}",
                             description="512-channel G-chip recording/stimulation ASIC with probe")
    location = session.get("location", "unknown")
    groups = {}
    for s in sorted({r["shank"] for r in rows}):
        label = f"shank{s}" if s >= 0 else "all_channels"
        groups[s] = nwb.create_electrode_group(
            name=label, device=chip, location=location,
            description=f"GCv2 shank ({PROBE_JSON.name})" if s >= 0 else "probe positions not known for this chip")
    known = "x" in rows[0]
    cols = [("hw_channel", "recording channel: position in the packet (0-based), = .rec hwChan"),
            ("chip_channel", "chip channel id (1-based) = hw_channel + 1")]
    if known:
        cols += [("contact_id", "GCv2 contact id"), ("shank_id", "shank (0-based)"),
                 ("contact_shape", "contact shape"), ("contact_shape_params", "JSON shape parameters (um)")]
    for col, desc in cols:
        nwb.add_electrode_column(name=col, description=desc)
    for r in rows:
        extra = ({"rel_x": r["x"], "rel_y": r["y"], "contact_id": r["contact_id"],
                  "shank_id": str(r["shank"]), "contact_shape": r["contact_shape"],
                  "contact_shape_params": r["contact_shape_params"]} if known else {})
        nwb.add_electrode(id=r["hw_channel"], group=groups[r["shank"]], location=location,
                          hw_channel=r["hw_channel"], chip_channel=r["hw_channel"] + 1, **extra)
    region = nwb.create_electrode_table_region(list(range(NCH)), "all 512 channels, shank by shank")
    uv = lay["uv_per_count"]
    nwb.add_acquisition(ElectricalSeries(
        name="ElectricalSeries", data=_growing(NCH, np.int16, CHUNK), electrodes=region, rate=rate,
        starting_time=0.0, conversion=(uv * 1e-6) if uv else 1.0, filtering="none (raw counts)",
        description=("Raw counts; volts = counts x conversion. " + lay.get("gain_note", "") +
                     " Columns are stored shank by shank; the electrode table gives each column's "
                     "recording channel (hw_channel). Dropped packets are filled (PCHIP over up to "
                     f"{CTX} recorded samples on each side, rounded to int16) and listed in invalid_times.")))
    nwb.add_acquisition(TimeSeries(
        name="packet_prefix", data=_growing(lay["prefix"], np.uint8, (65536, lay["prefix"])),
        unit="n.a.", rate=rate, starting_time=0.0,
        description=("Bytes in front of the samples of every packet, one row per sample. Trodes: sync "
                     "byte, device bytes, uint32 timestamp (last 4). Lab Tools: 14-byte header, uint32 "
                     "counter at bytes 10..13. A filled row repeats the packet before it with the "
                     "timestamp counted on.")))
    with NWBHDF5IO(str(out), "w") as io:
        io.write(nwb)


def gain_note(lay: dict, session: dict, rate: float) -> None:
    """Set lay's uv_per_count and gain_note from the session's gain."""
    g = session.get("gain")
    if lay["kind"] == "rec" and isinstance(g, int) and not isinstance(g, bool) and g >= 1:
        lay["uv_per_count"] = UV_PER_COUNT_GAIN1 / g
        lay["gain_note"] = (f"Conversion {UV_PER_COUNT_GAIN1} / gain {g} = {lay['uv_per_count']:.6g} uV/count "
                            f"(gain from the session answers; Trodes header rawScalingToUv {lay['gains']}; "
                            f"header rate {lay['header_rate']:g} Hz, true rate {rate:g} Hz).")
    elif lay["kind"] == "rec":
        lay["gain_note"] = (f"Conversion from the Trodes header rawScalingToUv {lay['gains']} uV/count "
                            f"(header rate {lay['header_rate']:g} Hz, true rate {rate:g} Hz); the session "
                            "gives no gain, so this may be off by the chip gain (uV/count = 0.4166 / gain).")
    else:
        lay["gain_note"] = f"Lab Tools: {DAT_UV_PER_COUNT:.10g} uV/count (Weinan, docs/data_layout.md)."


# ---------------------------------------------------------------- filling

def pchip_fill(pre: np.ndarray, post: np.ndarray, n: int) -> np.ndarray:
    """n samples between pre (k, C) and post (j, C) recorded samples, PCHIP, rounded to int16."""
    from scipy.interpolate import PchipInterpolator
    x = np.concatenate([np.arange(-len(pre), 0), np.arange(n, n + len(post))]).astype(float)
    y = np.concatenate([pre, post]).astype(float)
    if len(x) < 2:
        return np.repeat(y[:1], n, axis=0).astype(np.int16)
    v = PchipInterpolator(x, y)(np.arange(n, dtype=float))
    return np.clip(np.round(v), -32768, 32767).astype(np.int16)


def _blocks(srcs: list, lays: list, hashes: list, heads: list, tails: list):
    """(part, raw rows) for every BLOCK packets of every file, hashing every byte as read."""
    for k, (src, lay) in enumerate(zip(srcs, lays)):
        sha1, sha256 = hashes[k]
        with src.open("rb") as fs:
            head = fs.read(lay["header_len"])
            sha1.update(head); sha256.update(head); heads.append(head)
            done = 0
            while done < lay["frames"]:
                n = min(BLOCK, lay["frames"] - done)
                blob = fs.read(n * lay["packet"])
                if len(blob) != n * lay["packet"]:
                    raise ConversionError(f"{src.name}: short read at packet {done}")
                sha1.update(blob); sha256.update(blob)
                yield k, np.frombuffer(blob, np.uint8).reshape(n, lay["packet"])
                done += n
            tail = fs.read()
            sha1.update(tail); sha256.update(tail); tails.append(tail)


# ---------------------------------------------------------------- convert / verify

def convert(srcs, out: Path, name: str, session: dict, rate: float = RATE_HZ, log=print,
            original_name: str | None = None, max_fill_s: float = MAX_FILL_S) -> dict:
    """Write out (.nwb) from one recording (its .partN files in order) in one read of each file.
    original_name: the name the file had when recorded, when a single src is a renamed copy (raw/).
    Returns frames, filled samples and, for the first file, size and hashes (all files in "parts")."""
    srcs = [Path(s) for s in (srcs if isinstance(srcs, (list, tuple)) else [srcs])]
    out = Path(out)
    if original_name and len(srcs) != 1:
        raise ConversionError("--original-name is for one file")
    lays = [layout(s) for s in srcs]
    lay0 = lays[0]
    if any((l["kind"], l["prefix"], l["ts_at"]) != (lay0["kind"], lay0["prefix"], lay0["ts_at"]) for l in lays):
        raise ConversionError("the files are not parts of one recording: their packets differ")
    gain_note(lay0, session, rate)
    m = NAME_RE.match(name)
    device = ((m.group("device") if m else None) or session.get("device") or
              (m.group("animal") if m else ""))
    rows = electrodes(device)
    column_hw = np.array([r["hw_channel"] for r in rows])
    names = [original_name or s.name for s in srcs]
    tmp = out.with_name(out.stem + ".partial.nwb")
    if tmp.exists():
        tmp.unlink()
    build_nwb(tmp, lay0, name, session, rows, rate,
              {"original_names": names, "gain_note": lay0["gain_note"]})

    max_fill = int(round(max_fill_s * rate))
    hashes = [(hashlib.sha1(), hashlib.sha256()) for _ in srcs]
    heads, tails = [], []
    fills, breaks, part_first, skipped = [], [], {}, {}
    n_out = 0
    recent = np.empty((0, NCH), np.int16)  # last recorded samples written, stored order
    prev_ts = prev_prefix = None
    fill_on = {}
    done_blocks, total = 0, max(sum(l["frames"] for l in lays), 1)

    with h5py.File(tmp, "r+") as h:
        es, pp = h["acquisition/ElectricalSeries/data"], h["acquisition/packet_prefix/data"]

        def write(counts, prefix, part=None):
            """part: the file these recorded samples come from (None for filled samples)."""
            nonlocal n_out
            n = len(counts)
            if n and part is not None and part_first.get(part) is None:
                part_first[part] = n_out  # the part's first recorded sample
            if n:
                es.resize((n_out + n, NCH)); es[n_out:n_out + n] = counts
                pp.resize((n_out + n, lay0["prefix"])); pp[n_out:n_out + n] = prefix
                n_out += n

        it = _blocks(srcs, lays, hashes, heads, tails)
        cur = next(it, None)
        while cur is not None:
            nxt = next(it, None)
            k, raw = cur
            lay = lays[k]
            counts = to_counts(lay, raw)[:, column_hw]
            prefix = raw[:, :lay["prefix"]]
            ts = timestamps(lay, raw)
            if k not in part_first:
                part_first[k] = None
                d0 = np.diff(ts) % 2**32
                # Lab Tools counters are trusted only if they count packets one by one
                fill_on[k] = not (lay["kind"] == "dat" and len(d0) and np.mean(d0 != 1) > 0.01)
                if not fill_on[k]:
                    skipped[names[k]] = "packet counter does not step by 1; nothing filled"
            steps = (np.diff(np.concatenate([[prev_ts], ts])) % 2**32 if prev_ts is not None
                     else np.concatenate([[1], np.diff(ts) % 2**32]))
            gaps = np.flatnonzero(steps != 1) if fill_on[k] else []
            pos = 0
            for i in gaps:
                i, step = int(i), int(steps[i])
                write(counts[pos:i], prefix[pos:i], k)
                recent = np.concatenate([recent, counts[pos:i]])[-CTX:]
                pos = i
                if step == 0 or step > 2**31:  # repeated or backwards: nothing to fill
                    breaks.append((n_out, step - 2**32 if step > 2**31 else step))
                    continue
                miss = step - 1
                if miss > max_fill:
                    raise ConversionError(
                        f"{names[k]}: {miss} samples ({miss / rate:.2f} s) missing after packet timestamp "
                        f"{int(prev_ts if i == 0 else ts[i - 1])}; longer than {max_fill_s:g} s, so not filled. "
                        "Ask a person (--max-fill-s to allow it).")
                post = counts[i:i + CTX]
                if len(post) < CTX and nxt is not None:
                    post = np.concatenate([post, to_counts(lays[nxt[0]], nxt[1][:CTX])[:, column_hw]])[:CTX]
                base = (prefix[i - 1] if i > 0 else prev_prefix).copy()
                fp = np.repeat(base[None, :], miss, axis=0)
                last = int(prev_ts if i == 0 else ts[i - 1])
                at = lay["ts_at"]
                fp[:, at:at + 4] = ((last + 1 + np.arange(miss)) % 2**32).astype("<u4").view(np.uint8).reshape(miss, 4)
                fills.append({"start_sample": n_out, "n_samples": miss, "file": names[k],
                              "timestamp_before": last})
                write(pchip_fill(recent, post, miss), fp)
            write(counts[pos:], prefix[pos:], k)
            recent = np.concatenate([recent, counts[pos:]])[-CTX:]
            prev_ts, prev_prefix = int(ts[-1]), prefix[-1].copy()
            done_blocks += 1
            if done_blocks % 32 == 0:
                log(f"  {names[k]}: {done_blocks * BLOCK / total:.0%} ({len(fills)} gap(s) filled so far)")
            cur = nxt

        # empty files: still a part
        for k in range(len(srcs)):
            if part_first.get(k) is None:
                part_first[k] = n_out

    # invalid_times through pynwb, so the table is a proper NWB table
    from pynwb import NWBHDF5IO
    if fills:
        with NWBHDF5IO(str(tmp), "a") as io:
            nwb = io.read()
            nwb.add_invalid_times_column("start_sample", "first filled NWB sample (0-based)")
            nwb.add_invalid_times_column("n_samples", "filled samples")
            nwb.add_invalid_times_column("source_file", "recording file the gap is in or after")
            nwb.add_invalid_times_column("timestamp_before", "packet timestamp of the last recorded sample before the gap")
            for g in fills:
                nwb.add_invalid_time_interval(
                    start_time=g["start_sample"] / rate, stop_time=(g["start_sample"] + g["n_samples"]) / rate,
                    tags=["filled"], start_sample=g["start_sample"], n_samples=g["n_samples"],
                    source_file=g["file"], timestamp_before=g["timestamp_before"])
            io.write(nwb)

    parts = []
    for k, (src, lay) in enumerate(zip(srcs, lays)):
        parts.append({"name": names[k], "size": lay["size"], "sha1": hashes[k][0].hexdigest(),
                      "sha256": hashes[k][1].hexdigest(), "kind": lay["kind"], "frames": lay["frames"],
                      "packet_bytes": lay["packet"], "prefix_bytes": lay["prefix"],
                      "header_bytes": lay["header_len"], "trailing_bytes": lay["trailing"],
                      "nwb_first_sample": part_first[k]})
    with h5py.File(tmp, "r+") as h:
        scratch = h.require_group("scratch")

        def keep(key, data, what):
            ds = scratch.create_dataset(key, data=data)
            ds.attrs.update({"namespace": "core", "neurodata_type": "ScratchData",
                             "object_id": hashlib.md5((name + key).encode()).hexdigest(), "notes": what})
        for k in range(len(srcs)):
            sfx = "" if k == 0 else f"_{k}"
            keep(f"original_header{sfx}", np.frombuffer(heads[k], np.uint8),
                 f"bytes before the first packet of {names[k]} (Trodes XML header)")
            keep(f"original_trailing_bytes{sfx}", np.frombuffer(tails[k], np.uint8),
                 f"bytes after the last whole packet of {names[k]}")
        keep("filled_samples", np.array([[g["start_sample"], g["n_samples"]] for g in fills],
                                        np.int64).reshape(-1, 2),
             "[first NWB sample, count] of every filled stretch; left out to rebuild the originals")
        keep("timestamp_breaks", np.array(breaks, np.int64).reshape(-1, 2),
             "[NWB sample, timestamp step] where the packet timestamp repeated or went back; not filled")
        keep("column_hw_channel", column_hw.astype(np.int16),
             "recording channel of each stored column (columns are stored shank by shank)")
        info = dict(parts[0], format=FORMAT, column_hw=column_hw.tolist(), parts=parts,
                    nwb_samples=n_out, filled_samples=sum(g["n_samples"] for g in fills),
                    filled_gaps=len(fills), timestamp_breaks=len(breaks), not_filled=skipped)
        h.attrs["gchip_original"] = json.dumps(info)
    tmp.rename(out)
    return {"frames": lay0["frames"], "size": lay0["size"], "sha1": parts[0]["sha1"],
            "sha256": parts[0]["sha256"], "nwb_bytes": out.stat().st_size, "nwb_samples": n_out,
            "filled_samples": info["filled_samples"], "filled_gaps": len(fills),
            "timestamp_breaks": len(breaks), "not_filled": skipped, "parts": parts}


def _recorded(filled: np.ndarray, a: int, b: int) -> np.ndarray:
    """Mask of NWB samples a..b-1 that were recorded (not filled)."""
    mask = np.ones(b - a, bool)
    if len(filled):
        ends = filled[:, 0] + filled[:, 1]
        lo = np.searchsorted(ends, a, side="right")   # sorted by start, and stretches never overlap
        hi = np.searchsorted(filled[:, 0], b, side="left")
        for s, e in zip(filled[lo:hi, 0], ends[lo:hi]):
            mask[max(s, a) - a:min(e, b) - a] = False
    return mask


def rebuild(nwb_path: Path, sink, part: int | None = None) -> dict:
    """Feed the original file's bytes, rebuilt from the NWB, to sink(bytes). With several parts,
    sink(part_index, bytes) gets every part when part is None, else only that part."""
    with h5py.File(nwb_path, "r") as h:
        info = json.loads(h.attrs["gchip_original"])
        parts = info.get("parts") or [dict(info, nwb_first_sample=0)]
        inv = np.argsort(np.asarray(info.get("column_hw") or range(NCH)))
        filled = (h["scratch/filled_samples"][()].astype(np.int64) if "scratch/filled_samples" in h
                  else np.empty((0, 2), np.int64))
        if len(filled):
            filled = filled[np.argsort(filled[:, 0])]
        es, pp = h["acquisition/ElectricalSeries/data"], h["acquisition/packet_prefix/data"]
        multi = len(parts) > 1
        for k, p in enumerate(parts):
            if part is not None and k != part:
                continue
            emit = (lambda b, k=k: sink(k, b)) if multi else sink
            lay = {"kind": p["kind"], "prefix": p["prefix_bytes"]}
            sfx = "" if k == 0 else f"_{k}"
            emit(h[f"scratch/original_header{sfx}"][()].tobytes())
            i, got = p["nwb_first_sample"], 0
            while got < p["frames"]:
                j = min(i + BLOCK, es.shape[0])
                if j <= i:
                    raise ConversionError(f"{p['name']}: NWB ends before all its packets")
                keep = _recorded(filled, i, j)
                take = np.flatnonzero(keep)[: p["frames"] - got]
                if len(take):
                    c, q = np.ascontiguousarray(es[i:j][take][:, inv]), pp[i:j][take]
                    emit(np.concatenate([q, from_counts(lay, c)], axis=1).tobytes())
                got += len(take)
                i = j
            emit(h[f"scratch/original_trailing_bytes{sfx}"][()].tobytes())
    return info


def verify(nwb_path: Path, expect_sha1: str | None = None) -> dict:
    """Rebuild the originals from the NWB; their SHA-1/SHA-256/size must match the record.
    "expected" and "sha1" are the first file's (the only one for an upload)."""
    with h5py.File(nwb_path, "r") as h:
        info = json.loads(h.attrs["gchip_original"])
    parts = info.get("parts") or [info]
    sums = [[hashlib.sha1(), hashlib.sha256(), 0] for _ in parts]

    def sink(*a):
        k, b = a if len(a) == 2 else (0, a[0])
        sums[k][0].update(b); sums[k][1].update(b); sums[k][2] += len(b)
    rebuild(nwb_path, sink)
    results = []
    for p, (s1, s256, n) in zip(parts, sums):
        results.append({"name": p["name"], "ok": s1.hexdigest() == p["sha1"] and s256.hexdigest() == p["sha256"]
                        and n == p["size"], "sha1": s1.hexdigest(), "size": n})
    ok = all(r["ok"] for r in results) and (expect_sha1 is None or expect_sha1 == parts[0]["sha1"])
    expected = {k: v for k, v in parts[0].items() if k != "nwb_first_sample"}
    out = {"ok": ok, "sha1": results[0]["sha1"], "size": results[0]["size"], "expected": expected}
    if len(parts) > 1:
        out["parts"] = results
    return out


# ---------------------------------------------------------------- digital inputs (DIO)

def dio_lines(header: bytes) -> dict:
    """{line id, e.g. "Controller_Din1": (byte in the packet prefix, bit)} from a .rec header."""
    end = header.index(b"</Configuration>") + len(b"</Configuration>")
    hw = ET.fromstring(header[:end].decode("utf8")).find("HardwareConfiguration")
    lines, at = {}, 1  # byte 0 is the sync byte; the devices follow in packetOrderPreference order
    for dev in sorted(hw.findall("Device"), key=lambda d: float(d.attrib.get("packetOrderPreference", 0))):
        for ch in dev.findall("Channel"):
            if ch.attrib.get("dataType") == "digital":
                lines[ch.attrib["id"]] = (at + int(ch.attrib["startByte"]), int(ch.attrib["bit"]))
        at += int(dev.attrib.get("numBytes", 0))
    return lines


def load_dio(nwb_path: Path, line) -> tuple:
    """On/off changes of one Trodes digital input, from an NWB made by this file.

    line: a number (3 = Din3) or the line's id in the .rec header ("Controller_Din3").
    Returns (sample, seconds, state), one entry per change; the first entry is the state at the
    start of the recording. sample is the NWB sample, so it lines up with spike times; seconds =
    sample / rate. A change inside a filled gap is at the first recorded packet after the gap.

        sample, seconds, state = load_dio("x.nwb", 3)
        on_times = seconds[1:][state[1:] == 1]
    """
    with h5py.File(nwb_path, "r") as h:
        if "gchip_original" not in h.attrs or "acquisition/packet_prefix" not in h:
            raise ConversionError(f"{Path(nwb_path).name}: not made by tools/nwb.py; it holds no DIO")
        if json.loads(h.attrs["gchip_original"])["kind"] != "rec":
            raise ConversionError(f"{Path(nwb_path).name}: not a Trodes recording; only those have Din lines")
        lines = dio_lines(h["scratch/original_header"][()].tobytes())
        want = f"Din{line}" if isinstance(line, (int, np.integer)) else line
        found = [k for k in lines if k == want or k.endswith("_" + want)]
        if len(found) != 1:
            raise ConversionError(f"{Path(nwb_path).name}: {want} matches {found or 'no line'}; "
                                  f"the lines are {', '.join(lines) or 'none'}")
        at, bit = lines[found[0]]
        pp = h["acquisition/packet_prefix/data"]
        rate = float(h["acquisition/packet_prefix/starting_time"].attrs["rate"])
        n, step = pp.shape[0], 2**20
        level = np.empty(n, np.uint8)
        for i in range(0, n, step):
            level[i:i + step] = (pp[i:i + step, at] >> bit) & 1
    sample = np.concatenate([[0], np.flatnonzero(level[1:] != level[:-1]) + 1]) if n else np.empty(0, np.int64)
    return sample, sample / rate, level[sample]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("convert", help="one recording (its .partN files in order) -> one NWB")
    c.add_argument("src", type=Path, nargs="+", help="the recording's files in order, then the NWB to write")
    c.add_argument("--name", help="pipeline name without extension (default: what gchip.py would name "
                   "the first file, from --session)")
    c.add_argument("--session", type=Path, help="session.json for metadata (and the gain)")
    c.add_argument("--rate", type=float, default=RATE_HZ)
    c.add_argument("--original-name", help="the recorded file name, when src was renamed")
    c.add_argument("--max-fill-s", type=float, default=MAX_FILL_S,
                   help=f"longest gap to fill, seconds (default {MAX_FILL_S:g}); only when a person says so")
    v = sub.add_parser("verify")
    v.add_argument("nwb", type=Path); v.add_argument("--sha1")
    a = ap.parse_args(argv)
    if a.cmd == "convert":
        if len(a.src) < 2:
            ap.error("convert: give the recording's file(s), then the NWB to write")
        *srcs, out = a.src
        session = json.loads(a.session.read_text(encoding="utf-8")) if a.session else {}
        if not a.name:
            if not a.session:
                ap.error("convert: give --name, or --session so the name can be worked out")
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import gchip  # the names come only from gchip.py (AGENTS.md)
            try:
                a.name = gchip.ingest([srcs[0]], a.session, None, dry_run=True)[0]["stem"]
            except gchip.GchipError as e:
                ap.error(f"cannot work out the name: {e}")
        print(json.dumps(convert(srcs, out, a.name, session, a.rate, original_name=a.original_name,
                                 max_fill_s=a.max_fill_s, log=lambda s: print(s, file=sys.stderr)), indent=1))
    else:
        r = verify(a.nwb, a.sha1)
        print(json.dumps(r, indent=1))
        return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
