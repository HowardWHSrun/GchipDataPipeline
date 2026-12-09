# G-chip Data Pipeline

How the lab records, names, uploads and processes G-chip recordings, written so that people and AI agents all do it the same way.

- **AI agents:** read [AGENTS.md](AGENTS.md) first. Its rules are binding.
- **Names:** [NAMING.md](NAMING.md). Every recording is named by `tools/gchip.py`, never by hand.
- **Steps:** [PIPELINE.md](PIPELINE.md), from planning a session to shared results.

## Where things live

| What | Where |
|---|---|
| Raw recordings and computed results | the lab server (`raw/`, `derived/`), with a second copy; **never in this repository** |
| Code, rules, registries, stimulation patterns, the catalog of every recording | this repository |
| Figures and reports for others | the shared Drive or Box folder |

## Quick start

```bash
git clone https://github.com/HowardWHSrun/GchipDataPipeline.git
cd GchipDataPipeline
python3 tools/gchip.py template > session.json        # fill this in before recording
# record with Trodes or Lab Tools, then:
python3 tools/gchip.py name   RECORDING --session session.json --dest DEST   # shows the new name
python3 tools/gchip.py ingest RECORDING --session session.json --dest DEST --by INITIALS
python3 tools/gchip.py check --dest DEST
```

`DEST` is a mounted server folder or an rclone `remote:path`. Copy `config.local.example.json` to `config.local.json` to set it once (that file is never committed).

Python 3.9 or newer, standard library only. Tests: `python3 -m unittest discover -s tests -v`.

## Layout

```text
AGENTS.md  CLAUDE.md      rules for AI agents (CLAUDE.md points to AGENTS.md)
NAMING.md  PIPELINE.md    the naming scheme and the steps
tools/gchip.py            name, upload, check
registry/*.csv            the only allowed animals, devices, experiments, systems, steps, stimulation patterns
stim_patterns/            every stimulation pattern ever sent, named by its content hash
catalog/catalog.csv       one row per uploaded recording
templates/                a blank session.json
```

This repository is public. Never commit recordings, results, server addresses, passwords or share links.
