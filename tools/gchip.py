#!/usr/bin/env python3
"""Name, upload and check G-chip recordings.

Every person and every AI agent makes recording names with this tool; names are
never typed by hand. Rules: AGENTS.md. Scheme: NAMING.md. Steps: PIPELINE.md.

Standard library only, Python 3.9 or newer.

People:  python3 tools/gchip.py upload FOLDER           # asks the questions, shows the names, uploads

Agents (the same interview, one step at a time; see AGENTS.md):
    python3 tools/gchip.py find FOLDER                  # recordings there, grouped by day, what the files say
    python3 tools/gchip.py ask FILE...                  # the questions to put to the person, with choices
    python3 tools/gchip.py session FILE... --people ... # write the answers to a session file
    python3 tools/gchip.py name FILE... --session S     # the names and a confirm code; changes nothing
    python3 tools/gchip.py ingest FILE... --session S --confirm CODE   # only after the person says yes
    python3 tools/gchip.py check [--dest DEST]          # registries, catalog and the server tree

Also: add (a new animal, device, experiment or system a person named), install-skill
(the Claude upload skill for every session on this computer), parse NAME, template.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TOOL_VERSION = "1.5.0"
REPO = Path(__file__).resolve().parent.parent

CODE = r"[a-z0-9]+(?:-[a-z0-9]+)*"
CODE_RE = re.compile(rf"^{CODE}$")
_NAME_TAIL = (
    rf"_(?P<stim>nostim|stim-unk|stim-p[0-9a-f]{{6}})"
    rf"_(?P<exp>{CODE}(?:\+{CODE})*)"
    rf"_(?P<system>{CODE})"
    rf"_r(?P<run>\d{{2}})"
    rf"(?P<ext>(?:\.[a-z0-9]+)+)$"
)


class _Fields(dict):
    def groupdict(self):
        return dict(self)


class _TwoForms:
    """The full form names the animal and the device. When the animal has no ID of its own, the chip ID
    stands in for it and is written once (NAMING.md, 14 Dec 2026); the short form then has device = animal."""

    def __init__(self, full: str, short: str):
        self.full, self.short = re.compile(full), re.compile(short)

    def match(self, text: str):
        m = self.full.match(text)
        if m:
            return _Fields(m.groupdict(), chip_only=False)
        m = self.short.match(text)
        if m:
            d = m.groupdict()
            return _Fields(d, device=d["animal"], chip_only=True)
        return None


NAME_RE = _TwoForms(rf"^(?P<start>\d{{8}}-\d{{6}})_(?P<animal>{CODE})_(?P<device>{CODE})" + _NAME_TAIL,
                    rf"^(?P<start>\d{{8}}-\d{{6}})_(?P<animal>{CODE})" + _NAME_TAIL)
SESSION_RE = _TwoForms(rf"^(?P<date>\d{{8}})_(?P<animal>{CODE})_(?P<device>{CODE})$",
                       rf"^(?P<date>\d{{8}})_(?P<animal>{CODE})$")
DERIVED_RE = re.compile(rf"^(?P<step>{CODE})_(?P<commit>[0-9a-f]{{7}})$")
PATTERN_ID_RE = re.compile(r"^p[0-9a-f]{6}$")
TS_IN_NAME = re.compile(r"(20\d{6})[_-]?(\d{6})")

RAW_EXTS = (".rec", ".dat", ".pkt", ".bin", ".spikes")
NAME_EXTS = RAW_EXTS + (".nwb",)  # --nwb: a lossless NWB copy is stored instead of the original
SIDECAR_EXTS = (".meta.json", ".info.json", ".events.json", ".stim.csv", ".stdout.txt")
# --shank-nwb: one NWB per shank, made from the recording (gaps filled), stored as <stem>.sh<N>.nwb
SHANK_EXT_RE = re.compile(r"^\.sh(\d+)\.nwb$")
FILES_DIR = ".files"  # <stem>.files/: files a person sent along (DIO, bad channels, ...), original names
HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"


def is_data_ext(ext: str) -> bool:
    """A file the catalog lists: a recording, a lossless NWB or one shank NWB."""
    return ext in NAME_EXTS or bool(SHANK_EXT_RE.match(ext))
SESSION_FILE = "session.json"
SESSION_SCHEMA = "gchip-session-1"
META_SCHEMA = "gchip-recording-1"
SESSION_REQUIRED = ("schema", "date", "people", "animal", "device", "system",
                    "experiments", "reference", "stimulation", "software")
REGISTRIES = ("animals", "devices", "experiments", "systems", "steps", "stim_patterns")
CATALOG_FIELDS = ["name", "session", "start", "animal", "device", "stim", "experiments",
                  "system", "run", "ext", "bytes", "sha256", "original_name", "path",
                  "uploaded_at", "uploaded_by", "tool_version"]
PATTERN_FIELDS = ["pattern_id", "file", "sha256", "description", "added"]
# Words in Lab Tools' .info.json "system" label -> system ID
SYSTEM_LABELS = (("fpga board", "labtools-fpga"), ("spikegadgets", "labtools-sg"),
                 ("simulat", "labtools-sim"))
ADDABLE = {"animal": "animals", "device": "devices", "experiment": "experiments",
           "system": "systems", "step": "steps"}
RESERVED_IDS = {"none", "unk", "nostim"}
# Registry columns a person may leave blank when adding a row (filled in later)
OPTIONAL_COLUMNS = {"notes", "sex", "dob", "surgery_date"}
# animals.csv: sex m/f/unk, dates YYYY-MM-DD or unk; blank = not filled in yet (XZ, 21 Dec 2026)
ANIMAL_SEX = {"", "m", "f", "unk"}
ANIMAL_DATE_RE = re.compile(r"^(|unk|\d{4}-\d{2}-\d{2})$")
# Top-level folders of the destination that are never a person's upload folder
SHARED_TOP = {"raw", "incoming", "derived"}
UPLOAD_DIR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
# G-chip in Trodes: uV per count = 0.4166 / gain, gain a whole number from 1 (XZ, 20 Dec 2026)
UV_PER_COUNT_GAIN1 = 0.4166


def is_chip_gain(g) -> bool:
    """The session's gain as the person gives it: a whole number from 1."""
    return isinstance(g, int) and not isinstance(g, bool) and g >= 1


def uv_per_count(session: dict):
    """uV per count from the session's gain (0.4166 / gain), or None when the session has no
    whole-number gain (sessions written before 20 Dec 2026; Lab Tools {left, right} codes)."""
    g = session.get("gain")
    return UV_PER_COUNT_GAIN1 / g if is_chip_gain(g) else None


def os_metadata(name: str) -> bool:
    """macOS bookkeeping files (AppleDouble ._x on SMB shares, .DS_Store): not data, never checked."""
    return name.startswith("._") or name == ".DS_Store"


class GchipError(Exception):
    """A problem the person or agent has to fix; nothing was changed past this point."""


# --------------------------------------------------------------------------- registries

def load_registries(repo: Path = REPO) -> dict:
    regs = {}
    for reg in REGISTRIES:
        path = repo / "registry" / f"{reg}.csv"
        with path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            key = reader.fieldnames[0]
            regs[reg] = {row[key]: row for row in reader if row.get(key)}
    return regs


def check_registries(repo: Path, regs: dict) -> list:
    errors = []
    for reg in REGISTRIES:
        path = repo / "registry" / f"{reg}.csv"
        with path.open(newline="", encoding="utf-8") as f:
            ids = [row[next(iter(row))] for row in csv.DictReader(f)]
        seen = set()
        for i in ids:
            ok = PATTERN_ID_RE.match(i) if reg == "stim_patterns" else CODE_RE.match(i)
            if not ok:
                errors.append(f"registry/{reg}.csv: id {i!r} is not a lowercase code")
            if i in seen:
                errors.append(f"registry/{reg}.csv: id {i!r} appears twice")
            seen.add(i)
    errors += check_animal_row_values(regs["animals"])
    for pid, row in regs["stim_patterns"].items():
        f = repo / row["file"]
        if not f.is_file():
            errors.append(f"registry/stim_patterns.csv: {pid}: file {row['file']} is missing")
            continue
        sha = sha256_file(f)
        if sha != row["sha256"] or pid != "p" + sha[:6]:
            errors.append(f"registry/stim_patterns.csv: {pid}: file content does not match its id")
    return errors


def check_animal_row_values(animals: dict) -> list:
    """sex m/f/unk; dob and surgery_date YYYY-MM-DD (a real date) or unk; blank allowed."""
    errors = []
    for aid, row in animals.items():
        sex = (row.get("sex") or "").strip()
        if sex not in ANIMAL_SEX:
            errors.append(f"registry/animals.csv: {aid}: sex {sex!r} is not m, f or unk")
        for col in ("dob", "surgery_date"):
            v = (row.get(col) or "").strip()
            bad = not ANIMAL_DATE_RE.match(v)
            if not bad and v not in ("", "unk"):
                try:
                    dt.date.fromisoformat(v)
                except ValueError:
                    bad = True
            if bad:
                errors.append(f"registry/animals.csv: {aid}: {col} {v!r} is not YYYY-MM-DD or unk")
    return errors


def append_csv(path: Path, fields: list, row: dict) -> None:
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        if new:
            w.writeheader()
        w.writerow(row)


def add_registry_row(repo: Path, kind: str, new_id: str, values: dict) -> dict:
    """Add one animal, device, experiment, system or step that a person named."""
    if kind not in ADDABLE:
        raise GchipError(f"can add: {', '.join(ADDABLE)}")
    reg = ADDABLE[kind]
    path = repo / "registry" / f"{reg}.csv"
    with path.open(newline="", encoding="utf-8") as f:
        fields = csv.DictReader(f).fieldnames
    if not CODE_RE.match(new_id) or new_id in RESERVED_IDS:
        raise GchipError(f"{new_id!r}: IDs are short lower-case codes (letters, digits, '-'), "
                         "not none/unk/nostim")
    if new_id in load_registries(repo)[reg]:
        raise GchipError(f"{new_id} is already in registry/{reg}.csv")
    unknown = set(values) - set(fields[1:])
    if unknown:
        raise GchipError(f"registry/{reg}.csv has no column {', '.join(sorted(unknown))}; "
                         f"columns: {', '.join(fields[1:])}")
    missing = [c for c in fields[1:]
               if c not in OPTIONAL_COLUMNS and not str(values.get(c, "")).strip()]
    if missing:
        raise GchipError(f"{kind} {new_id}: ask the person for {', '.join(missing)}")
    row = {fields[0]: new_id, **{c: str(values.get(c, "")).strip() for c in fields[1:]}}
    for v in row.values():
        if "\n" in v:
            raise GchipError("one line per value")
    if reg == "animals":
        bad = check_animal_row_values({new_id: row})
        if bad:
            raise GchipError("; ".join(bad))
    append_csv(path, fields, row)
    return row


# --------------------------------------------------------------------------- names

def build_name(start: dt.datetime, animal: str, device: str, stim: str,
               experiments: list, system: str, run: int, ext: str) -> str:
    """animal == device means the animal has no ID of its own and the chip ID stands in: written once."""
    exp = "+".join(sorted(set(experiments)))
    who = animal if animal == device else f"{animal}_{device}"
    return f"{start:%Y%m%d-%H%M%S}_{who}_{stim}_{exp}_{system}_r{run:02d}{ext}"


def parse_name(name: str) -> dict:
    m = NAME_RE.match(name)
    if not m:
        raise GchipError(f"{name!r} does not follow NAMING.md")
    d = m.groupdict()
    d["experiments"] = d.pop("exp").split("+")
    d["run"] = int(d["run"])
    d["stem"] = name[: -len(d["ext"])]
    return d


def validate_name(name: str, regs: dict) -> list:
    try:
        f = parse_name(name)
    except GchipError as e:
        return [str(e)]
    errors = []
    try:
        dt.datetime.strptime(f["start"], "%Y%m%d-%H%M%S")
    except ValueError:
        errors.append(f"{name}: start {f['start']} is not a real date and time")
    for field, reg in (("animal", "animals"), ("device", "devices"), ("system", "systems")):
        if field == "animal" and f["chip_only"]:
            continue  # the chip ID stands in for an animal with no ID; checked as the device
        if f[field] not in regs[reg]:
            errors.append(f"{name}: {field} {f[field]!r} is not in registry/{reg}.csv")
    if not f["chip_only"] and f["animal"] == f["device"]:
        errors.append(f"{name}: when the chip ID stands in for the animal, write it once")
    errors += experiment_errors(f["experiments"], regs, name)
    if "+".join(f["experiments"]) != "+".join(sorted(set(f["experiments"]))):
        errors.append(f"{name}: experiment codes must be sorted and not repeated")
    if f["stim"] not in ("nostim", "stim-unk") and f["stim"][5:] not in regs["stim_patterns"]:
        errors.append(f"{name}: stimulation pattern {f['stim']} is not in registry/stim_patterns.csv")
    if f["run"] < 1:
        errors.append(f"{name}: run numbers start at r01")
    if not is_data_ext(f["ext"]) and f["ext"] not in SIDECAR_EXTS:
        errors.append(f"{name}: extension {f['ext']} is not a recording or sidecar extension")
    return errors


def experiment_errors(codes: list, regs: dict, where: str) -> list:
    errors = []
    if not codes:
        errors.append(f"{where}: experiments is empty; use ['none'] when nothing else was done")
    for c in codes:
        if c not in regs["experiments"]:
            errors.append(f"{where}: experiment {c!r} is not in registry/experiments.csv")
    for alone in ("none", "unk"):
        if alone in codes and len(codes) > 1:
            errors.append(f"{where}: '{alone}' cannot be combined with other experiment codes")
    return errors


# --------------------------------------------------------------------------- session.json

def session_template() -> dict:
    return {
        "schema": SESSION_SCHEMA,
        "date": "YYYY-MM-DD",
        "people": ["initials of everyone running the session"],
        "animal": "animal ID from registry/animals.csv, or none; no animal ID: the chip ID (same as device)",
        "device": "chip/probe ID from registry/devices.csv",
        "system": "trodes | labtools-sg | labtools-fpga | labtools-sim",
        "experiments": ["codes from registry/experiments.csv, or none"],
        "reference": "how reference and ground were wired",
        "gain": "chip gain, a whole number from 1 (uV per count = 0.4166 / gain); "
                "Lab Tools files: the {left, right} codes their .info.json gives",
        "firmware": "FPGA design ID, MCU firmware or Trodes hardware version",
        "software": "Lab Tools commit or Trodes version",
        "stimulation": None,
        "stimulation_example": {
            "pattern_file": "path to the pattern CSV that was sent",
            "description": "what the pattern does, e.g. left 52, code 15, 2 phases",
            "clock_khz": 32,
            "reset_ms": 3,
        },
        "notes": "",
    }


def load_session(path: Path) -> dict:
    try:
        s = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise GchipError(f"cannot read {path}: {e}")
    s.pop("stimulation_example", None)
    return s


def validate_session(s: dict, regs: dict) -> list:
    errors = [f"session.json: '{k}' is missing" for k in SESSION_REQUIRED if k not in s]
    if errors:
        return errors
    if s["schema"] != SESSION_SCHEMA:
        errors.append(f"session.json: schema must be {SESSION_SCHEMA}")
    try:
        dt.date.fromisoformat(s["date"])
    except (TypeError, ValueError):
        errors.append("session.json: date must be YYYY-MM-DD")
    if not isinstance(s["people"], list) or not s["people"] or not all(
            isinstance(p, str) and p.strip() for p in s["people"]):
        errors.append("session.json: people must be a non-empty list of names or initials")
    for field, reg in (("animal", "animals"), ("device", "devices"), ("system", "systems")):
        if field == "animal" and s["animal"] == s["device"]:
            continue  # no animal ID: the chip ID stands in, checked as the device
        if s[field] not in regs[reg]:
            errors.append(f"session.json: {field} {s[field]!r} is not in registry/{reg}.csv")
    if not isinstance(s["experiments"], list):
        errors.append("session.json: experiments must be a list of codes")
    else:
        errors += experiment_errors(s["experiments"], regs, "session.json")
    for field in ("reference", "software"):
        if not isinstance(s[field], str) or not s[field].strip():
            errors.append(f"session.json: {field} must say what was used (ask if unknown)")
    g = s.get("gain")
    if g is not None and not is_chip_gain(g) and not (isinstance(g, dict) and ("left" in g or "right" in g)):
        errors.append("session.json: gain must be a whole number from 1 (uV per count = 0.4166 / gain)")
    stim = s["stimulation"]
    if stim is not None and stim != "unk":
        if not isinstance(stim, dict):
            errors.append('session.json: stimulation must be null, "unk" or an object')
        else:
            for k in ("pattern_file", "description"):
                if not str(stim.get(k, "")).strip():
                    errors.append(f"session.json: stimulation.{k} is missing")
    return errors


def session_folder(s: dict) -> str:
    who = s["animal"] if s["animal"] == s["device"] else f"{s['animal']}_{s['device']}"
    return f"{dt.date.fromisoformat(s['date']):%Y%m%d}_{who}"


def upload_dir_name(name):
    """config upload_dir: one folder directly under the destination that only this person writes to."""
    if name is None or not str(name).strip():
        return None
    name = str(name).strip().strip("/\\")
    if not UPLOAD_DIR_RE.match(name) or name.lower() in SHARED_TOP:
        raise GchipError(f"upload_dir {name!r}: one folder name directly under the destination "
                         "(letters, digits, _ . -), not raw, incoming or derived")
    return name


def session_dir(s: dict, upload_dir: str = None) -> str:
    """Where a session goes on the destination: <upload_dir>/<animal>/<session>/ for a person's own
    upload folder, else the shared raw/<YYYY>/<session>/ (NAMING.md, Folders)."""
    if upload_dir:
        return f"{upload_dir}/{s['animal']}/{session_folder(s)}"
    return f"raw/{dt.date.fromisoformat(s['date']):%Y}/{session_folder(s)}"


def upload_roots(rows: list, upload_dir: str = None) -> list:
    """Every person's upload folder: the catalog's top folders other than raw/, plus this one's."""
    roots = {r["path"].split("/", 1)[0] for r in rows if "/" in r.get("path", "")} - {"raw"}
    if upload_dir:
        roots.add(upload_dir)
    return sorted(roots)


def build_session(files: list, regs: dict, people: list, animal: str, device: str, system: str,
                  experiments: list, reference: str, software: str, stim_pattern=None,
                  stim_desc=None, nostim=False, firmware="", notes="", stim_unk=False,
                  gain=None) -> dict:
    """Turn the person's answers into a session.json. Facts in the files fill the rest."""
    if not files:
        raise GchipError("name the recordings this session covers")
    facts = [detect(Path(f)) for f in files]
    starts = [f["start"] for f in facts if f.get("start")]
    if len(starts) != len(facts):
        raise GchipError("a file has no start time; ask the person and pass --start when uploading")
    if sum(map(bool, (nostim, stim_pattern, stim_unk))) != 1:
        raise GchipError("stimulation: answer one of --nostim, --stim-pattern FILE or --stim-unk "
                         "(--stim-unk only when a person confirms it was never recorded)")
    stimulation = "unk" if stim_unk else None
    if stim_pattern:
        ppath = Path(stim_pattern).expanduser().resolve()
        if not ppath.is_file():
            raise GchipError(f"stimulation pattern {stim_pattern} not found")
        pid = pattern_id(ppath)
        known = regs["stim_patterns"].get(pid)
        desc = (stim_desc or (known or {}).get("description") or "").strip()
        if not desc:
            raise GchipError(f"pattern {pid} is new: ask the person for a one-line description")
        stimulation = {"pattern_file": str(ppath), "pattern_id": pid, "description": desc}
    gains = {json.dumps(f.get("gain"), sort_keys=True) for f in facts}
    file_gain = facts[0].get("gain") if len(gains) == 1 else None
    if file_gain is not None:
        if gain is not None:
            raise GchipError(f"--gain {gain}: the files already give the gain {file_gain}; leave --gain out")
        gain = file_gain  # what the files say is kept as it is
    elif gain is None:
        raise GchipError("--gain N: ask the person which chip gain was set (a whole number from 1; "
                         "uV per count = 0.4166 / gain)")
    elif not is_chip_gain(gain):
        raise GchipError(f"--gain {gain}: must be a whole number from 1")
    s = {
        "schema": SESSION_SCHEMA,
        "date": f"{min(starts):%Y-%m-%d}",
        "people": [p.strip() for p in people if p.strip()],
        "animal": animal, "device": device, "system": system,
        "experiments": sorted(set(experiments)),
        "reference": (reference or "").strip(),
        "software": (software or "").strip(),
        "firmware": (firmware or "").strip(),
        "gain": gain,
        "stimulation": stimulation,
        "notes": (notes or "").strip(),
    }
    errs = validate_session(s, regs)
    if errs:
        raise GchipError("\n".join(errs))
    return s


def default_session_path(files: list, s: dict) -> Path:
    return Path(files[0]).resolve().parent / f"{session_folder(s)}.session.json"


def write_session(s: dict, path: Path, replace: bool = False) -> Path:
    path = Path(path)
    text = json.dumps(s, indent=2) + "\n"
    if path.exists() and not replace:
        try:
            same = json.loads(path.read_text(encoding="utf-8")) == s
        except ValueError:
            same = False
        if not same:
            raise GchipError(f"{path} already holds different answers; show both to the person, "
                             "and pass --replace only if they say the new answers are right")
        return path
    path.write_text(text, encoding="utf-8")
    return path


# --------------------------------------------------------------------------- source files

def file_hashes(path: Path) -> tuple:
    """SHA-256 and SHA-1 in one read (Box lists SHA-1, so a staged copy can be compared)."""
    h, h1 = hashlib.sha256(), hashlib.sha1()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
            h1.update(block)
    return h.hexdigest(), h1.hexdigest()


def retry_io(fn, tries: int = 5, wait: float = 60.0):
    """Call fn again after a pause when a network share times out (OSError); re-raise after tries."""
    for i in range(tries):
        try:
            return fn()
        except OSError:
            if i == tries - 1:
                raise
            time.sleep(wait)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def find_start(src: Path, explicit: str = None) -> tuple:
    if explicit:
        for fmt in ("%Y%m%d-%H%M%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return dt.datetime.strptime(explicit, fmt), "given"
            except ValueError:
                pass
        raise GchipError(f"--start {explicit!r}: use YYYYMMDD-HHMMSS")
    info = find_sidecars(src).get(".info.json")
    if info:
        started = json.loads(info.read_text(encoding="utf-8")).get("started")
        if started:
            return dt.datetime.strptime(started, "%Y-%m-%d %H:%M:%S"), "info.json"
    m = TS_IN_NAME.search(src.name)
    if m:
        try:
            return dt.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S"), "original name"
        except ValueError:
            pass
    raise GchipError(f"{src.name}: start time is not in a .info.json or in the file name; "
                     "ask the person who recorded it and pass --start YYYYMMDD-HHMMSS")


def find_sidecars(src: Path) -> dict:
    found = {}
    for ext in (".info.json", ".events.json", ".stdout.txt"):
        for cand in (src.parent / f"{src.stem}{ext}", src.parent / f"{src.name}{ext}"):
            if cand.is_file():
                found[ext] = cand
                break
    return found


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def detect(src: Path) -> dict:
    """What a recording and its sidecars already say, so the person is not asked twice."""
    src = Path(src)
    side = find_sidecars(src)
    d = {"file": str(src), "name": src.name, "bytes": src.stat().st_size,
         "sidecars": sorted(side), "start": None, "start_source": None,
         "system": None, "system_source": None, "gain": None, "stim_pattern": None}
    try:
        d["start"], d["start_source"] = find_start(src)
    except (GchipError, ValueError):
        pass
    ext = src.suffix.lower()
    if ext == ".rec":
        d["system"], d["system_source"] = "trodes", "file type .rec"
    elif ext == ".pkt":
        d["system"], d["system_source"] = "labtools-fpga", "file type .pkt (FPGA stream)"
    elif src.name.startswith("SIMULATION_"):
        d["system"], d["system_source"] = "labtools-sim", "Lab Tools names simulator files SIMULATION_"
    info = _read_json(side[".info.json"]) if ".info.json" in side else {}
    label = str(info.get("system") or "")
    for words, sid in SYSTEM_LABELS:
        if words in label.lower():
            d["system"], d["system_source"] = sid, f'.info.json says "{label}"'
            break
    g = info.get("gain")
    if isinstance(g, dict) and ("left" in g or "right" in g):
        d["gain"] = {"left": g.get("left"), "right": g.get("right")}
    events = _read_json(side[".events.json"]) if ".events.json" in side else {}
    if events.get("pattern"):
        d["stim_pattern"] = str(events["pattern"])
    return d


def find_recordings(paths: list, repo: Path = REPO) -> list:
    """Recordings in the given files/folders (up to two levels of sub-folders, not Trodes .DIO
    exports), oldest first."""
    files = []
    for p in map(Path, paths):
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            for q in sorted(p.rglob("*")):
                rel = q.relative_to(p).parts
                if (q.is_file() and q.suffix.lower() in RAW_EXTS and not q.name.startswith(".")
                        and len(rel) <= 3 and not any(d.lower().endswith(".dio") for d in rel[:-1])):
                    files.append(q)
        else:
            raise GchipError(f"{p} not found")
    done = {}
    for r in catalog_rows(repo):
        done.setdefault((r["original_name"], r["start"]), r["path"])
    out = []
    for f in files:
        d = detect(f)
        d["uploaded_as"] = done.get((f.name, d["start"].isoformat() if d["start"] else None))
        out.append(d)
    out.sort(key=lambda d: (d["start"] is None, d["start"] or dt.datetime.min, d["name"]))
    return out


def size_text(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000


def pattern_id(path: Path) -> str:
    return "p" + sha256_file(path)[:6]


def register_pattern(repo: Path, regs: dict, path: Path, description: str, dry_run: bool) -> str:
    if not Path(path).is_file():
        raise GchipError(f"stimulation pattern {path} not found")
    sha = sha256_file(path)
    pid = "p" + sha[:6]
    row = regs["stim_patterns"].get(pid)
    if row:
        if row["sha256"] != sha:
            raise GchipError(f"pattern id {pid} already belongs to a different file; tell a person")
        return pid
    if not description or not description.strip():
        raise GchipError("new stimulation pattern: give a one-line description "
                         "(session.json stimulation.description or --stim-desc)")
    if not dry_run:
        dest = repo / "stim_patterns" / f"{pid}.csv"
        dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(path, dest)
        row = {"pattern_id": pid, "file": f"stim_patterns/{pid}.csv", "sha256": sha,
               "description": description.strip(), "added": f"{dt.date.today():%Y-%m-%d}"}
        append_csv(repo / "registry" / "stim_patterns.csv", PATTERN_FIELDS, row)
        regs["stim_patterns"][pid] = row
    return pid


# --------------------------------------------------------------------------- destinations

class LocalDest:
    """A folder on this computer or a mounted server share."""

    def __init__(self, root: str):
        self.root = Path(root)
        self.label = str(root)
        self.protected = {"raw", "derived"}  # never a staging area; ingest adds the upload folders

    def list(self, rel: str) -> list:
        p = self.root / rel
        return sorted(x.name for x in p.iterdir() if not os_metadata(x.name)) if p.is_dir() else []

    def read_text(self, rel: str):
        p = self.root / rel
        return p.read_text(encoding="utf-8") if p.is_file() else None

    def put_file(self, src: Path, rel: str, adopt: bool = False) -> str:
        """adopt (--resume): a file already at rel is kept only if it is byte-identical to src."""
        dest = self.root / rel
        if dest.exists():
            if adopt:
                there = retry_io(lambda: sha256_file(dest))
                if there == sha256_file(src):
                    return there
                raise GchipError(f"{rel} already exists on the destination with different content; "
                                 "nothing overwritten, tell a person")
            raise GchipError(f"{rel} already exists on the destination; nothing overwritten")
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".partial")
        retry_io(lambda: shutil.copyfile(src, part))
        os.replace(part, dest)
        return retry_io(lambda: sha256_file(dest))

    def put_text(self, text: str, rel: str) -> str:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d) / "f"
            tmp.write_text(text, encoding="utf-8")
            return self.put_file(tmp, rel)

    def staged(self, src: Path) -> bool:
        root, srcr = self.root.resolve(), Path(src).resolve()
        return root in srcr.parents and not any(root / d in srcr.parents for d in self.protected)

    def move_file(self, src: Path, rel: str, size: int) -> None:
        """--move: rename a copy already staged on this destination (outside raw/) into place.
        Never used for an original on a recording computer: the source must be inside the
        destination tree, so the original stays wherever it came from (Box, Drive, the rig)."""
        if not self.staged(src):
            raise GchipError(f"--move: {src} is not a staged copy on the destination "
                             "(it must be under the destination, outside raw/, derived/ and upload folders)")
        srcr = Path(src).resolve()
        dest = self.root / rel
        if dest.exists():
            raise GchipError(f"{rel} already exists on the destination; nothing overwritten")
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.rename(srcr, dest)
        if dest.stat().st_size != size:
            raise GchipError(f"{rel}: size changed during the move; tell a person")

    def walk(self, rel: str) -> list:
        base = self.root / rel
        if not base.is_dir():
            return []
        return sorted(str(p.relative_to(self.root)).replace(os.sep, "/")
                      for p in base.rglob("*") if p.is_file() and not os_metadata(p.name))


class RcloneDest:
    """Any rclone remote, written remote:path (SFTP server, Box, Google Drive, ...)."""

    def __init__(self, spec: str):
        if not shutil.which("rclone"):
            raise GchipError("rclone is not installed here; install it or use a mounted folder")
        self.base = spec.rstrip("/")
        self.label = spec

    def _p(self, rel: str) -> str:
        return f"{self.base}/{rel}" if rel else self.base

    def _run(self, *args, binary=False):
        r = subprocess.run(["rclone", *args], capture_output=True)
        return r.returncode, (r.stdout if binary else r.stdout.decode()), r.stderr.decode()

    def list(self, rel: str) -> list:
        code, out, _ = self._run("lsf", "--max-depth", "1", self._p(rel))
        return sorted(x.rstrip("/") for x in out.splitlines() if x) if code == 0 else []

    def read_text(self, rel: str):
        code, out, _ = self._run("cat", self._p(rel))
        return out if code == 0 and out else None

    def put_file(self, src: Path, rel: str, adopt: bool = False) -> str:
        parent, name = rel.rsplit("/", 1)
        if name in self.list(parent):
            raise GchipError(f"{rel} already exists on the destination; nothing overwritten")
        code, _, err = self._run("copyto", str(src), self._p(rel))
        if code != 0:
            raise GchipError(f"rclone copyto failed: {err.strip()}")
        code, out, _ = self._run("hashsum", "sha256", self._p(rel))
        if code == 0 and re.match(r"^[0-9a-f]{64}\b", out):
            return out.split()[0]
        h = hashlib.sha256()  # backend has no SHA-256: read the copy back
        proc = subprocess.Popen(["rclone", "cat", self._p(rel)], stdout=subprocess.PIPE)
        for block in iter(lambda: proc.stdout.read(8 << 20), b""):
            h.update(block)
        proc.wait()
        return h.hexdigest()

    def put_text(self, text: str, rel: str) -> str:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d) / "f"
            tmp.write_text(text, encoding="utf-8")
            return self.put_file(tmp, rel)

    def walk(self, rel: str) -> list:
        code, out, _ = self._run("lsf", "-R", "--files-only", self._p(rel))
        return sorted(f"{rel}/{x}" for x in out.splitlines() if x) if code == 0 else []


def open_dest(spec: str):
    if re.match(r"^[A-Za-z0-9_.-]{2,}:", spec):
        return RcloneDest(spec)
    return LocalDest(spec)


def config_value(key: str, given):
    if given:
        return given
    env = os.environ.get(f"GCHIP_{key.upper()}")
    if env:
        return env
    cfg = REPO / "config.local.json"
    if cfg.is_file():
        return json.loads(cfg.read_text(encoding="utf-8")).get(key)
    return None


# --------------------------------------------------------------------------- ingest

def catalog_rows(repo: Path) -> list:
    path = repo / "catalog" / "catalog.csv"
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def plan_one(src: Path, session: dict, session_path: Path, regs: dict, dest, repo: Path,
             stim_pattern=None, stim_desc=None, nostim=False, experiments=None,
             start=None, run=None, pending=(), system=None, stim_unk=False, nwb=False,
             resume=False, upload_dir=None, shank_nwbs=None, extras=None) -> dict:
    """Work out one recording's name. Writes nothing."""
    ext = src.suffix.lower()
    if ext not in RAW_EXTS:
        raise GchipError(f"{src.name}: {ext} is not a recording type ({', '.join(RAW_EXTS)})")
    if (nwb or shank_nwbs) and ext not in (".rec", ".dat"):
        raise GchipError(f"{src.name}: NWB uploads are for Trodes .rec and Lab Tools .dat only")
    if nwb or shank_nwbs:
        ext = ".nwb"
    start_dt, how = find_start(src, start)
    sdate = dt.date.fromisoformat(session["date"])
    if start_dt.date() not in (sdate, sdate + dt.timedelta(days=1)):
        raise GchipError(f"{src.name} started {start_dt:%Y-%m-%d} but session.json says {sdate}")

    stim_cfg = session["stimulation"]
    new_pattern = None
    if sum(map(bool, (nostim, stim_pattern, stim_unk))) > 1:
        raise GchipError("give one of --nostim, --stim-pattern or stim-unk, not several")
    if nostim or (not stim_pattern and not stim_unk and stim_cfg is None):
        stim = "nostim"
    elif stim_unk or (not stim_pattern and stim_cfg == "unk"):
        stim = "stim-unk"
    else:
        if stim_pattern:
            ppath = Path(stim_pattern).expanduser()
        else:
            ppath = Path(stim_cfg["pattern_file"]).expanduser()
            if not ppath.is_absolute():
                ppath = session_path.parent / ppath
        if not ppath.is_file():
            raise GchipError(f"stimulation pattern {ppath} not found")
        sha = sha256_file(ppath)
        pid = "p" + sha[:6]
        row = regs["stim_patterns"].get(pid)
        if row and row["sha256"] != sha:
            raise GchipError(f"pattern id {pid} already belongs to a different file; tell a person")
        if not row:
            desc = (stim_desc or (stim_cfg if isinstance(stim_cfg, dict) else {}).get("description")
                    or "").strip()
            if not desc:
                raise GchipError(f"stimulation pattern {pid} is new: ask the person for a one-line "
                                 "description (--stim-desc)")
            new_pattern = {"path": ppath, "description": desc, "id": pid}
        stim = "stim-" + pid

    exps = sorted(set(experiments if experiments else session["experiments"]))
    errs = experiment_errors(exps, regs, src.name)
    if errs:
        raise GchipError("\n".join(errs))

    system = system or session["system"]
    if system not in regs["systems"]:
        raise GchipError(f"{src.name}: system {system!r} is not in registry/systems.csv")
    sess = session_folder(session)
    rel_dir = session_dir(session, upload_dir)
    existing = []
    listed = {r["name"] for r in catalog_rows(repo)} if resume else None
    for n in (dest.list(rel_dir) if dest else []):
        m = NAME_RE.match(n)
        if m and is_data_ext(m["ext"]) and (listed is None or n in listed):
            existing.append(parse_name(n))  # --resume: a file not in the catalog is an interrupted upload
    existing += list(pending)
    start_key = f"{start_dt:%Y%m%d-%H%M%S}"
    for e in existing:
        if e["start"] == start_key and e["system"] == system:
            raise GchipError(f"{src.name} is already uploaded (or listed twice) as {e['stem']}{e['ext']}")
    for r in catalog_rows(repo):  # the same recording in any folder (raw/ or anyone's upload folder)
        if (r["start"] == start_dt.isoformat() and r["device"] == session["device"]
                and r["system"] == system):
            raise GchipError(f"{src.name} is already uploaded as {r['path']} (same start, device "
                             "and system)")
    if run is None:
        later = [e for e in existing if e["start"] > start_key]
        if later:
            raise GchipError(f"{src.name} is older than {later[0]['stem']}, already in this session; "
                             "upload in recording order or ask a person for --run")
        run = max((e["run"] for e in existing), default=0) + 1
    name = build_name(start_dt, session["animal"], session["device"], stim, exps,
                      system, int(run), ext)
    errs = validate_name(name, regs)
    if new_pattern:
        errs = [e for e in errs if "stimulation pattern" not in e]
    if errs:
        raise GchipError("\n".join(errs))
    stem = name[: -len(ext)]
    sidecars = {ext2: p for ext2, p in find_sidecars(src).items()}
    shanks = [(k, p, f"{stem}.sh{k}.nwb") for k, p in shank_inputs(shank_nwbs)] if shank_nwbs else []
    if shanks:
        name, ext = shanks[0][2], f".sh{shanks[0][0]}.nwb"
    return {"src": src, "name": name, "stem": stem, "ext": ext, "rel_dir": rel_dir,
            "shanks": shanks, "extras": extra_inputs(extras, src) if extras else [],
            "session": sess, "start": start_dt, "start_source": how, "stim": stim, "system": system,
            "experiments": exps, "run": int(run), "sidecars": sidecars,
            "new_pattern": new_pattern, "run_assumed": dest is None}


def shank_inputs(paths: list) -> list:
    """[(shank, path)] from files named ...sh<N>.nwb; every shank from sh0 up, none missing."""
    found = {}
    for p in map(Path, paths):
        m = re.search(r"sh(\d+)\.nwb$", p.name, re.I)
        if not m or not p.is_file():
            raise GchipError(f"{p}: --shank-nwb takes NWB files whose names end in sh<N>.nwb")
        k = int(m.group(1))
        if k in found:
            raise GchipError(f"two files for shank {k}: {found[k].name} and {p.name}")
        with p.open("rb") as f:
            if f.read(8) != HDF5_MAGIC:
                raise GchipError(f"{p.name} is not an NWB (HDF5) file")
        found[k] = p
    if sorted(found) != list(range(len(found))):
        raise GchipError(f"shank NWBs must be sh0 to sh{len(found) - 1} with none missing; got "
                         + ", ".join(f"sh{k}" for k in sorted(found)))
    return [(k, found[k]) for k in sorted(found)]


def extra_inputs(paths: list, recording: Path) -> list:
    """Files to send along with a recording (folders: every file in them). Original names kept."""
    files = []
    for p in map(Path, paths):
        if p.is_dir():
            files += [q for q in sorted(p.rglob("*")) if q.is_file() and not os_metadata(q.name)]
        elif p.is_file():
            files.append(p)
        else:
            raise GchipError(f"{p} not found")
    names = {}
    for q in files:
        if q.resolve() == Path(recording).resolve() or q.suffix.lower() in (".rec", ".nwb"):
            raise GchipError(f"{q.name}: a recording or NWB file is not an extra file")
        if q.name in names:
            raise GchipError(f"two extra files are both called {q.name}")
        names[q.name] = q
    return files


def make_plans(items: list, session: dict, session_path: Path, regs: dict, dest, repo: Path) -> list:
    """Plan a batch in recording order; runs count up across the batch. Writes nothing."""
    keyed = []
    for src, opts in items:
        if not src.is_file():
            raise GchipError(f"{src} is not a file")
        keyed.append((find_start(src, opts.get("start"))[0], src, opts))
    keyed.sort(key=lambda k: k[0])
    plans = []
    for _, src, opts in keyed:
        p = plan_one(src, session, session_path, regs, dest, repo,
                     pending=[parse_name(q["name"]) for q in plans], **opts)
        plans.append(p)
    return plans


def confirm_code(plans: list, session: dict, dest_label) -> str:
    """Six characters that change whenever anything in the shown plan changes."""
    payload = {"session": session, "dest": dest_label,
               "files": [[str(p["src"].resolve()), p["src"].stat().st_size, p["rel_dir"], p["name"],
                          sorted(p["sidecars"]), (p["new_pattern"] or {}).get("description"),
                          [[n, str(f.resolve()), f.stat().st_size] for _, f, n in p.get("shanks", [])],
                          [[str(f.resolve()), f.stat().st_size] for f in p.get("extras", [])]]
                         for p in plans]}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:6]


def format_plan(plans: list, session: dict, dest_label, code: str) -> str:
    lines = [f"Session folder  {plans[0]['rel_dir']}/" if plans else "Nothing to upload.",
             f"  on            {dest_label or '(no destination given: run numbers assumed)'}",
             f"  people {', '.join(session['people'])} · animal {session['animal']} · device "
             f"{session['device']} · system {session['system']}",
             f"  reference     {session['reference']}",
             f"  software      {session['software']}", ""]
    for p in plans:
        side = ", ".join(p["sidecars"]) or "none"
        lines.append(f"  {p['src'].name}  ({size_text(p['src'].stat().st_size)}, start from "
                     f"{p['start_source']}, sidecars: {side})")
        if p.get("shanks"):
            lines.append("    the recording itself stays here (its SHA-256 goes in the .meta.json); "
                         "its shank NWBs (gaps filled) go up:")
            lines += [f"    {f.name}  ({size_text(f.stat().st_size)})\n      -> {n}" for _, f, n in p["shanks"]]
        else:
            lines.append(f"    -> {p['name']}")
        if p.get("extras"):
            lines.append(f"    with {len(p['extras'])} file(s), names kept, in {p['stem']}{FILES_DIR}/:")
            lines += [f"      {f.parent.name}/{f.name}  ({size_text(f.stat().st_size)})" for f in p["extras"]]
        if p["new_pattern"]:
            lines.append(f"       new stimulation pattern {p['new_pattern']['id']}: "
                         f"\"{p['new_pattern']['description']}\" (added to registry/stim_patterns.csv)")
    if plans:
        lines += ["", f"Confirm code: {code}   (pass --confirm {code} to ingest only after the person "
                  "says yes to this list)"]
    return "\n".join(lines)


def nwb_convert(src: Path, plan: dict, session: dict, regs: dict, repo: Path,
                resume: bool = False, original_name: str = None) -> tuple:
    """Write a lossless NWB copy of src to the local NWB folder and prove the original can be
    rebuilt from it byte for byte. Returns (nwb path, original size/sha1/sha256)."""
    py = config_value("nwb_python", None) or str(Path.home() / "kicad_work/gchip_nwb_venv/bin/python")
    tmpdir = Path(config_value("nwb_tmp", None) or Path.home() / "kicad_work/nwb_tmp")
    tmpdir.mkdir(parents=True, exist_ok=True)
    out = tmpdir / plan["name"]
    tool = str(Path(__file__).resolve().parent / "nwb.py")
    if resume and out.exists():  # --resume: the NWB made before the interruption, if it still rebuilds
        v = subprocess.run([py, "-I", tool, "verify", str(out)], capture_output=True, text=True)
        if v.returncode == 0:
            e = json.loads(v.stdout)["expected"]
            if e.get("name") == (original_name or src.name) and e.get("size") == src.stat().st_size:
                return out, {"size": e["size"], "sha1": e["sha1"], "sha256": e["sha256"]}
    for old in (out, out.with_name(out.stem + ".partial.nwb")):
        if old.exists():
            old.unlink()
    arow = regs["animals"].get(session["animal"]) or {}
    notes = arow.get("notes", "")
    loc = re.search(r"location:\s*([^;]+)", notes)
    meta = dict(session, session=plan["session"], animal_notes=notes, species=arow.get("species", ""),
                sex=arow.get("sex") or "", dob=arow.get("dob") or "",
                surgery_date=arow.get("surgery_date") or "",
                location=loc.group(1).strip() if loc else "unknown")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(meta, f)
    try:
        r = subprocess.run([py, "-I", tool, "convert", str(src), str(out), "--name", plan["stem"],
                            "--session", f.name] + (["--original-name", original_name] if original_name else []),
                           capture_output=True, text=True)
    finally:
        os.unlink(f.name)
    if r.returncode:
        raise GchipError(f"NWB conversion of {src.name} failed; nothing uploaded:\n{r.stderr.strip()[-1500:]}")
    info = json.loads(r.stdout[r.stdout.index("{"):])
    v = subprocess.run([py, "-I", tool, "verify", str(out), "--sha1", info["sha1"]],
                       capture_output=True, text=True)
    if v.returncode:
        out.unlink()
        raise GchipError(f"{plan['name']}: the original could not be rebuilt from the NWB "
                         "byte for byte; nothing uploaded, tell a person")
    return out, info


def put_session(session: dict, dest, rel_dir: str) -> None:
    sess_text = json.dumps(session, indent=2, sort_keys=True) + "\n"
    on_dest = dest.read_text(f"{rel_dir}/{SESSION_FILE}")
    if on_dest is None:
        dest.put_text(sess_text, f"{rel_dir}/{SESSION_FILE}")
    elif json.loads(on_dest) != session:
        raise GchipError(f"{rel_dir}/{SESSION_FILE} on the destination differs from yours; "
                         "a person must decide which is right")


def put_extras(plan: dict, dest, resume: bool) -> list:
    out = []
    for q in plan.get("extras", []):
        sha = sha256_file(q)
        if dest.put_file(q, f"{plan['rel_dir']}/{plan['stem']}{FILES_DIR}/{q.name}", adopt=resume) != sha:
            raise GchipError(f"{q.name}: copy does not match the original (SHA-256); tell a person")
        out.append({"name": q.name, "folder": q.parent.name, "bytes": q.stat().st_size, "sha256": sha})
    return out


def ingest_shanks(plan: dict, session: dict, dest, repo: Path, by: str, resume: bool = False) -> list:
    """Shank NWBs (gaps filled) in place of the recording: each copied and checked, then one
    .meta.json for the recording and one catalog row per shank. The recording is only read."""
    src, rel_dir, stem = plan["src"], plan["rel_dir"], plan["stem"]
    rec_sha, rec_sha1 = file_hashes(src)
    shas = {r["sha256"] for r in catalog_rows(repo)}
    put_session(session, dest, rel_dir)
    shanks = []
    for k, f, name in plan["shanks"]:
        sha = sha256_file(f)
        if sha in shas:
            raise GchipError(f"{f.name} is already uploaded (same content)")
        if dest.put_file(f, f"{rel_dir}/{name}", adopt=resume) != sha:
            raise GchipError(f"{name}: copy does not match the original (SHA-256); tell a person")
        shanks.append({"shank": k, "name": name, "original_name": f.name, "bytes": f.stat().st_size,
                       "sha256": sha})
    for ext, f in plan["sidecars"].items():
        dest.put_file(f, f"{rel_dir}/{stem}{ext}")
    files = put_extras(plan, dest, resume)
    now = dt.datetime.now().replace(microsecond=0)
    meta = {
        "schema": META_SCHEMA, "name": stem, "session": plan["session"],
        "start": plan["start"].isoformat(), "start_source": plan["start_source"],
        "animal": session["animal"], "device": session["device"], "system": plan["system"],
        "stim": plan["stim"], "experiments": plan["experiments"], "run": plan["run"],
        "format": "nwb-shanks",
        "note": ("one NWB per shank made from the recording; gaps (lost packets) are filled, so the "
                 "recording cannot be rebuilt from these files. Where the gaps were: the files in "
                 f"{stem}{FILES_DIR}/ (conversion list, DIO)."),
        "shanks": shanks,
        "files": files,
        "original": {"name": src.name, "bytes": src.stat().st_size, "sha256": rec_sha, "sha1": rec_sha1,
                     "stored": "no: kept on the recording computer"},
        "original_name": src.name,
        "sidecars": sorted(f"{stem}{e}" for e in plan["sidecars"]),
        "uploaded_at": now.isoformat(), "uploaded_by": by, "tool_version": TOOL_VERSION,
    }
    dest.put_text(json.dumps(meta, indent=2) + "\n", f"{rel_dir}/{stem}.meta.json")
    rows = []
    for sh in shanks:
        row = {"name": sh["name"], "session": plan["session"], "start": plan["start"].isoformat(),
               "animal": session["animal"], "device": session["device"], "stim": plan["stim"],
               "experiments": "+".join(plan["experiments"]), "system": plan["system"],
               "run": plan["run"], "ext": f".sh{sh['shank']}.nwb", "bytes": sh["bytes"],
               "sha256": sh["sha256"], "original_name": src.name, "path": f"{rel_dir}/{sh['name']}",
               "uploaded_at": meta["uploaded_at"], "uploaded_by": by, "tool_version": TOOL_VERSION}
        append_csv(repo / "catalog" / "catalog.csv", CATALOG_FIELDS, row)
        rows.append(row)
    return rows


def ingest_one(plan: dict, session: dict, dest, repo: Path, by: str, move: bool = False,
               nwb: bool = False, regs: dict = None, resume: bool = False) -> dict:
    src = plan["src"]
    rel_dir = plan["rel_dir"]
    staged_at = (Path(os.path.relpath(src.resolve(), dest.root.resolve())).as_posix()
                 if isinstance(dest, LocalDest) and dest.staged(src) else None)
    original = None
    if nwb:
        tmp_nwb, info = nwb_convert(src, plan, session, regs or load_registries(repo), repo, resume)
        original = {"name": src.name, "bytes": info["size"], "sha1": info["sha1"],
                    "sha256": info["sha256"], "staged_at": staged_at,
                    "rebuilt_from_nwb": "byte for byte, SHA-1 and SHA-256 equal"}
        sha, sha1, size = sha256_file(tmp_nwb), None, tmp_nwb.stat().st_size
        dup = info["sha256"]
    else:
        size = src.stat().st_size
        sha, sha1 = file_hashes(src)
        dup = sha
    for row in catalog_rows(repo):
        if row["sha256"] == dup:
            raise GchipError(f"{src.name} has the same content as {row['name']}, already uploaded")

    put_session(session, dest, rel_dir)

    if nwb:
        got = dest.put_file(tmp_nwb, f"{rel_dir}/{plan['name']}", adopt=resume)
        if got == sha:
            tmp_nwb.unlink()
    elif move:
        dest.move_file(src, f"{rel_dir}/{plan['name']}", size)
        got = sha  # a rename on one volume leaves the bytes as they were read above
    else:
        got = dest.put_file(src, f"{rel_dir}/{plan['name']}", adopt=resume)
    if got != sha:
        raise GchipError(f"{plan['name']}: copy does not match the original (SHA-256); "
                         "the original was not touched, tell a person")
    for ext, p in plan["sidecars"].items():
        dest.put_file(p, f"{rel_dir}/{plan['stem']}{ext}")
    files = put_extras(plan, dest, resume)

    now = dt.datetime.now().replace(microsecond=0)
    meta = {
        "schema": META_SCHEMA,
        "name": plan["name"],
        "session": plan["session"],
        "start": plan["start"].isoformat(),
        "start_source": plan["start_source"],
        "animal": session["animal"],
        "device": session["device"],
        "system": plan["system"],
        "stim": plan["stim"],
        "experiments": plan["experiments"],
        "run": plan["run"],
        "bytes": size,
        "sha256": sha,
        "sha1": sha1,
        "original_name": src.name,
        "staged_at": staged_at,
        "format": "nwb" if nwb else src.suffix.lower().lstrip("."),
        "original": original,
        "sidecars": sorted(f"{plan['stem']}{e}" for e in plan["sidecars"]),
        "files": files,
        "uploaded_at": now.isoformat(),
        "uploaded_by": by,
        "tool_version": TOOL_VERSION,
    }
    dest.put_text(json.dumps(meta, indent=2) + "\n", f"{rel_dir}/{plan['stem']}.meta.json")

    row = {"name": plan["name"], "session": plan["session"], "start": plan["start"].isoformat(),
           "animal": session["animal"], "device": session["device"], "stim": plan["stim"],
           "experiments": "+".join(plan["experiments"]), "system": plan["system"],
           "run": plan["run"], "ext": plan["ext"], "bytes": meta["bytes"], "sha256": sha,
           "original_name": src.name, "path": f"{rel_dir}/{plan['name']}",
           "uploaded_at": meta["uploaded_at"], "uploaded_by": by, "tool_version": TOOL_VERSION}
    append_csv(repo / "catalog" / "catalog.csv", CATALOG_FIELDS, row)
    return row


def ingest(files: list, session_path: Path, dest_spec: str, by: str = None, repo: Path = REPO,
           dry_run: bool = False, confirm: str = None, per_file: dict = None, move: bool = False,
           nwb: bool = False, upload_dir: str = None, shank_nwbs: list = None,
           extras: list = None, **opts) -> list:
    """dry_run: return the plans (each with its batch's 'confirm' code) and write nothing.
    Otherwise upload, but only with the confirm code of the plan the person agreed to.
    upload_dir: the person's own folder on the destination (<upload_dir>/<animal>/<session>/);
    without it the session goes to the shared raw/<YYYY>/<session>/."""
    upload_dir = upload_dir_name(upload_dir)
    regs = load_registries(repo)
    session_path = Path(session_path)
    session = load_session(session_path)
    errs = validate_session(session, regs)
    if errs:
        raise GchipError("\n".join(errs))
    by = (by or "").strip() or session["people"][0]
    dest = open_dest(dest_spec) if dest_spec else None
    if not dry_run and dest is None:
        raise GchipError("--dest: where the data goes (a mounted folder or an rclone remote:path)")
    if move and nwb:
        raise GchipError("--nwb writes a new file; it cannot be combined with --move (the staged "
                         "original stays until a person decides to delete it)")
    if move and not isinstance(dest, LocalDest):
        raise GchipError("--move works only for a mounted destination folder")
    if isinstance(dest, LocalDest):
        dest.protected |= set(upload_roots(catalog_rows(repo), upload_dir))
    if move:
        outside = [f for f in files if not dest.staged(Path(f))]
        if outside:
            raise GchipError("--move is only for copies already staged on the destination "
                             f"(outside raw/ and upload folders); not: {', '.join(Path(f).name for f in outside)}")
    srcs = [Path(f) for f in files]
    if (shank_nwbs or extras) and len(srcs) != 1:
        raise GchipError("--shank-nwb and --extra go with one recording at a time")
    if shank_nwbs and (nwb or move):
        raise GchipError("--shank-nwb uploads the shank NWBs in place of the recording; "
                         "not with --nwb or --move")
    if extras and move:
        raise GchipError("--extra cannot be combined with --move")
    if len(srcs) > 1 and (opts.get("start") or opts.get("run")):
        raise GchipError("--start and --run apply to one file at a time (use --for FILE start=...)")
    per_file = per_file or {}
    stray = set(per_file) - {s.name for s in srcs}
    if stray:
        raise GchipError(f"--for names files that are not in this upload: {', '.join(sorted(stray))}")
    def run_opts(s):
        o, pf = dict(opts), per_file.get(s.name, {})
        if "stim_pattern" in pf:
            o["nostim"] = o["stim_unk"] = False
        if pf.get("nostim"):
            o["stim_pattern"], o["stim_unk"] = None, False
        if pf.get("stim_unk"):
            o["stim_pattern"], o["nostim"] = None, False
        o.update(pf)
        return o
    items = [(s, dict(run_opts(s), nwb=nwb, upload_dir=upload_dir, shank_nwbs=shank_nwbs, extras=extras))
             for s in srcs]
    plans = make_plans(items, session, session_path, regs, dest, repo)
    code = confirm_code(plans, session, (dest.label + (" [move]" if move else "") + (" [nwb]" if nwb else "")
                                         + (" [shank-nwb]" if shank_nwbs else ""))
                        if dest else None)
    for p in plans:
        p["confirm"] = code
    if dry_run:
        return plans
    if not confirm:
        raise GchipError("no --confirm code. Run the upload interview first (AGENTS.md): ask the "
                         "questions, run `gchip.py name` with the same files and options, show the "
                         "list to the person, and pass --confirm <code> only after they say yes")
    if confirm.strip().lower() != code:
        raise GchipError(f"the plan is not the one that was shown (its code is now {code}); "
                         "run `gchip.py name` again and show the new list to the person")
    for p in plans:
        if p["new_pattern"]:
            np = p["new_pattern"]
            register_pattern(repo, regs, np["path"], np["description"], dry_run=False)
    if shank_nwbs:
        return ingest_shanks(plans[0], session, dest, repo, by, resume=bool(opts.get("resume")))
    return [ingest_one(p, session, dest, repo, by, move=move, nwb=nwb, regs=regs,
                       resume=bool(opts.get("resume"))) for p in plans]

def rewrite_catalog_row(repo: Path, old_name: str, new_row: dict) -> None:
    """Replace one catalog row (written to a temporary file, then renamed over the catalog)."""
    path = repo / "catalog" / "catalog.csv"
    rows = catalog_rows(repo)
    if sum(r["name"] == old_name for r in rows) != 1:
        raise GchipError(f"{old_name} is not in the catalog exactly once; tell a person")
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CATALOG_FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(new_row if r["name"] == old_name else r for r in rows)
    os.replace(tmp, path)


def to_nwb(paths: list, dest_spec: str, by: str = None, repo: Path = REPO, dry_run: bool = False,
           confirm: str = None, resume: bool = False) -> list:
    """Replace originals already in raw/ with lossless NWB copies (a person said yes).
    Per file: convert, rebuild the original from the NWB byte for byte (its SHA-256 must equal
    the catalog's), copy the NWB into the session folder, move the original out of raw/ to where
    it was staged (meta staged_at) or to incoming/<upload date>_raw_originals/, then update the
    .meta.json and the catalog row. Nothing is deleted or overwritten."""
    dest = open_dest(dest_spec) if dest_spec else None
    if not isinstance(dest, LocalDest):
        raise GchipError("to-nwb works only for a mounted destination folder")
    regs = load_registries(repo)
    rows = {r["path"]: r for r in catalog_rows(repo)}
    plans = []
    for given in paths:
        g = Path(given)
        rel = Path(os.path.relpath(g, dest.root)).as_posix() if g.is_absolute() else str(given).strip("/")
        row = rows.get(rel)
        if row is None:
            raise GchipError(f"{rel} is not in catalog/catalog.csv")
        if row["ext"] not in (".rec", ".dat"):
            raise GchipError(f"{rel}: only Trodes .rec and Lab Tools .dat are converted")
        rel_dir, fname = rel.rsplit("/", 1)
        stem = fname[: -len(row["ext"])]
        meta = json.loads(dest.read_text(f"{rel_dir}/{stem}.meta.json") or "null")
        sess_text = dest.read_text(f"{rel_dir}/{SESSION_FILE}")
        if not meta or sess_text is None:
            raise GchipError(f"{rel}: .meta.json or {SESSION_FILE} missing; run check first")
        session = json.loads(sess_text)
        errs = validate_session(session, regs)
        if errs:
            raise GchipError("\n".join(errs))
        stash = meta.get("staged_at") or f"incoming/{row['uploaded_at'][:10]}_raw_originals/{row['original_name']}"
        if not stash.startswith("incoming/") or ".." in stash.split("/"):
            raise GchipError(f"{rel}: original would go to {stash}, outside incoming/; tell a person")
        raw_abs, stash_abs = dest.root / rel, dest.root / stash
        if raw_abs.exists() and stash_abs.exists():
            raise GchipError(f"{stash} already exists; nothing overwritten, tell a person")
        if not raw_abs.exists() and not (resume and stash_abs.exists()):
            raise GchipError(f"{rel} is not on the destination")
        name = stem + ".nwb"
        if name in dest.list(rel_dir) and not resume:
            raise GchipError(f"{rel_dir}/{name} already exists; nothing overwritten (--resume?)")
        plans.append({"rel": rel, "rel_dir": rel_dir, "name": name, "stem": stem,
                      "session": rel_dir.rsplit("/", 1)[1], "session_obj": session, "row": row,
                      "meta": meta, "stash": stash})
    code = hashlib.sha256(json.dumps([[p["rel"], p["row"]["sha256"], p["name"], p["stash"]]
                                      for p in plans] + [dest.label]).encode()).hexdigest()[:6]
    for p in plans:
        p["confirm"] = code
    if dry_run:
        return plans
    if not confirm or confirm.strip().lower() != code:
        raise GchipError(f"run `gchip.py to-nwb` without --confirm, show the list to the person, and "
                         f"pass --confirm <code> only after they say yes (the code is now {code})")
    by = (by or "").strip() or config_value("by", None) or "unk"
    done = []
    for p in plans:
        row, rel_dir = p["row"], p["rel_dir"]
        raw_abs, stash_abs = dest.root / p["rel"], dest.root / p["stash"]
        src = raw_abs if raw_abs.exists() else stash_abs
        tmp_nwb, info = nwb_convert(src, p, p["session_obj"], regs, repo, resume, row["original_name"])
        if info["sha256"] != row["sha256"] or info["size"] != int(row["bytes"]):
            raise GchipError(f"{p['rel']} does not match its catalog SHA-256; nothing changed, tell a person")
        sha, size = sha256_file(tmp_nwb), tmp_nwb.stat().st_size
        if dest.put_file(tmp_nwb, f"{rel_dir}/{p['name']}", adopt=resume) != sha:
            raise GchipError(f"{p['name']}: copy on the destination differs; the original was not moved")
        if raw_abs.exists():
            stash_abs.parent.mkdir(parents=True, exist_ok=True)
            os.rename(raw_abs, stash_abs)
            if stash_abs.stat().st_size != int(row["bytes"]):
                raise GchipError(f"{p['stash']}: size changed during the move; tell a person")
        now = dt.datetime.now().replace(microsecond=0).isoformat()
        meta = dict(p["meta"], name=p["name"], bytes=size, sha256=sha, sha1=None, format="nwb",
                    tool_version=TOOL_VERSION, converted_at=now, converted_by=by)
        meta["original"] = {"name": row["original_name"], "bytes": info["size"], "sha1": info["sha1"],
                            "sha256": info["sha256"], "staged_at": p["stash"],
                            "rebuilt_from_nwb": "byte for byte, SHA-1 and SHA-256 equal",
                            "was_in_raw_as": p["rel"],
                            "raw_upload": {k: p["meta"].get(k) for k in
                                           ("uploaded_at", "uploaded_by", "tool_version", "sha1")}}
        meta_rel = f"{rel_dir}/{p['stem']}.meta.json"
        new_rel = meta_rel + ".new"
        if (dest.root / new_rel).exists():
            (dest.root / new_rel).unlink()
        dest.put_text(json.dumps(meta, indent=2) + "\n", new_rel)
        os.replace(dest.root / new_rel, dest.root / meta_rel)
        new_row = dict(row, name=p["name"], ext=".nwb", bytes=size, sha256=sha,
                       path=f"{rel_dir}/{p['name']}", uploaded_at=now, uploaded_by=by,
                       tool_version=TOOL_VERSION)
        rewrite_catalog_row(repo, row["name"], new_row)
        tmp_nwb.unlink()
        done.append(dict(new_row, moved_original_to=p["stash"], original_sha1=info["sha1"]))
    return done


def parse_for(pairs) -> dict:
    """--for FILE SETTING (repeatable) -> {file name: options for that run}."""
    out = {}
    for fname, setting in pairs or []:
        o = out.setdefault(Path(fname).name, {})
        key, _, val = setting.partition("=")
        if key == "nostim" and not val:
            o["nostim"] = True
        elif key == "stim" and val:
            o["stim_pattern"] = val
        elif key == "stim-unk" and not val:
            o["stim_unk"] = True
        elif key == "sys" and val:
            o["system"] = val
        elif key == "desc" and val:
            o["stim_desc"] = val
        elif key == "exp" and val:
            o["experiments"] = val.split("+")
        elif key == "start" and val:
            o["start"] = val
        elif key == "run" and val.isdigit():
            o["run"] = int(val)
        else:
            raise GchipError(f"--for {fname} {setting}: use nostim, stim=PATTERN.csv, stim-unk, "
                             "desc=TEXT, exp=a+b, sys=SYSTEM, start=YYYYMMDD-HHMMSS or run=N")
    return out


# --------------------------------------------------------------------------- upload interview
# The one list of questions every upload asks. `upload` (people), `ask` (agents) and the
# Claude /upload skill all use it. Answers go into the session file, so they reach the server.

QUESTIONS = [
    {"id": "people", "flag": "--people HW,XR", "kind": "list", "required": True,
     "ask": "Who ran the session? Initials; the first person is responsible for the upload."},
    {"id": "animal", "flag": "--animal ID", "kind": "choice", "registry": "animals", "required": True,
     "ask": "Which animal? 'none' for bench or simulated data. No animal ID (old recordings): "
            "give the chip ID here and as the device.",
     "new": "a new animal: its ID is its chip name (for example b3-1); ask for species and, if known, "
            "sex (m/f/unk), dob and surgery_date (YYYY-MM-DD), then gchip.py add animal ID "
            "--set species=... [--set sex=... --set dob=... --set surgery_date=...]"},
    {"id": "device", "flag": "--device ID", "kind": "choice", "registry": "devices", "required": True,
     "ask": "Which chip/probe assembly?",
     "new": "a new device: ask for its ID, chip and probe, then "
            "gchip.py add device ID --set chip=... --set probe=..."},
    {"id": "system", "flag": "--system ID", "kind": "choice", "registry": "systems", "required": True,
     "ask": "What recorded it?"},
    {"id": "stimulation", "flag": "--nostim | --stim-pattern FILE.csv [--stim-desc TEXT]",
     "kind": "stim", "required": True,
     "ask": "Was stimulation delivered? No / yes, the same pattern in every run / it differs by run. "
            "For a pattern: the CSV that was sent, and one line on what it does if it is new."},
    {"id": "experiments", "flag": "--experiments a+b", "kind": "multi", "registry": "experiments",
     "required": True,
     "ask": "What else was going on (saline, a signal generator, a resistor load, ...)? "
            "All that apply, or none."},
    {"id": "per_run", "flag": "--for FILE nostim|stim=P.csv|exp=a+b (on name and ingest)",
     "kind": "text", "required": True, "when": "more than one file",
     "ask": "Was any run different from the rest (stimulation off, saline added, ...)? Which, and how?"},
    {"id": "gain", "flag": "--gain N", "kind": "int", "required": True,
     "when": "the files do not give it",
     "ask": "Which chip gain was set? A whole number from 1; uV per count = 0.4166 / gain."},
    {"id": "reference", "flag": "--reference TEXT", "kind": "text", "required": True,
     "ask": "How were reference and ground wired?"},
    {"id": "software", "flag": "--software TEXT", "kind": "text", "required": True,
     "ask": "Which Lab Tools commit or Trodes version recorded it?"},
    {"id": "notes", "flag": "--notes TEXT", "kind": "text", "required": False,
     "ask": "Anything unusual: signal generator settings, anaesthesia, firmware, something that "
            "happened during a run?"},
]


def registry_choices(regs: dict, reg: str) -> list:
    out = []
    for rid, row in regs[reg].items():
        info = " · ".join(v for k, v in row.items() if k != next(iter(row)) and v)
        out.append({"id": rid, "about": info})
    return out


def interview(files: list, regs: dict, by: str = None) -> dict:
    """The questions for these recordings, with choices and what the files already answer."""
    facts = [detect(Path(f)) for f in files]
    systems = {f["system"] for f in facts}
    patterns = [f["stim_pattern"] for f in facts]
    qs = []
    for q in QUESTIONS:
        if q.get("when") == "more than one file" and len(facts) < 2:
            continue
        if q["id"] == "gain" and all(f.get("gain") for f in facts):
            continue  # the files give it (Lab Tools .info.json): kept as it is
        q = dict(q)
        if q.get("registry"):
            q["choices"] = registry_choices(regs, q["registry"])
        if q["id"] == "people" and by:
            q["suggested"], q["because"] = by, "config.local.json"
        if q["id"] == "system" and len(systems) == 1 and None not in systems:
            q["suggested"] = systems.pop()
            q["because"] = facts[0]["system_source"]
        if q["id"] == "stimulation" and any(patterns):
            used = sorted({p for p in patterns if p})
            q["suggested"] = used[0] if len(used) == 1 and all(patterns) else "differs by run"
            q["because"] = ("Lab Tools noted pattern " + ", ".join(used) + " for "
                            + ("every run" if all(patterns) else "some runs")
                            + "; confirm it was actually sent")
        qs.append(q)
    return {"facts": facts, "questions": qs}


def format_interview(iv: dict) -> str:
    facts = iv["facts"]
    lines = [f"Upload interview for {len(facts)} recording(s). What the files already say:"]
    for f in facts:
        bits = [f"start {f['start']:%Y-%m-%d %H:%M:%S} ({f['start_source']})" if f["start"]
                else "NO START TIME: ask, then pass --for FILE start=YYYYMMDD-HHMMSS"]
        if f["system"]:
            bits.append(f"system {f['system']} ({f['system_source']})")
        if f["gain"]:
            bits.append(f"gain L{f['gain']['left']} R{f['gain']['right']}")
        if f["stim_pattern"]:
            bits.append(f"pattern noted: {Path(f['stim_pattern']).name}")
        lines.append(f"  {f['name']}  {size_text(f['bytes'])}: " + ", ".join(bits))
    lines += ["", "Ask the person every question below (AGENTS.md: never guess; confirm suggestions):"]
    for i, q in enumerate(iv["questions"], 1):
        req = "" if q["required"] else " (optional)"
        lines.append(f"{i:2d}. {q['id']}{req}: {q['ask']}   [{q['flag']}]")
        if q.get("choices"):
            lines.append("      choices: " + "; ".join(
                f"{c['id']}" + (f" ({c['about']})" if c["about"] else "") for c in q["choices"]))
        if q.get("new"):
            lines.append(f"      {q['new']}")
        if q.get("suggested"):
            lines.append(f"      suggested: {q['suggested']}  ({q['because']})")
    lines += ["", "Then: gchip.py session FILES... <answers>  ->  gchip.py name FILES... --session S  "
              "->  show the list and ask 'Upload these?'  ->  gchip.py ingest ... --confirm CODE  "
              "->  gchip.py check --dest DEST  ->  commit and push catalog/ registry/ stim_patterns/"]
    return "\n".join(lines)


def format_found(found: list) -> str:
    if not found:
        return "No recordings (.rec .dat .pkt .bin .spikes) found."
    lines, day = [], object()
    for f in found:
        d = f["start"].date() if f["start"] else None
        if d != day:
            day = d
            n = sum(1 for g in found if (g["start"].date() if g["start"] else None) == d)
            lines.append(f"{d or 'No start time'}  ({n} recording(s))")
        status = f"already uploaded as {f['uploaded_as']}" if f["uploaded_as"] else "not uploaded"
        when = f"{f['start']:%H:%M:%S}" if f["start"] else "--:--:--"
        lines.append(f"  {when}  {f['name']}  {size_text(f['bytes'])}  "
                     f"system {f['system'] or '?'}  {status}")
    return "\n".join(lines)


def _pick_numbers(text: str, n: int) -> list:
    picked = set()
    for part in text.replace(" ", "").split(","):
        if not part:
            continue
        a, _, b = part.partition("-")
        if not a.isdigit() or (b and not b.isdigit()):
            raise ValueError(part)
        lo, hi = int(a), int(b or a)
        if not 1 <= lo <= hi <= n:
            raise ValueError(part)
        picked.update(range(lo, hi + 1))
    if not picked:
        raise ValueError(text)
    return sorted(picked)


def make_prompts(repo: Path, regs: dict, inp=input, out=print):
    """ask, yes and choose for an interview at a terminal (upload or NWB conversion)."""
    def ask(prompt, default=None, allow_empty=False):
        while True:
            hint = f" [{default}]" if default else ""
            ans = inp(f"{prompt}{hint}: ").strip()
            if not ans and default is not None:
                return default
            if ans or allow_empty:
                return ans
            out("  (an answer is needed; type ? to stop and ask someone)")

    def yes(prompt, default=False):
        ans = inp(f"{prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
        return default if not ans else ans.startswith("y")

    def choose(q, default=None, multi=False):
        reg = q["registry"]
        opts = registry_choices(regs, reg)
        out(q["ask"])
        for i, c in enumerate(opts, 1):
            out(f"  {i}. {c['id']}" + (f"  ({c['about']})" if c["about"] else ""))
        while True:
            ans = ask("Number(s) or ID(s)" if multi else "Number or ID", default)
            picked = []
            for part in ans.replace("+", ",").split(","):
                part = part.strip()
                if part.isdigit() and 1 <= int(part) <= len(opts):
                    picked.append(opts[int(part) - 1]["id"])
                elif part in regs[reg] or (q["id"] == "animal" and part in regs["devices"]):
                    picked.append(part)  # a chip ID may stand in for an animal with no ID
                elif part and q["id"] in ("animal", "device") and not multi:
                    if yes(f"{part} is new. Add it to registry/{reg}.csv?"):
                        kind = q["id"]
                        cols = ["species"] if kind == "animal" else ["chip", "probe"]
                        vals = {c: ask(f"  {kind} {part}: {c}") for c in cols}
                        if kind == "animal":
                            for c, hint in (("sex", "m/f/unk"), ("dob", "YYYY-MM-DD"),
                                            ("surgery_date", "YYYY-MM-DD")):
                                vals[c] = ask(f"  animal {part}: {c} ({hint}; Enter if not known yet)",
                                              "", allow_empty=True)
                        vals["notes"] = ask(f"  {kind} {part}: notes", "", allow_empty=True)
                        try:
                            add_registry_row(repo, kind, part, vals)
                        except GchipError as e:
                            out(f"  {e}")
                            break
                        regs.update(load_registries(repo))
                        picked.append(part)
                    else:
                        break
                elif part:
                    out(f"  {part!r} is not on the list. New experiment or system codes come from "
                        "Howard or Xiaorong (gchip.py add).")
                    picked = []
                    break
            if picked and (multi or len(picked) == 1):
                return picked if multi else picked[0]

    return ask, yes, choose


def session_interview(files: list, found: list, repo: Path, regs: dict, ask, yes, choose,
                      out=print) -> dict:
    """Ask the session questions about these recordings and write the session file next to
    them. Returns {"session", "path", "per_file", "stim_pattern", "stim_desc", "nostim"},
    or None when the person keeps an existing session file's other answers."""
    iv = interview(files, regs, config_value("by", None))
    q = {x["id"]: x for x in iv["questions"]}
    last = _read_json(repo / "last_answers.local.json")

    people = ask(QUESTIONS[0]["ask"] + " (comma-separated)", ",".join(last.get("people", [])) or
                 q["people"].get("suggested")).replace(" ", "").split(",")
    animal = choose(q["animal"])
    device = choose(q["device"], last.get("device"))
    system = choose(q["system"], q["system"].get("suggested"))
    out(q["stimulation"]["ask"])
    if q["stimulation"].get("suggested"):
        out(f"  (the files say: {q['stimulation']['because']})")
    stim_kind = ask("1 no stimulation · 2 same pattern every run · 3 differs by run", "1")
    per_file, stim_pattern, stim_desc, nostim = {}, None, None, False

    def pattern_answer(default):
        p = ask("  Pattern CSV that was sent", default)
        pid = pattern_id(Path(p).expanduser()) if Path(p).expanduser().is_file() else None
        if pid is None:
            raise GchipError(f"{p} not found")
        desc = regs["stim_patterns"].get(pid, {}).get("description") or \
            ask(f"  Pattern {pid} is new. One line on what it does")
        return str(Path(p).expanduser().resolve()), desc

    suggested_pattern = next((f["stim_pattern"] for f in found if f["stim_pattern"]), None)
    if stim_kind == "2":
        stim_pattern, stim_desc = pattern_answer(suggested_pattern)
    elif stim_kind == "3":
        nostim = True
        for f in found:
            if yes(f"  {f['name']}: stimulation in this run?", bool(f["stim_pattern"])):
                pth, desc = pattern_answer(f["stim_pattern"] or suggested_pattern)
                per_file[f["name"]] = {"stim_pattern": pth, "stim_desc": desc}
    else:
        nostim = True
    experiments = choose(q["experiments"], "none", multi=True)
    if len(found) > 1 and yes("Was anything else different in some runs (saline added, ...)?"):
        for f in found:
            if yes(f"  {f['name']}: different from the rest?"):
                per_file.setdefault(f["name"], {})["experiments"] = choose(
                    q["experiments"], "+".join(experiments), multi=True)
    gain = None
    if "gain" in q:
        while True:
            g = ask(q["gain"]["ask"], str(last["gain"]) if last.get("gain") else None)
            if g.isdigit() and int(g) >= 1:
                gain = int(g)
                break
            out("  a whole number from 1, e.g. 1 or 2")
    reference = ask(q["reference"]["ask"], last.get("reference"))
    software = ask(q["software"]["ask"], last.get("software"))
    notes = ask(q["notes"]["ask"] + " (Enter to skip)", "", allow_empty=True)

    session = build_session(files, regs, people, animal, device, system, experiments, reference,
                            software, stim_pattern=stim_pattern, stim_desc=stim_desc,
                            nostim=nostim and not stim_pattern, notes=notes, gain=gain)
    spath = default_session_path(files, session)
    if spath.exists() and json.loads(spath.read_text(encoding="utf-8")) != session:
        if not yes(f"{spath.name} already has other answers. Replace it?"):
            out("Stopped; the answers were not saved.")
            return None
    write_session(session, spath, replace=True)
    (repo / "last_answers.local.json").write_text(json.dumps(
        {"people": people, "device": device, "reference": reference, "software": software,
         "gain": gain},
        indent=2), encoding="utf-8")
    return {"session": session, "path": spath, "per_file": per_file, "stim_pattern": stim_pattern,
            "stim_desc": stim_desc, "nostim": nostim, "people": people}


def upload_wizard(paths: list, repo: Path = REPO, dest_spec: str = None, inp=input, out=print,
                  git: bool = True, upload_dir: str = None) -> list:
    """The interview for people at a terminal: the same questions, then the list, then a yes."""
    regs = load_registries(repo)

    ask, yes, choose = make_prompts(repo, regs, inp, out)

    out("G-chip upload: a few questions, then the new names to check, then the upload.\n")
    if git:
        r = subprocess.run(["git", "pull", "--ff-only"], cwd=repo, capture_output=True, text=True)
        if r.returncode:
            out(f"git pull failed: {(r.stderr or r.stdout).strip()}\nThe catalog may be out of date; "
                "fix this (or ask Howard) before uploading.")
            return []
    if not paths:
        paths = [ask("Folder or files with the recordings")]
    found = [f for f in find_recordings(paths, repo) if not f["uploaded_as"]]
    if not found:
        out("Nothing new to upload here.")
        return []
    days = sorted({f["start"].date() if f["start"] else dt.date.min for f in found})
    if len(days) > 1:
        out("Recordings by day (upload one session at a time):")
        for i, d in enumerate(days, 1):
            n = sum(1 for f in found if (f["start"].date() if f["start"] else dt.date.min) == d)
            out(f"  {i}. {d if d != dt.date.min else 'no start time'}  ({n})")
        while True:
            try:
                day = days[_pick_numbers(ask("Which day? number"), len(days))[0] - 1]
                break
            except ValueError:
                out("  type one of the numbers")
        found = [f for f in found if (f["start"].date() if f["start"] else dt.date.min) == day]
    for i, f in enumerate(found, 1):
        when = f"{f['start']:%H:%M:%S}" if f["start"] else "no start time"
        out(f"  {i}. {when}  {f['name']}  {size_text(f['bytes'])}  system {f['system'] or '?'}")
    if not yes(f"Upload all {len(found)} of these as one session?", True):
        while True:
            try:
                found = [found[i - 1] for i in _pick_numbers(ask("Which numbers (e.g. 1,3-4)"),
                                                             len(found))]
                break
            except ValueError:
                out("  type numbers from the list")
    if any(f["start"] is None for f in found):
        out("A file has no start time in its name or notes. Ask who recorded it; upload it later "
            "with gchip.py name/ingest --start.")
        return []
    files = [Path(f["file"]) for f in found]
    a = session_interview(files, found, repo, regs, ask, yes, choose, out)
    if a is None:
        out("Stopped; nothing uploaded.")
        return []
    session, spath, per_file = a["session"], a["path"], a["per_file"]
    stim_pattern, stim_desc, nostim, people = a["stim_pattern"], a["stim_desc"], a["nostim"], a["people"]
    dest_spec = dest_spec or config_value("dest", None) or ask("Where does it go (mounted server "
                                                               "folder or rclone remote:path)")
    opts = {"nostim": nostim and not stim_pattern, "stim_pattern": stim_pattern,
            "stim_desc": stim_desc}
    plans = ingest(files, spath, dest_spec, people[0], repo=repo, dry_run=True,
                   per_file=per_file, upload_dir=upload_dir, **opts)
    out("\n" + format_plan(plans, session, dest_spec, plans[0]["confirm"]) + "\n")
    if not yes(f"Upload these {len(plans)} recording(s) with these names?"):
        out(f"Stopped; nothing uploaded. Your answers are saved in {spath}.")
        return []
    rows = ingest(files, spath, dest_spec, people[0], repo=repo, confirm=plans[0]["confirm"],
                  per_file=per_file, upload_dir=upload_dir, **opts)
    for r in rows:
        out(f"uploaded {r['original_name']} -> {r['path']}  sha256 {r['sha256'][:12]}…")
    problems = check(repo, dest_spec, upload_dir)
    out(f"check: {len(problems)} problem(s)" + "".join(f"\n  {p}" for p in problems))
    msg = f"data: {session_folder(session)} r{rows[0]['run']:02d}-r{rows[-1]['run']:02d} ({people[0]})"
    if git and yes("Commit and push the catalog to GitHub now?", True):
        for cmd in (["git", "add", "catalog", "registry", "stim_patterns"],
                    ["git", "commit", "-m", msg], ["git", "push"]):
            r = subprocess.run(cmd, cwd=repo, capture_output=True, text=True)
            if r.returncode:
                out(f"{' '.join(cmd)} failed: {(r.stderr or r.stdout).strip()}\n"
                    "Ask an agent or Howard to commit catalog/ registry/ stim_patterns/.")
                break
        else:
            out("Catalog pushed.")
    return rows


UPLOAD_DIR_HELP = ("your own folder directly under --dest; sessions go to <it>/<animal>/<session>/ "
                   "(default: config.local.json upload_dir; none: the shared raw/<YYYY>/<session>/)")

SKILL_NOTE = "Installed by `gchip.py install-skill`."


def install_skill(target_root: Path = None, repo: Path = REPO) -> Path:
    """Copy the upload skill into ~/.claude/skills so every Claude session on this computer has it."""
    src = repo / ".claude" / "skills" / "gchip-upload" / "SKILL.md"
    head, sep, body = src.read_text(encoding="utf-8").partition("\n---\n")
    if not sep:
        raise GchipError(f"{src} has no front matter")
    note = (f"\n{SKILL_NOTE} The repository is at `{repo}`: run `cd \"{repo}\"` first. "
            "Run `python3 tools/gchip.py install-skill` there again after `git pull` to update this "
            "copy; delete this folder to remove it.\n")
    dest = (target_root or Path.home() / ".claude" / "skills") / "gchip-upload" / "SKILL.md"
    if dest.exists() and SKILL_NOTE not in dest.read_text(encoding="utf-8"):
        raise GchipError(f"{dest} exists and was not installed by this tool; nothing changed")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(head + sep + note + body, encoding="utf-8")
    return dest


# --------------------------------------------------------------------------- check

def check(repo: Path = REPO, dest_spec: str = None, upload_dir: str = None) -> list:
    regs = load_registries(repo)
    errors = check_registries(repo, regs)
    rows = catalog_rows(repo)
    names, shas = set(), set()
    for i, row in enumerate(rows, start=2):
        where = f"catalog.csv line {i}"
        errs = validate_name(row["name"], regs)
        errors += [f"{where}: {e}" for e in errs]
        if errs:
            continue
        f = parse_name(row["name"])
        for k in ("animal", "device", "stim", "system", "ext"):
            if row[k] != f[k]:
                errors.append(f"{where}: column {k} does not match the name")
        if row["experiments"] != "+".join(f["experiments"]) or int(row["run"]) != f["run"]:
            errors.append(f"{where}: experiments or run does not match the name")
        if not is_data_ext(row["ext"]):
            errors.append(f"{where}: only recordings go in the catalog, not sidecars")
        if row["name"] in names:
            errors.append(f"{where}: {row['name']} listed twice")
        if row["sha256"] in shas:
            errors.append(f"{where}: same content as an earlier row")
        names.add(row["name"])
        shas.add(row["sha256"])
    if dest_spec:
        errors += check_dest(open_dest(dest_spec), regs, rows, upload_dir_name(upload_dir))
    return errors


def _check_session_file(rel: str, name: str, m, regs: dict, errors: list, present: set) -> None:
    if name == SESSION_FILE:
        return
    errs = validate_name(name, regs)
    errors += [f"{rel}: {e}" for e in errs]
    if not errs and is_data_ext(parse_name(name)["ext"]):
        present.add(rel)
        if m and (parse_name(name)["animal"], parse_name(name)["device"]) != (m["animal"], m["device"]):
            errors.append(f"{rel}: animal or device differs from its session folder")


def check_dest(dest, regs: dict, rows: list, upload_dir: str = None) -> list:
    """raw/<YYYY>/<session>/ and every upload folder <person's folder>/<animal>/<session>/."""
    errors = []
    present = set()
    by_dir = {}
    files_dirs = set()
    for top in ["raw"] + upload_roots(rows, upload_dir):
        shared = top == "raw"
        for rel in dest.walk(top):
            parts = rel.split("/")
            if len(parts) == 5 and parts[3].endswith(FILES_DIR):
                files_dirs.add(("/".join(parts[:3]), parts[3][: -len(FILES_DIR)]))
                continue
            if len(parts) != 4 or (shared and not re.match(r"^\d{4}$", parts[1])):
                errors.append(f"{rel}: raw files go in raw/<YYYY>/<session>/" if shared else
                              f"{rel}: files go in {top}/<animal>/<session>/")
                continue
            _, level, sess, name = parts
            m = SESSION_RE.match(sess)
            if not m or (shared and not m["date"].startswith(level)):
                errors.append(f"{rel}: session folder name does not follow NAMING.md")
            elif not shared and m["animal"] != level:
                errors.append(f"{rel}: session folder is not in its animal's folder ({m['animal']}/)")
            by_dir.setdefault(f"{top}/{level}/{sess}", set()).add(name)
            _check_session_file(rel, name, m, regs, errors, present)
    for d, stem in sorted(files_dirs):
        if not NAME_RE.match(stem + ".nwb"):
            errors.append(f"{d}/{stem}{FILES_DIR}/: not named after a recording")
        elif f"{stem}.meta.json" not in by_dir.get(d, set()):
            errors.append(f"{d}/{stem}{FILES_DIR}/: {stem}.meta.json is missing")
    for d, files in by_dir.items():
        if SESSION_FILE not in files:
            errors.append(f"{d}: {SESSION_FILE} is missing")
        for n in files:
            m = NAME_RE.match(n)
            if m and is_data_ext(m["ext"]) and f"{n[: -len(m['ext'])]}.meta.json" not in files:
                errors.append(f"{d}/{n}: .meta.json is missing")
    listed = {r["path"] for r in rows}
    for rel in sorted(present - listed):
        errors.append(f"{rel}: on the destination but not in catalog/catalog.csv")
    for rel in sorted(listed - present):
        errors.append(f"{rel}: in catalog/catalog.csv but not on the destination")
    for rel in dest.walk("derived"):
        parts = rel.split("/")
        if len(parts) < 6 or not SESSION_RE.match(parts[2]) or not DERIVED_RE.match(parts[4]):
            errors.append(f"{rel}: derived files go in derived/<YYYY>/<session>/<stem>/<step>_<commit>/")
        elif DERIVED_RE.match(parts[4])["step"] not in regs["steps"]:
            errors.append(f"{rel}: step is not in registry/steps.csv")
    return errors


# --------------------------------------------------------------------------- command line

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_stim(p):
        p.add_argument("--stim-pattern", help="pattern CSV that was sent (every run, unless --for)")
        p.add_argument("--stim-desc", help="one-line description when the pattern is new")
        p.add_argument("--nostim", action="store_true", help="no stimulation (every run, unless --for)")
        p.add_argument("--stim-unk", action="store_true",
                       help="old recordings only: stimulation was never written down (a person confirms)")

    def add_common(p):
        p.add_argument("files", nargs="+", help="recording files as written by Trodes or Lab Tools")
        p.add_argument("--session", required=True, help="the session file for these recordings")
        p.add_argument("--dest", help="mounted folder or rclone remote:path (default: config.local.json)")
        add_stim(p)
        p.add_argument("--exp", help="experiment codes for every run, joined with + (overrides the session)")
        p.add_argument("--for", dest="per_file", nargs=2, action="append", metavar=("FILE", "SETTING"),
                       help="one run differs: nostim | stim=P.csv | stim-unk | desc=TEXT | exp=a+b | "
                            "sys=SYSTEM | start=YYYYMMDD-HHMMSS | run=N (repeatable)")
        p.add_argument("--move", action="store_true",
                       help="the files are copies already staged on the destination (e.g. incoming/): "
                            "rename them into raw/ instead of copying")
        p.add_argument("--resume", action="store_true",
                       help="finish an upload that stopped half way: a file in the session folder that "
                            "is not in the catalog is kept only if byte-identical; nothing overwritten")
        p.add_argument("--nwb", action="store_true",
                       help="store a lossless NWB copy (.nwb) instead of the original; the original "
                            "must be rebuildable from it byte for byte or nothing is uploaded")
        p.add_argument("--upload-dir", help=UPLOAD_DIR_HELP)
        p.add_argument("--shank-nwb", nargs="+", metavar="NWB",
                       help="upload these per-shank NWBs (...sh0.nwb, sh1, ...: every shank, gaps filled) "
                            "in place of the recording, which stays here; one recording at a time")
        p.add_argument("--extra", nargs="+", metavar="FILE_OR_FOLDER",
                       help="files that go with the recording (DIO folder, bad channels, conversion "
                            "list, experiment log), stored with their names in <name>.files/")
        p.add_argument("--start", help="start time YYYYMMDD-HHMMSS, one file, only when the file lacks it")
        p.add_argument("--run", type=int, help="run number, one file, only when a person says so")

    p_up = sub.add_parser("upload", help="for people: ask the questions, show the names, upload")
    p_up.add_argument("paths", nargs="*", help="folder or files with the recordings")
    p_up.add_argument("--dest", help="mounted folder or rclone remote:path (default: config.local.json)")
    p_up.add_argument("--upload-dir", help=UPLOAD_DIR_HELP)
    p_fi = sub.add_parser("find", help="recordings in a folder, by day, with what the files say")
    p_fi.add_argument("paths", nargs="+")
    p_fi.add_argument("--json", action="store_true")
    p_as = sub.add_parser("ask", help="the questions to ask the person about these recordings")
    p_as.add_argument("files", nargs="+")
    p_as.add_argument("--json", action="store_true")
    p_se = sub.add_parser("session", help="write the person's answers to a session file")
    p_se.add_argument("files", nargs="+")
    p_se.add_argument("--people", required=True, help="initials, comma-separated; first is responsible")
    for f in ("animal", "device", "system", "experiments", "reference", "software"):
        p_se.add_argument(f"--{f}", required=True)
    p_se.add_argument("--gain", type=int, help="chip gain, a whole number from 1 (uV/count = 0.4166 / gain); "
                      "leave out when the files give it (Lab Tools)")
    p_se.add_argument("--firmware", default="")
    p_se.add_argument("--notes", default="")
    add_stim(p_se)
    p_se.add_argument("--out", help="where to write it (default: <recordings folder>/<session>.session.json)")
    p_se.add_argument("--replace", action="store_true", help="only when the person says the new answers are right")
    add_common(sub.add_parser("name", help="show the names and the confirm code; changes nothing"))
    p_in = sub.add_parser("ingest", help="copy, verify, name and catalog; needs the confirm code")
    add_common(p_in)
    p_in.add_argument("--confirm", help="the code `name` printed, after the person said yes")
    p_in.add_argument("--by", help="initials of the person responsible (default: first in people)")
    p_tn = sub.add_parser("to-nwb", help="replace originals already in raw/ with lossless NWB "
                          "(a person said yes); the original moves to incoming/, nothing is deleted")
    p_tn.add_argument("paths", nargs="+", help="raw/... paths as listed in the catalog")
    p_tn.add_argument("--dest", help="mounted destination folder (default: config.local.json)")
    p_tn.add_argument("--confirm", help="the code a run without --confirm printed, after the person said yes")
    p_tn.add_argument("--resume", action="store_true", help="finish a conversion that stopped half way")
    p_tn.add_argument("--by", help="initials of the person responsible")
    p_ck = sub.add_parser("check", help="check registries and catalog (and the destination tree)")
    p_ck.add_argument("--dest", help="also check this destination tree")
    p_ck.add_argument("--upload-dir", help="also check this upload folder (default: config.local.json)")
    p_ad = sub.add_parser("add", help="add an animal, device, experiment, system or step a person named")
    p_ad.add_argument("kind", choices=sorted(ADDABLE))
    p_ad.add_argument("id")
    p_ad.add_argument("--set", action="append", default=[], metavar="COLUMN=VALUE")
    sub.add_parser("install-skill", help="give every Claude session on this computer the upload interview")
    p_pa = sub.add_parser("parse", help="split a name into fields")
    p_pa.add_argument("name")
    sub.add_parser("template", help="print a blank session file")
    a = ap.parse_args(argv)

    def dumps(x):
        return json.dumps(x, indent=2, default=str)

    try:
        if a.cmd == "template":
            print(dumps(session_template()))
        elif a.cmd == "parse":
            print(dumps(parse_name(a.name)))
        elif a.cmd == "check":
            errors = check(REPO, config_value("dest", a.dest) if a.dest else None,
                           config_value("upload_dir", a.upload_dir))
            for e in errors:
                print("ERROR", e)
            print(f"{len(errors)} problem(s)")
            return 1 if errors else 0
        elif a.cmd == "to-nwb":
            dest = config_value("dest", a.dest)
            if not a.confirm:
                plans = to_nwb(a.paths, dest, dry_run=True, resume=a.resume)
                for p in plans:
                    print(f"{p['rel']}\n  -> {p['rel_dir']}/{p['name']}\n  original -> {p['stash']}")
                print(f"confirm code: {plans[0]['confirm'] if plans else ''}")
            else:
                for r in to_nwb(a.paths, dest, config_value("by", a.by), confirm=a.confirm, resume=a.resume):
                    print(f"stored {r['path']} ({size_text(int(r['bytes']))}); original rebuilt, SHA-1 "
                          f"{r['original_sha1']}; original moved to {r['moved_original_to']}")
        elif a.cmd == "install-skill":
            print(f"installed {install_skill()}; Claude now runs the upload interview when asked to upload")
        elif a.cmd == "upload":
            upload_wizard(a.paths, REPO, a.dest, upload_dir=config_value("upload_dir", a.upload_dir))
        elif a.cmd == "find":
            found = find_recordings(a.paths)
            print(dumps(found) if a.json else format_found(found))
        elif a.cmd == "ask":
            iv = interview(a.files, load_registries(), config_value("by", None))
            print(dumps(iv) if a.json else format_interview(iv))
        elif a.cmd == "session":
            regs = load_registries()
            s = build_session(a.files, regs, a.people.split(","), a.animal, a.device, a.system,
                              a.experiments.split("+"), a.reference, a.software,
                              stim_pattern=a.stim_pattern, stim_desc=a.stim_desc, nostim=a.nostim,
                              firmware=a.firmware, notes=a.notes, stim_unk=a.stim_unk, gain=a.gain)
            path = write_session(s, Path(a.out) if a.out else default_session_path(a.files, s), a.replace)
            print(f"session file: {path}")
        elif a.cmd == "add":
            vals = {}
            for kv in a.set:
                k, eq, v = kv.partition("=")
                if not eq:
                    raise GchipError(f"--set {kv}: use COLUMN=VALUE")
                vals[k.strip()] = v
            row = add_registry_row(REPO, a.kind, a.id, vals)
            print(f"added to registry/{ADDABLE[a.kind]}.csv: {row}")
        else:
            opts = {"stim_pattern": a.stim_pattern, "stim_desc": a.stim_desc, "nostim": a.nostim,
                    "stim_unk": a.stim_unk,
                    "experiments": a.exp.split("+") if a.exp else None, "start": a.start, "run": a.run,
                    "resume": a.resume, "shank_nwbs": a.shank_nwb, "extras": a.extra}
            dest = config_value("dest", a.dest)
            updir = config_value("upload_dir", a.upload_dir)
            per_file = parse_for(a.per_file)
            if a.cmd == "name":
                plans = ingest(a.files, a.session, dest, dry_run=True, per_file=per_file,
                               move=a.move, nwb=a.nwb, upload_dir=updir, **opts)
                print(format_plan(plans, load_session(Path(a.session)),
                                  (dest + "  (move from staging)") if a.move else
                                  (dest + "  (as lossless NWB)") if a.nwb else dest,
                                  plans[0]["confirm"] if plans else ""))
            else:
                rows = ingest(a.files, a.session, dest, config_value("by", a.by), confirm=a.confirm,
                              per_file=per_file, move=a.move, nwb=a.nwb, upload_dir=updir, **opts)
                for r in rows:
                    print(f"uploaded {r['original_name']} -> {r['path']}  sha256 {r['sha256']}")
                print("Next: gchip.py check --dest ..., then commit and push catalog/ registry/ stim_patterns/")
    except GchipError as e:
        print(f"STOP: {e}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("\nStopped; nothing more was uploaded.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
