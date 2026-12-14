# G-chip Data Pipeline

How the lab records, names, uploads and processes G-chip recordings, written so that people and AI agents all do it the same way.

- **AI agents:** read [AGENTS.md](AGENTS.md) first. Its rules are binding.
- **Names:** [NAMING.md](NAMING.md). Every recording is named by `tools/gchip.py`, never by hand.
- **Uploading:** always through the upload interview (below).
- **Steps:** [PIPELINE.md](PIPELINE.md), from planning a session to shared results.
- **Sorting and curation:** [analysis/README.md](analysis/README.md), pipeline V1 (proposal) with its graph and accuracy test.

## Where things live

| What | Where |
|---|---|
| Raw recordings and computed results | the lab server (`raw/`, `derived/`), with a second copy; **never in this repository** |
| Code, rules, registries, stimulation patterns, the catalog of every recording | this repository |
| Figures and reports for others | the shared Drive or Box folder |

## Uploading recordings

Record with Trodes or Lab Tools as usual, with any file name. Then upload one of two ways; both ask
the same questions and show the new names before anything is copied.

**Ask an AI agent.** Say "upload today's recordings in ~/LabTools_recordings". Claude runs the
`gchip-upload` skill; other agents follow [AGENTS.md](AGENTS.md). Either way the agent asks who ran
it, which animal and device, the system, stimulation, other experiments, reference wiring and
software, shows the list of new names, and uploads only after you say yes.

**Or run it yourself:**

```bash
git clone https://github.com/HowardWHSrun/GchipDataPipeline.git
cd GchipDataPipeline
python3 tools/gchip.py upload ~/LabTools_recordings
```

Set the server once: copy `config.local.example.json` to `config.local.json` and fill in `dest`
(a mounted server folder or an rclone `remote:path`) and your initials. That file is never committed.

**Make Claude ask on every computer:** `python3 tools/gchip.py install-skill` copies the skill into
`~/.claude/skills/`, so any Claude session on that computer (in any folder) runs the interview when
asked to upload. Run it again after `git pull` to update it.

What the tool refuses: a missing or unknown answer, a guessed start time, the same recording twice,
recordings out of order, and any upload without the confirm code of the list you agreed to.

Python 3.9 or newer, standard library only. Tests: `python3 -m unittest discover -s tests -v`.

## Layout

```text
AGENTS.md  CLAUDE.md      rules for AI agents (CLAUDE.md points to AGENTS.md)
NAMING.md  PIPELINE.md    the naming scheme and the steps
.claude/skills/gchip-upload   the upload interview for Claude
tools/gchip.py            upload (interview), find, ask, session, name, ingest, check, add
registry/*.csv            the only allowed animals, devices, experiments, systems, steps, stimulation patterns
stim_patterns/            every stimulation pattern ever sent, named by its content hash
catalog/catalog.csv       one row per uploaded recording
templates/                a blank session.json
preprocessing/            Xiaorong's conversion, bad-channel screen and sorting code
analysis/                 sorting and curation pipeline V1 (proposal), curation rules, accuracy test
```

This repository is public. Never commit recordings, results, server addresses, passwords or share links.
