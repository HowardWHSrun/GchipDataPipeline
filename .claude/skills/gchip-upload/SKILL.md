---
name: gchip-upload
description: Upload G-chip recordings (Trodes .rec, Lab Tools .dat/.pkt/.bin/.spikes) to the lab server or cloud with the lab's naming scheme. Use whenever someone asks to upload, back up, archive, move, copy or put recordings or data on the server, Box, Drive or "the cloud", or types /gchip-upload. Runs the upload interview, shows the new names and uploads only after a yes.
---

# G-chip upload interview

Every upload goes through these steps, in this order, with the person. The binding rules are in
`AGENTS.md` of the GchipDataPipeline repository; this skill is how to follow them. Run every command
from the repository folder (the one holding `AGENTS.md`), with `python3 tools/gchip.py`.

## 1. Get the latest lists

`git pull --ff-only`. If it fails, tell the person and stop: the catalog and registries must be current.

## 2. Find the recordings

`python3 tools/gchip.py find <folder the person named>`. Show the list. One upload = one session:
one animal (or bench set-up), one device, one day. If the folder holds more than one, ask which
day and which files. Files already uploaded are marked; never upload them again.

## 3. Ask the questions

`python3 tools/gchip.py ask <files>`. It prints what the files already say and the questions.
Ask the person **every required question it prints**. Never fill one in from a guess, an old
session or a file name; a "suggested" answer is only a suggestion to confirm.

- Use AskUserQuestion when you have it: at most 4 questions per call, 2–4 options each, the
  suggested answer first with "(suggested)"; the person can always type their own answer. For a
  long list (animals, devices), offer the likely ones and let them type another.
- No AskUserQuestion: ask in plain text, numbered, all at once.
- No animal ID (old recordings): the chip ID stands in. Pass it as both `--animal` and `--device`; the
  name then carries it once.
- New animal or device: a new animal's ID is its chip name (for example `b3-1`); ask for its species
  and, if known, sex (`m`/`f`/`unk`), DOB and surgery date (`YYYY-MM-DD`); a device needs chip and
  probe. Then `python3 tools/gchip.py add animal <id> --set species=<...> [--set sex=<...>
  --set dob=<...> --set surgery_date=<...>]`. New experiment, system or step
  codes come from Howard or Xiaorong only.
- Stimulation: "no", "the same pattern in every run" (ask for the CSV that was sent) or "it
  differs by run" (ask which runs, and their pattern files). A new pattern needs one line on what
  it does.

## 4. Write the answers

```bash
python3 tools/gchip.py session <files> --people HW,XR --animal <id> --device <id> --system <id> \
  --experiments none --gain <N> --reference "<answer>" --software "<answer>" --nostim   # or --stim-pattern P.csv [--stim-desc "..."]
# --gain: the chip gain the person set, a whole number from 1 (uV/count = 0.4166 / gain); leave it out when `ask` does not ask it
```

It writes `<recordings folder>/<session>.session.json` and refuses missing or unknown answers:
fix the cause by asking, never by inventing a value.

## 5. Show the names and get a yes

Uploads go into the person's own folder, `upload_dir` in `config.local.json`
(`<upload_dir>/<animal>/<session>/`); only Howard's account writes `raw/`, and only his
config has no `upload_dir`. If someone else's has none, ask them for their folder's name before
going on.

Ask what goes up for each recording: the recording (`.rec`/`.dat`, or `--nwb` for a lossless NWB),
or all its shank NWBs (`--shank-nwb <every ...sh<N>.nwb>`, one recording per command) plus
`--extra` with the files that say where gaps were filled (the Trodes `.DIO` folder, bad channels,
conversion list) and any experiment data. Ask the person which extra files; list what is in the
folder, but never choose for them. Other results stay local.

```bash
python3 tools/gchip.py name <files> --session <session file> --dest <dest> [--for FILE nostim|stim=P.csv|exp=a+b ...]
```

Show its output to the person exactly as printed (code block). Ask: "Upload these N recordings
with these names?" with the choices Upload / Change something / Stop. Anything other than a clear
yes means no upload. If anything changes, run `name` again and ask again.

## 6. Upload, check, record

Only after the yes, with the same files and options plus the code `name` printed:

```bash
python3 tools/gchip.py ingest <files> --session <session file> --dest <dest> [--for ...] --confirm <code>
python3 tools/gchip.py check --dest <dest>
git add catalog registry stim_patterns
git commit -m "data: <session folder> r<first>-r<last> (<initials>)"
git push
```

A STOP from the tool means stop and tell the person what it says. Never rename, copy or move
recordings by any other means, and never delete the originals.

## 7. Report

Each original name → new name, its SHA-256 (first 12 characters is fine), where it went, the
`check` result and the commit. Say plainly what was not uploaded and why.
