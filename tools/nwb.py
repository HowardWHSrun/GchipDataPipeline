"""Lossless NWB copies of G-chip recordings (Trodes .rec, Lab Tools .dat).

An NWB file made here holds everything that was in the original file, so the
original can be rebuilt byte for byte (``verify`` does exactly that and compares
SHA-1 and SHA-256):

- ``acquisition/ElectricalSeries``: the 512 sample words of every packet as int16
  counts, in file order (column n = hardware channel n = chip channel n + 1).
  Trodes words are stored as they are; Lab Tools words are decoded the way
  Weinan's reader does (bits 15..4, bit 15 inverted, minus 2048). The 4 low bits
  of a Lab Tools word must be zero, or the conversion stops.
- ``acquisition/packet_prefix``: the bytes in front of the samples in every packet
  (Trodes: sync byte, device bytes, uint32 timestamp; Lab Tools: 14-byte header
  with the uint32 packet counter at bytes 10..13).
- ``scratch/original_header`` and ``scratch/original_trailing_bytes``: the bytes
  before the first packet (Trodes XML header) and any bytes after the last whole one.

Sampling rate is 31,250 Hz unless told otherwise (Weinan's Oct 19 analysis: the
Trodes header's 20 kHz is wrong for G-chip recordings).

Needs pynwb (kept out of gchip.py, which uses only the standard library). Run it
with the venv that has pynwb, for example ``~/kicad_work/gchip_nwb_venv/bin/python``.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import h5py
import numpy as np

RATE_HZ = 31_250.0
NCH = 512
DAT_PREFIX = 14
DAT_UV_PER_COUNT = 1e6 * 3 / 4096 / 110  # Weinan, docs/data_layout.md
BLOCK = 65_536  # packets per read (about 68 MB)
TZ = "America/Chicago"
REPO = Path(__file__).resolve().parent.parent
PROBE_MAP = REPO / "local" / "gcv2_512_channel_map.csv"  # Weinan's map, private: kept out of git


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
    gains = sorted({float(t.attrib["rawScalingToUv"])
                    for t in root.iter("SpikeNTrode") if "rawScalingToUv" in t.attrib})
    gv = root.find("GlobalConfiguration")
    return {"kind": "rec", "header_len": header_len, "packet": packet,
            "prefix": packet - 2 * nch, "nch": nch, "header_rate": rate,
            "uv_per_count": gains[0] if len(gains) == 1 else None, "gains": gains,
            "trodes_version": gv.attrib.get("trodesVersion", "") if gv is not None else ""}


def dat_layout(path: Path) -> dict:
    return {"kind": "dat", "header_len": 0, "packet": DAT_PREFIX + 2 * NCH,
            "prefix": DAT_PREFIX, "nch": NCH, "header_rate": None,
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
    """(n, packet) uint8 rows -> (n, 512) int16 counts."""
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


# ---------------------------------------------------------------- metadata

# The device is left out of the name when the chip ID stands in for an animal with no ID (NAMING.md).
NAME_RE = re.compile(r"^(?P<start>\d{8}-\d{6})_(?P<animal>[a-z0-9-]+)_(?:(?P<device>[a-z0-9-]+)_)?"
                     r"(?P<stim>nostim|stim-unk|stim-p[0-9a-f]{6})_(?P<exps>[a-z0-9+-]+)_(?P<system>[a-z0-9-]+)"
                     r"_r(?P<run>\d{2})$")


def electrodes(device: str) -> list[dict]:
    """One row per column. V2 chips get Weinan's GCv2 contact positions."""
    rows = [{"hw_channel": n, "chip_channel": n + 1, "shank": -1, "x": float("nan"),
             "y": float("nan")} for n in range(NCH)]
    if device.startswith("v2") and PROBE_MAP.is_file():
        for r in csv.DictReader(PROBE_MAP.open()):
            n = int(r["gcv2_chip_channel_1based"]) - 1
            rows[n].update(shank=int(r["shank_id_0based"]), x=float(r["x_um"]),
                           y=float(r["y_um"]), contact=int(r["contact_id"]))
    return rows


def _empty(frames: int, width: int, dtype, **io):
    """An empty (frames, width) dataset, filled afterwards with h5py. An empty iterator with a fixed
    maxshape works with hdmf 3.14 (no H5DataIO(shape=...)) as well as newer hdmf."""
    from hdmf.backends.hdf5.h5_utils import H5DataIO
    from hdmf.data_utils import DataChunkIterator
    if frames == 0:
        return H5DataIO(shape=(0, width), dtype=dtype, **io)
    it = DataChunkIterator(data=None, maxshape=(frames, width), dtype=np.dtype(dtype))
    return H5DataIO(data=it, **io)


def build_nwb(out: Path, lay: dict, name: str, session: dict, original: str, rate: float):
    from pynwb import NWBFile, NWBHDF5IO, TimeSeries
    from pynwb.ecephys import ElectricalSeries
    from pynwb.file import Subject
    from hdmf.backends.hdf5.h5_utils import H5DataIO
    from zoneinfo import ZoneInfo

    m = NAME_RE.match(name)
    if not m:
        raise ConversionError(f"not a pipeline name: {name}")
    f = m.groupdict()
    f["device"] = f["device"] or session.get("device") or f["animal"]
    start = dt.datetime.strptime(f["start"], "%Y%m%d-%H%M%S").replace(tzinfo=ZoneInfo(TZ))
    notes = session.get("notes", "")
    people = [p for p in session.get("people", []) if p != "unk"]
    nwb = NWBFile(
        session_description=(f"G-chip recording {name}. Device {f['device']}, animal {f['animal']}, "
                             f"stimulation {f['stim']}, experiments {f['exps']}, system {f['system']}. "
                             f"Reference: {session.get('reference', 'unk')}. {notes}").strip(),
        identifier=name,
        session_start_time=start,
        session_id=session.get("session", ""),
        experimenter=people or None,
        lab="Xie Lab", institution="Rice University",
        notes=json.dumps({"original_name": original, "gain_note": lay.get("gain_note", "")}),
        source_script="GchipDataPipeline tools/nwb.py (lossless; original rebuildable byte for byte)",
        source_script_file_name="tools/nwb.py",
        experiment_description=session.get("experiment_description", "G-chip 512-channel recording"),
        keywords=["G-chip", "512 channels", f["system"], f["device"]],
    )
    animal = f["animal"]
    species = {"mouse": "Mus musculus", "rat": "Rattus norvegicus"}.get(
        session.get("species", ""), session.get("species", ""))
    if animal == "unk" and "animal recording" in notes.lower():
        species = species or "Mus musculus"  # Howard, 12 Dec 2026: the lab records lab mice
    if animal != "none" and (animal != "unk" or "animal recording" in notes.lower()):
        nwb.subject = Subject(subject_id=animal, species=species or None,
                              description=session.get("animal_notes") or "not written down")
    chip = nwb.create_device(name=f"G-chip {f['device']}",
                             description="512-channel G-chip recording/stimulation ASIC with probe")
    rows = electrodes(f["device"])
    location = session.get("location", "unknown")
    groups = {}
    for s in sorted({r["shank"] for r in rows}):
        label = f"shank{s}" if s >= 0 else "all_channels"
        groups[s] = nwb.create_electrode_group(
            name=label, device=chip, location=location,
            description="GCv2 shank (Weinan's probe map)" if s >= 0 else "probe positions not known for this chip")
    for col, desc in (("hw_channel", "column in the file packet (0-based)"),
                      ("chip_channel", "chip channel id (1-based) = hw_channel + 1"),
                      ("contact_id", "GCv2 contact id, -1 when not known")):
        nwb.add_electrode_column(name=col, description=desc)
    known = not np.isnan(rows[0]["x"])
    for r in rows:
        pos = {"rel_x": r["x"], "rel_y": r["y"]} if known else {}
        nwb.add_electrode(group=groups[r["shank"]], location=location, hw_channel=r["hw_channel"],
                          chip_channel=r["chip_channel"], contact_id=r.get("contact", -1), **pos)
    region = nwb.create_electrode_table_region(list(range(NCH)), "all 512 columns in file order")
    uv = lay["uv_per_count"]
    frames, chunk = lay["frames"], (min(max(lay["frames"], 1), 2048), 64)
    data = _empty(frames, NCH, np.int16, chunks=chunk, compression="gzip",
                  compression_opts=4, shuffle=True)
    nwb.add_acquisition(ElectricalSeries(
        name="ElectricalSeries", data=data, electrodes=region, rate=rate, starting_time=0.0,
        conversion=(uv * 1e-6) if uv else 1.0, filtering="none (raw counts)",
        description=("Raw counts exactly as recorded. Volts = counts x conversion. " + lay.get("gain_note", ""))))
    pdata = _empty(frames, lay["prefix"], np.uint8,
                   chunks=(min(max(frames, 1), 65536), lay["prefix"]), compression="gzip", compression_opts=4)
    nwb.add_acquisition(TimeSeries(
        name="packet_prefix", data=pdata, unit="n.a.", rate=rate, starting_time=0.0,
        description=("Bytes in front of the samples in every packet. Trodes: sync byte, device bytes, "
                     "uint32 timestamp (last 4). Lab Tools: 14-byte header, uint32 counter at bytes 10..13.")))
    with NWBHDF5IO(str(out), "w") as io:
        io.write(nwb)


# ---------------------------------------------------------------- convert / verify

def convert(src: Path, out: Path, name: str, session: dict, rate: float = RATE_HZ,
            log=print, original_name: str | None = None) -> dict:
    """Write out (.nwb) from src in one read of src. Returns size, frames and source hashes.
    original_name: the name the file had when recorded, when src is a renamed copy (raw/)."""
    original_name = original_name or src.name
    lay = layout(src)
    if lay["kind"] == "rec":
        lay["gain_note"] = (f"Conversion from the Trodes header rawScalingToUv {lay['gains']} uV/count "
                            f"(header rate {lay['header_rate']:g} Hz, true rate {rate:g} Hz). Weinan's tools "
                            "sometimes apply a x2.1341 EBL512 factor; not applied here.")
    else:
        lay["gain_note"] = f"Lab Tools: {DAT_UV_PER_COUNT:.10g} uV/count (Weinan, docs/data_layout.md)."
    tmp = out.with_name(out.stem + ".partial.nwb")
    build_nwb(tmp, lay, name, session, original_name, rate)
    sha1, sha256 = hashlib.sha1(), hashlib.sha256()
    with src.open("rb") as fs, h5py.File(tmp, "r+") as h:
        es, pp = h["acquisition/ElectricalSeries/data"], h["acquisition/packet_prefix/data"]
        head = fs.read(lay["header_len"])
        sha1.update(head); sha256.update(head)
        done = 0
        while done < lay["frames"]:
            n = min(BLOCK, lay["frames"] - done)
            blob = fs.read(n * lay["packet"])
            if len(blob) != n * lay["packet"]:
                raise ConversionError(f"{src.name}: short read at packet {done}")
            sha1.update(blob); sha256.update(blob)
            raw = np.frombuffer(blob, np.uint8).reshape(n, lay["packet"])
            es[done:done + n] = to_counts(lay, raw)
            pp[done:done + n] = raw[:, :lay["prefix"]]
            done += n
            if done % (BLOCK * 32) < BLOCK:
                log(f"  {src.name}: {done / lay['frames']:.0%}")
        tail = fs.read()
        sha1.update(tail); sha256.update(tail)
        scratch = h.require_group("scratch")
        for key, b, what in (("original_header", head, "bytes before the first packet (Trodes XML header)"),
                             ("original_trailing_bytes", tail, "bytes after the last whole packet")):
            ds = scratch.create_dataset(key, data=np.frombuffer(b, np.uint8), dtype=np.uint8)
            ds.attrs.update({"namespace": "core", "neurodata_type": "ScratchData",
                             "object_id": hashlib.md5((name + key).encode()).hexdigest(),
                             "notes": what})
        h.attrs["gchip_original"] = json.dumps({
            "name": original_name, "size": lay["size"], "sha1": sha1.hexdigest(),
            "sha256": sha256.hexdigest(), "kind": lay["kind"], "frames": lay["frames"],
            "packet_bytes": lay["packet"], "prefix_bytes": lay["prefix"],
            "header_bytes": lay["header_len"], "trailing_bytes": lay["trailing"]})
    tmp.rename(out)
    return {"frames": lay["frames"], "size": lay["size"], "sha1": sha1.hexdigest(),
            "sha256": sha256.hexdigest(), "nwb_bytes": out.stat().st_size}


def rebuild(nwb_path: Path, sink) -> dict:
    """Feed the original file's bytes, rebuilt from the NWB, to sink(bytes)."""
    with h5py.File(nwb_path, "r") as h:
        info = json.loads(h.attrs["gchip_original"])
        lay = {"kind": info["kind"], "prefix": info["prefix_bytes"]}
        sink(h["scratch/original_header"][()].tobytes())
        es, pp = h["acquisition/ElectricalSeries/data"], h["acquisition/packet_prefix/data"]
        for i in range(0, info["frames"], BLOCK):
            j = min(i + BLOCK, info["frames"])
            sink(np.concatenate([pp[i:j], from_counts(lay, es[i:j])], axis=1).tobytes())
        sink(h["scratch/original_trailing_bytes"][()].tobytes())
    return info


def verify(nwb_path: Path, expect_sha1: str | None = None) -> dict:
    """Rebuild the original from the NWB; its SHA-1/SHA-256/size must match the record."""
    sha1, sha256, size = hashlib.sha1(), hashlib.sha256(), [0]

    def sink(b):
        sha1.update(b); sha256.update(b); size[0] += len(b)
    info = rebuild(nwb_path, sink)
    ok = (sha1.hexdigest() == info["sha1"] and sha256.hexdigest() == info["sha256"]
          and size[0] == info["size"] and (expect_sha1 is None or expect_sha1 == info["sha1"]))
    return {"ok": ok, "sha1": sha1.hexdigest(), "size": size[0], "expected": info}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("convert")
    c.add_argument("src", type=Path); c.add_argument("out", type=Path)
    c.add_argument("--name", required=True, help="pipeline name without extension")
    c.add_argument("--session", type=Path, help="session.json for metadata")
    c.add_argument("--rate", type=float, default=RATE_HZ)
    c.add_argument("--original-name", help="the recorded file name, when src was renamed")
    v = sub.add_parser("verify")
    v.add_argument("nwb", type=Path); v.add_argument("--sha1")
    a = ap.parse_args(argv)
    if a.cmd == "convert":
        session = json.loads(a.session.read_text()) if a.session else {}
        print(json.dumps(convert(a.src, a.out, a.name, session, a.rate,
                                 original_name=a.original_name), indent=1))
    else:
        r = verify(a.nwb, a.sha1)
        print(json.dumps(r, indent=1))
        return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
