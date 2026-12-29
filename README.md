# G-chip Data Pipeline

**From a G-chip recording to a checked list of neurons, done the same way by every person and AI agent in the lab.**

![The pipeline: record, upload, bad channels, sort, merge, label, AI check, sign off](docs/overview.svg)

- **What the probe records.** A G-chip probe records 512 contacts on 4 shanks, 31,250 times a second. A neuron near the probe shows up as a short dip, a *spike*, on a few neighbouring contacts.
- **What the pipeline does.** It names and stores every recording, removes bad channels, and sorts the spikes into neurons. Then it checks each neuron, so a person only has to look at the few unclear ones.
- **Store:** working now (`tools/gchip.py`).
- **Clean and sort:** Xiaorong's code, in [`sorting/`](sorting/README.md).
- **Curate:** [pipeline V1](analysis/README.md), a proposal tested on 14 Dec 2026.

## What each step does

<table>
<tr>
<td width="50%" valign="top"><img src="docs/step_record.svg" width="420" alt="Probe with 4 shanks and a few channels with spikes"><br>
<b>Record.</b> Lab Tools or Trodes saves all 512 channels. Spikes of one neuron appear on neighbouring contacts, bigger on the nearest.<br><sub>Status: working</sub></td>
<td width="50%" valign="top"><img src="docs/step_upload.svg" width="420" alt="A recording file renamed by the lab's naming rule"><br>
<b>Upload and name.</b> Each recording gets one name that says when, which animal (or chip), stimulation, system and run. It is stored on the lab server as a lossless NWB copy and listed in the catalog. Rules: <a href="NAMING.md">NAMING.md</a>.<br><sub>Status: working (<code>tools/gchip.py upload</code>)</sub></td>
</tr>
<tr>
<td valign="top"><img src="docs/step_bad_channels.svg" width="420" alt="A shank with ok, dead and shorted contacts"><br>
<b>Bad-channel check.</b> Finds contacts that are dead (flat), shorted together (the same signal twice) or noisy, and shanks that never went into the brain. Left in, they hide spikes or count them twice.<br><sub>Status: Xiaorong's screen, <code>tools/screen_bad_ch.py</code>; an automatic version was tested and is still to build</sub></td>
<td valign="top"><img src="docs/step_sort.svg" width="420" alt="Spikes on one channel grouped into three units by shape"><br>
<b>Sort.</b> Cleans the signal (artifact repair, common reference, 300–6000 Hz filter). Then it groups every spike by its shape and by where on the probe it is biggest. Each group is a <i>unit</i>; ideally one unit is one neuron.<br><sub>Status: Xiaorong's <code>MsSorting.py</code> with MountainSort 5</sub></td>
</tr>
<tr>
<td valign="top"><img src="docs/step_merge.svg" width="420" alt="Two units with the same shape joined; two with different shapes kept apart"><br>
<b>Merge split units.</b> A sorter sometimes cuts one neuron into two units. Units with the same shape, in the same place, whose spikes never clash, are joined; different shapes stay apart.<br><sub>Status: proposal (SpikeInterface <code>x_contaminations</code>)</sub></td>
<td valign="top"><img src="docs/step_label.svg" width="420" alt="SUA, MUA and Noise examples with their spike-timing histograms"><br>
<b>Label each unit.</b> Written rules label every unit:
<ul>
<li><b>SUA:</b> one clean neuron;</li>
<li><b>MUA:</b> several neurons mixed;</li>
<li><b>Noise:</b> not a neuron.</li>
</ul>
They look at spike size and shape, and at the time between spikes: one neuron can't fire twice within about 2 ms, so a clean unit shows a gap there. Rules: <a href="analysis/CURATION_RULES.md">CURATION_RULES.md</a>.<br><sub>Status: rules from tripleatom's <code>curation_lazy.py</code>, 4 fixes proposed</sub></td>
</tr>
<tr>
<td valign="top"><img src="docs/step_ai_check.svg" width="420" alt="A unit card read by an AI that returns a label"><br>
<b>AI check.</b> For each unclear unit, an AI reads its picture card against the same written rules. It either agrees, or passes the unit to a person.<br><sub>Status: proposal; one test, 30 units in 11 min, none passed on</sub></td>
<td valign="top"><img src="docs/step_sign_off.svg" width="420" alt="A one-page report signed off by a person and the saved result files"><br>
<b>Sign off.</b> A person reads one page per recording and re-checks a random 5 % of units, instead of every unit. The neurons are saved as <code>units.nwb</code> with a report, next to the recording on the server.<br><sub>Status: to build</sub></td>
</tr>
</table>

<sub>The pictures are drawn illustrations, not recorded data.</sub>

## How well it works

**The test (14 Dec 2026):** 24 made-up neurons with known spike times were hidden in a real G-chip recording, then sorted and curated.

| | Made-up neurons found (of 24) |
|---|---|
| Sort alone | 18 |
| + the lab's current merge | 20 in 6 of 8 runs; 18 when it joined two different neurons |
| + the proposed merge (`x_contaminations`) | 20 in 8 of 8 runs |

- **Missed:** the 4 smallest neurons, which are close to the noise.
- **Details:** [the accuracy test](analysis/accuracy_test_2026-12-14/README.md).
- **Limits:** one shank of one recording, and the probe map is not yet checked on hardware.

## Upload a recording

Record with Trodes or Lab Tools as usual, with any file name. Then upload one of two ways. Both ask the same questions and show the new names before anything is copied.

**Ask an AI agent.**
- Say "upload today's recordings in ~/LabTools_recordings". Claude runs the `gchip-upload` skill; other agents follow [AGENTS.md](AGENTS.md).
- The agent asks who ran it, which animal and device, the system, stimulation, other experiments, reference wiring and software.
- It shows the list of new names, and uploads only after you say yes.

**Or run it yourself:**

```bash
git clone https://github.com/HowardWHSrun/GchipDataPipeline.git
cd GchipDataPipeline
python3 tools/gchip.py upload ~/LabTools_recordings
```

**Set the server once:**
- Copy `config.local.example.json` to `config.local.json`.
- Fill in `dest` (a mounted server folder or an rclone `remote:path`) and your initials.
- That file is never committed.

**Make Claude ask on every computer:** `python3 tools/gchip.py install-skill` copies the skill into `~/.claude/skills/`. Any Claude session on that computer, in any folder, then runs the interview when asked to upload. Run it again after `git pull` to update it.

**What the tool refuses:**
- a missing or unknown answer;
- a guessed start time;
- the same recording twice;
- recordings out of order;
- any upload without the confirm code of the list you agreed to.

## More

- **AI agents:** read [AGENTS.md](AGENTS.md) first. Its rules are binding.
- **Names:** [NAMING.md](NAMING.md). Every recording is named by `tools/gchip.py`, never by hand.
- **All steps,** from planning a session to shared results, including stimulation runs: [PIPELINE.md](PIPELINE.md).
- **Sorting and curation in detail:** [analysis/README.md](analysis/README.md).

| What | Where |
|---|---|
| Raw recordings and computed results | the lab server (`raw/`, `derived/`), with a second copy; **never in this repository** |
| Code, rules, registries, stimulation patterns, the catalog of every recording | this repository |
| Figures and reports for others | the shared Drive or Box folder |

```text
AGENTS.md  CLAUDE.md      rules for AI agents (CLAUDE.md points to AGENTS.md)
NAMING.md  PIPELINE.md    the naming scheme and the steps
.claude/skills/gchip-upload   the upload interview for Claude
tools/gchip.py            upload (interview), find, ask, session, name, ingest, check, add
registry/*.csv            the only allowed animals, devices, experiments, systems, steps, stimulation patterns
stim_patterns/            every stimulation pattern ever sent, named by its content hash
catalog/catalog.csv       one row per uploaded recording
templates/                a blank session.json
tools/screen_bad_ch.py    Xiaorong's interactive bad-channel screen
sorting/                  Xiaorong's sorting code
analysis/                 sorting and curation pipeline V1 (proposal), curation rules, accuracy test
docs/                     the front-page pictures (python3 docs/make_figures.py redraws them)
```

Python 3.9 or newer, standard library only. Tests: `python3 -m unittest discover -s tests -v`.

This repository is public. Never commit recordings, results, server addresses, passwords or share links.
