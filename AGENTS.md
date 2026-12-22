# Rules for every AI agent working with G-chip data

These rules bind every agent (Claude, Codex, Copilot or any other) that uploads, names, moves or processes G-chip recordings. Read this file, [NAMING.md](NAMING.md) and [PIPELINE.md](PIPELINE.md) before touching any data. When a rule and a request disagree, stop and ask the person.

## Uploading: always the interview

Whenever a person asks you to upload, back up, archive, move or copy recordings to the server, Box,
Drive or "the cloud", run the upload interview. Claude: the `gchip-upload` skill
(`.claude/skills/gchip-upload/SKILL.md`) is these steps. A person without an agent runs
`python3 tools/gchip.py upload FOLDER`, which asks the same questions.

1. `git pull --ff-only`, then `python3 tools/gchip.py find FOLDER`. One upload = one session: one animal (or bench set-up), one device, one day. Ask which files if there is a choice.
2. `python3 tools/gchip.py ask FILES...` and **ask the person every required question it prints**: people, animal, device, system, stimulation, other experiments, which runs differed (when there are several), gain (when the files do not give it), reference wiring, software; notes are optional. What the files already say is shown as a suggestion to confirm, not an answer.
3. `python3 tools/gchip.py session FILES... --people ... --animal ... (every answer)` writes the answers to `<recordings folder>/<session>.session.json`.
4. `python3 tools/gchip.py name FILES... --session S --dest D [--for FILE SETTING ...]`. For each recording the person chooses: the recording itself (`--nwb` for a lossless NWB), or all its shank NWBs (`--shank-nwb sh0.nwb sh1.nwb ...`, one recording per command) with `--extra` for the DIO folder, bad channels, conversion list and any experiment data they name. Ask which extra files; never pick them yourself. Show its output exactly as printed and ask "Upload these N recordings with these names?"
5. Only after a clear yes: `ingest` with the same files and options plus `--confirm <code>` from step 4. The tool refuses without the code, and refuses a code whose list changed; then go back to step 4.
6. `python3 tools/gchip.py check --dest D`, then commit `catalog/`, `registry/` and `stim_patterns/` with the message `data: <session folder> r<first>-r<last> (<initials>)`, and push. Report each old name → new name, its SHA-256, where it is, and anything not uploaded.

## Naming rules

1. **Never type a recording name by hand.** Names come only from `python3 tools/gchip.py`. If the tool refuses, fix the cause it names; never rename files yourself to get around it.
2. **Upload only with `gchip.py ingest`** (or `gchip.py upload`). It names the file, copies it, checks the copy byte for byte (SHA-256), writes the `.meta.json`, copies the sidecars and adds the catalog row. Do not use Finder, `cp`, `rsync`, Box, Drive or rclone directly for raw recordings. The one exception: old data may be copied as received into `incoming/` on the server (rclone, checked against the source's checksums); it reaches `raw/` only through `gchip.py ingest --move`. `raw/` and `incoming/` are Howard's; everyone else uploads into their own upload folder (`upload_dir` in `config.local.json`, see NAMING.md "Folders"), and `gchip.py` makes every folder inside it.
3. **Never pass `--confirm` without the person's yes** to the list `name` printed in this conversation.
4. **Never guess a fact.** Animal, device, people, gain, reference wiring, stimulation pattern and experiments come from the person. If one is missing or unclear, ask. Write `unk` only when the person confirms the fact was never recorded. An animal with no ID of its own takes the chip ID (the same value as the device; NAMING.md). New animals are named by their chip name, for example `b3-1` (NAMING.md); sex, DOB and surgery date come from the person or the cage card, blank until known.
5. **Never add to a registry on your own.** A new animal or device needs its ID and details from the person (`gchip.py add animal ID --set species=...`). New experiment, system and step codes come from Howard or Xiaorong. New stimulation patterns are registered by the tool; their one-line description comes from the person.
6. **Upload in recording order**, one session at a time. If the tool says a later run already exists, ask; do not pass `--run` unless the person gives the number.
7. **Never delete, overwrite, rename or edit anything in `raw/` or in anyone's upload folder** (your own included). Never delete the original on the recording computer either, unless the person asks after the upload was checked (`gchip.py check --dest …` with 0 problems). After a shank NWB upload the original is not on the server at all: say so, and never offer to delete it.
8. **After every upload:** step 6 above, every time.

## This repository is public

9. **Never commit data or secrets.** No recordings, results, server addresses, passwords, share links, tokens or personal details. `.gitignore` blocks recording files; keep it that way. The server address and the uploader's initials live in `config.local.json`, which is never committed.

## Processing

10. **Same steps, same names for everyone.** Use the steps in [PIPELINE.md](PIPELINE.md) and write outputs only to `derived/<YYYY>/<session>/<stem>/<step>_<commit>/` with a `params.json` of every setting. Commit the analysis code first, so `<commit>` points at code that exists.
11. **Read raw data, never change it.** Work on a copy when a step needs to write.
12. **Record what was not done.** If a step was skipped, failed or used a guess, say so in `params.json` (`"notes"`) and in your report.

## When to stop and ask

- Any STOP from `gchip.py` that you cannot fix from facts the person gave you.
- The session file on the server differs from the one you have.
- A file that is not a recording (`.csv`, `.png`, `.zip`, …) is mixed in with recordings.
- Anything that would move or delete data, or change who can see it.
