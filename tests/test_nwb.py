"""tools/nwb.py: one NWB per recording, dropped packets filled, columns shank by shank,
originals rebuildable byte for byte. Needs h5py, numpy, pynwb and scipy (skipped without them)."""
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
try:
    import h5py
    import numpy as np
    import pynwb  # noqa: F401
    import scipy  # noqa: F401
    import nwb
except ImportError as e:  # pragma: no cover
    raise unittest.SkipTest(f"needs h5py, numpy, pynwb, scipy: {e}")

NAME = "20261220-120000_v2-2_nostim_none_trodes_r01"
SESSION = {"people": ["XZ"], "device": "v2-2", "reference": "x", "software": "Trodes 2.4", "notes": "", "gain": 2}
HEADER = ('<?xml version="1.0"?>\n<Configuration>\n<GlobalConfiguration trodesVersion="2.4"/>\n'
          '<HardwareConfiguration numChannels="512" samplingRate="30000"><Device numBytes="2"/>'
          '</HardwareConfiguration>\n<SpikeConfiguration><SpikeNTrode rawScalingToUv="0.4166"/>'
          '</SpikeConfiguration>\n</Configuration>\n').encode()


def signal(ts):
    """Smooth made-up counts at these timestamps (so filled values can be checked): (n, 512)."""
    t = np.asarray(ts, float)[:, None]
    ch = np.arange(512)[None, :]
    return np.round(800 * np.sin(t / 37.0 + ch / 50.0) + ch).astype(np.int16)


def write_rec(path, ts, trailing=b""):
    n = len(ts)
    pkt = np.zeros((n, 1 + 2 + 4 + 1024), np.uint8)
    pkt[:, 0] = 0x55
    pkt[:, 1:3] = 7
    pkt[:, 3:7] = np.asarray(ts, "<u4").view(np.uint8).reshape(n, 4)
    pkt[:, 7:] = signal(ts).astype("<i2").view(np.uint8).reshape(n, 1024)
    path.write_bytes(HEADER + pkt.tobytes() + trailing)
    return path


def write_dat(path, counters):
    n = len(counters)
    pkt = np.zeros((n, 14 + 1024), np.uint8)
    pkt[:, 10:14] = np.asarray(counters, "<u4").view(np.uint8).reshape(n, 4)
    words = ((((signal(counters).astype(np.int32) // 4 + 2048) & 0xFFF) ^ 0x800) << 4).astype("<u2")
    pkt[:, 14:] = words.view(np.uint8).reshape(n, 1024)
    path.write_bytes(pkt.tobytes())
    return path


def sha256(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class NwbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._block = nwb.BLOCK
        nwb.BLOCK = 64  # small blocks so gaps fall on block edges

    def tearDown(self):
        nwb.BLOCK = self._block

    def convert(self, srcs, name=NAME, session=SESSION, **kw):
        out = self.tmp / "out.nwb"
        if out.exists():
            out.unlink()
        r = nwb.convert(srcs, out, name, session, log=lambda *_: None, **kw)
        return out, r

    def test_gaps_filled_and_original_rebuilt(self):
        # 300 packets; gaps of 3 (mid block), 1 (on the edge of block 1/2: after packet 127),
        # 2 (in the last rows of block 3: after packet 190)
        ts = list(range(1000, 1100)) + list(range(1103, 1131)) + list(range(1132, 1195)) + list(range(1197, 1306))
        src = write_rec(self.tmp / "a.rec", ts, trailing=b"xyz")
        out, r = self.convert([src])
        self.assertEqual((r["filled_gaps"], r["filled_samples"]), (3, 6))
        self.assertEqual(r["nwb_samples"], len(ts) + 6)
        self.assertEqual(r["sha256"], sha256(src))
        v = nwb.verify(out)
        self.assertTrue(v["ok"], v)
        with h5py.File(out) as h:
            es = h["acquisition/ElectricalSeries/data"][()]
            pp = h["acquisition/packet_prefix/data"][()]
            hw = h["scratch/column_hw_channel"][()]
            filled = h["scratch/filled_samples"][()]
            conv = h["acquisition/ElectricalSeries/data"].attrs["conversion"]
        self.assertAlmostEqual(conv, 0.4166 / 2 * 1e-6)
        # every sample is at its true time: the prefix timestamps count on by one
        tsn = pp[:, 3:7].copy().view("<u4").ravel()
        self.assertTrue(np.array_equal(tsn, np.arange(1000, 1306)))
        # recorded samples unchanged; filled ones close to the true smooth signal
        truth = signal(np.arange(1000, 1306))[:, hw]
        rec_mask = np.isin(np.arange(1000, 1306), ts)
        self.assertTrue(np.array_equal(es[rec_mask], truth[rec_mask]))
        self.assertLess(np.abs(es[~rec_mask].astype(int) - truth[~rec_mask]).max(), 40)
        self.assertEqual(filled.tolist(), [[100, 3], [131, 1], [195, 2]])  # = timestamp - 1000
        # columns shank by shank, and each shank is 128 neighbouring columns
        self.assertEqual(sorted(hw.tolist()), list(range(512)))
        pnwb = __import__("pynwb")
        with pnwb.NWBHDF5IO(str(out), "r") as io:
            f = io.read()
            el = f.electrodes.to_dataframe()
            self.assertEqual(list(el.index), hw.tolist())
            self.assertEqual(list(el["group_name"][::128]), ["shank0", "shank1", "shank2", "shank3"])
            self.assertTrue((el["group_name"].values.reshape(4, 128) == el["group_name"].values[::128, None]).all())
            self.assertEqual(len(f.invalid_times), 3)
            self.assertEqual(list(f.invalid_times["start_sample"][:]), [100, 131, 195])

    def test_parts_joined(self):
        a = write_rec(self.tmp / "s.rec", range(0, 100))
        b = write_rec(self.tmp / "s.part2.rec", range(105, 180))  # 5 missing between the parts
        out, r = self.convert([a, b])
        self.assertEqual((r["nwb_samples"], r["filled_samples"]), (180, 5))
        v = nwb.verify(out)
        self.assertTrue(v["ok"] and all(p["ok"] for p in v["parts"]), v)
        self.assertEqual([p["nwb_first_sample"] for p in r["parts"]], [0, 105])
        self.assertEqual(r["parts"][1]["sha256"], sha256(b))

    def test_long_gap_stops(self):
        src = write_rec(self.tmp / "a.rec", list(range(0, 50)) + list(range(50 + 40000, 50 + 40010)))
        with self.assertRaises(nwb.ConversionError):
            self.convert([src])
        self.assertFalse((self.tmp / "out.nwb").exists())
        out, r = self.convert([src], max_fill_s=2.0)  # a person said so
        self.assertEqual(r["filled_samples"], 40000)
        self.assertTrue(nwb.verify(out)["ok"])

    def test_timestamp_going_back_is_kept_not_filled(self):
        src = write_rec(self.tmp / "a.rec", list(range(0, 80)) + list(range(70, 120)))
        out, r = self.convert([src])
        self.assertEqual((r["filled_samples"], r["timestamp_breaks"], r["nwb_samples"]), (0, 1, 130))
        self.assertTrue(nwb.verify(out)["ok"])

    def test_lab_tools_dat(self):
        src = write_dat(self.tmp / "hsdata_20261210_140509.dat", list(range(0, 90)) + list(range(92, 200)))
        out, r = self.convert([src], name="20261210-140509_r101_gc5-1_nostim_none_labtools-fpga_r01",
                              session={"people": ["HW"], "device": "gc5-1"})
        self.assertEqual(r["filled_samples"], 2)
        self.assertTrue(nwb.verify(out)["ok"])
        with h5py.File(out) as h:  # no probe map for this chip: recording order
            self.assertEqual(h["scratch/column_hw_channel"][()].tolist(), list(range(512)))

    def test_load_dio(self):
        """On/off changes at their true sample after lost packets, DIO byte found from the header."""
        head = HEADER.replace(  # listed out of packet order: the DIO byte is the second device byte
            b'<Device numBytes="2"/>',
            b'<Device name="Controller_DIO" numBytes="1" packetOrderPreference="20">'
            b'<Channel bit="0" dataType="digital" id="Controller_Din1" startByte="0"/>'
            b'<Channel bit="2" dataType="digital" id="Controller_Din3" startByte="0"/></Device>'
            b'<Device name="Other" numBytes="1" packetOrderPreference="10"/>')
        # lost: 60-62 (no change there), 118-122 (Din1 goes off at 120), 300-309 (a whole Din3 pulse)
        ts = np.array([t for t in range(400) if not (60 <= t < 63 or 118 <= t < 123 or 300 <= t < 310)])
        src = write_rec(self.tmp / "a.rec", ts)
        pkt = np.frombuffer(src.read_bytes()[len(HEADER):], np.uint8).reshape(len(ts), -1).copy()
        din1 = (ts >= 50) & (ts < 120)
        din3 = ((ts >= 200) & (ts < 210)) | ((ts >= 302) & (ts < 305))
        pkt[:, 1] = 0xFF - ts % 2  # the other device's byte must not be read
        pkt[:, 2] = din1 * 1 + din3 * 4
        src.write_bytes(head + pkt.tobytes())
        out, _ = self.convert([src])
        sample, seconds, state = nwb.load_dio(out, 1)
        self.assertEqual((sample.tolist(), state.tolist()), ([0, 50, 123], [0, 1, 0]))
        self.assertTrue(np.allclose(seconds, sample / 31250))
        for line in (3, "Din3", "Controller_Din3"):
            sample, _, state = nwb.load_dio(out, line)
            self.assertEqual((sample.tolist(), state.tolist()), ([0, 200, 210], [0, 1, 0]))
        with self.assertRaisesRegex(nwb.ConversionError, "Controller_Din1, Controller_Din3"):
            nwb.load_dio(out, 2)

    def test_load_dio_refuses_other_files(self):
        src = write_dat(self.tmp / "hsdata_20261210_140509.dat", range(0, 50))
        out, _ = self.convert([src], name="20261210-140509_r101_gc5-1_nostim_none_labtools-fpga_r01",
                              session={"people": ["HW"], "device": "gc5-1"})
        with self.assertRaisesRegex(nwb.ConversionError, "not a Trodes"):
            nwb.load_dio(out, 1)
        other = self.tmp / "sh0.nwb"
        h5py.File(other, "w").close()
        with self.assertRaisesRegex(nwb.ConversionError, "no DIO"):
            nwb.load_dio(other, 1)

    def test_old_nwb_still_verifies(self):
        old = subprocess.run(["git", "show", "2a12467:tools/nwb.py"], cwd=REPO, capture_output=True, text=True)
        if old.returncode:
            self.skipTest("old tools/nwb.py not in git history here")
        p = self.tmp / "nwb_old.py"
        p.write_text(old.stdout, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("nwb_old", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        src = write_rec(self.tmp / "a.rec", range(0, 100))
        out = self.tmp / "old.nwb"
        mod.convert(src, out, NAME, SESSION, log=lambda *_: None)
        v = nwb.verify(out)
        self.assertTrue(v["ok"], v)
        self.assertEqual(v["expected"]["sha256"], sha256(src))

    def test_gcv2_map_uses_hwchan_numbers(self):
        """Same numbers as gcv2-stimulation-analysis configs/channel_map.csv, not Neo ids."""
        probe = json.loads(nwb.PROBE_JSON.read_text())["probes"][0]
        dev = probe["device_channel_indices"]
        self.assertEqual(sorted(dev), list(range(512)))
        self.assertEqual(dev[:12], [218, 245, 376, 378, 343, 216, 217, 247, 383, 377, 336, 223])
        self.assertEqual([int(s) for s in probe["shank_ids"][:1]], [0])

    def test_header_channels_out_of_order_stop(self):
        chans = "".join(f'<SpikeChannel hwChan="{h}"/>' for h in [1, 0] + list(range(2, 512)))
        head = HEADER.replace(b'<SpikeNTrode rawScalingToUv="0.4166"/>',
                              f'<SpikeNTrode rawScalingToUv="0.4166">{chans}</SpikeNTrode>'.encode())
        src = write_rec(self.tmp / "a.rec", range(0, 10))
        src.write_bytes(head + src.read_bytes()[len(HEADER):])
        with self.assertRaises(nwb.ConversionError):
            nwb.layout(src)
        ok = HEADER.replace(b'<SpikeNTrode rawScalingToUv="0.4166"/>',
                            ('<SpikeNTrode rawScalingToUv="0.4166">' + "".join(
                                f'<SpikeChannel hwChan="{h}"/>' for h in range(512)) + '</SpikeNTrode>').encode())
        src.write_bytes(ok + src.read_bytes()[len(head):])
        self.assertEqual(nwb.layout(src)["frames"], 10)

    def test_raw_reader_matches_nwb(self):
        try:
            from gchip_io import shank_recordings
        except ImportError:
            self.skipTest("spikeinterface not installed")
        ts = list(range(0, 100)) + list(range(103, 150))
        src = write_rec(self.tmp / "a.rec", ts)
        out, _ = self.convert([src])
        raw = shank_recordings(src, device="v2-2")
        new = shank_recordings(out)
        for s in range(4):
            self.assertEqual(list(raw[s].get_channel_ids()), [str(c) for c in new[s].get_channel_ids()])
            x = raw[s].get_traces(start_frame=0, end_frame=147, return_in_uV=False)
            y = new[s].get_traces(start_frame=0, end_frame=150, return_in_uV=False)
            self.assertTrue(np.array_equal(x[:100], y[:100]))
            self.assertTrue(np.array_equal(x[100:], y[103:]))   # the NWB has the 3 filled samples
            self.assertAlmostEqual(raw[s].get_channel_gains()[0], 0.4166)  # no session file: header
        del raw, new

    def test_spikeinterface_reads_shanks(self):
        try:
            from gchip_io import read_nwb_recording, shank_recordings
        except ImportError:
            self.skipTest("spikeinterface not installed")
        src = write_rec(self.tmp / "a.rec", list(range(0, 100)) + list(range(102, 150)))
        out, _ = self.convert([src])
        rec = read_nwb_recording(str(out))
        self.assertEqual(rec.get_num_frames(), 150)
        self.assertIsNotNone(rec.get_probe())
        self.assertEqual(sorted(rec.split_by("group")), ["shank0", "shank1", "shank2", "shank3"])
        shanks = shank_recordings(out)
        self.assertEqual(sorted(shanks), [0, 1, 2, 3])
        probe = json.loads(nwb.PROBE_JSON.read_text())["probes"][0]
        pos = {int(h): xy for h, xy in zip(probe["device_channel_indices"], probe["contact_positions"])}
        for s in shanks.values():
            ids = [int(c) for c in s.get_channel_ids()]
            self.assertEqual(len(ids), 128)
            self.assertTrue(np.allclose(s.get_channel_locations(), [pos[c] for c in ids]))
            want = signal(np.arange(0, 150))[:, ids]
            got = s.get_traces(return_scaled=False)
            keep = np.isin(np.arange(150), list(range(0, 100)) + list(range(102, 150)))
            self.assertTrue(np.array_equal(got[keep], want[keep]))
        del rec, shanks


if __name__ == "__main__":
    unittest.main()
