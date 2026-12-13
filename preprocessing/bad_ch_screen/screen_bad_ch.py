import spikeinterface.preprocessing as sp
import matplotlib.pyplot as plt
from matplotlib.widgets import CheckButtons, Button, Slider
import numpy as np
import pandas as pd
from pathlib import Path
from spikeinterface import extractors as se
import shutil
import re
import random
import json
import sys as _sys
from pathlib import Path as _Path
_PRE = str(_Path(__file__).resolve().parents[1])  # preprocessing/
if _PRE not in _sys.path:
    _sys.path.insert(0, _PRE)
from rec2nwb.utils.preproc_func import get_or_set_device_type, get_animal_id, find_bad_ch_candidates
from rec2nwb.utils.probes import probe_for_channels
from rec2nwb.utils.spikegadgets import read_rec
from rec2nwb.utils.direct_recording import SamplingFrequencyRecording
from rec2nwb.utils.acquisition import ANIMAL_SAMPLING_FREQUENCIES, ANIMAL_UV_PER_BIT
from rec2nwb.utils.file_io import load_bad_ch, merge_bad_ch
from sorting.recording.ss_proc_func import get_sortout_folder


from rec2nwb.utils.electrode import get_all_shanks, get_ch_index_on_shank


# Trace colour for each kind of suggested bad channel (see find_bad_ch_candidates)
CANDIDATE_COLORS = {'dead': 'tab:blue', 'noise': 'tab:red', 'out': 'tab:orange'}
# Channels per screen column; a 128-channel shank is shown as 4 columns of 32
ROWS_PER_COLUMN = 32


def get_n_shank(device_type: str) -> int:
    return len(get_all_shanks(device_type))


def format_impedance(imp):
    """
    Format the impedance value:
      - If imp >= 1e6: show as x.xx Mohm.
      - If imp >= 1e3: show as xxxk Ω.
      - Else, show as integer ohms.
    """
    if pd.isna(imp) or imp == 0:
        return "N/A"
    if imp >= 1e6:
        return f"{imp/1e6:.2f} Mohm"
    elif imp >= 1e3:
        return f"{imp/1e3:.0f}k Ω"
    else:
        return f"{imp:.0f} Ω"


class BadChannelScreener:
    """Unified bad channel screener for Intan, SpikeGadgets and converted NWB data."""

    def __init__(self, recording_method: str):
        """
        Initialize screener with recording method.

        Args:
            recording_method: 'intan', 'spikegadget_rec', or 'nwb' (per-shank
                ``<session>sh<N>.nwb`` files written by rec2nwb)
        """
        if recording_method not in ['intan', 'spikegadget_rec', 'nwb']:
            raise ValueError("Recording method must be 'intan', 'spikegadget_rec' or 'nwb'")
        self.recording_method = recording_method

    @staticmethod
    def _nwb_shank_files(data_folder: Path) -> dict:
        """Map shank number -> ``*sh<N>.nwb`` file in the folder."""
        files = {}
        for p in sorted(data_folder.glob('*.nwb')):
            m = re.search(r'sh(\d+)\.nwb$', p.name)
            if m:
                files.setdefault(int(m.group(1)), p)
        return files

    @staticmethod
    def _preprocess(recording, max_seconds: float = 60, groups=None):
        """First ``max_seconds`` of data, bandpassed 300-6000 Hz and median-referenced."""
        fs = recording.sampling_frequency
        max_samples = min(recording.get_num_samples(), int(max_seconds * fs))
        print(f"Using first {max_samples/fs:.1f} seconds of data for screening")
        rec = recording.frame_slice(start_frame=0, end_frame=max_samples)
        rec = sp.bandpass_filter(rec, freq_min=300, freq_max=6000, dtype=np.float32)
        return sp.common_reference(rec, reference='global', operator='median', groups=groups)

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

    def _load_nwb_shank(self, nwb_path: Path):
        """Load one converted shank: (traces, channel names, impedance, x, y, fs, in_uv,
        suggested bad channels {name: label}).

        Channel names come from the electrode label ``shank<N>:<name>``, so they
        match the names used in bad_channels.txt. Channels already marked bad
        were dropped at conversion and are not in the file.
        """
        from rec2nwb.utils.nwb_recording import read_nwb_recording
        recording = read_nwb_recording(str(nwb_path))
        print(f"Recording info: {recording.get_num_channels()} channels, "
              f"{recording.get_num_samples()} samples, {recording.sampling_frequency} Hz")
        keys = recording.get_property_keys()
        if 'label' in keys:
            names = np.array([str(l).split(':', 1)[-1] for l in recording.get_property('label')])
        else:
            names = np.array([str(c) for c in recording.get_channel_ids()])
        imp = recording.get_property('imp') if 'imp' in keys else np.full(len(names), np.nan)
        locs = recording.get_channel_locations()
        in_uv = recording.has_scaleable_traces()
        trace = self._preprocess(recording).get_traces(return_in_uV=in_uv)
        name_of = dict(zip((str(c) for c in recording.get_channel_ids()), names))
        candidates = {name_of[c]: lab for c, lab in self._suggest(recording).items()}
        return (trace, names, np.asarray(imp, dtype=float), locs[:, 0], locs[:, 1],
                recording.sampling_frequency, in_uv, candidates)

    def _setup_spikegadget_files(self, data_file: Path):
        """Copy params.json next to the .rec file so SpikeInterface can find it."""
        if self.recording_method != 'spikegadget_rec':
            return
        params_path = Path(__file__).resolve().parents[1] / "rec2nwb" / "utils" / "params.json"
        if params_path.exists():
            shutil.copy2(params_path, data_file.parent)
        else:
            print("Warning: params.json not found. SpikeGadgets reading may fail.")
    
    def _read_recording(self, data_file: Path):
        """Read recording data based on recording method."""
        if self.recording_method == 'intan':
            recording = se.read_intan(data_file, stream_id='0')
        else:  # spikegadget_rec
            self._setup_spikegadget_files(data_file)
            recording = read_rec(data_file)
        return recording

    def _get_channel_info(self, ishank: int, device_type: str, impedance_path: Path = None, recording=None):
        """Get channel information for a specific shank."""
        # Get channel indices and coordinates for this shank
        channel_index, xcoord, ycoord = get_ch_index_on_shank(ishank, device_type)
        
        # Handle impedance data and channel names
        impedance_sh = None
        channel_ids = None
        
        if impedance_path and impedance_path.exists():
            impedance_table = pd.read_csv(impedance_path)
            impedance = impedance_table['Impedance Magnitude at 1000 Hz (ohms)'].to_numpy()
            channel_name = impedance_table['Channel Name'].to_numpy()
            impedance_sh = impedance[channel_index]
            channel_ids = channel_name[channel_index]
        else:
            # Get channel names from recording if available
            if recording is not None:
                all_channel_ids = recording.get_channel_ids()
                if self.recording_method == 'intan':
                    channel_ids = np.array([all_channel_ids[i] for i in channel_index])
                else:  # spikegadget_rec: bare numeric strings
                    channel_ids = np.array([str(i) for i in channel_index])
            else:
                if self.recording_method == 'intan':
                    channel_ids = np.array([f"ch{i}" for i in channel_index])
                else:  # spikegadget_rec
                    channel_ids = np.array([str(i) for i in channel_index])
            impedance_sh = np.full(len(channel_index), np.nan)
        
        return channel_index, channel_ids, impedance_sh, xcoord, ycoord

    def _get_all_channel_groups(self, n_shank: int, device_type: str, impedance_path: Path = None, recording=None):
        """Get all channel groups for common reference."""
        all_groups = []
        for s in range(n_shank):
            ch_idx, ch_ids, _, _, _ = self._get_channel_info(s, device_type, impedance_path, recording)
            if self.recording_method == 'intan':
                all_groups.append(ch_ids.tolist())
            else:  # spikegadget_rec
                all_groups.append([str(i) for i in ch_idx])
        return all_groups

    def get_data_files(self, data_folder: Path) -> list:
        """Get list of data files based on recording method."""
        if self.recording_method == 'nwb':
            data_files = list(self._nwb_shank_files(data_folder).values())
            if not data_files:
                raise FileNotFoundError("No *sh<N>.nwb files found in the specified folder.")
            return data_files
        if self.recording_method == 'intan':
            # Get .rhd or .rhs files, exclude macOS system files
            data_files = sorted(
                p for p in data_folder.iterdir()
                if p.suffix.lower() in ('.rhd', '.rhs') and not p.name.startswith("._"))
        else:  # spikegadget_rec
            def _part_num(p: Path) -> int:
                m = re.search(r'\.part(\d+)\.rec$', p.name)
                return int(m.group(1)) if m else 0
            data_files = sorted(
                (p for p in data_folder.rglob('*.rec') if p.is_file()), key=_part_num)

        if not data_files:
            file_types = ".rhd/.rhs" if self.recording_method == 'intan' else ".rec"
            raise FileNotFoundError(f"No {file_types} files found in the specified folder.")
        
        return data_files

    def get_session_description(self, data_folder: Path) -> str:
        """Extract session description from folder path."""
        if self.recording_method == 'spikegadget':
            # For SpikeGadgets: extract from .rec folder
            folder_str = str(data_folder)
            pattern = r'[\\\/]([^\\\/]+)\.rec$'
            match = re.search(pattern, folder_str)
            if match:
                return match.group(1)
            return data_folder.stem
        else:
            # For Intan: use folder name
            return data_folder.name

    def manual_bad_ch_id(self, animal_id, data_folder: Path, first_file: Path, n_shank: int,
                        impedance_path: Path = None, device_type: str = "4shank16",
                        n_segments: int = 10, target_shank=None) -> list:
        """
        Manually screen bad channels across shanks with RANDOM segment selection.
        Continues until user presses 'Finish' button.
        
        Args:
            n_segments: Number of random segments to generate for screening (default: 10)
        """
        bad_file = data_folder / "bad_channels.txt"
        existing_bad_ch_ids = load_bad_ch(bad_file)
        is_nwb = self.recording_method == 'nwb'
        # NWB review only adds to / edits the existing list, so no redo prompt
        if bad_file.exists() and not is_nwb:
            answer = input(f"{bad_file} already exists. Redo screening? (y/n): ")
            if answer.lower() not in ['y', 'yes']:
                print("Screening aborted. Using existing bad channel file.")
                return existing_bad_ch_ids

        # Derive animal_id and session_id from folder structure
        session_id = self.get_session_description(data_folder)
        sortoutfolder = get_sortout_folder()
        out_root = sortoutfolder / animal_id / session_id

        if is_nwb:
            nwb_files = self._nwb_shank_files(data_folder)
            available = sorted(nwb_files)
        else:
            # Load recording
            print("Loading recording...")
            recording = self._read_recording(first_file)
            true_fs = ANIMAL_SAMPLING_FREQUENCIES.get(animal_id)
            if true_fs is not None:   # the file header is wrong for this animal
                print(f"Sampling rate override for {animal_id}: "
                      f"{recording.sampling_frequency:g} -> {true_fs:g} Hz")
                recording = SamplingFrequencyRecording(recording, true_fs)
            uv_per_bit = ANIMAL_UV_PER_BIT.get(animal_id)
            if uv_per_bit is not None:
                print(f"Gain override for {animal_id}: {recording.get_channel_gains()[0]:g} -> "
                      f"{uv_per_bit:g} uV per step")
                recording.set_channel_gains(uv_per_bit)
            fs = recording.sampling_frequency
            print(f"Recording info: {recording.get_num_channels()} channels, {recording.get_num_samples()} samples, {fs} Hz")

            # Bandpass + median reference within each shank
            print("Applying bandpass filter and common reference...")
            all_groups = self._get_all_channel_groups(n_shank, device_type, impedance_path, recording)
            rec_cr = self._preprocess(recording, groups=all_groups)
            available = list(range(n_shank))

        # A targeted redo (or NWB review) replaces labels only for the shanks
        # screened. Start with the existing file so all other labels are kept.
        # In NWB mode, channels already marked bad are absent from the files,
        # so they are never screened and stay in the list.
        all_bad_ch_ids = existing_bad_ch_ids if (target_shank is not None or is_nwb) else []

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
            # Make output folder for this shank
            out_folder = out_root / f"shank{ishank}"
            out_folder.mkdir(parents=True, exist_ok=True)

            # Get traces for this shank
            print(f"Loading traces for shank {ishank}...")
            if is_nwb:
                print(f"Reading {nwb_files[ishank].name}")
                (trace, display_ids, impedance_sh, xcoord, ycoord,
                 fs, in_uv, candidates) = self._load_nwb_shank(nwb_files[ishank])
            else:
                channel_index, channel_ids, impedance_sh, xcoord, ycoord = self._get_channel_info(
                    ishank, device_type, impedance_path, recording)
                in_uv = rec_cr.has_scaleable_traces()
                if self.recording_method == 'intan':
                    display_ids = channel_ids
                else:  # spikegadget_rec: channel IDs are bare numeric strings
                    display_ids = [str(i) for i in channel_index]
                trace = rec_cr.get_traces(channel_ids=list(display_ids), return_in_uV=in_uv)
                # Raw shank channels with their probe positions, for the neighbour comparison
                shank_rec = recording.select_channels(list(display_ids)).set_probe(
                    probe_for_channels(device_type, channel_index))
                candidates = self._suggest(shank_rec)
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
            shank_bad = (
                set(existing_bad_ch_ids) & screened_channel_ids
                if target_shank is not None else set()
            )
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
                             f"{self.recording_method.upper()} | μm above tip, surface first",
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
                prefix = "nwb_" if is_nwb else ""  # keep raw-screening images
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
    """Main function to run the bad channel screener."""
    # Choose recording method
    print("Choose recording method:")
    print("1. Intan")
    print("2. SpikeGadgets (.rec)")
    print("3. Converted NWB (review <session>sh<N>.nwb files)")
    choice = input("Enter choice (1, 2 or 3): ").strip()

    if choice == '1':
        recording_method = 'intan'
        folder_prompt = "Enter full path to Intan data folder: "
    elif choice == '2':
        recording_method = 'spikegadget_rec'
        folder_prompt = "Enter path to session folder (e.g. <data root>\\B4-NR3\\B4-NR3_20261120): "
    elif choice == '3':
        recording_method = 'nwb'
        folder_prompt = "Enter path to folder with the .nwb files (e.g. <data root>\\B4-NR3\\B4-NR3_20261120): "
    else:
        print("Invalid choice. Exiting.")
        return

    # Initialize screener
    screener = BadChannelScreener(recording_method)
    
    # Get inputs
    data_folder = Path(input(folder_prompt).strip().strip('"').strip("'"))
    animal_id = get_animal_id(data_folder)

    if recording_method == 'nwb':
        # Channel names, impedance and geometry are stored in the NWB files
        impedance_file, device_type = None, None
        n_shank = len(screener._nwb_shank_files(data_folder))
        print(f"Found NWB files for {n_shank} shanks.")
    else:
        impedance_path_input = input("Please enter the full path to the impedance file (optional, press Enter to skip): ").strip().strip('"').strip("'")
        impedance_file = Path(impedance_path_input) if impedance_path_input else None

        if impedance_file and impedance_file.exists():
            print("Using impedance file:", impedance_file)
        else:
            print("No impedance file provided or file not found. Using default channel info.")
            impedance_file = None

        device_type = get_or_set_device_type(animal_id)
        print("Using device type:", device_type)

        n_shank = get_n_shank(device_type)
        print(f"Detected {n_shank} shanks from mapping.")

    # Get number of random segments to generate
    n_segments_input = input("Enter number of random segments to generate (default: 10): ").strip()
    n_segments = int(n_segments_input) if n_segments_input else 10

    # Optionally target a single shank
    shank_input = input("Enter shank number(s) to screen, e.g. 5 or 5,6,7 (press Enter to screen all): ").strip()
    try:
        target_shank = ([int(s) for s in re.split(r'[,\s]+', shank_input) if s]
                        if shank_input else None)
    except ValueError:
        print(f"Invalid shank input: {shank_input!r}. Use numbers like 5 or 5,6,7.")
        return

    # Get data files
    try:
        data_files = screener.get_data_files(data_folder)
        first_file = data_files[0]
        print(f"Found {len(data_files)} data files. Using first file: {first_file.name}")
    except FileNotFoundError as e:
        print(f"Error: {e}")
        return

    # Run screening
    try:
        bad_channels = screener.manual_bad_ch_id(
            animal_id, data_folder, first_file, n_shank, impedance_file, device_type,
            n_segments, target_shank)
        print(f"Screening completed. Found {len(bad_channels)} bad channels total.")
    except Exception as e:
        print(f"Error during screening: {e}")
        return


if __name__ == "__main__":
    main()
