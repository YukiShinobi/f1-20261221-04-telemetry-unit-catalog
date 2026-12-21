import json
from pathlib import Path
import tempfile
import unittest

from catalog import bundle, compare, convert, load, publish, scan

A = Path("release-a.json").read_bytes()
B = Path("release-b.json").read_bytes()
DATA = Path("synthetic.csv").read_bytes()


class CatalogTests(unittest.TestCase):
    def test_rename_and_tighter_speed_limit(self):
        changes = compare(load(A), load(B))
        self.assertEqual(changes["speed"], ["renamed", "convert", "limits_changed"])
        self.assertEqual(changes["coolant"], ["convert"])
        self.assertEqual(changes["pressure"], ["added"])
        self.assertEqual(changes["gear"], ["removed"])
        self.assertEqual(compare(load(A), load(A)), {})

    def test_dimension_change_blocks_export(self):
        old = b'{"speed":["v","bar",0,100]}'
        new = b'{"speed":["v","km/h",0,100]}'
        self.assertEqual(compare(load(old), load(new)), {"speed": ["incompatible"]})
        with self.assertRaisesRegex(ValueError, "dimensions"):
            bundle(old, b"v\n20\n", new)

    def test_catalogue_collisions_and_invalid_limits(self):
        for raw in ('"a":["v","s",0,1],"a":["w","s",0,1]',
                    '"a":["v","s",0,1],"b":["v","ms",0,1]',
                    '"a":["v","rps",0,1]', '"a":["v","s",2,1]',
                    '"a":["v","s",0,NaN]'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                load("{" + raw + "}")

    def test_audit_keeps_zero_separate_from_missing(self):
        rows = b"lap,clock,v,gas,brake,gear,water\n" + b"".join(
            f"1,0,{v},1,0,1,180\n".encode() for v in ("", "NaN", "121", "0", "20", "1_0"))
        result, _ = scan(load(A), rows)
        self.assertEqual(result["channels"]["speed"], dict(valid=2, missing=1, invalid=2,
                         outside=1, min=0, max=20, first_bad_line=2))

    def test_conversions(self):
        for value, src, dst, expected in [(212, "F", "K", 373.15), (0, "C", "F", 32),
                                           (1, "mph", "km/h", 1.609344),
                                           (200000, "Pa", "bar", 2), (0.07, "fraction", "%", 7)]:
            self.assertEqual(convert(value, src, dst), expected)
            self.assertAlmostEqual(convert(expected, dst, src), value)

    def test_release_export_uses_stable_id_and_target_order(self):
        target = b'{"coolant":["temp","C",0,120],"time":["t","s",0,3600]}'
        self.assertEqual(bundle(A, DATA.replace(b"3,\n", b"3,32\n"), target)["session.csv"]
                         .splitlines()[:4], [b"temp,t", b"100,0", b"100,0.5", b"0,1"])
        with self.assertRaisesRegex(ValueError, "missing sensor pressure"):
            bundle(A, DATA, B)

    def test_target_limit(self):
        with self.assertRaisesRegex(ValueError, "target limits"):
            bundle(A, DATA, b'{"speed":["kph","km/h",0,175]}')

    def test_replay_clock_and_required_fields(self):
        for bad in [DATA.replace(b"500,45", b"0,45"), DATA.replace(b"500,45", b"500,"),
                    DATA.replace(b"4,212", b"4.2,212"), DATA.replace(b"1,0,50", b"2,0,50"),
                    DATA.replace(b"gas,", b"v,"), DATA.replace(b"1,0,50", b"1,50")]:
            with self.assertRaises(ValueError):
                bundle(A, bad)

    def test_manifest_and_replay(self):
        files = bundle(A, DATA)
        self.assertEqual(files["session.csv"].splitlines()[2], b"1,0.5,162,0,70,4")
        manifest = json.loads(files["manifest.json"])
        self.assertEqual(manifest["profile"]["channels"]["coolant"]["missing"], 1)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "export"
            publish(files, dest, False)
            publish(files, dest, True)
            with self.assertRaises(FileExistsError):
                publish(files, dest, False)
            with self.assertRaisesRegex(ValueError, "manifest"):
                publish(bundle(A + b" ", DATA), dest, True)
            (dest / "session.csv").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "session.csv"):
                publish(files, dest, True)
