"""Synthetic CSV only. No simulator, input file, clipboard or network."""

from decimal import localcontext
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_retention as retention
import core_wave as wave


@unittest.skipUnless(sys.platform == "win32", "Windows scratch volume policy")
class WaveScratch(unittest.TestCase):
    def test_local_drive_types_only(self):
        root = Path(r"R:\synthetic\scratch")
        for kind in (2, 3, 6):
            with self.subTest(kind=kind), patch.object(retention, "_drive", return_value=kind) as drive:
                self.assertEqual(retention.Scratch(root).root, root)
                drive.assert_called_once_with(root.anchor)
        for kind in (0, 1, 4, 5):
            with self.subTest(kind=kind), patch.object(retention, "_drive", return_value=kind):
                with self.assertRaises(ValueError):
                    retention.Scratch(root)
        with patch.object(retention, "_drive") as drive, self.assertRaises(ValueError):
            retention.Scratch(r"\\server\share\scratch")
        drive.assert_not_called()

    def test_remapped_remote_drive_rejected_before_access(self):
        with patch.object(retention, "_drive", side_effect=[2, 4]), patch.object(Path, "lstat") as access:
            scratch = retention.Scratch(r"R:\synthetic\scratch")
            with self.assertRaises(ValueError):
                scratch.status("P-" + "0" * 32)
            access.assert_not_called()


class WaveSummary(unittest.TestCase):
    def test_exact_bytes_signed_values_and_first_tied_extremum(self):
        text = '\ufeffTime [us],"V(out,ref) [V]",I(R1) (mA),sense\r\n-2,1,-5,1e-3\r\n0,3,-1,+2\r\n2,3,-8,-.5\r\n'
        data = wave.summarize(text)
        self.assertEqual(data["schema"], "aw.core.wave.v1")
        self.assertEqual(data["unit"], "s")
        self.assertEqual(data["count"], 3)
        self.assertEqual(data["digest"], sha256(text.encode("utf-8")).hexdigest())
        self.assertNotEqual(data["digest"], wave.summarize(text.replace("\r\n", "\n"))["digest"])
        self.assertEqual(data["t"], [-2e-6, 0, 2e-6])
        a, b, c = data["series"]
        self.assertEqual((a["name"], a["unit"], a["atMax"], a["max"]), ("V(out,ref)", "V", 0, 3))
        self.assertEqual((b["name"], b["unit"], b["atMin"], b["min"]), ("I(R1)", "mA", 2e-6, -8))
        self.assertEqual(b["values"], [-5, -1, -8])
        self.assertEqual((b["max"], b["final"]), (-1, -8))
        self.assertEqual(c["values"], [0.001, 2, -0.5])
        self.assertEqual(c["unit"], "")
        json.dumps(data, allow_nan=False)

    def test_supported_time_headers_and_spice_traces(self):
        for label, factor in (
            ("t", 1),
            ("TIME", 1),
            ("time(s)", 1),
            ("Time / ms", 1e-3),
            ("t [us]", 1e-6),
            ("时间(µs)", 1e-6),
            ("Time [μs]", 1e-6),
            ("t_ns", 1e-9),
            ("time(ps)", 1e-12),
            ("T (S)", 1),
            ("TIME [MS]", 1e-3),
            ("Time / US", 1e-6),
            ("t_NS", 1e-9),
            ("时间 PS", 1e-12),
        ):
            with self.subTest(label=label):
                data = wave.summarize(f"{label},V(out),I(R1),bias(mV),data[0]\n0,1,2,3,4\n2,2,1,4,3")
                self.assertEqual(data["t"], [0, factor * 2])
                self.assertEqual(
                    [(s["name"], s["unit"]) for s in data["series"]],
                    [("V(out)", ""), ("I(R1)", ""), ("bias", "mV"), ("data[0]", "")],
                )

    def test_scale_decimal_time_before_rounding_to_seconds(self):
        # These distinct times both round to 1.0 when read as binary microseconds.
        with localcontext() as context:
            context.prec = 6
            data = wave.summarize("t(us),v\n1,0\n1.0000000000000001,3")
        self.assertEqual(data["t"], [1e-6, 1.0000000000000001e-6])
        self.assertEqual(data["series"][0]["atMax"], data["t"][1])
        # When the second values really coincide, strict ordering still applies.
        with self.assertRaisesRegex(ValueError, "递增"):
            wave.summarize("t(us),v\n1,0\n1.00000000000000001,3")

    def test_signed_zeros_are_canonical_in_samples_and_statistics(self):
        text = "t(ns),v\n-0.0,-0\n3,-0.00e-7"
        data = wave.summarize(text)
        channel = data["series"][0]
        self.assertEqual(data["t"], [0, 3e-9])
        stats = [channel[k] for k in ("min", "max", "atMin", "atMax", "final")]
        for value in (data["t"][0], *channel["values"], *stats):
            self.assertEqual(math.copysign(1, value), 1)
        self.assertEqual(data["digest"], sha256(text.encode()).hexdigest())

    def test_reject_unsafe_integers_and_unrepresentable_scaled_times(self):
        for rows in (
            "0,9007199254740992\n1,9007199254740993",
            "0,1\n1,-9.007199254740992e15",
            "0,1\n1,1e101",
            "0,1\n9007199254740992000000000,2",
            "0,1\n1e-320,2",
            "0,1\n1e999999999999999999999999999,2",
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                wave.summarize("t(ns),v\n" + rows)
        data = wave.summarize("t(ns),v\n0,-9007199254740991\n10000000000000000,9007199254740991")
        self.assertEqual(data["t"], [0, 1e7])
        self.assertEqual(data["series"][0]["values"], [-(2**53 - 1), 2**53 - 1])

    def test_all_eight_traces_share_original_rows_and_global_extrema(self):
        header = "time(ns)," + ",".join(f"signal{i} [V]" for i in range(8))
        at = [(23 + i * 29, 1103 + i * 61) for i in range(8)]
        rows = []
        for i in range(3103):
            values = [
                100 + j if i == peak else -100 - j if i == pit else (i + j) % 7
                for j, (peak, pit) in enumerate(at)
            ]
            rows.append((i * i + i, values))
        text = header + "\n" + "\n".join(",".join(map(str, [t, *values])) for t, values in rows)
        result = wave.summarize(text)
        self.assertEqual(result, wave.summarize(text))
        self.assertEqual(result["count"], len(rows))
        t = result["t"]
        self.assertLessEqual(len(t), 600)
        self.assertEqual(t, sorted(set(t)))
        self.assertEqual((t[0], t[-1]), (0, float(f"{rows[-1][0]}e-9")))
        source = {float(f"{time}e-9"): values for time, values in rows}
        for i, s in enumerate(result["series"]):
            peak, pit = at[i]
            self.assertEqual(s["values"], [source[stamp][i] for stamp in t])
            self.assertEqual(s["atMin"], float(f"{rows[pit][0]}e-9"))
            self.assertEqual(s["atMax"], float(f"{rows[peak][0]}e-9"))
            self.assertIn(s["atMin"], t)
            self.assertIn(s["atMax"], t)
            self.assertEqual((s["min"], s["max"]), (-100 - i, 100 + i))
            self.assertEqual(s["final"], rows[-1][1][i])

    def test_turn_prominence_uses_full_runs_and_both_plateau_edges(self):
        samples = [0, 1, 3, 6, 6, 5, 4, 2, 2, 4, 3]
        self.assertEqual(list(wave._turns(samples)), [(4, 3), (4, 4), (2, 7), (2, 8), (1, 9)])
        self.assertEqual(list(wave._turns([0, 0, 1, 1, 2, 3, 3])), [])

    def test_local_spike_and_plateau_preserve_times(self):
        spikes = {91: 9, 92: -8, 93: 4, 94: -2, 1243: 3, 1244: 3, 1245: 3}
        text = "t,gate\n" + "\n".join(f"{i},{spikes.get(i, 0)}" for i in range(2400))
        result = wave.summarize(text)
        chosen = dict(zip(result["t"], result["series"][0]["values"], strict=True))
        for i in (91, 92, 93, 94, 1243, 1245):
            self.assertEqual(chosen[i], spikes[i])

    def test_flat_and_boundary_lengths(self):
        for count in (2, 599, 600, 601, 900):
            result = wave.summarize("t,X,Y\n" + "\n".join(f"{i},1,{-i}" for i in range(count)))
            self.assertEqual(len(result["t"]), min(count, 600))
            self.assertEqual(result["series"][0]["atMax"], 0)
            self.assertEqual(result["series"][1]["final"], 1 - count)
            if count <= 600:
                self.assertEqual(result["t"], list(range(count)))

    def test_reject_bad_headers_and_column_counts(self):
        for data in (
            "",
            "t\n0\n1",
            "seconds,X",
            "index,Y",
            "time(fs),out",
            "time(ps),T [NS]",
            "t (V),I",
            "time,",
            "t , [V]",
            "t,x,x",
            "t,x [V],X(V)",
            "time(s),time",
            "t,=SUM(A1)",
            "time,@command",
            "time," + ",".join("abcdefghi"),
        ):
            with self.subTest(text=data), self.assertRaises(ValueError):
                wave.summarize(data + "\n0,1\n1,2\n")

    def test_missing_decreasing_duplicate_and_invalid_rows(self):
        for values in (
            "",
            "0,1",
            "0,1\n0,2",
            "0,1\n-1,2",
            "0,1\n\n2,2",
            "0,1\n2",
            "0,1\n2,",
            '0,1\n2,"missing',
            "0,1\n2,2,3",
            "0,1\n2," + "8" * 101,
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                wave.summarize("time(s),out\n" + values)

    def test_nonfinite_and_expressions_rejected(self):
        for value in (
            "inf",
            "-Infinity",
            "nan",
            "1e309",
            "1e-9999",
            "2_000",
            "=3+4",
            "+2+3",
            "-SUM(A1)",
            "1/2",
            "1k",
            "1+2j",
            "0x10",
            "null",
            "--2",
            "@TEST",
        ):
            for row in (f"1,{value}", f"{value},1"):
                with self.subTest(row=row), self.assertRaises(ValueError):
                    wave.summarize("time,out\n0,1\n" + row)

    def test_limits_and_text_only_contract(self):
        for invalid in (
            None,
            123,
            b"t,Y\n0,1\n1,2",
            Path("fake.csv"),
            "time,v\n0,1\n1,\ud800",
        ):
            with self.assertRaises(ValueError):
                wave.summarize(invalid)
        with patch.object(wave, "MAX_ROWS", 2), self.assertRaises(ValueError):
            wave.summarize("time,v\n0,1\n1,2\n2,3")
        text = "时间,电压\n0,1\n1,2"
        with patch.object(wave, "MAX_BYTES", len(text)), self.assertRaises(ValueError):
            wave.summarize(text)
        with patch("builtins.open", side_effect=AssertionError("unexpected file read")):
            self.assertEqual(wave.summarize(text)["count"], 2)


if __name__ == "__main__":
    unittest.main()
