"""End-to-end, offline tests. Use only disposable inputs and installation roots."""
import ast
from contextlib import closing, redirect_stderr, redirect_stdout
import csv
from hashlib import sha256
from html.parser import HTMLParser
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

STAFF = Path(__file__).resolve().parents[1]
ROOT = STAFF.parent
TOOLS = ROOT / "EDA导出工具"
GEO = TOOLS / "virtuoso_to_aw.py"
WAVE = TOOLS / "spectre_to_aw_csv.py"
INSTALLER = ROOT / "安装AI技能.py"
DRAWING = TOOLS / "模板" / "原理图与版图标准模板.geometry.json"
CSV = TOOLS / "模板" / "仿真波形标准模板.csv"
SKILL = ROOT / "ai-skills" / "pmic-workbench"

sys.path.insert(0, str(STAFF))
import core_capture
import core_review
import core_wave
import jobs
import server


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def primitive_count(data):
    count = 0
    for name in ("layout", "schematic"):
        view = data.get(name, {})
        count += len(view.get("shapes", []))
        count += sum(1 + len(inst.get("shapes", [])) for inst in view.get("instances", []))
    return count


class Sandbox(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.home = self.work / "测试 HOME"
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")

    def cli(self, script, *args, success=True):
        cmd = [script] if script.suffix == ".cmd" else [sys.executable, "-B", "-X", "utf8", script]
        proc = subprocess.run([*cmd, *args], cwd=self.work, env=self.env, encoding="utf-8",
                              capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode == 0, success, proc.stdout + proc.stderr)
        return proc

    def make(self, name, text):
        path = self.work / name
        path.write_bytes(text.encode("utf-8"))
        return path


class TransientValidationTests(Sandbox):
    def waveform(self, name, text, *args, reject=None):
        source = self.make(name, text)
        out = self.work / (name + ".out.csv")
        proc = self.cli(WAVE, "--input", source, "--output", out, *args, success=reject is None)
        if reject is not None:
            self.assertIn(reject, proc.stderr)
            self.assertFalse(out.exists())
            self.assertFalse(Path(str(out) + ".source.json").exists())
            return
        return core_wave.summarize(out.read_text(encoding="utf-8")), proc.stderr

    def test_non_time_units_round_trip_without_reusing_the_axis_name(self):
        for i, columns in enumerate((["T [degC]"], ["time [V]"], ["T [K]", "time [V]"])):
            with self.subTest(columns=columns):
                header = ",".join(["time [s]", *columns])
                data, _ = self.waveform(f"time-{i}.csv", header + "\n0" + ",1" * len(columns)
                                        + "\n2" + ",3" * len(columns))
                self.assertEqual(data["t"], [0, 2])
                self.assertEqual([f"{s['name']} [{s['unit']}]" for s in data["series"]], columns)
                for series in data["series"]:
                    self.assertEqual(series["values"], [1, 3])
        self.waveform("all.csv", "time [s],time [V],T [K],时间 [A]\n0,1,2,3\n1,4,5,6\n",
                      reject="全部时间轴名称")

    def test_unit_conversion_and_dialects(self):
        table = ('time [us],ILOAD [mA],IIN [A],VOUT [mV],T_DIE,"V(a;b) [V]"\n'
                 '0,1mA,1mA,1V,27,1M\n1us,1A,2,1mV,28,1m\n2000ns,1m,1uA,1,29,1meg\n')
        for mode, mega in (("auto", 1e6), ("spectre", 1e6), ("spice", 1e-3)):
            data, _ = self.waveform(mode + ".csv", table, "--dialect", mode)
            self.assertEqual(data["t"], [0, 1e-6, 2e-6])
            values = {item["name"]: item["values"] for item in data["series"]}
            self.assertEqual(values["ILOAD"], [1, 1000, 1])
            self.assertEqual(values["IIN"], [.001, 2, 1e-6])
            self.assertEqual(values["VOUT"], [1000, 1, 1])
            self.assertEqual(values["T_DIE"], [27, 28, 29])
            self.assertEqual(values["V(a;b)"], [mega, .001, 1e6])
        for sample in ("1,1mA", "1V,1", "1,1ms"):
            self.waveform("wrong.csv", "time,VOUT [V]\n0,2\n" + sample, reject="量纲")
        table = 'time;"A;B [A]"\n0;1mA\n1;1A\n'
        data, _ = self.waveform("semicolon.csv", table)
        self.assertEqual(data["series"][0]["name"], "A;B")
        data, _ = self.waveform("temp.csv", "time,T_DIE [K]\n0,300K\n1,301K\n")
        self.assertEqual(data["series"][0]["values"], [300, 301])

    def test_atto_scale_and_explicit_ampere(self):
        table = ("time [as],ISD [A],IQ [uA],ILOAD [mA],VOUT [V]\n"
                 "0,120a,120a,1A,50a\n2,1A,2uA,1mA,50f\n")
        for dialect in ("spectre", "spice"):
            with self.subTest(dialect=dialect):
                data, _ = self.waveform(dialect + "-atto.csv", table, "--dialect", dialect)
                self.assertEqual(data["t"], [0, 2e-18])
                self.assertEqual({s["name"]: s["values"] for s in data["series"]}, {
                    "ISD": [1.2e-16, 1], "IQ": [1.2e-10, 2], "ILOAD": [1000, 1],
                    "VOUT": [5e-17, 5e-14]})
        self.waveform("ampere.csv", "time,VOUT [V]\n0,0\n1,1A\n", reject="量纲")

    def test_engineering_suffix_for_phase_levels_and_slew(self):
        number = runpy.run_path(str(WAVE))["number"]
        for unit in ("deg", "dB", "dBm", "ppm", "rad", "°", "C", "%", "V/us", "V/µs",
                     "V/μs", "V/ns", "V/ms", "V/s", "A/us", "A/µs", "A/ns"):
            with self.subTest(unit=unit):
                self.assertEqual(number("500m", "spectre", unit), .5)
        self.assertEqual(number("500mV/µs", "spectre", "V/us"), .5)
        with self.assertRaisesRegex(ValueError, "量纲"):
            number("500mA/us", "spectre", "V/us")

    def test_psf_requires_one_time_sweep_and_declared_channels(self):
        psf = ('HEADER\nSWEEP\n"time" "sweep"\nTRACE\n"out" "potential"\nVALUE\n'
               '"time" 0 "out" 1M\n"time" 1n "out" 1m\nEND\n')
        data, _ = self.waveform("tran.psf", psf)
        self.assertEqual(data["series"][0]["values"], [1e6, .001])
        props = psf.replace('"sweep"', '"sweep" PROP(\n"units" "s"\n)').replace(
            '"potential"', '"potential" PROP(\n"units" "V"\n)')
        self.assertEqual(self.waveform("props.psf", props)[0]["series"], data["series"])
        milli = props.replace('"s"', '"ms"').replace('"time" 1n', '"time" 1')
        self.assertEqual(self.waveform("milli.psf", milli)[0]["t"], [0, .001])
        for axes in ('"temp" "sweep"', '"time" "sweep"\n"param" "sweep"', '"time" "sweep" "temp" "sweep"',
                     '"time" "sweep" PROP("units" "s") "temp" "sweep"', '"time" "voltage"',
                     '"time" "sweep" PROP("units" "V")', ''):
            self.waveform("axes.psf", psf.replace('"time" "sweep"', axes), reject="SWEEP")
        missing = psf.replace("VALUE", '"missing" "current"\nVALUE')
        self.waveform("missing.psf", missing, "--signals", "out", reject="missing")
        self.waveform("units.psf", psf.replace("1M", "1mA"), reject="量纲")
        self.waveform("limit.psf", psf, "--max-input-points", "1", reject="输入总采样点")

    def test_psf_scalar_type_units_and_missing_unitless_trace(self):
        psf = '''HEADER
TYPE
"node" FLOAT DOUBLE PROP( "units" "V" )
"branch" FLOAT DOUBLE PROP(
"units" "A"
)
SWEEP
"time" "sweep"
TRACE
"out" "node"
"load" "branch"
VALUE
"time" 0 "out" 1 "load" 1mA
"time" 1n "out" 2 "load" 0
END
'''
        for i, scalar in enumerate(("FLOAT DOUBLE", "FLOAT", "DOUBLE")):
            data, _ = self.waveform(f"scalar{i}.psf", psf.replace("FLOAT DOUBLE", scalar))
            self.assertEqual([(s["name"], s["unit"], s["values"]) for s in data["series"]],
                             [("out", "V", [1, 2]), ("load", "A", [.001, 0])])
        self.waveform("wrong.psf", psf.replace("1mA", "1mV"), reject="量纲")
        self.waveform("missing.psf", psf.replace("VALUE", '"lost" "other"\nVALUE'),
                      "--signals", "out", reject="lost")

    def test_psf_sweep_resolves_type_and_rejects_conflicting_units(self):
        psf = ('HEADER\nTYPE\n"sweep" FLOAT DOUBLE PROP("units" "ns")\nSWEEP\n"time" "sweep"'
               '\nTRACE\n"out" "potential"\nVALUE\n"time" 0 "out" 1\n"time" 2 "out" 3\nEND\n')
        inline = psf.replace('\nTRACE', ' PROP(\n"units" "ns"\n)\nTRACE')
        for i, text in enumerate((psf, inline, psf.replace('"sweep"', '"time_base"'))):
            data, _ = self.waveform(f"sweep{i}.psf", text)
            self.assertEqual(data["t"], [0, 2e-9])
        equivalent = inline.replace('"ns"', '"us"', 1).replace('"ns"', '"µs"')
        self.assertEqual(self.waveform("alias.psf", equivalent)[0]["t"], [0, 2e-6])
        for unit in ("V", "Hz", "s", "us"):
            with self.subTest(unit=unit):
                self.waveform("bad-axis.psf", inline.replace('"ns"', f'"{unit}"', 1), reject="TYPE")

    def test_psf_inline_units_and_property_value_parity(self):
        psf = ('HEADER\nTYPE\n"node" FLOAT DOUBLE PROP("units" "V")\nSWEEP\n'
               '"time" "ms" PROP("desc" "units")\nTRACE\n"out" "node" PROP("desc" "unit")\n'
               'VALUE\n"time" 0 "out" 0\n"time" 2 "out" 1mV\nEND\n')
        nested = psf.replace('"desc" "units"', '"desc" "units" "extra" ("unit" ("s"))\n"units" "ms"')
        for i, sample in enumerate((psf, nested)):
            data, _ = self.waveform(f"props{i}.psf", sample)
            self.assertEqual(data["t"], [0, .002])
            self.assertEqual(data["series"][0]["values"], [0, .001])
        self.waveform("inline.psf", psf.replace('"desc" "units"', '"units" "ns"'), reject="SWEEP")
        self.waveform("nested.psf", nested.replace('"units" "ms"', '"units" "ns"'), reject="SWEEP")
        self.waveform("trace.psf", psf.replace('"desc" "unit"', '"units" "mV"'), reject="TRACE")

    def test_viva_explicit_header_must_agree_with_channel_metadata(self):
        text = ";VOUT\n;X,Y\n;time,Voltage\n;s,V\ntime [s],{}\n0,0\n1,1\n"
        for header in ("freq [Hz],ILOAD [mA]", "vdc [V],ILOAD [mA]", "time [s]", "X,Y,X"):
            with self.subTest(header=header):
                self.waveform("wrong-axis.vcsv", text.replace("time [s],{}", header),
                              reject="ViVA 表头与注释元数据不一致。")
        for col in ("ILOAD [mA]", "ILOAD [V]", "VOUT [mA]", "VOUT [mV]", "y0 [mV]"):
            with self.subTest(column=col):
                self.waveform("bad-header.vcsv", text.format(col), reject="VOUT")
        self.waveform("xy.vcsv", text.replace("time [s]", "X [s]").format("Y [A]"), reject="VOUT")
        self.waveform("xy-time.vcsv", text.replace("time [s]", "X [ns]").format("Y [V]"), reject="时间轴")
        xy, _ = self.waveform("bare-xy.vcsv", text.replace("time [s]", "X").format("Y"))
        self.assertEqual(xy["series"][0]["name"], "VOUT")
        for i, col in enumerate((" vOut [V]", "Y0 [V]", "value")):
            data, _ = self.waveform(f"good-header{i}.vcsv", text.format(col))
            self.assertEqual((data["series"][0]["name"], data["series"][0]["unit"]), ("VOUT", "V"))
        two = (";VIN;VOUT\n;X,Y;X,Y\n;time,Voltage;time,Voltage\n;s,V;s,V\n"
               "time [s],VIN [V],time [s],VOUT [mV]\n0,0,0,0\n1,1,1,1\n")
        self.waveform("second.vcsv", two, "--signals", "VIN", reject="VOUT")

    def test_viva_comma_semicolon_groups(self):
        viva = (';Version,1,0\n;/out,; /in\n;X, Y,; X, Y\n;Re, Re,; Re, Re\n'
                ';time, V,; time, V\n;s, V,; s, V\n0,0,0,5\n1n,2,1n,4\n')
        for i, (raw, expected) in enumerate((("/out", "/out"), ('"a,;b,"', "a,;b,"),
                                            ("V(out,ref)", "V(out,ref)"))):
            header = viva.replace("/out", raw)
            data, _ = self.waveform(f"groups{i}.vcsv", header.replace(",; ", ", ; ") if i else header)
            self.assertEqual([(s["name"], s["unit"], s["values"]) for s in data["series"]],
                             [(expected, "V", [0, 2]), ("/in", "V", [5, 4])])

    def test_probe_names_and_attached_units(self):
        names = ['ID(M_HS)', 'ID(M_LS)', 'VGS(M1)', 'VDC("/out")', 'IDC("/V0/PLUS")',
                 'gain(/V)', 'V(V)', 'I(A)']
        source = self.work / "probes.csv"
        with source.open("w", encoding="utf-8", newline="") as file:
            csv.writer(file).writerows([["time", *names], range(9), range(1, 10)])
        out = self.work / "out.csv"
        self.cli(WAVE, "--input", source, "--output", out, "--write-source-meta")
        with out.open(encoding="utf-8", newline="") as file:
            self.assertEqual(next(csv.reader(file))[1:], names)
        self.assertEqual([(s["name"], s["unit"]) for s in read_json(str(out) + ".source.json")["series"]],
                         [(n, "") for n in names])
        label = runpy.run_path(str(WAVE))["label"]
        for name in ("P(W)", "VT(V)", "it(A)", "bias(1V)", "ID(a,b)", "X(V/Hz/s)", "X(Volt)"):
            self.assertEqual((label(name).name, label(name).unit), (name, ""))
        for unit in ("mV", "V/us", "megOhm", "MHz", "µA", "μF", "kΩ", "dBm", "°C", "%", "rad"):
            trace = label(f"bias({unit})")
            self.assertEqual((trace.name, trace.unit), ("bias", unit))
        data, _ = self.waveform("units.csv", "time,X(V),bias(mV),VOUT (V),I(R1) (mA),V (counts)\n"
                                "0,1,2,3,4,5\n1,2,3,4,5,6\n")
        self.assertEqual([(s["name"], s["unit"]) for s in data["series"]],
                         [("X", "V"), ("bias", "mV"), ("VOUT", "V"), ("I(R1)", "mA"), ("V", "counts")])

    def test_auto_spaced_csv_and_differential_print_header(self):
        for i, sep in enumerate((" , ", " ; ", " ,", " ;")):
            raw = f"time [us]{sep}VIN [V]{sep}VOUT [V]\n0,5,0\n1,5,2\n".replace(",", sep.strip())
            data, _ = self.waveform(f"spaces{i}.csv", raw, "--format", "auto")
            self.assertEqual(data["t"], [0, 1e-6])
            self.assertEqual([(s["name"], s["values"]) for s in data["series"]],
                             [("VIN", [5, 5]), ("VOUT", [0, 2])])
        data, _ = self.waveform("diff.txt", "time V(out,ref) I(R1) (mA)\n0 1 2\n1 3 4\n")
        self.assertEqual([(s["name"], s["unit"]) for s in data["series"]],
                         [("V(out,ref)", ""), ("I(R1)", "mA")])

    def test_viva_rejects_dc_partial_axes_and_stitched_blocks(self):
        viva = (';Version,1,0\n;"V(a;b)";ILOAD\n;X,Y;X,Y\n;Re,Re;Re,Re\n'
                ';time,Voltage;time,Current\n;s,V;ns,mA\n0,1M,0,1mA\n1n,1m,1,1A\n')
        data, _ = self.waveform("tran.vcsv", viva)
        self.assertEqual(data["series"][0]["name"], "V(a;b)")
        self.assertEqual(data["series"][0]["values"], [1e6, .001])
        self.assertEqual(data["series"][1]["values"], [1, 1000])
        diff, _ = self.waveform("diff.vcsv", viva.replace('"V(a;b)"', 'V(out,ref)'))
        self.assertEqual(diff["series"][0]["name"], "V(out,ref)")
        for axis in ("voltage", "current", "temp", "frequency"):
            self.waveform("dc.vcsv", viva.replace("time,Current", axis + ",Current"), reject="时间轴")
        for bad in (viva.replace(";time,Voltage;time,Current\n", ""), viva.replace(";s,V;ns,mA\n", ""),
                    viva.replace("ns,mA", "V,mA"), "VOUT X,VOUT Y\n0,0\n1,1\n"):
            self.waveform("units.vcsv", bad, reject="时间单位")
        self.waveform("multi.vcsv", viva + viva, reject="拼接")
        self.waveform("mixed.vcsv", "time [s],out [V],DC X [V],DC Y [A]\n0,0,0,0\n1,1,1,1",
                      reject="时间轴")
        self.waveform("masked.vcsv", ";I\n;X,Y\n;Voltage,Current\n;V,A\ntime [s],I [A]\n0,1\n1,2",
                      reject="时间轴")
        self.waveform("limit.vcsv", viva, "--signals", "ILOAD", "--max-input-points", "3", reject="输入总采样点")

    def test_precision_collision_and_true_duplicate(self):
        raw = "time,V\n0,0\n1,99\n1.00000000000000001,1\n2,0\n"
        self.waveform("precision.csv", raw, reject="双精度相对分辨率")
        duplicate = raw.replace("1.00000000000000001", "1.000")
        with self.assertRaises(ValueError):
            core_wave.summarize(duplicate)
        data, warning = self.waveform("duplicate.csv", duplicate)
        self.assertIn("重复时间戳", warning)
        self.assertEqual(data["series"][0]["values"], [0, 1, 0])
        self.waveform("limit.csv", duplicate, "--max-input-points", "3", reject="输入总采样点")
        for condition in ("TT\x85", "\tTT", "TT\x9f27", "TT\u202827", "TT\u202927"):
            self.waveform("control.csv", duplicate, "--sim-condition", condition,
                          "--write-source-meta", reject="控制字符")


class GeometryTests(Sandbox):
    def check(self, path):
        data = read_json(path)
        self.assertLessEqual(path.stat().st_size, 8 * 1024 * 1024)
        self.assertEqual(core_review.geometry_check(data), data)
        self.assertLessEqual(primitive_count(data), 30000)
        return data

    def test_templates_and_wave_summary_together(self):
        data = self.check(DRAWING)
        self.assertTrue(data["layout"]["shapes"])
        self.assertTrue(data["schematic"]["instances"])
        self.assertIn("designPath", data["sourceMeta"])
        raw = CSV.read_text(encoding="utf-8")
        self.assertEqual(raw.splitlines()[0], "time [us],VIN [V],VOUT [V],ILOAD [mA]")
        data["wave"] = core_wave.summarize(raw)
        self.assertEqual(data["wave"]["series"][1]["name"], "VOUT")
        core_review.geometry_check(data)
        wave_only = {"schema": data["schema"], "wave": data["wave"]}
        self.cli(GEO, "--in-json", self.make("wave.json", json.dumps(wave_only)), "--out", "review.json")
        self.assertEqual(self.check(self.work / "review.json")["wave"], data["wave"])

    def test_normalize_layout_and_detach_seven_locators(self):
        data = read_json(DRAWING)
        data["localSource"] = {"waveFile": "raw.csv"}
        data["layout"]["instances"][0]["shapes"] = [
            {"type": "rect", "layer": layer, "bbox": [0, 0, 1, 1]} for layer in ("M1", "M2")]
        original = self.make("原稿.json", json.dumps(data))
        out = self.work / "核对.json"
        expected = dict(waveFile="raw.csv", geometryFile=out.name, libCellView="demo/buck/layout",
                        wavePath="/sim/psf", designPath="/eda/demo", simCondition="TT 27C", verifyHint="核对电流")
        self.cli(GEO, "--in-json", original, "--out", out, "--layers", "M1",
                 "--lib-cell-view", "demo/buck/layout", "--wave-path", "/sim/psf",
                 "--design-path", "/eda/demo", "--sim-condition", " TT 27C ", "--verify-hint", "核对电流")
        got = self.check(out)
        self.assertEqual(got["sourceMeta"], expected)
        self.assertNotIn("localSource", got)
        self.assertEqual(got["schematic"]["shapes"], data["schematic"]["shapes"])
        for item in [got["layout"], got["layout"]["instances"][0]]:
            self.assertEqual({s["layer"] for s in item["shapes"]}, {"M1"})
        pure = self.work / "clean.json"
        self.cli(GEO, "--in-json", out, "--out", pure, "--strip-source-meta")
        cleaned = self.check(pure)
        self.assertFalse({"sourceMeta", "localSource"}.intersection(cleaned))
        self.assertEqual(read_json(str(pure) + ".source.json"), dict(expected, geometryFile=pure.name))
        self.assertEqual(read_json(original), data)
        self.cli(GEO, "--in-json", original, "--out", original, success=False)
        self.assertEqual(read_json(original), data)

    def test_global_limit_and_invalid_geometry(self):
        data = read_json(DRAWING)
        data["schematic"]["instances"][0]["shapes"] = [{"type": "rect", "bbox": [0, 0, 1, 1]}] * 30001
        source = self.make("many.json", json.dumps(data))
        for limit in (30000, 7):
            out = self.work / f"{limit}.json"
            proc = self.cli(GEO, "--in-json", source, "--out", out, "--max-primitives", str(limit))
            self.assertIn("裁剪", proc.stderr)
            self.assertEqual(primitive_count(self.check(out)), limit)
        for invalid in ({"bbox": [0, 0, 0, 2]}, {"shapes": [{"type": "polygon", "points": [[0, 0]]}]},
                        {"instances": [{"bbox": [0, 1, 1, 2], "pins": [{"x": 1}]}]}):
            data = read_json(DRAWING)
            data["schematic"].update(invalid)
            source = self.make("invalid.json", json.dumps(data))
            self.cli(GEO, "--in-json", source, "--out", "bad.json", success=False)
            self.assertFalse((self.work / "bad.json").exists())

    def test_multiline_geometry_values_and_single_line_keys(self):
        data = read_json(DRAWING)
        text = "工况\tVout\r\n第二行\n第三行"
        for key in ("schematic", "layout"):
            data[key]["shapes"].append({"type": "label", "at": [0, 0], "text": text})
            data[key]["instances"][0].setdefault("params", {})["cdf"] = text
        source = self.make("multi.json", json.dumps(data))
        self.cli(GEO, "--in-json", source, "--out", "review.json")
        review = self.check(self.work / "review.json")
        for key in ("schematic", "layout"):
            self.assertEqual(review[key]["shapes"][-1]["text"], text)
            self.assertEqual(review[key]["instances"][0]["params"]["cdf"], text)
        for char in ("\t", "\n", "\r", "\u2028", "\u2029"):
            self.make("multi.json", json.dumps({**data, "bad" + char: 1}))
            result = self.cli(GEO, "--in-json", source, "--out", "bad.json", success=False)
            self.assertIn("字段名", result.stderr)
        for char in ("\x0b", "\x85", "\u202a"):
            data["layout"]["shapes"][-1]["text"] = char
            self.make("multi.json", json.dumps(data))
            result = self.cli(GEO, "--in-json", source, "--out", "bad.json", success=False)
            self.assertIn("几何文本", result.stderr)

    def test_spectre_top_and_buck(self):
        source = self.make("buck.scs", """simulator lang=spectre
subckt buck (VIN GATE OUT VSS)
MH (SW GATE VIN VIN) pmos w=12u l=180n \\
    nf=4 m=2
L0 (SW OUT) inductor l=1u
Cout (OUT VSS) capacitor c=10u
Rload (OUT VSS) resistor r=6
ends buck
Xstage (VDD PWM VOUT 0) buck
""")
        top = self.work / "top.json"
        self.cli(GEO, "--from-netlist", source, "--out", top)
        block = self.check(top)["schematic"]["instances"][0]
        self.assertEqual(block["name"], "Xstage")
        self.assertEqual([(p["name"], p["net"]) for p in block["pins"]][1], ("GATE", "PWM"))
        out = self.work / "child.json"
        self.cli(GEO, "--from-netlist", source, "--subckt", "buck", "--out", out)
        data = self.check(out)
        digest = sha256(source.read_bytes()).hexdigest()
        self.assertIn(digest[:12], data["sourceMeta"]["designPath"])
        self.assertIn(str(source.resolve()), data["sourceMeta"]["designPath"])
        self.assertEqual(data["digests"]["netlist"], digest)
        view = data["schematic"]
        self.assertEqual([t["name"] for t in view["terminals"]], ["VIN", "GATE", "OUT", "VSS"])
        devices = {i["name"]: i for i in view["instances"]}
        self.assertEqual(len(devices), 4)
        self.assertEqual(devices["MH"]["params"]["nf"], "4")
        self.assertEqual(devices["MH"]["params"]["w"], "12u")
        self.assertEqual([p["net"] for p in devices["MH"]["pins"]], ["SW", "GATE", "VIN", "VIN"])
        self.assertEqual(devices["Cout"]["params"]["c"], "10u")
        self.assertTrue(all("x" in p and "y" in p for d in devices.values() for p in d["pins"]))
        self.cli(GEO, "--from-netlist", source, "--subckt", "absent", "--out", "bad.json", success=False)

    def test_cdl_and_spice_params(self):
        for ext in ("cdl", "sp"):
            source = self.make("buck." + ext, """* Synthetic Buck power stage
.SUBCKT BUCK IN G OUT GND
M1 SW G IN IN PMOS W=20u L=1u
+ M=4
Q1 SW G GND NPN
L1 SW OUT 1u
R1 OUT GND 5
C1 OUT GND 2u
X1 SW GND / CLAMP
.ENDS BUCK
.END
""")
            out = self.work / (ext + ".json")
            self.cli(GEO, "--from-netlist", source, "--out", out, "--subckt", "BUCK")
            sch = self.check(out)["schematic"]
            self.assertEqual([p["net"] for p in sch["terminals"]], ["IN", "G", "OUT", "GND"])
            devices = {d["name"]: d for d in sch["instances"]}
            self.assertEqual(devices["M1"]["params"]["m"], "4")
            self.assertEqual(devices["R1"]["params"]["r"], "5")
            self.assertEqual(devices["X1"]["master"], "CLAMP")
            self.assertEqual([p["net"] for p in devices["Q1"]["pins"]], ["SW", "G", "GND"])

    def test_skill_read_only_surface(self):
        il = (TOOLS / "virtuoso_export.il").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"dbOpenCellViewByType\(([^)]*)\)", il), ['lib cell view nil "r"'])
        self.assertNotRegex(il, r"\bdb(?:Save|Delete|Create|Replace|Move|Copy|Rename)\w*\(")
        for name in ("awExportSchematic", "awExportLayout", "awExportDesign", "ddGetObjReadPath",
                     "dbTransformPoint", "cdfGetInstCDF", "AW_LIB", "AW_CELL", "AW_OUT_JSON",
                     "AW_SCH_VIEW", "AW_LAY_VIEW", "AW_LAYERS", "sourceMeta", "30000"):
            self.assertIn(name, il)

    def test_skill_load_auto_export_and_exit_require_batch_or_headless(self):
        il = (TOOLS / "virtuoso_export.il").read_text(encoding="utf-8")
        guard = re.search(r'''if\(\s*getShellEnvVar\("AW_BATCH"\)\s*==\s*"1"\s*\|\|\s*
                             \(isCallable\('hiGraphicMode\)\s*&&\s*!hiGraphicMode\(\)\)\s+then''', il, re.X)
        self.assertIsNotNone(guard)
        batch, interactive = il[guard.end():].split("\nelse\n")
        for name in ("AW_LIB", "AW_CELL", "AW_OUT_JSON"):
            self.assertIn(f'getShellEnvVar("{name}")', batch)
        self.assertIn('lib && cell && outFile && lib != "" && cell != "" && outFile != ""', batch)
        self.assertIn("awExportDesign(lib cell outFile", batch)
        export, missing = batch.split("\n    else\n")
        self.assertEqual(re.findall(r"\bexit\(\d\)", export), ["exit(0)", "exit(1)"])
        self.assertRegex(missing, r'when\(getShellEnvVar\("AW_BATCH"\) == "1"\s+'
                                  r'warn\(".*AW_LIB.*AW_CELL.*AW_OUT_JSON.*"\)\s+exit\(1\)\s+\)')
        self.assertNotRegex(il[:guard.start()] + interactive, r"\bexit\(")
        for tip in ("awExportSchematic", "awExportLayout", "AW_BATCH=1"):
            self.assertIn(tip, interactive)

    def test_skill_balanced_forms_and_declared_locals(self):
        il = (TOOLS / "virtuoso_export.il").read_text(encoding="utf-8")
        code = re.sub(r'"(?:\\.|[^"\\])*"|;[^\n]*', ' ', il)
        opens, closes = [], {}
        for index, char in enumerate(code):
            if char == "(":
                opens.append(index)
            elif char == ")":
                self.assertTrue(opens, f"Extra ')' at {index}")
                closes[opens.pop()] = index
        self.assertEqual(opens, [])
        args = []
        for proc in re.finditer(r"\bprocedure\(\w+\(", code):
            start = proc.end() - 1
            stop = closes[code.index("(", proc.start())]
            args.append((proc.start(), stop, set(re.findall(r"\w+", code[start:closes[start]]))))
        lets = list(re.finditer(r"\blet\(\(", code))
        self.assertTrue(lets)
        for form in lets:
            start, end = form.end() - 1, closes[form.end() - 2]
            local = code[start + 1:closes[start]].split()
            self.assertEqual(len(local), len(set(local)))
            body = code[closes[start] + 1:end]
            assigned = set(re.findall(r"\b(\w+)\s*(?:\[[^\]]*\]\s*)?=(?!=)", body))
            params = next((names for first, last, names in args if first < start < end < last), set())
            self.assertEqual(assigned - params, set(local), body[:100])

    def test_skill_endpoint_style_controls_distance(self):
        # Verify both style sets and the guarded expressions, including the
        # default for stale positive extensions on truncate/flush/nil ends.
        il = (TOOLS / "virtuoso_export.il").read_text(encoding="utf-8")
        proc = il.split("procedure(awGeoExtendStart(", 1)[1].split("\nprocedure(", 1)[0]
        cond = " ".join(proc.split("amount = cond(", 1)[1].split("when(amount", 1)[0].split())
        branches = re.fullmatch(
            r"\(member\(style '\(([^)]+)\)\) if\(numberp\(ext\) && ext > 0 then ext else 0\)\) "
            r"\(member\(style '\(([^)]+)\)\) if\(numberp\(width\) && width > 0 then width / 2\.0 else 0\)\) "
            r"\(t 0\)\)", cond)
        self.assertIsNotNone(branches, cond)
        variable, half = [set(re.findall(r'"(\w+)"', group)) for group in branches.groups()]
        self.assertEqual(variable, {"varExtend", "varExtendExtend"})
        self.assertEqual(half, {"extend", "extendExtend", "round", "roundRound", "squareOffset", "octagonEnded"})
        for style in ("truncate", "truncateExtend", "squareFlush", None):
            self.assertNotIn(style, variable | half)

    def test_skill_utf8_source_limits_and_publication(self):
        # Static contract only. Running the exporter requires Cadence and an OA library.
        il = (TOOLS / "virtuoso_export.il").read_text(encoding="utf-8")
        source = il.split("procedure(awGeoSourceText(", 1)[1].split("\nprocedure(", 1)[0]
        self.assertNotIn("strlen(s) <= limit", source)
        self.assertIn("charToInt(getchar(s i))", source)
        self.assertIn("unless(byte >= 128 && byte <= 191 count = count + 1)", source)
        self.assertIn("count > limit", source)
        self.assertIn("byte < 32 || byte == 127", source)
        self.assertIn("previous == 194 && byte >= 128 && byte <= 159", source)
        self.assertIn("beforePrevious == 226 && previous == 128 && (byte == 168 || byte == 169)", source)
        self.assertEqual(re.findall(r"awGeoSourceText\(.+? (\d+) esc\)", il), ["240", "512", "240", "500"])
        publish = il.split("procedure(awGeoPublish(", 1)[1].split("\nprocedure(", 1)[0]
        self.assertLess(publish.index("makeDir(lockDir)"), publish.index("awGeoRequireNew(outFile dir)"))
        self.assertLess(publish.index("awGeoRequireNew(outFile dir)"), publish.index("renameFile(tmpFile outFile)"))
        self.assertIn("deleteDir(lockDir)", publish)
        export = il.split("procedure(awExportDesign(", 1)[1]
        self.assertRegex(export, r"tmpFile = strcat\(dir .*makeTempFileName\(")
        self.assertNotIn("outfile(outFile", export)
        self.assertLess(export.index('outfile(tmpFile "w")'), export.index("close(port)"))
        self.assertLess(export.index("close(port)"), export.index("awGeoPublish(tmpFile outFile dir)"))
        self.assertIn("deleteFile(tmpFile)", export)

    def test_skill_native_vias_and_extended_paths(self):
        il = (TOOLS / "virtuoso_export.il").read_text(encoding="utf-8")
        via = il.split("procedure(awGeoVia(", 1)[1].split("\nprocedure(", 1)[0]
        self.assertIn("foreach(via cv~>vias", il)
        self.assertIn("def~>cutLayer", il)
        for item in ("via~>bBox", "awGeoNet(via esc)", "viaBounds", "member(layer keepLayers)",
                     "counts['shapes] >= counts['limit]", "counts['unresolvedVias]"):
            self.assertIn(item, via)
        self.assertIn("unresolved vias", il)
        path = il.split("procedure(awGeoExtendStart(", 1)[1].split("procedure(awGeoViaLayer(", 1)[0]
        for item in ("or(shape~>beginStyle style)", "or(shape~>endStyle style)", "shape~>pathStyle", "amount * dx / span",
                     "amount * dy / span", "sqrt(dx * dx + dy * dy)", "awGeoExtendStart(pts shape~>beginExt",
                     "reverse(awGeoExtendStart(reverse(pts) shape~>endExt", 'kind == "pathSeg"',
                     'when(kind == "path" pts = awGeoPathPoints(shape pts width))'):
            self.assertIn(item, path)


class WaveTests(Sandbox):
    def convert(self, source, *args):
        out = self.work / (source.name + ".out.csv")
        before = source.read_bytes()
        proc = self.cli(WAVE, "--input", source, "--output", out, *args, "--write-source-meta")
        self.assertEqual(source.read_bytes(), before)
        raw = out.read_bytes()
        self.assertLessEqual(len(raw), 8 * 1024 * 1024)
        summary = core_wave.summarize(raw.decode("utf-8"))
        core_review.geometry_check({"schema": "aw.design.geometry.v1", "wave": summary})
        meta = read_json(str(out) + ".source.json")
        self.assertEqual(meta["wavePath"], str(source.resolve()))
        self.assertEqual(meta["waveFile"], out.name)
        self.assertEqual(meta["sha256"], sha256(before).hexdigest())
        self.assertEqual(meta["csvSha256"], sha256(raw).hexdigest())
        self.assertEqual(meta["outputRows"], summary["count"])
        self.assertEqual(len(meta["series"]), len(summary["series"]))
        for a, b in zip(meta["series"], summary["series"]):
            for k in ("name", "min", "atMin", "max", "atMax"):
                self.assertEqual(a[k], b[k])
        return summary, meta, proc.stderr

    def test_psf_ascii_narrow_spikes(self):
        rows = ['HEADER', '"PSFversion" "1.0"', 'SWEEP', '"time" "sweep"',
                'TRACE', '"/VOUT" "potential"', '"I(load)" "current"', 'VALUE']
        for i in range(1500):
            out = {117: 1.91, 118: 0.43}.get(i, 1.2)
            current = {421: 2.07, 1234: -0.02}.get(i, 0.3)
            rows.extend([f'"time" {i}e-9', f'"/VOUT" {out:.6E}', f'"I(load)" {current:.6e}'])
        source = self.make("tran.tran.tran", "\n".join([*rows, "END"]))
        summary, meta, log = self.convert(source, "--max-rows", "11", "--time-unit", "us",
                                          "--signals", "I(load),/VOUT", "--sim-condition", "TT 27C")
        self.assertEqual(meta["simCondition"], "TT 27C")
        self.assertIn("降采样", log)
        self.assertLessEqual(summary["count"], 11)
        current, out = summary["series"]
        self.assertEqual((out["max"], out["atMax"], out["min"], out["atMin"]), (1.91, 117e-9, 0.43, 118e-9))
        self.assertEqual((current["atMin"], current["atMax"]), (1234e-9, 421e-9))
        self.cli(WAVE, "--input", source, "--output", "small.csv", "--max-rows", "3", success=False)

    def test_viva_two_time_axes_and_shared_time(self):
        source = self.make("viva.vcsv", """;Version,1,0
;VOUT;VIN
;X,Y;X,Y
;Re,Re;Re,Re
;time,Voltage;time,Voltage
;s,V;s,V
0,0,0,5
1e-6,2,2e-6,7
2e-6,0,,
""")
        summary, _, _ = self.convert(source, "--format", "vcsv", "--time-unit", "ns")
        self.assertEqual(summary["t"], [0, 1e-6, 2e-6])
        self.assertEqual(summary["series"][1]["values"], [5, 6, 7])
        source = self.make("shared.csv", "time [us],VIN [V],VOUT [V]\n0,5,0\n1,5,2\n2,5,1\n3,5,1\n")
        summary, _, _ = self.convert(source, "--tstart", "1e-6", "--tstop", "2e-6", "--signals", "VOUT")
        self.assertEqual(summary["t"], [1e-6, 2e-6])
        self.assertEqual(summary["series"][0]["values"], [2, 1])

    def test_ascii_print_duplicate_and_bad_samples(self):
        source = self.make("print.txt", "Index time V(out) I(L)\n0 0 0 0\n1 1e-9 1.1 .2\n"
                           "2 1e-9 1.3 .4\n3 3e-9 1.2 .3\n")
        data, _, log = self.convert(source, "--format", "table", "--time-unit", "ns")
        self.assertIn("重复", log)
        self.assertEqual(data["t"], [0, 1e-9, 3e-9])
        self.assertEqual(data["series"][0]["values"], [0, 1.3, 1.2])
        for item in ("1,NaN", "1,Inf", "-1,0.9"):
            bad = self.make("bad.csv", "time,VOUT\n0,1.2\n" + item + "\n2,1.3\n")
            self.cli(WAVE, "--input", bad, "--output", "reject.csv", success=False)
            self.assertFalse((self.work / "reject.csv").exists())
        self.cli(WAVE, "--input", source, "--output", source, success=False)

    def test_byte_budget_eight_channels(self):
        path = self.work / "large.csv"
        with path.open("w", encoding="utf-8") as stream:
            stream.write("time," + ",".join("n" + str(i) for i in range(8)) + "\n")
            values = ["1.1234567890123456"] * 8
            regular = ",".join(values)
            for i in range(100001):
                line = regular
                if 101 <= i < 117:
                    peak = values.copy()
                    peak[(i-101)//2] = "3" if i % 2 else "-2"
                    line = ",".join(peak)
                stream.write(f"{i}e-9,{line}\n")
        wave, _, log = self.convert(path, "--max-rows", "100000")
        self.assertIn("8 MiB", log)
        self.assertLess(wave["count"], 100000)
        for i, series in enumerate(wave["series"]):
            self.assertEqual(series["atMax"], float(f"{101+2*i}e-9"))
            self.assertEqual(series["atMin"], float(f"{102+2*i}e-9"))


class InstallTests(Sandbox):
    @classmethod
    def setUpClass(cls):
        # TEMP can be inside the checkout. Keep the real installer and its payload
        # in a sibling of the disposable workspaces, as in a desktop distribution.
        package = tempfile.TemporaryDirectory()
        cls.addClassCleanup(package.cleanup)
        cls.installer = Path(package.name) / INSTALLER.name
        files = runpy.run_path(str(INSTALLER))["FILES"]
        for source in (INSTALLER, INSTALLER.with_suffix(".cmd"), *files.values()):
            target = cls.installer.parent / source.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())

    def install(self, *args, success=True):
        read_json_text = self.cli(self.installer, *args, "--json", success=success).stdout
        data = json.loads(read_json_text)
        self.assertEqual(data["ok"], success)
        return data

    def complete(self, root):
        target = root / "pmic-workbench"
        for source in (SKILL / "SKILL.md", SKILL / "references" / "data_contracts.md",
                       TOOLS / "virtuoso_export.il", GEO, WAVE, DRAWING, CSV):
            if source.is_relative_to(SKILL):
                dest = target / source.relative_to(SKILL)
            else:
                dest = target / ("templates" if source.parent == DRAWING.parent else "scripts") / source.name
            self.assertEqual(dest.read_bytes(), source.read_bytes())
        return target

    def test_installer_rejects_workspace_inside_app(self):
        result = self.install("--install", "--workspace", self.installer.parent, success=False)
        self.assertIn("源目录重叠", result["error"])
        self.assertFalse((self.installer.parent / ".agents").exists())

    def test_detect_defaults_dry_run_workspace_and_custom(self):
        codex = self.home / ".codex" / "skills"
        local = self.work / ".agents" / "skills"
        self.assertEqual(len(self.install("--detect")["targets"]), 4)
        self.assertTrue(self.install("--install", "--dry-run")["dryRun"])
        self.assertFalse(codex.parent.exists() or local.parent.exists())
        self.install("--install")
        self.complete(codex)
        self.assertFalse(local.parent.exists())
        self.install("--install", "--workspace", self.work)
        installed = self.complete(local)
        self.cli(installed / "scripts" / GEO.name, "--in-json", installed / "templates" / DRAWING.name,
                 "--out", "offline.json")
        core_review.geometry_check(read_json(self.work / "offline.json"))
        self.install("--uninstall", "--dry-run")
        self.complete(local)
        self.install("--uninstall")
        for root in (codex, local):
            self.assertFalse((root / "pmic-workbench").exists())
        for option in ("--workspace", "--target"):
            path = self.work / ("新 位置" + option)
            root = path if option == "--target" else path / ".agents" / "skills"
            self.install("--install", option, path)
            dest = self.complete(root)
            self.install("--install", option, path)
            self.complete(root)
            self.install("--uninstall", option, path)
            self.assertFalse(dest.exists())

    def test_three_tool_roots_and_foreign_files(self):
        homes = [self.home / p for p in (".codex", ".claude", ".gemini/antigravity")]
        for base in homes:
            base.mkdir(parents=True)
        other = homes[0] / "skills" / "other"
        other.mkdir(parents=True)
        (other / "SKILL.md").write_bytes(b"untouched")
        self.install("--install", "--target", "", success=False)
        self.install("--install", "--target", other / "scripts", success=False)
        self.assertFalse((other / "scripts").exists())
        self.install("--install")
        self.assertFalse((self.work / ".agents").exists())
        for base in homes:
            self.complete(base / "skills")
        stranger = self.complete(homes[-1] / "skills") / "my data"
        stranger.write_bytes(b"preserve")
        self.install("--uninstall", success=False)
        self.assertEqual(stranger.read_bytes(), b"preserve")
        self.complete(homes[0] / "skills")
        stranger.unlink()
        self.install("--uninstall")
        for base in homes:
            self.assertFalse((base / "skills" / "pmic-workbench").exists())
        self.assertEqual((other / "SKILL.md").read_bytes(), b"untouched")

    def test_digest_detect_and_default_upgrade_also_updates_managed_workspace(self):
        receipt = self.install("--install")
        self.assertEqual([item["tool"] for item in receipt["targets"]], ["Codex"])
        self.complete(self.home / ".codex" / "skills")
        self.assertFalse((self.work / ".agents").exists())
        self.install("--install", "--workspace", self.work)
        target = self.complete(self.work / ".agents" / "skills")
        old = target / "scripts" / GEO.name
        old.write_bytes(b"old")
        records = {item["tool"]: item for item in self.install("--detect")["targets"]}
        self.assertEqual(records["workspace"]["status"], "outdated")
        self.assertEqual(records["Codex"]["status"], "installed")
        self.assertIn("可升级", self.cli(self.installer, "--detect").stdout)
        self.install("--install", "--dry-run")
        self.assertEqual(old.read_bytes(), b"old")
        self.install("--install")
        self.complete(self.work / ".agents" / "skills")
        self.assertIn("sys.version_info >= (3,9)", INSTALLER.with_suffix(".cmd").read_text("ascii"))

    def test_default_install_requires_workspace_signature_even_without_clients(self):
        local = self.work / ".agents" / "skills"
        self.install("--install", "--workspace", self.work)
        target = self.complete(local)
        marker = target / ".aw-pmic-workbench"
        signature = marker.read_bytes()
        old = target / "SKILL.md"
        old.write_bytes(b"old")
        marker.write_bytes(b"foreign")
        receipt = self.install("--install", "--dry-run")
        self.assertEqual([item["tool"] for item in receipt["targets"]], ["Codex"])
        self.assertFalse((self.home / ".codex").exists())
        marker.write_bytes(signature)
        receipt = self.install("--install")
        self.assertEqual([item["tool"] for item in receipt["targets"]], ["Codex", "workspace"])
        self.complete(local)
        self.complete(self.home / ".codex" / "skills")

    def test_detect_lists_healthy_and_conflicting_clients_without_mutating_them(self):
        codex = self.home / ".codex/skills"
        self.install("--install", "--target", codex)
        managed = self.complete(codex)
        foreign = self.home / ".claude/skills/pmic-workbench"
        foreign.mkdir(parents=True)
        (foreign / "SKILL.md").write_bytes(b"independent skill")
        records = {item["tool"]: item for item in self.install("--detect")["targets"]}
        self.assertEqual({tool: item["status"] for tool, item in records.items()},
                         {"Codex": "installed", "Claude": "conflict", "Gemini": "absent", "workspace": "absent"})
        self.assertIn("缺少本安装器标记", records["Claude"]["detail"])
        self.assertIn(records["Claude"]["detail"], self.cli(self.installer, "--detect").stdout)
        # A conflict in a later client must prevent even the first client's upgrade or removal.
        (managed / "SKILL.md").write_bytes(b"older")
        for action in ("--install", "--uninstall"):
            self.install(action, success=False)
            self.assertEqual((managed / "SKILL.md").read_bytes(), b"older")
            self.assertEqual((foreign / "SKILL.md").read_bytes(), b"independent skill")
        self.install("--install", "--target", codex)
        self.complete(codex)

    def test_only_regular_script_bytecode_is_disposable(self):
        root = self.work / "clients"
        args = ("--target", root)
        self.install("--install", *args)
        target = self.complete(root)
        cache = target / "scripts/__pycache__"
        cache.mkdir()
        compiled = cache / "virtuoso_to_aw.cpython-312.pyc"
        compiled.write_bytes(b"cache")
        self.assertEqual(self.install("--detect", *args)["targets"][0]["status"], "installed")
        self.assertEqual(compiled.read_bytes(), b"cache")
        for extra in (cache / "notes", target / "scripts/other", target / "templates/__pycache__"):
            with self.subTest(extra=extra):
                extra.mkdir()
                item = self.install("--detect", *args)["targets"][0]
                self.assertEqual(item["status"], "conflict")
                self.assertEqual(item["detail"], f"保留非本技能子目录：{extra}")
                extra.rmdir()
        note = cache / "keep.txt"
        note.write_bytes(b"mine")
        self.install("--uninstall", *args, success=False)
        self.assertEqual(note.read_bytes(), b"mine")
        note.unlink()
        link = cache / "linked.pyc"
        os.link(compiled, link)
        self.install("--uninstall", *args, success=False)
        self.assertEqual(link.read_bytes(), b"cache")
        link.unlink()
        (target / "SKILL.md").write_bytes(b"old")
        self.install("--install", *args)
        self.complete(root)
        self.assertEqual(list(root.iterdir()), [target])
        self.assertFalse(cache.exists())
        cache.mkdir()
        compiled.write_bytes(b"cache")
        self.install("--uninstall", *args)
        self.assertFalse(target.exists())

    def test_failed_staging_or_publication_preserves_entire_prior_install(self):
        api = runpy.run_path(str(INSTALLER))
        root = self.work / "skills"
        self.install("--install", "--target", root)
        target = self.complete(root)
        payload = {key: path.read_bytes() for key, path in api["FILES"].items()}
        (target / "SKILL.md").write_bytes(b"older version")

        def snapshot():
            return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}

        original = snapshot()
        rename = Path.rename

        def fail_once(path, dest):
            if path.name == "new" and dest == target:
                raise OSError("simulated publication failure")
            return rename(path, dest)

        with self.assertRaises(ValueError):
            api["apply"](target, "install", {**payload, "SKILL.md": b"corrupt"})
        self.assertEqual(snapshot(), original)
        with patch.object(Path, "rename", fail_once), self.assertRaises(OSError):
            api["apply"](target, "install", payload)
        self.assertEqual(snapshot(), original)
        self.assertEqual(list(root.iterdir()), [target])
        self.install("--uninstall", "--target", root)
        self.assertFalse(target.exists())

    def test_symlinks_and_reparse_points(self):
        root = self.work / "skills"
        outside = self.work / "outside"
        outside.mkdir()
        link = self.work / "link"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            # Creating a Windows junction needs no symbolic-link privilege.
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
        self.install("--install", "--target", link / "nested", success=False)
        self.assertEqual(list(outside.iterdir()), [])
        self.install("--install", "--target", root)
        target = self.complete(root)
        script = target / "scripts" / GEO.name
        script.unlink()
        os.link(self.make("sensitive", "leave"), script)
        for command in ("--install", "--uninstall"):
            self.install(command, "--target", root, success=False)
            self.assertEqual(script.read_bytes(), b"leave")
        script.unlink()
        (target / "scripts").rename(self.work / "held")
        link.rename(target / "scripts")
        self.install("--uninstall", "--target", root, success=False)
        self.assertTrue((target / "SKILL.md").exists())

    @unittest.skipUnless(os.name == "nt", "Windows launcher")
    def test_cmd_forwards_arguments(self):
        result = self.cli(self.installer.with_suffix(".cmd"), "--no-pause", "--install", "--dry-run",
                          "--workspace", self.home, "--json")
        self.assertTrue(json.loads(result.stdout)["dryRun"])
        self.assertEqual(list(self.home.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Windows path semantics")
    def test_relative_destinations_reject_unc_and_device_cwd_before_access(self):
        from argparse import Namespace
        destinations = runpy.run_path(str(INSTALLER))["destinations"]
        for cwd in (r"\\server\share\dir", r"C:\work\CON\dir"):
            for args in (Namespace(workspace=".", target=None), Namespace(workspace=None, target="skills")):
                with self.subTest(cwd=cwd, args=args), patch("os.getcwd", return_value=cwd):
                    with self.assertRaisesRegex(ValueError, "普通本机路径"):
                        destinations(args, "install")


class DesktopLaunchTests(unittest.TestCase):
    def setUp(self):
        self.main = runpy.run_path(str(ROOT / "launch.py"))["main"]
        self.probe = Mock(return_value={})
        self.enterContext(patch.dict(self.main.__globals__, _health=self.probe))
        self.enterContext(patch("webbrowser.open", side_effect=AssertionError("unexpected browser")))
        self.start = self.enterContext(patch("subprocess.run", side_effect=AssertionError("unexpected launch")))
        self.health = dict(service="staff-desk-v1", core="aw.core.v1", coreOnly=True, release="1.0-pmic",
                           edition="pmic", build="2.1", access="owner-v1", generation="a" * 32)

    def print_entry(self, mode, health):
        self.probe.return_value = health
        with (patch.object(sys, "argv", ["launch.py", mode, "--print-entry"]),
              redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err):
            code = self.main()
        self.assertEqual(err.getvalue(), "")
        return code, out.getvalue()

    def test_print_entry_only_returns_matching_desktop_url(self):
        core = dict(self.health, release="1.3-core", edition="core")
        desk = dict(self.health, release="0.9", coreOnly=False)
        del desk["edition"]
        for mode, port, health in (("pmic", 18746, self.health), ("core", 18745, core),
                                   ("desk", 18743, desk), ("open", 18743, desk)):
            origin = f"http://127.0.0.1:{port}"
            entry = origin + "/entry#synthetic"
            with self.subTest(mode=mode), patch("desk_access.desktop_url", return_value=entry) as make_url:
                self.assertEqual(self.print_entry(mode, health), (0, entry + "\n"))
                self.probe.assert_called_with(origin + "/")
                make_url.assert_called_once_with(origin, health)
                other = core if mode == "pmic" else self.health
                self.assertEqual(self.print_entry(mode, other), (1, ""))
                self.assertEqual(make_url.call_count, 1)

    def test_print_entry_fails_silently_when_offline_mismatched_or_unavailable(self):
        with patch("desk_access.desktop_url", side_effect=ValueError("owner unavailable")) as make_url:
            self.assertEqual(self.print_entry("pmic", {}), (1, ""))
            for field, value in (("service", "other"), ("core", "old"), ("coreOnly", 1),
                                 ("release", "1.3-core"), ("edition", "core"), ("build", "2.0"), ("access", None)):
                with self.subTest(field=field):
                    self.assertEqual(self.print_entry("pmic", {**self.health, field: value}), (1, ""))
            make_url.assert_not_called()
            self.assertEqual(self.print_entry("pmic", self.health), (1, ""))
            make_url.assert_called_once()

    def test_desk_and_open_reject_core_or_pmic_before_making_entry(self):
        core = dict(self.health, release="1.3-core", edition="core")
        for mode in ("desk", "open"):
            for health in (core, self.health, {"service": "staff-desk-v1", "coreOnly": True},
                           {"service": "staff-desk-v1", "edition": "pmic"},
                           {"service": "staff-desk-v1", "build": "2.1", "access": "owner-v1"}):
                self.probe.return_value = health
                with (self.subTest(mode=mode, health=health), patch.object(sys, "argv", ["launch.py", mode]),
                      patch("desk_access.desktop_url") as make_url, redirect_stdout(io.StringIO()) as out):
                    self.assertEqual(self.main(), 1)
                    self.assertIn("版本", out.getvalue())
                    make_url.assert_not_called()
                    self.start.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows process creation flags")
    def test_pythonw_starts_server_without_console(self):
        self.start.side_effect = None
        self.start.return_value.returncode = 0
        with (patch.object(sys, "executable", "PythonW.exe"),
              patch.object(sys, "argv", ["launch.py", "pmic", "--no-browser"])):
            self.assertEqual(self.main(), 0)
        self.start.assert_called_once_with(
            ["PythonW.exe", "-B", "-X", "utf8", "server.py", "--pmic"], cwd=STAFF,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )


class WindowlessTests(unittest.TestCase):
    def test_missing_pythonw_streams(self):
        for script, name, args in ((ROOT / "launch.py", "main", ["pmic", "--diagnose"]),
                                   (STAFF / "server.py", "run", ["--pmic", "--status"])):
            with (self.subTest(script=script.name),
                  patch.multiple(sys, stdout=None, stderr=None, argv=[str(script), *args])):
                try:
                    start = runpy.run_path(str(script))[name]
                    with patch.dict(start.__globals__, _health=lambda url: {}):
                        start()
                    for stream in (sys.stdout, sys.stderr):
                        self.assertEqual(stream.name, os.devnull)
                        self.assertEqual(stream.encoding, "utf-8")
                        print("后台运行", file=stream, flush=True)
                finally:
                    for stream in (sys.stdout, sys.stderr):
                        if stream is not None:
                            stream.close()

    def test_entry_branding_and_headers(self):
        original = (STAFF / "entry.html").read_bytes()
        for pmic in (True, False):
            with (self.subTest(pmic=pmic), server.Local(0, core_only=True, pmic_only=pmic) as srv,
                  closing(HTTPConnection("127.0.0.1", srv.server_port, timeout=5)) as conn):
                self.assertNotIn(srv.server_port, (8743, 18743, 18745, 18746))
                thread = threading.Thread(target=srv.handle_request, daemon=True)
                thread.start()
                conn.request("GET", "/entry")
                with conn.getresponse() as response:
                    raw = response.read()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(int(response.getheader("Content-Length")), len(raw))
                    self.assertIn("script-src 'self';", response.getheader("Content-Security-Policy"))
                thread.join(3)
                self.assertFalse(thread.is_alive())
                text = raw.decode("utf-8")
                if pmic:
                    self.assertIn("AW PMIC辅助工作台 V1.0", text)
                    self.assertIn("请双击桌面「PMIC辅助工作台」图标或从右下角系统托盘打开工作台。", text)
                    self.assertNotIn(".cmd", text)
                    self.assertNotIn("AW-Desk.exe", text)
                else:
                    self.assertEqual(raw, original)
                    self.assertIn("AW 研发核心工作台 V1.3", text)
                    self.assertIn("打开核心工作台.cmd", text)

    def test_pdf_reader_uses_no_window_flag(self):
        with patch("core_capture.subprocess.run") as run:
            run.return_value.stdout = b'[1, ["VOUT 5 V"]]'
            result = core_capture._parse_pdf(b"%PDF-1.4")
        self.assertTrue(result["blocks"])
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))


class ManualParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = 0
        self.external = []
        self.ids = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == "script":
            self.scripts += 1
        embedded_icon = attr.get("rel") == "icon" and attr.get("href", "").startswith("data:image/")
        if (tag == "link" and not embedded_icon) or "src" in attr or any(k.startswith("on") for k in attr):
            self.external.append(tag)
        if "id" in attr:
            self.ids.append(attr["id"])
        if tag == "a" and attr.get("href", "").startswith("#"):
            self.links.append(attr["href"][1:])


class GuideTests(unittest.TestCase):
    guides = (ROOT / "工程师使用指南.html", ROOT / "docs/PMIC工程师使用指南.md",
              ROOT / "AI接入与协作指南.md", SKILL / "SKILL.md", SKILL / "references/data_contracts.md")
    workflow_docs = guides + (TOOLS / "README.md", ROOT / "docs/模型运行配置.md")

    def test_pmic_guides_match_installer_and_ingest_contracts(self):
        from html import unescape

        for path in self.guides:
            with self.subTest(guide=path.name):
                text = unescape(path.read_text(encoding="utf-8"))
                self.assertNotIn("--workspace .", text)
                self.assertNotIn("--client codex", text)
                self.assertRegex(text, r"gpt-6-luna.*gpt-5\.6-luna.*gpt-6\.2-sol")
                for term in ("Setup-<tag>.exe", "Portable-<tag>.zip", r"runtime\python.exe",
                             r"--workspace D:\PMIC_Design_Project", "IO_REPARSE_TAG_CLOUD", "AW_BATCH=1",
                             "立即创建项目（后台自动导入规格）", "规格基线概览", "叠放收起", "修订或采纳",
                             "＋ 发起 AI 设计 / 复核", "本机分析分类与查重校验", "models_cache.json",
                             "ingestReady", "ingestModel", "aiFallbackReason", "18,000", "240", "[表N]",
                             "architectureSummary", "hardBoundaries", "targetSpecs", "openQuestions",
                             "goalDraft", "constraints", "metrics", "checkNotes", "deliverables", "candidateCards"):
                    self.assertIn(term, text, term)

    def test_lifecycle_and_delivery_targets(self):
        for path in self.workflow_docs:
            with self.subTest(guide=path.name):
                text = path.read_text(encoding="utf-8")
                for term in ("6+1", "主控台", "目标与规格", "项目架构", "图纸与验证", "AI 作业", "知识库", "团队协同",
                             "个人项目 · 邀请同事", "项目管理与结项归档", "依据与变更影响", "deliveryTarget"):
                    self.assertIn(term, text)
                # Each value must be paired with its own outcome, in either column order.
                plain = re.sub(r"</?code>|<br>|[|`]", " ", text)
                for value, outcome in (("architecture", "写入项目架构"), ("cards", "沉淀模块经验卡"),
                                       ("analysis", r"专项分析.{0,8}不自动建卡")):
                    self.assertRegex(plain, rf"\b{value}\b.{{0,6}}{outcome}|{outcome}.{{0,6}}\b{value}\b")
                self.assertRegex(plain, r"architectureSummary\s*(?:≤|上限)?\s*360\s*字")
                self.assertNotRegex(plain, r"architectureSummary.{0,12}600\s*字")
                self.assertRegex(plain, r"≤\s*920px.*单列")
                self.assertIn("保持工作台窗口开启", text)

    def test_personal_knowledge_requires_explicit_opt_in(self):
        for path in self.workflow_docs:
            with self.subTest(guide=path.name):
                text = path.read_text(encoding="utf-8")
                for term in ("本人跨项目知识（M001 等）", "仅存本机", "本机所有项目检索", "查重完全离线",
                             "不参加内网团队协同同步", "默认不自动带入"):
                    self.assertIn(term, text)
                self.assertRegex(text, r"工程师在派工预览前手动勾选为?「手动随包带入」[^。]*才会随工作包发送给所选 AI 模型")

    def test_native_model_skills_and_external_installer(self):
        for path in self.workflow_docs:
            with self.subTest(guide=path.name):
                text = path.read_text(encoding="utf-8")
                for term in ("安装AI技能.exe", "pmic-workbench", "全局模型技能库 · AI 员工可调用",
                             "设置 · 主题与模型路由", r"%LOCALAPPDATA%\AW-PMIC-Workbench\core\skills",
                             "SKILL.md", ".zip", "YAML Frontmatter", "name", "description", "references/",
                             "~/.codex/skills", "~/.claude/skills", "~/.gemini/skills", "~/.agents/skills",
                             "新技能默认启用", "use_skill", "本轮预载技能全文", "本轮禁用", "步骤轨迹"):
                    self.assertIn(term, text)

    def test_batch_review_dashboard_and_edition_boundaries(self):
        config = ROOT / "docs/模型运行配置.md"
        for path in (config, SKILL / "SKILL.md", TOOLS / "README.md"):
            with self.subTest(guide=path.name):
                text = path.read_text(encoding="utf-8")
                for term in ("芯片模块覆盖地图", "已完成研发脉络", "统一待办收件箱", "建议下一步推进",
                             "全宽双列", "批量分类与查重验核", "batchAnalyzeKnowledge", "batchAdoptCards",
                             "100% 本机离线", "不调用模型", "工程师在界面勾选", "`draft`"):
                    self.assertIn(term, text)
        section = config.read_text(encoding="utf-8").split("## 配置文件与兼容", 1)[1].split("\n## ", 1)[0]
        for version, folder in (("PMIC V1.0", "AW-PMIC-Workbench"), ("Core 1.3", "AW-Design-Core")):
            self.assertIn(version, section)
            self.assertIn("%LOCALAPPDATA%\\" + folder, section)
        core = (ROOT / "docs/核心工作台.md").read_text(encoding="utf-8")
        self.assertIn("800 至 32,000 个 Unicode 字符，默认 3,200", core)
        self.assertIn("前置正文合计上限 96,000 字", core)

    def test_architecture_exports_and_model_timeouts(self):
        for path in (ROOT / "AI接入与协作指南.md", SKILL / "references/data_contracts.md"):
            with self.subTest(guide=path.name):
                text = path.read_text(encoding="utf-8")
                for term in ("index.json", "architectureRev", "architectureCount", "runs[].deliveryTarget",
                             "architectures.json", "archive_manifest.json", "`architectures`",
                             "00_项目架构与典型应用拓扑.md", "SHA256SUMS.txt", "无架构版本"):
                    self.assertIn(term, text)
        config = (ROOT / "docs/模型运行配置.md").read_text(encoding="utf-8")
        self.assertIn(r"%LOCALAPPDATA%\AW-PMIC-Workbench", config)
        for effort, timeout in (("low", 420), ("medium", 420), ("high", 660), ("xhigh", 1200)):
            self.assertRegex(config, rf"`{effort}`[^\n|]*\|\s*{timeout} 秒")

    def test_copyable_formula_and_consistent_guides(self):
        from html import unescape

        manual = (ROOT / "工程师使用指南.html").read_text("utf-8")
        md = (ROOT / "docs" / "PMIC工程师使用指南.md").read_text("utf-8")
        example = re.search(r"<pre><code>(```aw-calc\n.*?\n```)</code></pre>", manual, re.S)
        self.assertIsNotNone(example)
        formula = unescape(example[1])
        self.assertIn(formula, md)
        self.assertEqual(jobs.arithmetic(formula)[0]["status"], "pass")
        self.assertIn("navigator.clipboard.writeText(block.textContent)", manual)
        skill = re.search(r"<pre><code>(---\nname: [^\n]+\ndescription: [^\n]+\n---\n.+?)</code></pre>", manual, re.S)
        self.assertIsNotNone(skill)
        self.assertIn("```markdown\n" + unescape(skill[1]) + "\n```", md)
        core = (ROOT / "docs" / "核心工作台.md").read_text("utf-8")
        self.assertIn("作者、主机或系统与架构负责人", core)
        ai = (ROOT / "AI接入与协作指南.md").read_text("utf-8")
        contract = (SKILL / "references/data_contracts.md").read_text("utf-8")
        for doc in (ai, contract):
            for term in ("wave", "无需图元或实例", "24 层", "600,000"):
                self.assertIn(term, doc)
        for doc in (manual, md, core, ai, contract, (SKILL / "SKILL.md").read_text("utf-8"),
                    (ROOT / "AGENTS.md").read_text("utf-8")):
            for term in ("localSource", "checks", "脱敏工况", "本机所有项目", "派工预览", "查重完全离线",
                         "一键直接存为待核草稿", "默认未勾选生效", "负责人审批",
                         "retired_trace", "[原存档状态：已撤回留痕 · 复用前须重新核验]", "严格拒绝重复时间戳"):
                self.assertIn(term, doc)

    def test_html_and_markdown(self):
        def check(file, required):
            body = file.read_text(encoding="utf-8")
            self.assertNotIn("\ufffd", body)
            for key in required:
                self.assertIn(key, body, key)
            return body

        keys = ("AW PMIC辅助工作台 V1.0", "18746", "AW-PMIC-Workbench", "K001", "M001", "融合升版",
                "checkNotes", "draft", "测距", "Virtuoso", "Spectre", "DPAPI", "aw-calc",
                "接手", "S-*", "后仿", "知识存档", "安装AI技能.py")
        html = check(ROOT / "工程师使用指南.html", keys)
        check(ROOT / "docs" / "PMIC工程师使用指南.md", keys)
        parser = ManualParser()
        parser.feed(html)
        self.assertEqual(parser.scripts, 1)
        self.assertFalse(parser.external)
        self.assertGreaterEqual(len(parser.links), 9)
        self.assertFalse(set(parser.links) - set(parser.ids))
        self.assertEqual(len(parser.ids), len(set(parser.ids)))
        check(ROOT / "AGENTS.md", ("18746", "draft", "AI接入与协作指南.md", "EDA导出工具/",
                                  "AW-PMIC-Workbench-1.0-Setup-<tag>.exe",
                                  r"runtime\python.exe 安装AI技能.py --install"))
        skill = check(SKILL / "SKILL.md", ("references/data_contracts.md", "scripts/", "templates/"))
        self.assertRegex(skill, r"^---\nname: pmic-workbench\ndescription: .+\n---\n")
        for source in (ROOT / "AI接入与协作指南.md", SKILL / "references/data_contracts.md"):
            body = check(source, ("aw.design.geometry.v1", "sourceMeta", "localSource", "aw-calc", "draft",
                                  "aw.core.export.v1", "knowledge.json", "ARCHIVE_MANIFEST.json"))
            examples = [json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", body, re.S)]
            self.assertTrue(any(obj.get("schema") == "aw.design.geometry.v1" for obj in examples))
            for obj in examples:
                if "schema" in obj:
                    core_review.geometry_check(obj)
            formulas = re.findall(r"```aw-calc\n.*?\n```", body, re.S)
            self.assertEqual(len(formulas), 1)
            self.assertEqual(jobs.arithmetic(formulas[0])[0]["status"], "pass")

    def test_cli_python39_syntax_and_stdlib(self):
        for script in (INSTALLER, GEO, WAVE):
            tree = ast.parse(script.read_text(encoding="utf-8"), feature_version=(3, 9))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules = [item.name for item in node.names]
                elif isinstance(node, ast.ImportFrom):
                    modules = [node.module]
                else:
                    continue
                for name in modules:
                    self.assertIn(name.split(".")[0], sys.stdlib_module_names)


class NetlistAndLocatorTests(Sandbox):
    def schematic(self, name, text, *extra):
        source = self.make(name, text)
        out = self.work / (name + ".json")
        self.cli(GEO, "--from-netlist", source, *extra, "--out", out)
        data = read_json(out)
        self.assertEqual(core_review.geometry_check(data), data)
        return data["schematic"]

    def test_spectre_case_sensitive_assignments_and_external_master_pins(self):
        text = ("Mctrl (EN CLK RST OUT) bias_cell G=2 g=3\n"
                "Qctrl (A B C) startup\nXmos (A B C D) nfet_18\nXb (A B C D) npn_5\n")
        m, q, mos, bjt = self.schematic("controls.scs", text)["instances"]
        self.assertEqual(m["params"], {"G": "2", "g": "3", "model": "bias_cell"})
        for device, pins in ((m, "P1 P2 P3 P4"), (q, "P1 P2 P3"),
                             (mos, "D G S B"), (bjt, "C B E SUB")):
            self.assertEqual([p["name"] for p in device["pins"]], pins.split())
        source = self.make("duplicate.scs", text.replace("g=3", "G=3"))
        error = self.cli(GEO, "--from-netlist", source, "--out", "bad.json", success=False)
        self.assertIn("重复参数赋值：G", error.stderr)
        spice = self.schematic("case.sp", "M1 D G S B bias_cell W=2u\n")["instances"][0]
        self.assertEqual(spice["params"]["w"], "2u")
        self.assertEqual([p["name"] for p in spice["pins"]], ["D", "G", "S", "B"])

    def test_spectre_commented_brace_indexed_instance_and_positional_blocks(self):
        deck = '''subckt top (d g s b en)
{ // open
  M_DRV(0) (d g s b) nch note="keep // this" // ignore this
  Xp (d g s) pch
  Xn (d g s b en) pmos_ldo_core
  Xq (d g s b en) npn_5
  Xb (d g s) pnp_driver
  Xm (d g s b) nmos_switch
  Xs (d g) pmos
}
'''
        devices = self.schematic("external.scs", deck, "--subckt", "top")["instances"]
        self.assertEqual([d["name"] for d in devices], ["M_DRV(0)", "Xp", "Xn", "Xq", "Xb", "Xm", "Xs"])
        self.assertEqual(devices[0]["params"]["note"], '"keep // this"')
        self.assertEqual(devices[2]["master"], "pmos_ldo_core")
        for device, pins in zip(devices, ("D G S B", "D G S", "P1 P2 P3 P4 P5", "P1 P2 P3 P4 P5",
                                          "P1 P2 P3", "P1 P2 P3 P4", "P1 P2")):
            self.assertEqual([p["name"] for p in device["pins"]], pins.split())
            self.assertEqual([p["net"] for p in device["pins"]], "d g s b en".split()[:len(pins.split())])

    def test_cdl_parenthesized_models_and_two_pin_sources(self):
        deck = """* CDL
R1 (A B) $[rppoly] r=10k
M_DRV(0) (D G S B) $[nch] w=1u
R2 (A B) rppoly 10k
V1 (A B) dc 1.8
I1 (A B) dc 2m
C1 (A B) 1p
L1 (A B) 1n
D1 (A B) diode_5v
"""
        devices = {d["name"]: d for d in self.schematic("models.cdl", deck)["instances"]}
        mos = devices.pop("M_DRV(0)")
        self.assertEqual((mos["master"], mos["params"]["w"]), ("nch", "1u"))
        self.assertEqual([p["name"] for p in mos["pins"]], ["D", "G", "S", "B"])
        for name, master, param, value in (
                ("R1", "rppoly", "r", "10k"), ("R2", "rppoly", "r", "10k"),
                ("V1", "vsource", "vdc", "1.8"), ("I1", "isource", "idc", "2m"),
                ("C1", "capacitor", "c", "1p"), ("L1", "inductor", "l", "1n"),
                ("D1", "diode_5v", "model", "diode_5v")):
            with self.subTest(name=name):
                dev = devices[name]
                self.assertEqual((dev["master"], dev["params"][param]), (master, value))
                self.assertEqual([(p["name"], p["net"]) for p in dev["pins"]], [("P", "A"), ("N", "B")])

    def test_spectre_explicit_masters_and_balanced_values(self):
        deck = r'''I0 in 0 CAPX param=1 msg="a;b // ignored=not_a_key" ; skip=2
I1 IN 0 capx expr={if(x>0,1k,2k)} note="one; two" gain=base \
+delta
R1 in IN resistor r=if(test(a, b), 1k, 2k) msg="a \
; b" ; ignore
subckt CAPX (A B)
C1 (A B) capacitor c=1p
ends CAPX
subckt capx (X Y)
C2 (X Y) capacitor c=2p
ends capx
'''
        sch = self.schematic("cases.scs", deck)
        i0, i1, r1 = sch["instances"]
        self.assertEqual((i0["master"], i1["master"]), ("CAPX", "capx"))
        self.assertEqual([p["name"] for p in i0["pins"]], ["A", "B"])
        self.assertEqual([p["name"] for p in i1["pins"]], ["X", "Y"])
        self.assertEqual([p["net"] for p in r1["pins"]], ["in", "IN"])
        self.assertEqual(i0["params"], {"param": "1", "model": "CAPX", "msg": '"a;b // ignored=not_a_key"'})
        self.assertEqual(i1["params"]["expr"], "{if(x>0,1k,2k)}")
        self.assertEqual(i1["params"]["note"], '"one; two"')
        self.assertEqual(i1["params"]["gain"].replace(" ", ""), "base+delta")
        self.assertEqual(r1["params"]["r"], "if(test(a, b), 1k, 2k)")
        self.assertEqual(r1["params"]["msg"], '"a ; b"')
        self.cli(GEO, "--from-netlist", "cases.scs", "--subckt", "CapX", "--out", "no.json", success=False)

    def test_ade_analyses_nested_blocks_and_subckt_named_after_analysis(self):
        analyses = ("noise xf pz pss pac pnoise pxf psp stb dcmatch sp envlp hb hbnoise hbsp tdr sens "
                    "montecarlo sweep altergroup checklimit reliability correlate realTimeTuning").split()
        statements = "\n".join(f"run{i} (vout 0) {kind} start=1 stop=1G" for i, kind in enumerate(analyses))
        deck = """noise ( vout 0 ) noise start=1 stop=1G
mc1 montecarlo numruns=3 {
  run sweep param=foo {
    fake (a b) resistor r=500
  }
  temp altergroup { Rfake (a b) resistor r=3 }
}
statistics
{
  bogus (a b) resistor r=4
}
""" + statements + """
X1 (vout 0) NOISE
subckt NOISE (A B)
  X2 (A B) resistor r=1k
  checks checklimit {
    hidden (A B) capacitor c=1u
  }
  X3 (A B) capacitor c=1p
ends NOISE
Rreal (vout 0) resistor r=2k
"""
        top = self.schematic("ade.scs", deck)
        self.assertEqual([d["name"] for d in top["instances"]], ["X1", "Rreal"])
        self.assertEqual([p["name"] for p in top["instances"][0]["pins"]], ["A", "B"])
        child = self.schematic("child.scs", deck, "--subckt", "NOISE")
        self.assertEqual([d["name"] for d in child["instances"]], ["X2", "X3"])
        for i, opening in enumerate((" {", "\n{")):
            braced = deck.replace("NOISE (A B)", "NOISE (A B)" + opening).replace("ends NOISE", "}")
            view = self.schematic(f"braced{i}.scs", braced, "--subckt", "NOISE")
            self.assertEqual(view, child)

    def test_parenthesized_buses_pin_comments_and_not_equal_expressions(self):
        sch = self.schematic("bus.scs", r'''I0 (in(0) in(1)) inv2
I1 (in(0) out(1)) resistor r= sel!=0 ? 1k : 2k
I2 (in(0) \ // skip )
  // gate ) ignored
  ; second comment
  out(1) ; trailing comment
  ) resistor r=sel != 0 ? 1k : 2k
I3 ( \
  // continue
  in(1) \
  ; continue
  out(2)) resistor r=1k
subckt inv2 (A(0) A(1))
ends inv2
''')
        i0, i1, i2, i3 = sch["instances"]
        self.assertEqual([(p["name"], p["net"]) for p in i0["pins"]], [("A(0)", "in(0)"), ("A(1)", "in(1)")])
        for item, condition in ((i1, "sel!=0"), (i2, "sel != 0")):
            self.assertEqual([p["net"] for p in item["pins"]], ["in(0)", "out(1)"])
            self.assertEqual(item["params"], {"r": condition + " ? 1k : 2k"})
        self.assertEqual([p["net"] for p in i3["pins"]], ["in(1)", "out(2)"])

    def test_spice_array_devices_trailing_off_and_bcd_models(self):
        sch = self.schematic("bcd.sp", """M_DRV(0) d g s b nch w=1u l=100n
M_DRV(1) d g s b nch w=1u l=100n
M1 d g s b nch W=10u L=1u OFF
D1 d s dio area=2 off
J1 d g s njf area=3 Off
Q1 c b e [vss] 5vpnp m=4 OFF
Q2 c b e vss $[5vpnp]
Q3 c b e vss 5vpnp
Q4 c b e npn 2.5e-3
Q5 c b e npn 1meg
Q6 c b e npn {scale * 2}
Q7 c b e [vss] 2k
Q8 c b e vss $[2k]
Q9 c b e npn OFF m=5
""")
        dev = {d["name"]: d for d in sch["instances"]}
        for name in ("M_DRV(0)", "M_DRV(1)"):
            self.assertEqual(dev[name]["master"], "nch")
            self.assertEqual([p["net"] for p in dev[name]["pins"]], ["d", "g", "s", "b"])
        for name, key, value in (("M1", "l", "1u"), ("D1", "area", "2"), ("J1", "area", "3"), ("Q1", "m", "4")):
            self.assertEqual(dev[name]["params"][key], value)
            self.assertEqual(dev[name]["params"]["off"], "OFF")
        for i in (1, 2, 3, 7, 8):
            q = dev[f"Q{i}"]
            self.assertEqual(q["master"], "5vpnp" if i <= 3 else "2k")
            self.assertEqual([p["net"] for p in q["pins"]], ["c", "b", "e", "vss"])
            self.assertNotIn("area", q["params"])
        for i, area in enumerate(("2.5e-3", "1meg", "{scale * 2}"), 4):
            q = dev[f"Q{i}"]
            self.assertEqual((q["master"], len(q["pins"]), q["params"]["area"]), ("npn", 3, area))
        self.assertEqual(dev["Q9"]["params"], {"model": "npn", "off": "OFF", "m": "5"})

    def test_duplicate_cdl_pin_labels_have_unique_anchors(self):
        sch = self.schematic("repeat.cdl", ".SUBCKT clamp VDD VDD VSS\n.ENDS\nX1 a b gnd / clamp\n")
        self.assertEqual([p["name"] for p in sch["instances"][0]["pins"]], ["VDD", "VDD", "VSS"])
        shapes = {s["id"]: s["net"] for s in sch["shapes"]}
        self.assertEqual(len(shapes), 6)
        for kind in ("wire", "label"):
            self.assertEqual(shapes[f"{kind}:X1:VDD"], "a")
            self.assertEqual(shapes[f"{kind}:X1:VDD#1"], "b")

    def test_spice_title_end_switches_and_stable_ids(self):
        sch = self.schematic("mixed.sp", """RC low pass test circuit
R1 Vin mid {if(x>0,1k,2k)}
C1 MID 0 1p
simulator lang=spectre
I0 OUT 0 capacitor c=1p
simulator lang = spice
I1 OUT 0 DC 1m
.END
R2 Vin 0 9k
""")
        r1, c1, i0, i1 = sch["instances"]
        self.assertEqual([i["master"] for i in (r1, c1, i0, i1)],
                         ["resistor", "capacitor", "capacitor", "isource"])
        self.assertEqual(r1["params"]["r"], "{if(x>0,1k,2k)}")
        self.assertEqual(r1["pins"][1]["net"], c1["pins"][0]["net"])
        ids = {s["id"] for s in sch["shapes"]}
        self.assertTrue({"wire:R1:P", "label:R1:N"} <= ids)
        reordered = self.schematic("other.sp", "C1 MID 0 1p\nR1 Vin mid 1k\n.END\n")
        self.assertEqual({s["id"] for s in reordered["shapes"]},
                         {s for s in ids if ":C1:" in s or ":R1:" in s})
        supply = self.schematic("supply.sp", "VDD vdd 0 DC 5\n.END\nRghost vdd 0 1k\n")
        self.assertEqual([d["name"] for d in supply["instances"]], ["VDD"])

    def test_cdl_dollar_attributes_bjt_off_and_port_spelling(self):
        sch = self.schematic("demo.cdl", """* CDL
.SUBCKT Amp VIN OUT GND
*.PININFO vin:I out:O gnd:B
R1 vin Out 1k $[RP] $SUB=gnd $W=1u
+ $L=2u $ comment
M1 OUT VIN gnd Gnd $W=2u $[NCH] $L=200n
Q1 out vin gnd npn OFF
Q2 OUT VIN GND [gnd] pnp 2 off
X1 out gnd / clamp
.ENDS Amp
.SUBCKT CLAMP P N
R0 P N 500
.ENDS CLAMP
.END
""", "--subckt", "AMP")
        self.assertEqual([t["dir"] for t in sch["terminals"]], ["input", "output", "inputOutput"])
        r, m, q1, q2, x = sch["instances"]
        self.assertEqual(r["master"], "RP")
        self.assertEqual(r["params"], {"r": "1k", "model": "RP", "$sub": "gnd", "$w": "1u", "$l": "2u"})
        self.assertEqual([p["net"] for p in r["pins"]], ["VIN", "OUT"])
        self.assertEqual((m["master"], m["params"]["$l"]), ("NCH", "200n"))
        self.assertEqual((q1["master"], len(q1["pins"]), q1["params"]["off"]), ("npn", 3, "OFF"))
        self.assertEqual((q2["master"], q2["pins"][-1]["net"], q2["params"]["area"]), ("pnp", "GND", "2"))
        self.assertEqual((x["master"], x["pins"][1]["name"]), ("CLAMP", "N"))

    def test_mixed_declarations_do_not_override_spice_primitives(self):
        sch = self.schematic("models.scs", r'''subckt capx (A B)
ends capx
R0 (a b) resistor r=base \
*gain tc=2
simulator lang=spice
.SUBCKT CAPX P N B
.ENDS CAPX
.SUBCKT resistor P N B
.ENDS resistor
X1 P N B capx
R1 P N 1k
.END
''')
        r0, x1, r1 = sch["instances"]
        self.assertEqual(r0["params"]["r"].replace(" ", ""), "base*gain")
        self.assertEqual(x1["master"], "CAPX")
        self.assertEqual(len(r1["pins"]), 2)
        deck = self.schematic("device.sp", "Mpass out gate in in pmos w=10u\nR1 out 0 1k\n.end")
        self.assertEqual(deck["instances"][0]["name"], "Mpass")
        for i, title in enumerate(("My first voltage divider circuit", "RC filter test 1.2V")):
            deck = self.schematic(f"title{i}.sp", title + "\nR1 out 0 1k\n.end")
            self.assertEqual([dev["name"] for dev in deck["instances"]], ["R1"])

    def test_reject_duplicate_view_ids_before_filtering(self):
        data = read_json(DRAWING)
        inst = data["layout"]["instances"][0]
        inst["shapes"] = [{"id": inst["id"], "type": "rect", "bbox": [0, 0, 1, 1], "layer": "M9"}]
        source = self.make("duplicate.json", json.dumps(data))
        result = self.cli(GEO, "--in-json", source, "--out", "bad.json", "--layers", "M1",
                          "--max-primitives", "1", success=False)
        self.assertIn("id 重复", result.stderr)

    def test_detached_metadata_precedence_controls_and_nested_fields(self):
        data = read_json(DRAWING)
        data["localSource"] = {"designPath": "本机"}
        source = self.make("raw.json", json.dumps(data))
        self.cli(GEO, "--in-json", source, "--out", "clean.json", "--strip-source-meta")
        self.assertEqual(read_json(self.work / "clean.json.source.json")["designPath"], "本机")
        for field in ("localSource", "sourceMeta"):
            for char in ("\t", "\n", "\r", "\x7f", "\x85", "\x9f", "\u2028", "\u2029"):
                data[field]["designPath"] = char + "原件"
                self.make("raw.json", json.dumps(data))
                error = self.cli(GEO, "--in-json", source, "--out", "bad.json", success=False)
                self.assertIn("控制字符", error.stderr)
            data[field]["designPath"] = "原件"
            data["layout"]["shapes"][0]["extra"] = [{"nested": {field: {"designPath": "原件"}}}]
            self.make("raw.json", json.dumps(data))
            for flags in ([], ["--strip-source-meta"]):
                error = self.cli(GEO, "--in-json", source, "--out", "bad.json", *flags,
                                 "--layers", "M2", success=False)
                self.assertIn("嵌套", error.stderr)
                self.assertFalse((self.work / "bad.json").exists())
                self.assertFalse((self.work / "bad.json.source.json").exists())
            del data["layout"]["shapes"][0]["extra"]


if __name__ == "__main__":
    unittest.main()
