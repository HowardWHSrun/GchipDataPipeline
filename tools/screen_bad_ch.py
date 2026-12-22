"""Screen bad channels by eye, shank by shank, with suggestions from each channel's neighbours.

Reads a raw Trodes .rec or Lab Tools .dat (as recorded, no Neo), an NWB made by tools/nwb.py
(one file, all shanks), or an older folder of shank NWBs. Channel ids are the recording
channels (hwChan) for raw files and new NWBs alike, so one bad_channels.txt serves both.

bad_channels.txt (one channel id per line) is written next to the file (or in the shank-NWB
folder). Channels already listed start ticked; untick to clear them. Screening images go to
<sortout>/<animal>/<recording>/shank<N>/.
"""
import json
import random
import re
import sys as _sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import spikeinterface.preprocessing as sp
from matplotlib.widgets import Button, CheckButtons, Slider

_REPO = Path(__file__).resolve().parents[1]
for _p in (str(_REPO / "tools"), str(_REPO)):  # gchip_io; the sorting package
    if _p not in _sys.path:
        _sys.path.insert(0, _p)
from gchip_io import (bad_channel_file, is_raw, load_bad_ch, merge_bad_ch,  # noqa: E402
                      nwb_identity, shank_recordings)
from sorting.recording.ss_proc_func import get_sortout_folder  # noqa: E402

# Trace colour for each kind of suggested bad channel (see find_bad_ch_candidates)
CANDIDATE_COLORS = {'dead': 'tab:blue', 'noise': 'tab:red', 'out': 'tab:orange'}
# Channels per screen column; a 128-channel shank is shown as 4 columns of 32
ROWS_PER_COLUMN = 32


def find_bad_ch_candidates(rec, n_neighbors=11, dead_channel_threshold=-0.5,
                           outside_channels_location="top", seed=0) -> dict:
    r"""
    Suggest bad channels from how each channel compares with its depth neighbours.

    SpikeInterface's ``coherence+psd`` detector (the IBL method), as the LGN
    pipeline's ``get_bad_ch_id`` ran it, but it only returns labels for the
    screener to show; it neither drops channels nor writes files.

    - ``dead``: much less similar to its neighbours than expected. On B4-NR3
      these were quiet channels that nearly copy one other channel (shorted or
      disconnected contacts).
    - ``noise``: high-frequency power far above the rest.
    - ``out``: the surface end of the shank has lost similarity (outside the brain).

    Args:
        rec: Raw recording of one shank with channel locations; the detector
            high-passes it itself.
        n_neighbors: Neighbours along depth to compare with. LGN used 5 on
            32-channel shanks; 11 (SpikeInterface's default) suits 128 channels.
        dead_channel_threshold: SpikeInterface's -0.5; higher flags more channels
            as dead. LGN used -0.2, which on B4-NR3 20261120 flagged 14-25 of 128
            channels per shank against 7-19 at -0.5.
        outside_channels_location: SpikeInterface sorts channels by ascending y
            and calls the high-y end "top". ContinualLearning's
            identify_layers.py (which handles GCv2) takes y = 0 as the probe tip,
            so the brain surface is the high-y end: "top". Not yet checked
            against GCv2 probe documentation.
        seed: Fixes the random data chunks so repeated runs agree.

    Returns:
        dict: {channel_id (str): "dead" | "noise" | "out"} for flagged channels.
    """
    _, labels = sp.detect_bad_channels(
        rec, method="coherence+psd", n_neighbors=n_neighbors,
        dead_channel_threshold=dead_channel_threshold,
        outside_channels_location=outside_channels_location, seed=seed)
    return {str(c): str(l) for c, l in zip(rec.get_channel_ids(), labels) if l != "good"}


def format_impedance(imp):
    """x.xx Mohm, xxxk Ω or integer ohms; N/A when unknown."""
    if pd.isna(imp) or imp == 0:
        return "N/A"
    if imp >= 1e6:
        return f"{imp/1e6:.2f} Mohm"
    elif imp >= 1e3:
        return f"{imp/1e3:.0f}k Ω"
    else:
        return f"{imp:.0f} Ω"


class BadChannelScreener:
    """Bad channel screener for raw .rec/.dat files and pipeline NWBs."""

    @staticmethod
    def _preprocess(recording, max_seconds: float = 60):
        """First ``max_seconds`` of one shank, bandpassed 300-6000 Hz and median-referenced."""
        fs = recording.sampling_frequency
        max_samples = min(recording.get_num_samples(), int(max_seconds * fs))
        print(f"Using first {max_samples/fs:.1f} seconds of data for screening")
        rec = recording.frame_slice(start_frame=0, end_frame=max_samples)
        rec = sp.bandpass_filter(rec, freq_min=300, freq_max=6000, dtype=np.float32)
        return sp.common_reference(rec, reference='global', operator='median')

    @staticmethod
    def _suggest(shank_recording, max_seconds: float = 60) -> dict:
        """Suggested bad channels {channel_id: label} from the first ``max_seconds``."""
        fs = shank_recording.sampling_frequency
        n = min(shank_recording.get_num_samples(), int(max_seconds * fs))
        try:
            return find_bad_ch_candidates(shank_recording.frame_slice(0, n))
        except Exception as e:  # suggestions are a help; screening goes on without them
            print(f"Neighbour-based suggestions skipped: {e}")
            return {}

    def _load_shank(self, recording):
        """(traces, channel names, impedance, x, y, fs, in_uv, suggested {name: label}).
        Old shank NWBs name channels by their electrode label ``shank<N>:<name>``."""
        print(f"Recording info: {recording.get_num_channels()} channels, "
              f"{recording.get_num_samples()} samples, {recording.sampling_frequency} Hz")
        keys = recording.get_property_keys()
        if 'label' in keys:
            names = np.array([str(l).split(':', 1)[-1] for l in recording.get_property('label')])
        else:
            names = np.array([str(c) for c in recording.get_channel_ids()])
        imp = recording.get_property('imp') if 'imp' in keys else np.full(len(names), np.nan)
        if recording.has_probe() or 'location' in keys:
            locs = recording.get_channel_locations()
        else:
            print("No probe positions: channels shown in recording order.")
            locs = np.column_stack([np.zeros(len(names)), -np.arange(len(names), dtype=float)])
        in_uv = recording.has_scaleable_traces()
        trace = self._preprocess(recording).get_traces(return_in_uV=in_uv)
        name_of = dict(zip((str(c) for c in recording.get_channel_ids()), names))
        candidates = ({name_of[c]: lab for c, lab in self._suggest(recording).items()}
                      if recording.has_probe() or 'location' in keys else {})
        return (trace, names, np.asarray(imp, dtype=float), locs[:, 0], locs[:, 1],
                recording.sampling_frequency, in_uv, candidates)

    def manual_bad_ch_id(self, path: Path, n_segments: int = 10, target_shank=None,
                         device: str = None) -> list:
        """
        Screen bad channels shank by shank with random 3 s segments, until 'Finish'.

        Args:
            path: raw .rec/.dat, an NWB from tools/nwb.py, or a folder of shank NWBs.
            n_segments: Number of random segments to generate for screening (default: 10)
            target_shank: a shank number or list of them; None = every shank.
            device: chip ID for a raw file's probe map, when no session file is next to it.
        """
        path = Path(path)
        bad_file = bad_channel_file(path)
        existing_bad_ch_ids = load_bad_ch(bad_file)
        ident = nwb_identity(path)
        kind = ident["kind"]
        out_root = get_sortout_folder() / ident["animal"] / ident["name"]

        print("Loading recording...")
        recordings = shank_recordings(path, device=device)
        available = sorted(recordings)

        # Labels for shanks not screened now are kept; labels of screened channels are
        # replaced by what is ticked when Finish is pressed.
        all_bad_ch_ids = list(existing_bad_ch_ids)

        # Vertical scale: µV per channel spacing (starts at 100 µV); kept across segments and shanks
        scale_uv = 100.0

        if target_shank is None:
            shanks_to_screen = available
        elif isinstance(target_shank, int):
            shanks_to_screen = [target_shank]
        else:
            shanks_to_screen = list(target_shank)
        invalid = [s for s in shanks_to_screen if s not in available]
        if invalid:
            raise ValueError(f"Shank(s) {invalid} not available; choose from {available}")
        for ishank in shanks_to_screen:
            print(f"Processing shank {ishank}...")
            out_folder = out_root / f"shank{ishank}"
            out_folder.mkdir(parents=True, exist_ok=True)

            print(f"Loading traces for shank {ishank}...")
            (trace, display_ids, impedance_sh, xcoord, ycoord,
             fs, in_uv, candidates) = self._load_shank(recordings[ishank])
            if not in_uv:
                print("Warning: recording has no gain info; traces shown in raw ADC units, not µV.")
            unit = "μV" if in_uv else "ADC"

            # Surface first: y = 0 is the probe tip, so the largest y is shallowest
            depth_order = np.argsort(-ycoord, kind='stable')
            
            # Reorder everything according to depth
            trace = trace[:, depth_order]
            display_ids = [display_ids[i] for i in depth_order]
            impedance_sh_sorted = impedance_sh[depth_order]
            ycoord_sorted = ycoord[depth_order]
            xcoord_sorted = xcoord[depth_order]

            print(f"Trace shape: {trace.shape}")
            print(f"Height above tip: {ycoord_sorted.max():.1f} to {ycoord_sorted.min():.1f} μm (surface to tip)")
            if candidates:
                print(f"Suggested bad channels on shank {ishank} (not ticked; you decide): "
                      + ", ".join(f"{c} ({lab})" for c, lab in candidates.items()))
            else:
                print(f"No suggested bad channels on shank {ishank}.")
            (out_folder / "bad_ch_candidates.json").write_text(
                json.dumps(candidates, indent=2), encoding="utf-8")

            segment_duration = 3   # seconds per segment
            n_samples_segment = int(segment_duration * fs)
            
            # Calculate valid range for random sampling
            max_start_sample = trace.shape[0] - n_samples_segment
            
            # Generate random segment start positions
            segment_starts = sorted(random.sample(range(0, max_start_sample, int(fs)), 
                                                 min(n_segments, max_start_sample // int(fs))))

            print(f"Will screen {len(segment_starts)} RANDOM segments of {segment_duration}s each")

            screened_channel_ids = {str(cid) for cid in display_ids}
            shank_bad = set(existing_bad_ch_ids) & screened_channel_ids
            if shank_bad:
                print(f"Starting with existing bad channels on shank {ishank}: "
                      f"{sorted(shank_bad)}")
            
            # Flag to check if the loop should be exited
            exit_loop = False
            seg_idx = 0

            # CONTINUOUS LOOP - only stops when finish button is pressed
            while not exit_loop:
                # Cycle through the random segments
                seg_start = segment_starts[seg_idx % len(segment_starts)]
                seg_end = min(seg_start + n_samples_segment, trace.shape[0])
                time_axis = np.arange(seg_start, seg_end) / fs

                print(f"Displaying segment {seg_idx+1} (position {seg_idx % len(segment_starts) + 1}/{len(segment_starts)}): {seg_start/fs:.1f}-{seg_end/fs:.1f}s")

                n_ch = len(display_ids)
                n_cols = int(np.ceil(n_ch / ROWS_PER_COLUMN))
                fig = plt.figure(figsize=(max(12, 4.8 * n_cols), 9))
                col_w = 0.98 / n_cols            # each column: labels | traces | scale bar | checkboxes
                bottom, height = 0.08, 0.80

                seg_trace = trace[seg_start:seg_end, :]
                trace_colors = [CANDIDATE_COLORS.get(candidates.get(str(cid)), 'k')
                                for cid in display_ids]
                seg_bad_flags = {str(cid): (str(cid) in shank_bad) for cid in display_ids}
                lines, checks = [], []           # lines: (Line2D, channel row, offset)
                bar_text = None

                def checkbox_callback(label):
                    seg_bad_flags[label] = not seg_bad_flags[label]
                    print(f"Channel {label} {'marked bad' if seg_bad_flags[label] else 'unmarked'}.")
                    sync_select_all_label()

                for k in range(n_cols):
                    rows = np.arange(k * ROWS_PER_COLUMN, min((k + 1) * ROWS_PER_COLUMN, n_ch))
                    x0 = 0.01 + k * col_w
                    # channel labels are the trace axes' y tick labels, in the space to its left
                    ax_main = fig.add_axes([x0 + 0.30 * col_w, bottom, 0.50 * col_w, height])
                    ax_bar = fig.add_axes([x0 + 0.80 * col_w, bottom, 0.04 * col_w, height],
                                          sharey=ax_main)
                    ax_bar.axis('off')
                    rax = fig.add_axes([x0 + 0.85 * col_w, bottom, 0.14 * col_w, height])

                    # Channels sit 1 unit apart; 1 unit = scale_uv µV. Every column keeps
                    # ROWS_PER_COLUMN slots so rows line up across columns.
                    offsets = -np.arange(len(rows), dtype=float)
                    for off, i in zip(offsets, rows):
                        line = ax_main.plot(time_axis, seg_trace[:, i] / scale_uv + off,
                                            color=trace_colors[i], lw=0.6)[0]
                        lines.append((line, i, off))
                    ax_main.set_xlim([time_axis[0], time_axis[-1]])
                    ax_main.set_ylim([-ROWS_PER_COLUMN, 1])
                    ax_main.tick_params(axis='x', labelsize=7)
                    for spine in ('left', 'right', 'top'):
                        ax_main.spines[spine].set_visible(False)
                    ax_main.set_title(f"{ycoord_sorted[rows[0]]:.0f}→{ycoord_sorted[rows[-1]]:.0f} μm",
                                      fontsize=9)

                    labels = []
                    for i in rows:
                        cid = str(display_ids[i])
                        imp = impedance_sh_sorted[i]
                        labels.append(f"{cid} @{ycoord_sorted[i]:.0f}"
                                      + (f" {format_impedance(imp)}" if np.isfinite(imp) and imp else "")
                                      + (f" [{candidates[cid]}]" if cid in candidates else ""))
                    ax_main.set_yticks(offsets)
                    ax_main.set_yticklabels(labels, fontsize=7)
                    ax_main.tick_params(axis='y', length=0, pad=2)
                    for tick_label, i in zip(ax_main.get_yticklabels(), rows):
                        tick_label.set_color(trace_colors[i])

                    if k == 0:   # scale bar beside the first channel: 1 unit tall
                        ax_bar.set_xlim(0, 1)
                        ax_bar.plot([0.2, 0.2], [-0.5, 0.5], color='r', lw=2)
                        bar_text = ax_bar.text(0.45, 0, f"{scale_uv:.0f} {unit}", color='r',
                                               rotation=90, ha='left', va='center', fontsize=7)

                    names = [str(display_ids[i]) for i in rows]
                    check = CheckButtons(rax, names, [seg_bad_flags[n] for n in names])
                    for txt in check.labels:
                        txt.set_fontsize(7)
                    check.on_clicked(checkbox_callback)
                    checks.append(check)

                fig.suptitle(f"Shank {ishank} | {seg_start/fs:.1f}-{seg_end/fs:.1f}s | "
                             f"{kind.upper()} | μm above tip, surface first",
                             x=0.3, y=0.975, fontsize=11)
                if candidates:
                    fig.text(0.01, 0.935, "Suggested from neighbours (not ticked):", fontsize=9)
                    for k, (lab, col) in enumerate(CANDIDATE_COLORS.items()):
                        fig.text(0.20 + 0.05 * k, 0.935, lab, color=col, fontsize=9,
                                 fontweight='bold')

                # Scale slider (log, 10–1000 µV): smaller value = taller traces
                scale_ax = fig.add_axes([0.08, 0.015, 0.40, 0.025])
                scale_slider = Slider(scale_ax, f'Scale ({unit})', 1.0, 3.0,
                                      valinit=np.log10(scale_uv))
                scale_slider.valtext.set_text(f"{scale_uv:.0f} {unit}")

                def scale_callback(val):
                    nonlocal scale_uv
                    scale_uv = 10 ** val
                    for line, i, off in lines:
                        line.set_ydata(seg_trace[:, i] / scale_uv + off)
                    scale_slider.valtext.set_text(f"{scale_uv:.0f} {unit}")
                    bar_text.set_text(f"{scale_uv:.0f} {unit}")
                    fig.canvas.draw_idle()

                scale_slider.on_changed(scale_callback)

                def all_status():
                    return [s for c in checks for s in c.get_status()]

                def sync_select_all_label():
                    # the button clears the shank once everything is already marked
                    text = 'Deselect All' if all(all_status()) else 'Select All'
                    if select_all_button.label.get_text() != text:
                        select_all_button.label.set_text(text)
                        fig.canvas.draw_idle()

                # 'Select All' toggles every channel on this shank, across all columns
                select_all_ax = fig.add_axes([0.77, 0.93, 0.105, 0.045])
                select_all_button = Button(select_all_ax, 'Select All')
                select_all_button.label.set_fontsize(10)

                def select_all_callback(event):
                    # set_active toggles a box and fires checkbox_callback, which updates seg_bad_flags
                    target = not all(all_status())   # all marked -> clear, otherwise fill
                    for c in checks:
                        for j, is_checked in enumerate(list(c.get_status())):
                            if is_checked != target:
                                c.set_active(j)
                    print(f"All {n_ch} channels on shank {ishank} {'marked bad' if target else 'unmarked'}.")
                    sync_select_all_label()

                select_all_button.on_clicked(select_all_callback)
                sync_select_all_label()

                # Add a 'Finish' button to exit the loop
                finish_ax = fig.add_axes([0.885, 0.93, 0.105, 0.045])
                finish_button = Button(finish_ax, 'Finish')
                finish_button.label.set_fontsize(10)

                def finish_callback(event):
                    nonlocal exit_loop
                    print("Exiting screening loop.")
                    exit_loop = True
                    plt.close(fig)

                finish_button.on_clicked(finish_callback)

                print(f"Reviewing shank {ishank}, segment {seg_start/fs:.1f}-{seg_end/fs:.1f}s. Press 'Finish' to exit.")
                plt.show()

                # Update bad set after reviewing
                for cid, is_bad in seg_bad_flags.items():
                    if is_bad:
                        shank_bad.add(cid)
                    else:
                        shank_bad.discard(cid)

                # Save figure after closing
                seg_label = f"{int(seg_start/fs)}-{int(seg_end/fs)}s"
                prefix = "" if kind == "raw" else "nwb_"  # keep raw-screening images apart
                img_path = out_folder / f"{prefix}shank{ishank}_seg_{seg_label}_iter{seg_idx}.png"
                fig.savefig(img_path, dpi=150)
                print(f"Saved screening image to: {img_path}")
                plt.close(fig)

                # Increment segment index for next iteration
                seg_idx += 1

            # Replace labels for this shank and preserve labels for all other
            # shanks. This also avoids duplicate lines in bad_channels.txt.
            all_bad_ch_ids = merge_bad_ch(
                all_bad_ch_ids, screened_channel_ids, shank_bad)
            print(f"Shank {ishank} bad channels: {sorted(shank_bad)}")

        # Write out bad channels
        with open(bad_file, "w", encoding="utf-8") as f:
            for cid in all_bad_ch_ids:
                f.write(str(cid) + "\n")

        print(f"Bad channel IDs saved to {bad_file}")
        return all_bad_ch_ids


def main():
    """Ask for the file, then screen it."""
    path = Path(input("Path to the recording: a .rec or .dat, an .nwb, or a folder of shank "
                      "NWBs: ").strip().strip('"').strip("'"))
    if not path.exists():
        print(f"{path} not found. Exiting.")
        return
    device = None
    if is_raw(path) and not sorted(path.parent.glob("*.session.json")):
        device = input("Chip ID (v2-... uses the GCv2 probe map; Enter if none): ").strip() or None

    n_segments_input = input("Enter number of random segments to generate (default: 10): ").strip()
    n_segments = int(n_segments_input) if n_segments_input else 10

    shank_input = input("Enter shank number(s) to screen, e.g. 1 or 0,2 (press Enter to screen all): ").strip()
    try:
        target_shank = ([int(s) for s in re.split(r'[,\s]+', shank_input) if s]
                        if shank_input else None)
    except ValueError:
        print(f"Invalid shank input: {shank_input!r}. Use numbers like 1 or 0,2.")
        return

    try:
        bad_channels = BadChannelScreener().manual_bad_ch_id(path, n_segments, target_shank, device)
        print(f"Screening completed. Found {len(bad_channels)} bad channels total.")
    except Exception as e:
        print(f"Error during screening: {e}")
        return


if __name__ == "__main__":
    main()
