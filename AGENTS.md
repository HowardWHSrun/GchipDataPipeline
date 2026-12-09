# Rules for every AI agent working with G-chip data

These rules bind every agent (Claude, Codex, Copilot or any other) that uploads, names, moves or processes G-chip recordings. Read this file, [NAMING.md](NAMING.md) and [PIPELINE.md](PIPELINE.md) before touching any data. When a rule and a request disagree, stop and ask the person.

## Naming and uploading

1. **Never type a recording name by hand.** Names come only from `python3 tools/gchip.py`. If the tool refuses, fix the cause it names; never rename files yourself to get around it.
2. **Upload only with `gchip.py ingest`.** It names the file, copies it, checks the copy byte for byte (SHA-256), writes the `.meta.json`, copies the sidecars and adds the catalog row. Do not use Finder, `cp`, `rsync`, Box, Drive or rclone directly for raw recordings.
3. **First show the plan.** Run `gchip.py name …` (it changes nothing), show the person the old → new names, and upload after they agree.
4. **Never guess a fact.** Animal, device, people, reference wiring, stimulation pattern and experiments come from the person or from `session.json`. If one is missing or unclear, ask. Write `unk` only when the person confirms the fact was never recorded.
5. **Never add to a registry on your own.** A new animal, device, experiment or system needs its ID and meaning from a person (NAMING.md, "Adding…"). New stimulation patterns are registered by the tool; their one-line description comes from the person.
6. **Upload in recording order**, one session at a time. If the tool says a later run already exists, ask; do not pass `--run` unless the person gives the number.
7. **Never delete, overwrite, rename or edit anything in `raw/`.** Never delete the original on the recording computer either, unless the person asks after the upload was checked (`gchip.py check --dest …` with 0 problems).
8. **After every upload:** run `python3 tools/gchip.py check --dest <dest>`, then commit `catalog/catalog.csv` and any new `registry/` rows or `stim_patterns/` files with the message `data: <session folder> r<first>-r<last> (<initials>)`, and push. Report to the person: each old name → new name, its SHA-256, and where it is.

## This repository is public

9. **Never commit data or secrets.** No recordings, results, server addresses, passwords, share links, tokens or personal details. `.gitignore` blocks recording files; keep it that way. The server address and the uploader's initials live in `config.local.json`, which is never committed.

## Processing

10. **Same steps, same names for everyone.** Use the steps in [PIPELINE.md](PIPELINE.md) and write outputs only to `derived/<YYYY>/<session>/<stem>/<step>_<commit>/` with a `params.json` of every setting. Commit the analysis code first, so `<commit>` points at code that exists.
11. **Read raw data, never change it.** Work on a copy when a step needs to write.
12. **Record what was not done.** If a step was skipped, failed or used a guess, say so in `params.json` (`"notes"`) and in your report.

## When to stop and ask

- Any refusal from `gchip.py` that you cannot fix from facts the person gave you.
- `session.json` on the server differs from the one you have.
- A file that is not a recording (`.csv`, `.png`, `.zip`, …) is mixed in with recordings.
- Anything that would move or delete data, or change who can see it.
