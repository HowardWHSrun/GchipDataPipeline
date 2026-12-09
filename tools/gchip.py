#!/usr/bin/env python3
"""Name, upload and check G-chip recordings.

Every person and every AI agent makes recording names with this tool; names are
never typed by hand. Rules: AGENTS.md. Scheme: NAMING.md. Steps: PIPELINE.md.

Standard library only, Python 3.9 or newer.

    python3 tools/gchip.py template                    # print a session.json to fill in
    python3 tools/gchip.py name FILE --session S.json  # show the name, change nothing
    python3 tools/gchip.py ingest FILE... --session S.json --dest DEST --by INITIALS
    python3 tools/gchip.py check [--dest DEST]         # check registries, catalog, server tree
    python3 tools/gchip.py parse NAME                  # split a name into its fields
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
from pathlib import Path

TOOL_VERSION = "1.0.0"
REPO = Path(__file__).resolve().parent.parent

CODE = r"[a-z0-9]+(?:-[a-z0-9]+)*"
CODE_RE = re.compile(rf"^{CODE}$")
NAME_RE = re.compile(
    rf"^(?P<start>\d{{8}}-\d{{6}})"
    rf"_(?P<animal>{CODE})"
    rf"_(?P<device>{CODE})"
    rf"_(?P<stim>nostim|stim-p[0-9a-f]{{6}})"
    rf"_(?P<exp>{CODE}(?:\+{CODE})*)"
    rf"_(?P<system>{CODE})"
    rf"_r(?P<run>\d{{2}})"
    rf"(?P<ext>(?:\.[a-z0-9]+)+)$"
)
SESSION_RE = re.compile(rf"^(?P<date>\d{{8}})_(?P<animal>{CODE})_(?P<device>{CODE})$")
DERIVED_RE = re.compile(rf"^(?P<step>{CODE})_(?P<commit>[0-9a-f]{{7}})$")
PATTERN_ID_RE = re.compile(r"^p[0-9a-f]{6}$")
TS_IN_NAME = re.compile(r"(20\d{6})[_-]?(\d{6})")

RAW_EXTS = (".rec", ".dat", ".pkt", ".bin", ".spikes")
SIDECAR_EXTS = (".meta.json", ".info.json", ".events.json", ".stim.csv", ".stdout.txt")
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
    for pid, row in regs["stim_patterns"].items():
        f = repo / row["file"]
        if not f.is_file():
            errors.append(f"registry/stim_patterns.csv: {pid}: file {row['file']} is missing")
            continue
        sha = sha256_file(f)
        if sha != row["sha256"] or pid != "p" + sha[:6]:
            errors.append(f"registry/stim_patterns.csv: {pid}: file content does not match its id")
    return errors


def append_csv(path: Path, fields: list, row: dict) -> None:
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        if new:
            w.writeheader()
        w.writerow(row)


# --------------------------------------------------------------------------- names

def build_name(start: dt.datetime, animal: str, device: str, stim: str,
               experiments: list, system: str, run: int, ext: str) -> str:
    exp = "+".join(sorted(set(experiments)))
    return f"{start:%Y%m%d-%H%M%S}_{animal}_{device}_{stim}_{exp}_{system}_r{run:02d}{ext}"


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
        if f[field] not in regs[reg]:
            errors.append(f"{name}: {field} {f[field]!r} is not in registry/{reg}.csv")
    errors += experiment_errors(f["experiments"], regs, name)
    if "+".join(f["experiments"]) != "+".join(sorted(set(f["experiments"]))):
        errors.append(f"{name}: experiment codes must be sorted and not repeated")
    if f["stim"] != "nostim" and f["stim"][5:] not in regs["stim_patterns"]:
        errors.append(f"{name}: stimulation pattern {f['stim']} is not in registry/stim_patterns.csv")
    if f["run"] < 1:
        errors.append(f"{name}: run numbers start at r01")
    if f["ext"] not in RAW_EXTS + SIDECAR_EXTS:
        errors.append(f"{name}: extension {f['ext']} is not a recording or sidecar extension")
    return errors


def experiment_errors(codes: list, regs: dict, where: str) -> list:
    errors = []
    if not codes:
        errors.append(f"{where}: experiments is empty; use ['none'] when nothing else was done")
    for c in codes:
        if c not in regs["experiments"]:
            errors.append(f"{where}: experiment {c!r} is not in registry/experiments.csv")
    if "none" in codes and len(codes) > 1:
        errors.append(f"{where}: 'none' cannot be combined with other experiment codes")
    return errors


# --------------------------------------------------------------------------- session.json

def session_template() -> dict:
    return {
        "schema": SESSION_SCHEMA,
        "date": "YYYY-MM-DD",
        "people": ["initials of everyone running the session"],
        "animal": "animal ID from registry/animals.csv, or none",
        "device": "chip/probe ID from registry/devices.csv",
        "system": "trodes | labtools-sg | labtools-fpga | labtools-sim",
        "experiments": ["codes from registry/experiments.csv, or none"],
        "reference": "how reference and ground were wired",
        "gain": {"left": None, "right": None},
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
        if s[field] not in regs[reg]:
            errors.append(f"session.json: {field} {s[field]!r} is not in registry/{reg}.csv")
    if not isinstance(s["experiments"], list):
        errors.append("session.json: experiments must be a list of codes")
    else:
        errors += experiment_errors(s["experiments"], regs, "session.json")
    for field in ("reference", "software"):
        if not isinstance(s[field], str) or not s[field].strip():
            errors.append(f"session.json: {field} must say what was used (ask if unknown)")
    stim = s["stimulation"]
    if stim is not None:
        if not isinstance(stim, dict):
            errors.append("session.json: stimulation must be null or an object")
        else:
            for k in ("pattern_file", "description"):
                if not str(stim.get(k, "")).strip():
                    errors.append(f"session.json: stimulation.{k} is missing")
    return errors


def session_folder(s: dict) -> str:
    return f"{dt.date.fromisoformat(s['date']):%Y%m%d}_{s['animal']}_{s['device']}"


# --------------------------------------------------------------------------- source files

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

    def list(self, rel: str) -> list:
        p = self.root / rel
        return sorted(x.name for x in p.iterdir()) if p.is_dir() else []

    def read_text(self, rel: str):
        p = self.root / rel
        return p.read_text(encoding="utf-8") if p.is_file() else None

    def put_file(self, src: Path, rel: str) -> str:
        dest = self.root / rel
        if dest.exists():
            raise GchipError(f"{rel} already exists on the destination; nothing overwritten")
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".partial")
        shutil.copyfile(src, part)
        os.replace(part, dest)
        return sha256_file(dest)

    def put_text(self, text: str, rel: str) -> str:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d) / "f"
            tmp.write_text(text, encoding="utf-8")
            return self.put_file(tmp, rel)

    def walk(self, rel: str) -> list:
        base = self.root / rel
        if not base.is_dir():
            return []
        return sorted(str(p.relative_to(self.root)).replace(os.sep, "/")
                      for p in base.rglob("*") if p.is_file())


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

    def put_file(self, src: Path, rel: str) -> str:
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
             start=None, run=None, dry_run=True) -> dict:
    ext = src.suffix.lower()
    if ext not in RAW_EXTS:
        raise GchipError(f"{src.name}: {ext} is not a recording type ({', '.join(RAW_EXTS)})")
    start_dt, how = find_start(src, start)
    sdate = dt.date.fromisoformat(session["date"])
    if start_dt.date() not in (sdate, sdate + dt.timedelta(days=1)):
        raise GchipError(f"{src.name} started {start_dt:%Y-%m-%d} but session.json says {sdate}")

    stim_cfg = session["stimulation"]
    if nostim and stim_pattern:
        raise GchipError("give --nostim or --stim-pattern, not both")
    if nostim or (not stim_pattern and stim_cfg is None):
        stim = "nostim"
    else:
        if stim_pattern:
            ppath = Path(stim_pattern)
        else:
            ppath = Path(stim_cfg["pattern_file"]).expanduser()
            if not ppath.is_absolute():
                ppath = session_path.parent / ppath
        desc = stim_desc or (stim_cfg or {}).get("description")
        stim = "stim-" + register_pattern(repo, regs, ppath, desc, dry_run)

    exps = sorted(set(experiments if experiments else session["experiments"]))
    errs = experiment_errors(exps, regs, src.name)
    if errs:
        raise GchipError("\n".join(errs))

    sess = session_folder(session)
    rel_dir = f"raw/{sdate:%Y}/{sess}"
    existing = []
    for n in (dest.list(rel_dir) if dest else []):
        m = NAME_RE.match(n)
        if m and m["ext"] in RAW_EXTS:
            existing.append(parse_name(n))
    start_key = f"{start_dt:%Y%m%d-%H%M%S}"
    for e in existing:
        if e["start"] == start_key and e["system"] == session["system"]:
            raise GchipError(f"{src.name} is already uploaded as {e['stem']}{e['ext']}")
    if run is None:
        later = [e for e in existing if e["start"] > start_key]
        if later:
            raise GchipError(f"{src.name} is older than {later[0]['stem']}, already in this session; "
                             "upload in recording order or ask a person for --run")
        run = max((e["run"] for e in existing), default=0) + 1
    name = build_name(start_dt, session["animal"], session["device"], stim, exps,
                      session["system"], int(run), ext)
    errs = validate_name(name, regs) if not dry_run or stim == "nostim" else \
        [e for e in validate_name(name, regs) if "stimulation pattern" not in e]
    if errs:
        raise GchipError("\n".join(errs))
    stem = name[: -len(ext)]
    sidecars = {ext2: p for ext2, p in find_sidecars(src).items()}
    return {"src": src, "name": name, "stem": stem, "ext": ext, "rel_dir": rel_dir,
            "session": sess, "start": start_dt, "start_source": how, "stim": stim,
            "experiments": exps, "run": int(run), "sidecars": sidecars,
            "run_assumed": dest is None}


def ingest_one(plan: dict, session: dict, dest, repo: Path, by: str) -> dict:
    src = plan["src"]
    rel_dir = plan["rel_dir"]
    sha = sha256_file(src)
    for row in catalog_rows(repo):
        if row["sha256"] == sha:
            raise GchipError(f"{src.name} has the same content as {row['name']}, already uploaded")

    sess_text = json.dumps(session, indent=2, sort_keys=True) + "\n"
    on_dest = dest.read_text(f"{rel_dir}/{SESSION_FILE}")
    if on_dest is None:
        dest.put_text(sess_text, f"{rel_dir}/{SESSION_FILE}")
    elif json.loads(on_dest) != session:
        raise GchipError(f"{rel_dir}/{SESSION_FILE} on the destination differs from yours; "
                         "a person must decide which is right")

    got = dest.put_file(src, f"{rel_dir}/{plan['name']}")
    if got != sha:
        raise GchipError(f"{plan['name']}: copy does not match the original (SHA-256); "
                         "the original was not touched, tell a person")
    for ext, p in plan["sidecars"].items():
        dest.put_file(p, f"{rel_dir}/{plan['stem']}{ext}")

    now = dt.datetime.now().replace(microsecond=0)
    meta = {
        "schema": META_SCHEMA,
        "name": plan["name"],
        "session": plan["session"],
        "start": plan["start"].isoformat(),
        "start_source": plan["start_source"],
        "animal": session["animal"],
        "device": session["device"],
        "system": session["system"],
        "stim": plan["stim"],
        "experiments": plan["experiments"],
        "run": plan["run"],
        "bytes": src.stat().st_size,
        "sha256": sha,
        "original_name": src.name,
        "sidecars": sorted(f"{plan['stem']}{e}" for e in plan["sidecars"]),
        "uploaded_at": now.isoformat(),
        "uploaded_by": by,
        "tool_version": TOOL_VERSION,
    }
    dest.put_text(json.dumps(meta, indent=2) + "\n", f"{rel_dir}/{plan['stem']}.meta.json")

    row = {"name": plan["name"], "session": plan["session"], "start": plan["start"].isoformat(),
           "animal": session["animal"], "device": session["device"], "stim": plan["stim"],
           "experiments": "+".join(plan["experiments"]), "system": session["system"],
           "run": plan["run"], "ext": plan["ext"], "bytes": meta["bytes"], "sha256": sha,
           "original_name": src.name, "path": f"{rel_dir}/{plan['name']}",
           "uploaded_at": meta["uploaded_at"], "uploaded_by": by, "tool_version": TOOL_VERSION}
    append_csv(repo / "catalog" / "catalog.csv", CATALOG_FIELDS, row)
    return row


def ingest(files: list, session_path: Path, dest_spec: str, by: str, repo: Path = REPO,
           dry_run: bool = False, **opts) -> list:
    regs = load_registries(repo)
    session_path = Path(session_path)
    session = load_session(session_path)
    errs = validate_session(session, regs)
    if errs:
        raise GchipError("\n".join(errs))
    if not dry_run and not (by and by.strip()):
        raise GchipError("--by: say who is uploading (initials), e.g. --by HW")
    dest = open_dest(dest_spec) if dest_spec else None
    if not dry_run and dest is None:
        raise GchipError("--dest: where the data goes (a mounted folder or an rclone remote:path)")
    srcs = [Path(f) for f in files]
    for s in srcs:
        if not s.is_file():
            raise GchipError(f"{s} is not a file")
    srcs.sort(key=lambda s: find_start(s, opts.get("start"))[0])
    if len(srcs) > 1 and (opts.get("start") or opts.get("run")):
        raise GchipError("--start and --run apply to one file at a time")
    results = []
    for s in srcs:
        plan = plan_one(s, session, session_path, regs, dest, repo, dry_run=dry_run, **opts)
        results.append(plan if dry_run else ingest_one(plan, session, dest, repo, by))
    return results


# --------------------------------------------------------------------------- check

def check(repo: Path = REPO, dest_spec: str = None) -> list:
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
        if row["ext"] not in RAW_EXTS:
            errors.append(f"{where}: only recordings go in the catalog, not sidecars")
        if row["name"] in names:
            errors.append(f"{where}: {row['name']} listed twice")
        if row["sha256"] in shas:
            errors.append(f"{where}: same content as an earlier row")
        names.add(row["name"])
        shas.add(row["sha256"])
    if dest_spec:
        errors += check_dest(open_dest(dest_spec), regs, rows)
    return errors


def check_dest(dest, regs: dict, rows: list) -> list:
    errors = []
    raw_files = dest.walk("raw")
    present = set()
    by_dir = {}
    for rel in raw_files:
        parts = rel.split("/")
        if len(parts) != 4 or not re.match(r"^\d{4}$", parts[1]):
            errors.append(f"{rel}: raw files go in raw/<YYYY>/<session>/")
            continue
        _, year, sess, name = parts
        m = SESSION_RE.match(sess)
        if not m or not m["date"].startswith(year):
            errors.append(f"{rel}: session folder name does not follow NAMING.md")
        by_dir.setdefault(f"raw/{year}/{sess}", set()).add(name)
        if name == SESSION_FILE:
            continue
        errs = validate_name(name, regs)
        errors += [f"{rel}: {e}" for e in errs]
        if not errs and parse_name(name)["ext"] in RAW_EXTS:
            present.add(rel)
            if m and (parse_name(name)["animal"], parse_name(name)["device"]) != (m["animal"], m["device"]):
                errors.append(f"{rel}: animal or device differs from its session folder")
    for d, files in by_dir.items():
        if SESSION_FILE not in files:
            errors.append(f"{d}: {SESSION_FILE} is missing")
        for n in files:
            m = NAME_RE.match(n)
            if m and m["ext"] in RAW_EXTS and f"{n[: -len(m['ext'])]}.meta.json" not in files:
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

    def add_common(p):
        p.add_argument("files", nargs="+", help="recording files as written by Trodes or Lab Tools")
        p.add_argument("--session", required=True, help="the session.json for these recordings")
        p.add_argument("--dest", help="mounted folder or rclone remote:path (default: config.local.json)")
        p.add_argument("--stim-pattern", help="pattern CSV sent for this run (overrides session.json)")
        p.add_argument("--stim-desc", help="one-line description when the pattern is new")
        p.add_argument("--nostim", action="store_true", help="this run had no stimulation")
        p.add_argument("--exp", help="experiment codes for this run, joined with + (overrides session.json)")
        p.add_argument("--start", help="start time YYYYMMDD-HHMMSS, only when the file does not have it")
        p.add_argument("--run", type=int, help="run number, only when a person says so")

    add_common(sub.add_parser("name", help="show the names ingest would use; changes nothing"))
    p_in = sub.add_parser("ingest", help="copy, verify, name and catalog recordings")
    add_common(p_in)
    p_in.add_argument("--by", help="initials of the person responsible for the upload")
    p_ck = sub.add_parser("check", help="check registries and catalog (and the destination tree)")
    p_ck.add_argument("--dest", help="also check this destination tree")
    p_pa = sub.add_parser("parse", help="split a name into fields")
    p_pa.add_argument("name")
    sub.add_parser("template", help="print a session.json to fill in")
    a = ap.parse_args(argv)

    try:
        if a.cmd == "template":
            print(json.dumps(session_template(), indent=2))
        elif a.cmd == "parse":
            print(json.dumps(parse_name(a.name), indent=2))
        elif a.cmd == "check":
            errors = check(REPO, config_value("dest", a.dest) if a.dest else None)
            for e in errors:
                print("ERROR", e)
            print(f"{len(errors)} problem(s)")
            return 1 if errors else 0
        else:
            opts = {"stim_pattern": a.stim_pattern, "stim_desc": a.stim_desc, "nostim": a.nostim,
                    "experiments": a.exp.split("+") if a.exp else None, "start": a.start, "run": a.run}
            dest = config_value("dest", a.dest)
            dry = a.cmd == "name"
            out = ingest(a.files, a.session, dest, config_value("by", getattr(a, "by", None)),
                         dry_run=dry, **opts)
            for r in out:
                if dry:
                    note = " (run number assumed: no --dest)" if r["run_assumed"] else ""
                    print(f"{r['src'].name} -> {r['rel_dir']}/{r['name']}{note}")
                else:
                    print(f"uploaded {r['original_name']} -> {r['path']}  sha256 {r['sha256']}")
    except GchipError as e:
        print(f"STOP: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
