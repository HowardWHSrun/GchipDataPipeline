"""G-chip channel numbering. Run: python -m unittest discover -s tests -v"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessing"))
from rec2nwb.utils.spikegadgets import header_hw_channels  # noqa: E402

GCV2_MAP = ROOT / "preprocessing" / "rec2nwb" / "utils" / "mapping" / "NET-EBL-4-512_GCv2.probeinterface.json"


class GChipChannelNumbers(unittest.TestCase):
    def test_header_hwchan_in_file_order(self):
        header = (b'<?xml version="1.0"?><Configuration><SpikeConfiguration chanPerChip="0">'
                  b'<SpikeNTrode id="1"><SpikeChannel hwChan="0"/><SpikeChannel hwChan="1"/></SpikeNTrode>'
                  b'<SpikeNTrode id="2"><SpikeChannel hwChan="2"/></SpikeNTrode>'
                  b'</SpikeConfiguration></Configuration>\x00\x01binary')
        with tempfile.TemporaryDirectory() as tmp:
            rec = Path(tmp) / "x.rec"
            rec.write_bytes(header)
            self.assertEqual(header_hw_channels(rec), ("0", ["0", "1", "2"]))

    def test_gcv2_map_uses_hwchan_numbers(self):
        """Same numbers as gcv2-stimulation-analysis configs/channel_map.csv, not Neo ids."""
        probe = json.loads(GCV2_MAP.read_text())["probes"][0]
        dev = probe["device_channel_indices"]
        self.assertEqual(sorted(dev), list(range(512)))
        self.assertEqual(dev[:12], [218, 245, 376, 378, 343, 216, 217, 247, 383, 377, 336, 223])
        self.assertEqual([int(s) for s in probe["shank_ids"][:1]], [0])


if __name__ == "__main__":
    unittest.main()
