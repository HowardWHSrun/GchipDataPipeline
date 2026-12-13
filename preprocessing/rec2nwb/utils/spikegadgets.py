"""Read a SpikeGadgets .rec so channel ids are the header's hwChan numbers.

Neo (>= 0.14) does not use the hwChan numbers in the .rec header. It assumes
32-channel Intan chips and gives file position p the id
(p % chips) * 32 + p // chips. When the header says chanPerChip="0", as the
G-chip header does, that assumption is wrong. For those files read_rec renames
the channels back to the header's hwChan numbers (for the G-chip, the file
position 0-511), so a probe map can use the hwChan numbers directly. Other
.rec files keep Neo's ids, which their maps already use.
"""

from pathlib import Path
import xml.etree.ElementTree as ET


def read_rec_header(path) -> ET.Element:
    """Return the <Configuration> XML at the start of a .rec file."""
    end = b"</Configuration>"
    with open(path, "rb") as f:
        head = b""
        while end not in head:
            chunk = f.read(1 << 20)
            if not chunk:
                raise ValueError(f"{path}: no </Configuration> in .rec header")
            head += chunk
    return ET.fromstring(head[:head.index(end) + len(end)])


def header_hw_channels(path) -> tuple[str, list[str]]:
    """Return (chanPerChip, hwChan of each ephys channel in file order)."""
    sconf = read_rec_header(path).find("SpikeConfiguration")
    return (sconf.attrib.get("chanPerChip", ""),
            [schan.attrib["hwChan"] for trode in sconf for schan in trode])


def read_rec(path):
    """se.read_spikegadgets, with chanPerChip="0" channels renamed to their hwChan."""
    import spikeinterface.extractors as se

    recording = se.read_spikegadgets(str(path))
    chan_per_chip, hw = header_hw_channels(Path(path))
    if chan_per_chip == "0" and list(recording.get_channel_ids()) != hw:
        if len(hw) != recording.get_num_channels():
            raise ValueError(f"{path}: header lists {len(hw)} channels, Neo reads "
                             f"{recording.get_num_channels()}")
        recording = recording.rename_channels(new_channel_ids=hw)
    return recording
