"""Tests for tools/gchip.py. Run: python3 -m unittest discover -s tests -v"""
import contextlib
import csv
import hashlib
import io
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import gchip  # noqa: E402


NWB_PY = Path(os.environ.get("GCHIP_NWB_PYTHON") or gchip.config_value("nwb_python", None)
              or Path.home() / "kicad_work/gchip_nwb_venv/bin/python")


class Sandbox:
    """A copy of the repo's registries plus a fake destination and fake recordings."""

    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo"
        shutil.copytree(ROOT / "registry", self.repo / "registry")
        (self.repo / "catalog").mkdir()
        # header only: the real catalog grows with every upload
        header = (ROOT / "catalog" / "catalog.csv").read_text().splitlines()[0]
        (self.repo / "catalog" / "catalog.csv").write_text(header + "\n")
        with (self.repo / "registry" / "animals.csv").open("a") as f:
            f.write("r101,rat,,,,test animal\n")
        with (self.repo / "registry" / "devices.csv").open("a") as f:
            f.write("gc5-1,G-chip batch 5 #1,test probe,test device\n")
        self.dest = self.tmp / "server"
        self.src = self.tmp / "recorded"
        self.src.mkdir()

    def recording(self, name, started=None, content=b"\x00\x01" * 100):
        p = self.src / name
        p.write_bytes(content)
        if started:
            info = self.src / (p.stem + ".info.json")
            info.write_text(json.dumps({"started": started, "system": "FPGA board (USB 3)"}))
        return p

    def session(self, **over):
        s = {"schema": "gchip-session-1", "date": "2026-12-10", "people": ["HW", "XR"],
             "animal": "r101", "device": "gc5-1", "system": "labtools-fpga",
             "experiments": ["none"], "reference": "reference tied to ground at the headstage",
             "software": "Lab Tools a4359c5", "stimulation": None, "notes": ""}
        s.update(over)
        p = self.src / "session.json"
        p.write_text(json.dumps(s))
        return p

    def ingest(self, files, session, **opts):
        """Show the plan, then upload with its code (the person said yes)."""
        plans = gchip.ingest(files, session, str(self.dest), "HW", repo=self.repo, dry_run=True, **opts)
        return gchip.ingest(files, session, str(self.dest), "HW", repo=self.repo,
                            confirm=plans[0]["confirm"], **opts)

    def close(self):
        shutil.rmtree(self.tmp)


class NameTests(unittest.TestCase):
    def setUp(self):
        self.regs = gchip.load_registries(ROOT)
        self.regs["animals"]["r101"] = {}
        self.regs["devices"]["gc5-1"] = {}

    def test_build_and_parse_round_trip(self):
        name = gchip.build_name(dt.datetime(2026, 12, 10, 14, 5, 9), "r101", "gc5-1", "nostim",
                                ["saline", "resistor-load"], "labtools-fpga", 3, ".dat")
        self.assertEqual(name, "20261210-140509_r101_gc5-1_nostim_resistor-load+saline_labtools-fpga_r03.dat")
        f = gchip.parse_name(name)
        self.assertEqual(f["experiments"], ["resistor-load", "saline"])
        self.assertEqual(f["run"], 3)
        self.assertEqual(f["stem"], name[:-4])
        self.assertEqual(gchip.validate_name(name, self.regs), [])

    def test_sidecar_names_parse(self):
        f = gchip.parse_name("20261210-140509_r101_gc5-1_nostim_none_trodes_r01.info.json")
        self.assertEqual(f["ext"], ".info.json")

    def test_bad_names_are_refused(self):
        bad = [
            "20261210-140509_R101_gc5-1_nostim_none_trodes_r01.dat",        # upper case
            "20261210_140509_r101_gc5-1_nostim_none_trodes_r01.dat",        # date-time joined with _
            "20261210-140509_r101_gc5-1_nostim_none_r01.dat",               # field missing
            "20261210-140509_r101_gc5-1_stim_none_trodes_r01.dat",          # stim without pattern id
            "20261210-140509_r101_gc5-1_nostim_saline+none_trodes_r01.dat",  # none combined
            "20261210-140509_r101_gc5-1_nostim_saline+no-tissue_trodes_r01.dat",  # not sorted
            "20261210-140509_r999_gc5-1_nostim_none_trodes_r01.dat",        # animal not registered
            "20261210-140509_r101_gc5-1_nostim_none_trodes_r1.dat",         # run not two digits
            "20261310-140509_r101_gc5-1_nostim_none_trodes_r01.dat",        # month 13
            "20261210-140509_r101_gc5-1_nostim_none_trodes_r01.wav",        # unknown extension
            "20261210-140509_r101_gc5-1_nostim_none_trodes_r01 copy.dat",   # space
        ]
        for name in bad:
            with self.subTest(name=name):
                self.assertNotEqual(gchip.validate_name(name, self.regs), [])

    def test_pattern_id_is_content_hash(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "a.csv", Path(d) / "b.csv"
            a.write_text("bit_index,DL,DR\n1,0,0\n")
            b.write_text("bit_index,DL,DR\n1,0,0\n")
            self.assertEqual(gchip.pattern_id(a), gchip.pattern_id(b))
            b.write_text("bit_index,DL,DR\n1,0,1\n")
            self.assertNotEqual(gchip.pattern_id(a), gchip.pattern_id(b))
            self.assertRegex(gchip.pattern_id(a), r"^p[0-9a-f]{6}$")


class IngestTests(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()

    def tearDown(self):
        self.sb.close()

    def catalog(self):
        with (self.sb.repo / "catalog" / "catalog.csv").open() as f:
            return list(csv.DictReader(f))

    def test_ingest_names_copies_and_catalogs(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        rows = self.sb.ingest([rec], self.sb.session())
        name = "20261210-140509_r101_gc5-1_nostim_none_labtools-fpga_r01.dat"
        self.assertEqual(rows[0]["name"], name)
        folder = self.sb.dest / "raw" / "2026" / "20261210_r101_gc5-1"
        self.assertEqual((folder / name).read_bytes(), rec.read_bytes())
        self.assertTrue((folder / (name[:-4] + ".meta.json")).is_file())
        self.assertTrue((folder / (name[:-4] + ".info.json")).is_file())
        self.assertTrue((folder / "session.json").is_file())
        meta = json.loads((folder / (name[:-4] + ".meta.json")).read_text())
        self.assertEqual(meta["original_name"], "hsdata_20261210_140509.dat")
        self.assertEqual(meta["start_source"], "info.json")
        self.assertEqual(len(self.catalog()), 1)
        self.assertTrue(rec.is_file(), "the original must never be removed")
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])

    def test_same_recording_twice_is_refused(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        s = self.sb.session()
        self.sb.ingest([rec], s)
        with self.assertRaises(gchip.GchipError):
            self.sb.ingest([rec], s)
        copy = self.sb.recording("renamed_by_someone.dat", content=rec.read_bytes())
        with self.assertRaises(gchip.GchipError):
            self.sb.ingest([copy], s, start="20261210-150000")
        self.assertEqual(len(self.catalog()), 1)

    def test_runs_count_up_and_order_is_kept(self):
        s = self.sb.session()
        a = self.sb.recording("20261210_100000_test.rec", content=b"a" * 10)
        b = self.sb.recording("20261210_110000_test.rec", content=b"b" * 10)
        early = self.sb.recording("20261210_090000_test.rec", content=b"c" * 10)
        s2 = self.sb.session(system="trodes")
        rows = self.sb.ingest([b, a], s2)
        self.assertEqual([r["run"] for r in rows], [1, 2])
        self.assertTrue(rows[0]["name"].startswith("20261210-100000"))
        with self.assertRaises(gchip.GchipError):
            self.sb.ingest([early], s2)
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])
        del s

    def test_stimulation_pattern_is_registered(self):
        pattern = self.sb.src / "code15_left52.csv"
        pattern.write_text("bit_index,DL,DR\n1,0,0\n2,1,0\n")
        s = self.sb.session(stimulation={"pattern_file": "code15_left52.csv",
                                         "description": "left 52, code 15, 2 phases",
                                         "clock_khz": 32})
        rec = self.sb.recording("fpga_stim_20261210_141929.pkt")
        rows = self.sb.ingest([rec], s)
        pid = gchip.pattern_id(pattern)
        self.assertIn(f"_stim-{pid}_", rows[0]["name"])
        self.assertTrue((self.sb.repo / "stim_patterns" / f"{pid}.csv").is_file())
        regs = gchip.load_registries(self.sb.repo)
        self.assertIn(pid, regs["stim_patterns"])
        rec2 = self.sb.recording("fpga_rest_20261210_143000.pkt", content=b"z" * 50)
        rows2 = self.sb.ingest([rec2], s, nostim=True)
        self.assertIn("_nostim_", rows2[0]["name"])
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])

    def test_missing_facts_stop_the_upload(self):
        rec = self.sb.recording("mystery.dat")
        with self.assertRaises(gchip.GchipError):          # no start time anywhere
            self.sb.ingest([rec], self.sb.session())
        rec2 = self.sb.recording("hsdata_20261210_140509.dat")
        for over in ({"animal": "rat7"}, {"reference": ""}, {"experiments": []},
                     {"date": "10 Dec"}, {"people": []}):
            with self.subTest(over=over), self.assertRaises(gchip.GchipError):
                self.sb.ingest([rec2], self.sb.session(**over))
        self.assertFalse(self.sb.dest.exists(), "nothing may be written when a fact is missing")

    def test_check_finds_stray_files(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        self.sb.ingest([rec], self.sb.session())
        folder = self.sb.dest / "raw" / "2026" / "20261210_r101_gc5-1"
        (folder / "my recording final.dat").write_bytes(b"x")
        errors = gchip.check(self.sb.repo, str(self.sb.dest))
        self.assertTrue(any("my recording final.dat" in e for e in errors))

    def test_name_command_changes_nothing(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        plans = gchip.ingest([rec], self.sb.session(), None, None, repo=self.sb.repo, dry_run=True)
        self.assertEqual(plans[0]["name"], "20261210-140509_r101_gc5-1_nostim_none_labtools-fpga_r01.dat")
        self.assertFalse(self.sb.dest.exists())
        self.assertEqual(self.catalog(), [])


class InterviewTests(unittest.TestCase):
    """The questions every upload asks, and the yes it needs."""

    def setUp(self):
        self.sb = Sandbox()

    def tearDown(self):
        self.sb.close()

    def pattern(self, text="bit_index,DL,DR\n1,0,0\n2,1,0\n"):
        p = self.sb.src / "code15_left52.csv"
        p.write_text(text)
        return p

    def test_upload_needs_the_shown_plan_and_a_yes(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        s = self.sb.session()
        with self.assertRaises(gchip.GchipError):                      # no code: nothing shown
            gchip.ingest([rec], s, str(self.sb.dest), "HW", repo=self.sb.repo)
        plans = gchip.ingest([rec], s, str(self.sb.dest), repo=self.sb.repo, dry_run=True)
        with self.assertRaises(gchip.GchipError):                      # wrong code
            gchip.ingest([rec], s, str(self.sb.dest), repo=self.sb.repo, confirm="000000")
        other = self.sb.recording("hsdata_20261210_130000.dat", started="2026-12-10 13:00:00",
                                  content=b"o" * 30)
        self.sb.ingest([other], s)                                      # the server changed since
        with self.assertRaises(gchip.GchipError):
            gchip.ingest([rec], s, str(self.sb.dest), repo=self.sb.repo, confirm=plans[0]["confirm"])
        self.assertEqual(len(gchip.catalog_rows(self.sb.repo)), 1)

    def test_batch_runs_count_up_before_upload(self):
        a = self.sb.recording("20261210_100000_test.rec", content=b"a" * 10)
        b = self.sb.recording("20261210_110000_test.rec", content=b"b" * 10)
        s = self.sb.session(system="trodes")
        plans = gchip.ingest([b, a], s, str(self.sb.dest), repo=self.sb.repo, dry_run=True)
        self.assertEqual([p["run"] for p in plans], [1, 2])
        self.assertEqual(len({p["confirm"] for p in plans}), 1)

    def test_one_run_can_differ(self):
        pat = self.pattern()
        a = self.sb.recording("fpga_stim_20261210_141929.pkt", content=b"a" * 10)
        b = self.sb.recording("fpga_rest_20261210_143000.pkt", content=b"b" * 10)
        s = self.sb.session()
        per = gchip.parse_for([[a.name, f"stim={pat}"], [a.name, "desc=left 52, code 15"],
                               [b.name, "exp=saline"]])
        rows = self.sb.ingest([a, b], s, nostim=True, per_file=per)
        self.assertIn("_stim-p", rows[0]["name"])
        self.assertIn("_nostim_saline_", rows[1]["name"])
        self.assertTrue((self.sb.repo / "stim_patterns" / f"{gchip.pattern_id(pat)}.csv").is_file())
        with self.assertRaises(gchip.GchipError):
            gchip.parse_for([["x.dat", "stimulate"]])

    def test_old_recordings_can_say_not_recorded(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        rows = self.sb.ingest([rec], self.sb.session(stimulation="unk", experiments=["unk"]))
        self.assertEqual(rows[0]["name"], "20261210-140509_r101_gc5-1_stim-unk_unk_labtools-fpga_r01.dat")
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])
        regs = gchip.load_registries(self.sb.repo)
        with self.assertRaises(gchip.GchipError):  # unk stands alone
            gchip.build_session([rec], regs, ["HW"], "r101", "gc5-1", "labtools-fpga",
                                ["unk", "saline"], "x", "y", stim_unk=True, gain=1)
        with self.assertRaises(gchip.GchipError):  # one stimulation answer only
            gchip.build_session([rec], regs, ["HW"], "r101", "gc5-1", "labtools-fpga",
                                ["unk"], "x", "y", nostim=True, stim_unk=True, gain=1)

    def test_one_run_can_have_another_system(self):
        a = self.sb.recording("hsdata_20261210_140000.dat", started="2026-12-10 14:00:00")
        b = self.sb.recording("hsdata_20261210_150000.dat", started="2026-12-10 15:00:00", content=b"sg" * 50)
        per = gchip.parse_for([[b.name, "sys=labtools-sg"]])
        rows = self.sb.ingest([a, b], self.sb.session(), per_file=per)
        self.assertIn("_labtools-fpga_r01", rows[0]["name"])
        self.assertIn("_labtools-sg_r02", rows[1]["name"])
        self.assertEqual(rows[1]["system"], "labtools-sg")
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])

    def test_nwb_names_and_refuses_move(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        plans = gchip.ingest([rec], self.sb.session(system="labtools-sg"), str(self.sb.dest), "HW",
                             repo=self.sb.repo, dry_run=True, nwb=True)
        self.assertTrue(plans[0]["name"].endswith("_labtools-sg_r01.nwb"))
        with self.assertRaises(gchip.GchipError):
            gchip.ingest([rec], self.sb.session(system="labtools-sg"), str(self.sb.dest), "HW",
                         repo=self.sb.repo, dry_run=True, nwb=True, move=True)

    @unittest.skipUnless(NWB_PY.is_file(), "needs the pynwb venv (tools/nwb.py)")
    def test_nwb_copy_rebuilds_the_original(self):
        import random
        rnd = random.Random(7)
        packets = []
        for i in range(40):
            head = bytes(10) + i.to_bytes(4, "little")
            words = b"".join((((rnd.randrange(4096) ^ 0x800) << 4)).to_bytes(2, "little")
                             for _ in range(512))
            packets.append(head + words)
        data = b"".join(packets)
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09", content=data)
        rows = self.sb.ingest([rec], self.sb.session(system="labtools-sg"), nwb=True)
        stored = self.sb.dest / rows[0]["path"]
        self.assertEqual(stored.suffix, ".nwb")
        self.assertTrue(rec.is_file())  # the original is never touched
        meta = json.loads(stored.with_name(stored.name[:-4] + ".meta.json").read_text())
        self.assertEqual(meta["format"], "nwb")
        self.assertEqual(meta["original"]["sha1"], hashlib.sha1(data).hexdigest())
        self.assertEqual(meta["sha256"], hashlib.sha256(stored.read_bytes()).hexdigest())
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])

    @unittest.skipUnless(NWB_PY.is_file(), "needs the pynwb venv (tools/nwb.py)")
    def test_resume_finishes_an_interrupted_nwb_upload(self):
        import os
        import random
        from unittest import mock
        rnd = random.Random(8)
        data = b"".join(bytes(10) + i.to_bytes(4, "little") + b"".join(
            (((rnd.randrange(4096) ^ 0x800) << 4)).to_bytes(2, "little") for _ in range(512))
            for i in range(30))
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        os.environ["GCHIP_NWB_TMP"] = str(tmp)
        self.addCleanup(os.environ.pop, "GCHIP_NWB_TMP", None)
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09", content=data)
        session = self.sb.session(system="labtools-sg")
        real = gchip.LocalDest.put_file

        def stop_after_copy(dest, src, rel, adopt=False):  # the server timed out on the read-back
            got = real(dest, src, rel, adopt)
            if rel.endswith(".nwb"):
                raise TimeoutError(60, "Operation timed out")
            return got
        with mock.patch.object(gchip.LocalDest, "put_file", stop_after_copy):
            with self.assertRaises(OSError):
                self.sb.ingest([rec], session, nwb=True)
        self.assertEqual(gchip.catalog_rows(self.sb.repo), [])
        with self.assertRaises(gchip.GchipError):  # a plain retry refuses: the name is taken
            self.sb.ingest([rec], session, nwb=True)
        rows = self.sb.ingest([rec], session, nwb=True, resume=True)
        stored = self.sb.dest / rows[0]["path"]
        meta = json.loads(stored.with_name(stored.name[:-4] + ".meta.json").read_text())
        self.assertEqual(meta["original"]["sha1"], hashlib.sha1(data).hexdigest())
        self.assertEqual(meta["sha256"], hashlib.sha256(stored.read_bytes()).hexdigest())
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])
        self.assertEqual(list(tmp.iterdir()), [])  # the local NWB is removed once the copy matches
        # a different file already at the name is never taken over or overwritten
        stored.write_bytes(b"something else")
        with self.assertRaises(gchip.GchipError):
            gchip.LocalDest(self.sb.dest).put_file(rec, rows[0]["path"], adopt=True)

    @unittest.skipUnless(NWB_PY.is_file(), "needs the pynwb venv (tools/nwb.py)")
    def test_to_nwb_replaces_an_original_in_raw(self):
        import os
        import random
        rnd = random.Random(9)
        data = b"".join(bytes(10) + i.to_bytes(4, "little") + b"".join(
            (((rnd.randrange(4096) ^ 0x800) << 4)).to_bytes(2, "little") for _ in range(512))
            for i in range(25))
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        os.environ["GCHIP_NWB_TMP"] = str(tmp)
        self.addCleanup(os.environ.pop, "GCHIP_NWB_TMP", None)
        staged = self.sb.dest / "incoming" / "drive"
        staged.mkdir(parents=True)
        dat = staged / "hsdata_20261210_140509.dat"
        dat.write_bytes(data)
        (staged / "hsdata_20261210_140509.info.json").write_text(
            json.dumps({"started": "2026-12-10 14:05:09", "system": "FPGA board (USB 3)"}))
        row = self.sb.ingest([dat], self.sb.session(system="labtools-sg"), move=True)[0]
        # an original copied from a recording computer (no staged_at) goes to incoming/<date>_raw_originals
        other = self.sb.recording("hsdata_20261210_150000.dat", started="2026-12-10 15:00:00",
                                  content=data[: 1038 * 10])
        row2 = self.sb.ingest([other], self.sb.session(system="labtools-sg"))[0]
        paths = [row["path"], row2["path"]]
        plans = gchip.to_nwb(paths, str(self.sb.dest), repo=self.sb.repo, dry_run=True)
        self.assertEqual(plans[0]["stash"], "incoming/drive/hsdata_20261210_140509.dat")
        self.assertTrue(plans[1]["stash"].startswith("incoming/") and
                        plans[1]["stash"].endswith("_raw_originals/hsdata_20261210_150000.dat"))
        self.assertTrue((self.sb.dest / row["path"]).is_file())  # the plan changes nothing
        with self.assertRaises(gchip.GchipError):
            gchip.to_nwb(paths, str(self.sb.dest), repo=self.sb.repo, confirm="000000")
        done = gchip.to_nwb(paths, str(self.sb.dest), "HW", repo=self.sb.repo, confirm=plans[0]["confirm"])
        self.assertFalse((self.sb.dest / row["path"]).exists())
        self.assertEqual(dat.read_bytes(), data)  # the original is back where it was staged
        self.assertEqual((self.sb.dest / plans[1]["stash"]).read_bytes(), data[: 1038 * 10])
        stored = self.sb.dest / done[0]["path"]
        self.assertEqual(stored.suffix, ".nwb")
        meta = json.loads(stored.with_name(stored.name[:-4] + ".meta.json").read_text())
        self.assertEqual((meta["format"], meta["original"]["name"]), ("nwb", "hsdata_20261210_140509.dat"))
        self.assertEqual(meta["original"]["sha256"], row["sha256"])
        self.assertEqual(meta["sha256"], hashlib.sha256(stored.read_bytes()).hexdigest())
        cat = gchip.catalog_rows(self.sb.repo)
        self.assertEqual([r["ext"] for r in cat], [".nwb", ".nwb"])
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])
        self.assertEqual(list(tmp.iterdir()), [])
        r = subprocess.run([str(NWB_PY), "-I", str(ROOT / "tools" / "nwb.py"), "verify", str(stored)],
                           capture_output=True, text=True)
        self.assertEqual(json.loads(r.stdout)["sha1"], hashlib.sha1(data).hexdigest())
        # a converted file is not in the catalog as .rec/.dat any more: a second run refuses
        with self.assertRaises(gchip.GchipError):
            gchip.to_nwb(paths[:1], str(self.sb.dest), repo=self.sb.repo, dry_run=True)

    def test_move_renames_only_a_staged_copy(self):
        staged = self.sb.dest / "incoming" / "box"
        staged.mkdir(parents=True)
        rec = staged / "20261210_140509_v2_2.rec"
        rec.write_bytes(b"trodes" * 50)
        data = rec.read_bytes()
        rows = self.sb.ingest([rec], self.sb.session(system="trodes", stimulation="unk"), move=True)
        moved = self.sb.dest / rows[0]["path"]
        self.assertEqual(moved.read_bytes(), data)
        self.assertFalse(rec.exists())
        meta = json.loads(moved.with_name(moved.name[:-4] + ".meta.json").read_text())
        self.assertEqual(meta["staged_at"], "incoming/box/20261210_140509_v2_2.rec")
        self.assertEqual(meta["sha1"], hashlib.sha1(data).hexdigest())
        self.assertEqual(meta["sha256"], hashlib.sha256(data).hexdigest())
        (moved.parent / ("._" + moved.name)).write_bytes(b"\x00" * 16)  # macOS on an SMB share
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])
        # an original outside the destination is never moved, not even planned
        orig = self.sb.recording("hsdata_20261211_150000.dat", started="2026-12-11 15:00:00")
        with self.assertRaises(gchip.GchipError):
            gchip.ingest([orig], self.sb.session(date="2026-12-11"), str(self.sb.dest), "HW",
                         repo=self.sb.repo, dry_run=True, move=True)
        self.assertTrue(orig.is_file())
        self.assertFalse((self.sb.dest / "raw" / "2026" / "20261211_r101_gc5-1").exists())

    def test_new_pattern_is_only_written_after_yes(self):
        pat = self.pattern()
        rec = self.sb.recording("fpga_stim_20261210_141929.pkt")
        s = self.sb.session(stimulation={"pattern_file": str(pat), "description": "left 52"})
        gchip.ingest([rec], s, str(self.sb.dest), repo=self.sb.repo, dry_run=True)
        self.assertFalse((self.sb.repo / "stim_patterns").exists())
        self.assertEqual(gchip.load_registries(self.sb.repo)["stim_patterns"], {})

    def test_files_answer_what_they_can(self):
        rec = self.sb.recording("Batch5_1_20261210_111050.dat", started="2026-12-10 11:10:50")
        info = self.sb.src / "Batch5_1_20261210_111050.info.json"
        info.write_text(json.dumps({"started": "2026-12-10 11:10:50", "system": "SpikeGadgets MCU",
                                    "gain": {"left": 110, "right": 108, "how": "sent"}}))
        pkt = self.sb.recording("fpga_stim_reset_test_20261210_141419.pkt")
        (self.sb.src / (pkt.name + ".events.json")).write_text(json.dumps({"pattern": "/x/p.csv"}))
        d = gchip.detect(rec)
        self.assertEqual((d["system"], d["gain"]), ("labtools-sg", {"left": 110, "right": 108}))
        sim = self.sb.recording("SIMULATION_hsdata_20261210_120000.dat")
        self.assertEqual(gchip.detect(sim)["system"], "labtools-sim")
        d2 = gchip.detect(pkt)
        self.assertEqual((d2["system"], d2["stim_pattern"]), ("labtools-fpga", "/x/p.csv"))
        iv = gchip.interview([pkt], gchip.load_registries(self.sb.repo), "HW")
        q = {x["id"]: x for x in iv["questions"]}
        self.assertEqual(q["system"]["suggested"], "labtools-fpga")
        self.assertEqual(q["stimulation"]["suggested"], "/x/p.csv")
        self.assertEqual(q["people"]["suggested"], "HW")
        self.assertNotIn("per_run", q)                                  # one file: not asked
        self.assertIn("r101", [c["id"] for c in q["animal"]["choices"]])
        self.assertIn("per_run", [x["id"] for x in
                                  gchip.interview([rec, pkt], gchip.load_registries(self.sb.repo))["questions"]])

    def test_find_lists_by_day_and_marks_uploaded(self):
        a = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        self.sb.recording("hsdata_20261211_090000.dat", content=b"q" * 9)
        (self.sb.src / "notes.txt").write_text("not a recording")
        self.sb.ingest([a], self.sb.session())
        found = gchip.find_recordings([self.sb.src], self.sb.repo)
        self.assertEqual([f["name"] for f in found],
                         ["hsdata_20261210_140509.dat", "hsdata_20261211_090000.dat"])
        self.assertTrue(found[0]["uploaded_as"])
        self.assertIsNone(found[1]["uploaded_as"])
        self.assertIn("2026-12-11", gchip.format_found(found))

    def test_session_file_from_answers(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        regs = gchip.load_registries(self.sb.repo)
        base = dict(people=["HW", "XR"], animal="r101", device="gc5-1", system="labtools-fpga",
                    experiments=["none"], reference="tied", software="Lab Tools a4359c5", gain=1)
        with self.assertRaises(gchip.GchipError):                       # stimulation not answered
            gchip.build_session([rec], regs, **base)
        with self.assertRaises(gchip.GchipError):                       # new pattern, no description
            gchip.build_session([rec], regs, stim_pattern=str(self.pattern()), **base)
        with self.assertRaises(gchip.GchipError):                       # unknown animal
            gchip.build_session([rec], regs, nostim=True, **{**base, "animal": "rat7"})
        s = gchip.build_session([rec], regs, nostim=True, **base)
        self.assertEqual((s["date"], s["stimulation"]), ("2026-12-10", None))
        path = gchip.write_session(s, gchip.default_session_path([rec], s))
        self.assertEqual(path.name, "20261210_r101_gc5-1.session.json")
        with self.assertRaises(gchip.GchipError):                       # different answers
            gchip.write_session({**s, "reference": "floating"}, path)
        plans = gchip.ingest([rec], path, str(self.sb.dest), repo=self.sb.repo, dry_run=True)
        self.assertTrue(plans[0]["name"].startswith("20261210-140509_r101_gc5-1_nostim_none"))

    def test_add_takes_only_what_a_person_named(self):
        row = gchip.add_registry_row(self.sb.repo, "animal", "r102", {"species": "rat"})
        self.assertEqual(row["animal_id"], "r102")
        self.assertEqual((row["sex"], row["dob"], row["surgery_date"]), ("", "", ""))
        row = gchip.add_registry_row(self.sb.repo, "animal", "b9-9",
                                     {"species": "mouse", "sex": "f", "dob": "2026-01-02",
                                      "surgery_date": "2026-03-04"})
        self.assertEqual(row["sex"], "f")
        self.assertIn("r102", gchip.load_registries(self.sb.repo)["animals"])
        for kind, rid, vals in (("animal", "R103", {"species": "rat"}),      # upper case
                                ("animal", "unk", {"species": "rat"}),       # reserved
                                ("animal", "r102", {"species": "rat"}),      # exists
                                ("animal", "r104", {}),                      # species missing
                                ("device", "gc6-1", {"chip": "G-chip"}),     # probe missing
                                ("animal", "r105", {"species": "rat", "colour": "white"}),
                                ("animal", "r106", {"species": "rat", "sex": "male"}),
                                ("animal", "r107", {"species": "rat", "dob": "10/15/26"}),
                                ("animal", "r108", {"species": "rat", "surgery_date": "2026-02-30"}),
                                ("probe", "x1", {})):
            with self.subTest(kind=kind, rid=rid), self.assertRaises(gchip.GchipError):
                gchip.add_registry_row(self.sb.repo, kind, rid, vals)
        self.assertEqual(gchip.check(self.sb.repo), [])

    def test_wizard_end_to_end(self):
        pat = self.pattern()
        self.sb.recording("fpga_stim_20261210_141929.pkt", content=b"a" * 10)
        self.sb.recording("fpga_rest_20261210_150000.pkt", content=b"b" * 10)
        answers = iter([
            "",              # upload all 2 as one session? yes
            "HW, XR",        # people
            "r101",          # animal (by ID)
            "gc5-1",         # device
            "",              # system: suggested labtools-fpga
            "3",             # stimulation differs by run
            "y", str(pat), "left 52, code 15",    # run 1: yes, pattern, new description
            "n",             # run 2: no stimulation
            "none",          # experiments
            "n",             # nothing else differed
            "0", "2",        # gain: 0 is refused, then 2
            "reference tied to ground", "Lab Tools a4359c5", "",
            "y",             # upload these?
        ])
        printed = []
        rows = gchip.upload_wizard([str(self.sb.src)], self.sb.repo, str(self.sb.dest),
                                   inp=lambda prompt: next(answers), out=printed.append, git=False)
        self.assertEqual(len(rows), 2)
        self.assertIn("_stim-p", rows[0]["name"])
        self.assertIn("_nostim_", rows[1]["name"])
        self.assertTrue(any("Confirm code" in p for p in printed))
        spath = self.sb.src / "20261210_r101_gc5-1.session.json"
        self.assertEqual(json.loads(spath.read_text())["gain"], 2)
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])

    def test_wizard_no_means_nothing_uploaded(self):
        self.sb.recording("fpga_rest_20261210_150000.pkt", content=b"b" * 10)
        answers = iter(["", "HW", "1", "unk", "", "1", "none", "1", "tied", "LT abc", "", "n"])
        rows = gchip.upload_wizard([str(self.sb.src)], self.sb.repo, str(self.sb.dest),
                                   inp=lambda prompt: next(answers), out=lambda *_: None, git=False)
        self.assertEqual(rows, [])
        self.assertFalse(self.sb.dest.exists())

    def test_gain(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        regs = gchip.load_registries(self.sb.repo)
        base = dict(people=["HW"], animal="r101", device="gc5-1", system="labtools-fpga",
                    experiments=["none"], reference="tied", software="LT", nostim=True)
        for bad in (None, 0, -1, 1.5, True):                            # must be asked; whole number from 1
            with self.assertRaises(gchip.GchipError):
                gchip.build_session([rec], regs, gain=bad, **base)
        s = gchip.build_session([rec], regs, gain=2, **base)
        self.assertEqual(s["gain"], 2)
        self.assertAlmostEqual(gchip.uv_per_count(s), 0.4166 / 2)
        self.assertIsNone(gchip.uv_per_count({"gain": {"left": 110, "right": 108}}))
        self.assertIsNone(gchip.uv_per_count({}))                       # sessions before 20 Dec 2026
        self.assertTrue(gchip.validate_session({**s, "gain": "2"}, regs))
        q = [x["id"] for x in gchip.interview([rec], regs)["questions"]]
        self.assertIn("gain", q)
        # The files already give the gain (Lab Tools .info.json): kept as it is, not asked
        info = rec.with_name(rec.stem + ".info.json")
        info.write_text(json.dumps({"started": "2026-12-10 14:05:09", "gain": {"left": 110, "right": 108}}))
        self.assertNotIn("gain", [x["id"] for x in gchip.interview([rec], regs)["questions"]])
        s = gchip.build_session([rec], regs, **base)
        self.assertEqual(s["gain"], {"left": 110, "right": 108})
        self.assertEqual(gchip.validate_session(s, regs), [])
        with self.assertRaises(gchip.GchipError):                       # and not overridden
            gchip.build_session([rec], regs, gain=2, **base)

    def test_skill_installs_with_repo_path(self):
        home = self.sb.tmp / "home"
        dest = gchip.install_skill(home)
        text = dest.read_text()
        self.assertTrue(text.startswith("---\nname: gchip-upload\n"))
        self.assertIn(str(gchip.REPO), text)
        self.assertEqual(gchip.install_skill(home), dest)               # update in place
        dest.write_text("someone else's skill")
        with self.assertRaises(gchip.GchipError):
            gchip.install_skill(home)

    def test_command_line_refuses_without_code(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        s = self.sb.session(animal="none", device="unk")   # IDs the real registry has
        before = (ROOT / "catalog" / "catalog.csv").read_bytes()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = gchip.main(["ingest", str(rec), "--session", str(s), "--dest", str(self.sb.dest)])
        self.assertEqual(code, 2)
        self.assertIn("--confirm", err.getvalue())
        self.assertFalse(self.sb.dest.exists())
        self.assertEqual((ROOT / "catalog" / "catalog.csv").read_bytes(), before)


class ChipOnlyTests(unittest.TestCase):
    """No animal ID: the chip ID stands in for the animal and is written once (NAMING.md, 14 Dec 2026)."""

    def setUp(self):
        self.sb = Sandbox()

    def tearDown(self):
        self.sb.close()

    def test_short_form_round_trip(self):
        regs = gchip.load_registries(self.sb.repo)
        name = gchip.build_name(dt.datetime(2026, 12, 10, 14, 5, 9), "gc5-1", "gc5-1", "nostim", ["none"],
                                "labtools-fpga", 1, ".nwb")
        self.assertEqual(name, "20261210-140509_gc5-1_nostim_none_labtools-fpga_r01.nwb")
        f = gchip.parse_name(name)
        self.assertEqual((f["animal"], f["device"], f["chip_only"]), ("gc5-1", "gc5-1", True))
        self.assertEqual(gchip.validate_name(name, regs), [])
        self.assertFalse(gchip.parse_name("20261210-140509_r101_gc5-1_nostim_none_trodes_r01.dat")["chip_only"])
        self.assertNotEqual(gchip.validate_name(                                  # written twice
            "20261210-140509_gc5-1_gc5-1_nostim_none_labtools-fpga_r01.nwb", regs), [])
        self.assertNotEqual(gchip.validate_name(                                  # chip not registered
            "20261210-140509_gc9-9_nostim_none_labtools-fpga_r01.nwb", regs), [])

    def test_upload_and_check_with_chip_as_animal(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        rows = self.sb.ingest([rec], self.sb.session(animal="gc5-1", device="gc5-1"))
        self.assertEqual(rows[0]["path"], "raw/2026/20261210_gc5-1/20261210-140509_gc5-1_nostim_none_labtools-fpga_r01.dat")
        self.assertEqual((rows[0]["animal"], rows[0]["device"]), ("gc5-1", "gc5-1"))
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])
        rec2 = self.sb.recording("hsdata_20261210_150000.dat", started="2026-12-10 15:00:00", content=b"z" * 50)
        rows2 = self.sb.ingest([rec2], self.sb.session())                       # full form, same day
        self.assertTrue(rows2[0]["path"].startswith("raw/2026/20261210_r101_gc5-1/"))
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])

    def test_upload_folder_is_person_animal_session(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        rows = self.sb.ingest([rec], self.sb.session(), upload_dir="xiaorong_recording")
        self.assertEqual(rows[0]["path"], "xiaorong_recording/r101/20261210_r101_gc5-1/"
                         "20261210-140509_r101_gc5-1_nostim_none_labtools-fpga_r01.dat")
        folder = self.sb.dest / "xiaorong_recording" / "r101" / "20261210_r101_gc5-1"
        self.assertTrue((folder / "session.json").is_file())
        self.assertFalse((self.sb.dest / "raw").exists())
        # check finds the upload folder from the catalog, with or without being told
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest), "xiaorong_recording"), [])
        # chip standing in for the animal: the animal folder is the chip ID
        rec2 = self.sb.recording("hsdata_20261211_100000.dat", started="2026-12-11 10:00:00", content=b"y" * 60)
        rows2 = self.sb.ingest([rec2], self.sb.session(date="2026-12-11", animal="gc5-1", device="gc5-1"),
                               upload_dir="xiaorong_recording")
        self.assertTrue(rows2[0]["path"].startswith("xiaorong_recording/gc5-1/20261211_gc5-1/"))
        # the same content in someone else's folder is still refused
        dup = self.sb.src / "copy" / rec.name
        dup.parent.mkdir()
        dup.write_bytes(rec.read_bytes())
        (dup.parent / (dup.stem + ".info.json")).write_text(json.dumps({"started": "2026-12-10 14:05:09"}))
        with self.assertRaises(gchip.GchipError):
            self.sb.ingest([dup], self.sb.session(), upload_dir="howard_recording")
        # stray files and a session filed under the wrong animal are reported
        (folder / "notes.txt").write_text("x")
        wrong = self.sb.dest / "xiaorong_recording" / "r999" / "20261210_r101_gc5-1"
        wrong.mkdir(parents=True)
        (wrong / "session.json").write_text("{}")
        errs = gchip.check(self.sb.repo, str(self.sb.dest))
        self.assertTrue(any("notes.txt" in e for e in errs), errs)
        self.assertTrue(any("r999" in e and "animal" in e for e in errs), errs)

    def shank_session(self):
        """A Trodes session as rec2nwb_interp leaves it: the .rec in its folder, shank NWBs, extras."""
        folder = self.sb.src / "B4-NR3_20261210"
        recdir = folder / "B4-NR3_passive_20261210_122145.rec"
        (recdir / "B4-NR3_passive_20261210_122145.DIO").mkdir(parents=True)
        rec = recdir / "B4-NR3_passive_20261210_122145.rec"
        rec.write_bytes(b"trodes" * 100)
        for i in (1, 2):
            (recdir / "B4-NR3_passive_20261210_122145.DIO" /
             f"B4-NR3_passive_20261210_122145.dio_Controller_Din{i}.dat").write_bytes(bytes([i]) * 20)
        shanks = []
        for k in range(4):
            f = folder / f"B4-NR3_20261210sh{k}.nwb"
            f.write_bytes(gchip.HDF5_MAGIC + bytes([k]) * 50)
            shanks.append(str(f))
        (folder / "bad_channels.txt").write_text("12\n40\n")
        (folder / "conversion_list.txt").write_text("1. rec: 100 samples [nwb 0-99]\n")
        (folder / "B4_NR3_drifting_grating_exp_20261210_122157.txt").write_text("trial,ori\n1,0\n")
        extras = [str(recdir / "B4-NR3_passive_20261210_122145.DIO"), str(folder / "bad_channels.txt"),
                  str(folder / "conversion_list.txt"),
                  str(folder / "B4_NR3_drifting_grating_exp_20261210_122157.txt")]
        sess = self.sb.session(system="trodes", animal="gc5-1", device="gc5-1", stimulation="unk")
        return rec, shanks, extras, sess

    def test_shank_nwbs_go_up_in_place_of_the_recording(self):
        rec, shanks, extras, sess = self.shank_session()
        plans = gchip.ingest([rec], sess, str(self.sb.dest), "XR", repo=self.sb.repo, dry_run=True,
                             upload_dir="xiaorong_recording", shank_nwbs=shanks, extras=extras)
        text = gchip.format_plan(plans, gchip.load_session(sess), str(self.sb.dest), plans[0]["confirm"])
        self.assertIn("B4-NR3_20261210sh3.nwb", text)
        self.assertIn("bad_channels.txt", text)
        self.assertFalse(self.sb.dest.exists())                                   # name changes nothing
        rows = self.sb.ingest([rec], sess, upload_dir="xiaorong_recording", shank_nwbs=shanks, extras=extras)
        stem = "20261210-122145_gc5-1_stim-unk_none_trodes_r01"
        folder = self.sb.dest / "xiaorong_recording" / "gc5-1" / "20261210_gc5-1"
        self.assertEqual([r["name"] for r in rows], [f"{stem}.sh{k}.nwb" for k in range(4)])
        self.assertEqual(sorted(x.name for x in folder.iterdir()),
                         sorted([f"{stem}.sh{k}.nwb" for k in range(4)]
                                + [f"{stem}.meta.json", f"{stem}.files", "session.json"]))
        self.assertFalse(any(x.suffix == ".rec" for x in folder.rglob("*")))     # recording stays local
        self.assertEqual(sorted(x.name for x in (folder / f"{stem}.files").iterdir()), sorted([
            "B4-NR3_passive_20261210_122145.dio_Controller_Din1.dat",
            "B4-NR3_passive_20261210_122145.dio_Controller_Din2.dat", "bad_channels.txt",
            "conversion_list.txt", "B4_NR3_drifting_grating_exp_20261210_122157.txt"]))
        for k in range(4):
            self.assertEqual((folder / f"{stem}.sh{k}.nwb").read_bytes(), Path(shanks[k]).read_bytes())
        meta = json.loads((folder / f"{stem}.meta.json").read_text())
        self.assertEqual(meta["format"], "nwb-shanks")
        self.assertEqual(meta["original"]["sha256"], hashlib.sha256(rec.read_bytes()).hexdigest())
        self.assertEqual(len(meta["shanks"]), 4)
        self.assertEqual(len(meta["files"]), 5)
        self.assertEqual(gchip.check(self.sb.repo, str(self.sb.dest)), [])
        # the same recording again, in any folder and in any form, is refused
        with self.assertRaises(gchip.GchipError):
            gchip.ingest([rec], sess, str(self.sb.dest), "XR", repo=self.sb.repo, dry_run=True)
        with self.assertRaises(gchip.GchipError):
            gchip.ingest([rec], sess, str(self.sb.dest), "XR", repo=self.sb.repo, dry_run=True,
                         upload_dir="other_recording", shank_nwbs=shanks)
        # find says it is uploaded
        found = gchip.find_recordings([rec.parent.parent], self.sb.repo)
        self.assertEqual(len(found), 1)                                    # DIO .dat files are not recordings
        self.assertTrue(found[0]["uploaded_as"].endswith(".sh0.nwb"))
        # a stray file in .files/ without its meta is reported
        (folder / f"{stem}.meta.json").rename(folder / "moved.txt")
        self.assertTrue(any(".meta.json is missing" in e for e in gchip.check(self.sb.repo, str(self.sb.dest))))

    def test_shank_nwbs_must_be_complete_and_real(self):
        rec, shanks, extras, sess = self.shank_session()
        def plan(sh, **kw):
            return gchip.ingest([rec], sess, str(self.sb.dest), "XR", repo=self.sb.repo, dry_run=True,
                                upload_dir="xiaorong_recording", shank_nwbs=sh, **kw)
        for bad in (shanks[1:], shanks[:2] + shanks[3:], shanks + shanks[:1]):    # sh0 / sh2 missing, twice
            with self.assertRaises(gchip.GchipError):
                plan(bad)
        Path(shanks[3]).write_bytes(b"not hdf5")
        with self.assertRaises(gchip.GchipError):
            plan(shanks)
        Path(shanks[3]).write_bytes(gchip.HDF5_MAGIC + b"ok")
        with self.assertRaises(gchip.GchipError):                                 # the recording as an extra
            plan(shanks, extras=[str(rec)])
        with self.assertRaises(gchip.GchipError):                                 # not with lossless --nwb
            plan(shanks, nwb=True)
        other = self.sb.recording("hsdata_20261210_150000.dat", started="2026-12-10 15:00:00")
        with self.assertRaises(gchip.GchipError):                                 # one recording at a time
            gchip.ingest([rec, other], sess, str(self.sb.dest), "XR", repo=self.sb.repo, dry_run=True,
                         shank_nwbs=shanks)

    def test_upload_folder_name_is_checked(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        for bad in ("raw", "incoming", "derived", "a/b", "../up", "has space"):
            with self.assertRaises(gchip.GchipError, msg=bad):
                gchip.ingest([rec], self.sb.session(), str(self.sb.dest), "HW", repo=self.sb.repo,
                             dry_run=True, upload_dir=bad)

    def test_move_never_takes_from_an_upload_folder(self):
        rec = self.sb.recording("hsdata_20261210_140509.dat", started="2026-12-10 14:05:09")
        rows = self.sb.ingest([rec], self.sb.session(), upload_dir="xiaorong_recording")
        stored = self.sb.dest / rows[0]["path"]
        with self.assertRaises(gchip.GchipError):
            gchip.ingest([stored], self.sb.session(), str(self.sb.dest), "HW", repo=self.sb.repo,
                         dry_run=True, move=True)
        self.assertTrue(stored.is_file())

if __name__ == "__main__":
    unittest.main()
