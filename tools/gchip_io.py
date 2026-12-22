"""Read G-chip recordings for sorting and screening: one SpikeInterface recording per shank.

Raw files: a Trodes .rec or Lab Tools .dat is read packet by packet with tools/nwb.py's
layout (no Neo), as int16 counts with channel ids = recording channels (hwChan), the GCv2
probe for v2 chips, 31,250 Hz and uV per count = 0.4166 / the session's gain (Trodes) when
a session file is next to it. Dropped packets are not filled here (screening only).

NWBs, in two layouts:

- one NWB per recording, made by tools/nwb.py (20 Dec 2026 on): all 512 channels, stored
  shank by shank, dropped packets filled. Channel ids are the recording channels (hwChan).
  The shanks are its electrode groups shank0..shank3.
- older per-shank NWBs ``<...>sh<N>.nwb`` (rec2nwb_interp.py, removed 20 Dec 2026), one per
  shank, in one folder. Channels marked bad were left out when they were made.

``bad_channels.txt`` (one channel id per line) sits next to the NWB, or in the folder of
the shank NWBs.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import numpy as np

__version__ = "0.1.0"  # SpikeInterface checks it when it rebuilds a RawGchipRecording

REPO = Path(__file__).resolve().parent.parent
if str(REPO / "tools") not in sys.path:
    sys.path.insert(0, str(REPO / "tools"))
import nwb as _nwb  # noqa: E402  (tools/nwb.py: packet layout, probe map, gain rule)

# The device is left out of the name when the chip ID stands in for an animal with no ID (NAMING.md)
NAME_RE = re.compile(r"^(?P<start>\d{8}-\d{6})_(?P<animal>[a-z0-9-]+)_(?:(?P<device>[a-z0-9-]+)_)?"
                     r"(?P<stim>nostim|stim-unk|stim-p[0-9a-f]{6})_(?P<exps>[a-z0-9+-]+)_(?P<system>[a-z0-9-]+)"
                     r"_r(?P<run>\d{2})$")
SHANK_FILE_RE = re.compile(r"sh(\d+)\.nwb$")


def read_nwb_recording(path, **kwargs):
    """se.read_nwb_recording, with the ProbeInterface probe rebuilt from the electrode columns
    (contact_shape, contact_shape_params, contact_id, shank_id) when the file has them. The
    electrode groups (shank0..) are kept as the "group" property."""
    import spikeinterface.extractors as se
    from probeinterface import Probe

    kwargs.setdefault("load_channel_properties", True)
    recording = se.read_nwb_recording(str(path), **kwargs)
    required = {"contact_shape", "contact_shape_params", "contact_id", "shank_id"}
    if not required.issubset(recording.get_property_keys()):
        return recording  # older NWBs hold locations only
    probe = Probe(ndim=2, si_units="um")
    probe.set_contacts(
        recording.get_channel_locations()[:, :2],
        shapes=recording.get_property("contact_shape"),
        shape_params=[json.loads(p) for p in recording.get_property("contact_shape_params")],
        shank_ids=recording.get_property("shank_id"),
    )
    probe.set_contact_ids(recording.get_property("contact_id"))
    probe.set_device_channel_indices(np.arange(recording.get_num_channels()))
    groups = recording.get_property("group")  # set_probe would make them one group
    recording = recording.set_probe(probe, in_place=False)
    if groups is not None:
        recording.set_property("group", groups)
    return recording


# ---------------------------------------------------------------- raw .rec / .dat

from spikeinterface.core import BaseRecording, BaseRecordingSegment  # noqa: E402


class RawGchipSegment(BaseRecordingSegment):
    def __init__(self, path, lay, fs):
        BaseRecordingSegment.__init__(self, sampling_frequency=fs)
        self._lay = lay
        self._mm = np.memmap(path, np.uint8, mode="r", offset=lay["header_len"],
                             shape=(lay["frames"], lay["packet"]))

    def get_num_samples(self):
        return self._lay["frames"]

    def get_traces(self, start_frame=None, end_frame=None, channel_indices=None):
        start = 0 if start_frame is None else start_frame
        end = self._lay["frames"] if end_frame is None else end_frame
        counts = _nwb.to_counts(self._lay, np.asarray(self._mm[start:end]))
        return counts if channel_indices is None else counts[:, channel_indices]


class RawGchipRecording(BaseRecording):
    """A Trodes .rec or Lab Tools .dat as recorded (no gap filling), channel ids = hwChan."""

    def __init__(self, path, sampling_frequency=_nwb.RATE_HZ, uv_per_count=None):
        path = Path(path)
        lay = _nwb.layout(path)
        BaseRecording.__init__(self, sampling_frequency, [str(n) for n in range(_nwb.NCH)], np.int16)
        self.add_recording_segment(RawGchipSegment(path, lay, sampling_frequency))
        uv = uv_per_count or lay["uv_per_count"]
        if uv:
            self.set_channel_gains(float(uv))
            self.set_channel_offsets(0.0)
        self._kwargs = {"path": str(path), "sampling_frequency": sampling_frequency,
                        "uv_per_count": uv_per_count}


def _session_next_to(path: Path) -> dict:
    found = sorted(Path(path).parent.glob("*.session.json"))
    return json.loads(found[0].read_text(encoding="utf-8")) if found else {}


def read_raw_recording(path, device=None, session=None):
    """A raw .rec/.dat as a recording with the probe (v2 chips) and groups shank0..shank3.
    device and gain come from session (default: a *.session.json next to the file)."""
    from probeinterface import read_probeinterface
    path = Path(path)
    session = _session_next_to(path) if session is None else session
    lay = _nwb.layout(path)
    _nwb.gain_note(lay, session, _nwb.RATE_HZ)
    rec = RawGchipRecording(path, _nwb.RATE_HZ, lay["uv_per_count"])
    print(f"{path.name}: {lay['frames']} packets, {_nwb.RATE_HZ:g} Hz. {lay['gain_note']}")
    device = device or session.get("device") or ""
    if device.startswith("v2"):
        probe = read_probeinterface(_nwb.PROBE_JSON).probes[0]
        rec = rec.set_probe(probe, in_place=False)
        shank = {str(int(h)): s for h, s in zip(probe.device_channel_indices, probe.shank_ids)}
        rec.set_property("group", np.array([f"shank{shank[c]}" for c in rec.get_channel_ids()]))
    else:
        print(f"No probe map for device {device!r}: one group, no positions.")
        rec.set_property("group", np.array(["shank0"] * rec.get_num_channels()))
    return rec


def is_raw(path) -> bool:
    return Path(path).suffix.lower() in (".rec", ".dat")


# ---------------------------------------------------------------- NWB

def nwb_identity(path) -> dict:
    """{"animal", "name", "kind"} for an NWB file (kind "recording"), a folder of shank NWBs
    (kind "shanks") or a raw file (kind "raw"). name: the pipeline name, else the file or
    folder name."""
    path = Path(path)
    if path.is_dir():
        return {"animal": path.parent.name, "name": path.name, "kind": "shanks"}
    if is_raw(path):
        s = _session_next_to(path)
        return {"animal": s.get("animal") or path.parent.name, "name": path.stem, "kind": "raw"}
    stem = path.name[:-len(".nwb")] if path.name.endswith(".nwb") else path.stem
    m = NAME_RE.match(stem)
    return {"animal": m.group("animal") if m else path.parent.name, "name": stem, "kind": "recording"}


def shank_files(folder) -> dict:
    """Old layout: {shank number: ...sh<N>.nwb} in a folder."""
    files = {}
    for p in sorted(Path(folder).glob("*.nwb")):
        m = SHANK_FILE_RE.search(p.name)
        if m:
            files.setdefault(int(m.group(1)), p)
    return files


def shank_recordings(path, shanks=None, device=None) -> dict:
    """{shank number: recording} from one NWB (tools/nwb.py), a folder of shank NWBs, or a raw
    .rec/.dat (device: for its probe map, default the session file's). Reading a shank of an
    NWB reads only that shank's columns."""
    path = Path(path)
    if is_raw(path):
        rec = read_raw_recording(path, device=device)
    elif path.is_dir():
        files = shank_files(path)
        if not files:
            raise FileNotFoundError(f"no *sh<N>.nwb files in {path}")
        return {s: read_nwb_recording(f) for s, f in files.items() if shanks is None or s in shanks}
    else:
        rec = read_nwb_recording(path)
    out = {}
    for group, sub in rec.split_by("group").items():
        m = re.fullmatch(r"shank(\d+)", str(group))
        s = int(m.group(1)) if m else int(group) if str(group).isdigit() else 0
        if shanks is None or s in shanks:
            out[s] = sub
    if not out:
        raise ValueError(f"{path.name}: no shank {shanks} (groups: {sorted(map(str, rec.get_property('group')))})")
    return dict(sorted(out.items()))


def bad_channel_file(path) -> Path:
    """Where bad_channels.txt goes for this NWB (or folder of shank NWBs)."""
    path = Path(path)
    return (path if path.is_dir() else path.parent) / "bad_channels.txt"


def load_bad_ch(bad_file: Path) -> list:
    """Channel ids (strings) from a bad_channels.txt, one per line; [] when there is none."""
    bad_file = Path(bad_file)
    if not bad_file.exists():
        print(f"No bad channels file found at {bad_file}. Using all channels.")
        return []
    with open(bad_file, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


def merge_bad_ch(existing, screened_channel_ids, replacement) -> list[str]:
    """Replace bad-channel labels only for the channels just screened.

    Labels for channels outside ``screened_channel_ids`` keep their order. The replacement
    labels are made strings, deduplicated, and appended in sorted order."""
    screened = {str(c) for c in screened_channel_ids}
    replacement_set = {str(c) for c in replacement if str(c) in screened}
    merged, seen = [], set()
    for c in existing:
        c = str(c).strip()
        if c and c not in screened and c not in seen:
            merged.append(c)
            seen.add(c)
    for c in sorted(replacement_set):
        if c and c not in seen:
            merged.append(c)
            seen.add(c)
    return merged


def drop_bad_channels(recording, bad_ids):
    """The recording without the channels listed as bad (ids compared as strings)."""
    bad = {str(b) for b in bad_ids}
    drop = [c for c in recording.get_channel_ids() if str(c) in bad]
    return recording.remove_channels(drop) if drop else recording
