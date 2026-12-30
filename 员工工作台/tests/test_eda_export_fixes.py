"""Offline regressions for ViVA unit merging, publication and SPICE parameters."""
from contextlib import redirect_stderr, redirect_stdout
import csv
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).resolve().parents[2] / "EDA导出工具"
WAVE = runpy.run_path(str(TOOLS / "spectre_to_aw_csv.py"))
GEO = runpy.run_path(str(TOOLS / "virtuoso_to_aw.py"))


class VivaExportTests(unittest.TestCase):
    SAMPLE = ";VOUT\n;X,Y\n;time,Voltage\n;s,\ntime [s],VOUT [mV]\n0,250\n1,1V\n2,500uV\n"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "test.vcsv"
        self.csv = self.root / "wave.csv"
        self.meta = self.root / "wave.csv.source.json"
        self.errors = StringIO()

    def export(self, text):
        self.source.write_bytes(text.encode("utf-8"))
        argv = ["wave", "--input", str(self.source), "--output", str(self.csv), "--write-source-meta"]
        with patch.object(sys, "argv", argv), redirect_stdout(StringIO()), redirect_stderr(self.errors):
            WAVE["main"]()
        self.assertEqual(self.source.read_bytes(), text.encode("utf-8"))
        return list(csv.reader(self.csv.read_text(encoding="utf-8").splitlines()))

    def test_missing_metadata_unit_uses_header_scale_for_explicit_values(self):
        rows = self.export(self.SAMPLE)
        self.assertEqual(rows[0], ["time [s]", "VOUT [mV]"])
        self.assertEqual([float(row[1]) for row in rows[1:]], [250, 1000, .5])
        meta = json.loads(self.meta.read_text(encoding="utf-8"))
        self.assertEqual(meta["csvSha256"], sha256(self.csv.read_bytes()).hexdigest())
        self.assertEqual(meta["sha256"], sha256(self.source.read_bytes()).hexdigest())
        self.assertEqual(meta["series"], [dict(name="VOUT", unit="mV", min=.5, atMin=2,
                                              max=1000, atMax=1)])

    def test_paired_channels_inherit_units_independently_and_keep_metadata_names(self):
        rows = self.export(";VOUT;ILOAD\n;X,Y;X,Y\n;time,Voltage;time,Current\n;s,,s,mA\n"
                           "X [s],Y [mV],X [s],Y\n0,1V,0,2A\n1,2,1,3\n")
        self.assertEqual(rows[0], ["time [s]", "VOUT [mV]", "ILOAD [mA]"])
        self.assertEqual([list(map(float, row)) for row in rows[1:]], [[0, 1000, 2000], [1, 2, 3]])

    def test_reject_mismatched_dimension_or_scale_before_writing(self):
        for unit in ("A", "V"):
            with self.subTest(unit=unit), self.assertRaises(SystemExit):
                self.export(self.SAMPLE.replace(";s,\n", f";s,{unit}\n"))
            self.assertIn(f"表头单位 mV 与元数据单位 {unit} 不一致", self.errors.getvalue())
            self.assertEqual(list(self.root.iterdir()), [self.source])

    def test_reject_cell_with_wrong_dimension_when_header_supplies_unit(self):
        with self.assertRaises(SystemExit):
            self.export(self.SAMPLE.replace("1V", "1A"))
        self.assertIn("量纲不符", self.errors.getvalue())
        self.assertEqual(list(self.root.iterdir()), [self.source])

    def test_psf_wrapped_declarations_and_values_preserve_names_time_and_units(self):
        net = r"/TOP/I_PM/DRIVER/BOOTSTRAP/level_shifter/net\<3\>"
        rows = self.export(f'''HEADER
TYPE
"clock"
    FLOAT DOUBLE PROP(
    "units"
    "ns")
"branch"
    DOUBLE PROP("unit" "A")
SWEEP
"time"
    "clock"
TRACE
"{net}"
    "V" PROP("desc" "bootstrap voltage") "load"
    "branch"
VALUE
"time"
    0 "{net}"
    1.5 "load" 0
"time" 2
"{net}"
    750mV
"load"
    3mA
END
''')
        self.assertEqual(rows[0], ["time [s]", f"{net} [V]", "load [A]"])
        self.assertEqual([list(map(float, row)) for row in rows[1:]], [[0, 1.5, 0], [2e-9, .75, .003]])

    def test_psf_dangling_name_does_not_consume_a_section_or_property(self):
        for section, next_section in (("TYPE", "SWEEP"), ("SWEEP", "TRACE"),
                                      ("TRACE", "VALUE"), ("VALUE", "END")):
            prefix = 'SWEEP\n"time" "sweep"\n' if section == "VALUE" else ""
            for boundary in (next_section, 'PROP("units" "V")', ""):
                with self.subTest(section=section, boundary=boundary):
                    self.source.write_text(f'{prefix}{section}\n"missing"\n{boundary}\n', encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, f"{section}.*missing.*缺少"):
                        WAVE["read_wave"](self.source, "psfascii", [])

    def test_temperature_and_voltage_channels_named_t_are_not_time_axes(self):
        for name, unit in (("T", "degC"), ("T", "°C"), ("T", "K"), ("T", "V"), ("time", "V")):
            with self.subTest(name=name, unit=unit):
                self.source.write_text(f"time [s],{name} [{unit}]\n0,25\n1,30\n", encoding="utf-8")
                trace, = WAVE["read_wave"](self.source, "auto", [name])[0]
                self.assertEqual((trace.name, trace.unit, list(trace.y)), (name, unit, [25, 30]))
        for unit in ("", *WAVE["EXP"], "SEC", "Second", "seconds", "NS"):
            with self.subTest(unit=unit), self.assertRaises(ValueError):
                WAVE["select"]([WAVE["Trace"]("T", unit)], [])

    def test_concurrent_publication_never_overwrites_or_leaves_our_other_file(self):
        operation = "rename" if os.name == "nt" else "link"
        publish = getattr(os, operation)
        for collision in (self.meta, self.csv):
            def race(source, target):
                if target == collision:
                    collision.write_bytes(b"other writer")
                return publish(source, target)

            with self.subTest(collision=collision), patch.object(os, operation, race):
                with self.assertRaises(SystemExit):
                    self.export(self.SAMPLE)
                self.assertEqual(collision.read_bytes(), b"other writer")
                self.assertEqual(set(self.root.iterdir()), {self.source, collision})
                collision.unlink()

    def test_partial_staging_failure_leaves_no_files(self):
        write = Path.write_bytes

        def fail_sidecar(path, data):
            if path.suffix == ".json":
                write(path, data[:10])
                raise OSError("simulated disk full")
            return write(path, data)

        with patch.object(Path, "write_bytes", fail_sidecar), self.assertRaises(SystemExit):
            self.export(self.SAMPLE)
        self.assertIn("simulated disk full", self.errors.getvalue())
        self.assertEqual(list(self.root.iterdir()), [self.source])

    def test_rollback_does_not_delete_replaced_sidecar(self):
        operation = "rename" if os.name == "nt" else "link"
        publish = getattr(os, operation)

        def replace_sidecar(source, target):
            if target == self.csv:
                other = self.root / "other"
                other.write_bytes(b"other metadata")
                other.replace(self.meta)
                raise OSError("simulated CSV publish failure")
            return publish(source, target)

        with patch.object(os, operation, replace_sidecar), self.assertRaises(SystemExit):
            self.export(self.SAMPLE)
        self.assertEqual(self.meta.read_bytes(), b"other metadata")
        self.assertEqual(set(self.root.iterdir()), {self.source, self.meta})


class SpicePositionTests(unittest.TestCase):
    def test_passive_substrate_model_and_value_are_independent(self):
        for line, model, value, nets in (
                ("RR1 VOUT VFB VSS 200K $[rppoly3t] $W=2u $L=40u", "rppoly3t", "200K", "VOUT VFB VSS"),
                ("CC1 TOP BOT VSS 2p $[cmim3t]", "cmim3t", "2p", "TOP BOT VSS"),
                ("R1 A B [SUB] 10k", "resistor", "10k", "A B SUB"),
                ("R2 A B VSS rppoly3t 10k", "rppoly3t", "10k", "A B VSS"),
                ("R3 A B VSS 5vpoly {R0 + 10}", "5vpoly", "{R0 + 10}", "A B VSS"),
                ("RR1 (VOUT VFB VSS) 200K $[rppoly3t]", "rppoly3t", "200K", "VOUT VFB VSS"),
                ("CC1 (TOP BOT VSS) cmim3t 2p", "cmim3t", "2p", "TOP BOT VSS"),
                ("L1 A B VSS {L0 * 2} model=coil3t", "coil3t", "{L0 * 2}", "A B VSS"),
                ("L2 (A B [SUB]) 1n", "inductor", "1n", "A B SUB")):
            with self.subTest(line=line):
                inst = GEO["device"](line, {}, "spice")
                self.assertEqual((inst["master"], inst["params"][line[0].lower()]), (model, value))
                self.assertEqual([p["name"] for p in inst["pins"]], ["P", "N", "SUB"])
                self.assertEqual([p["net"] for p in inst["pins"]], nets.split())
        for line in ("R1 A B rppoly 10k", "R1 A B 10k 2 $[rppoly]", "R1 (A B) rppoly 10k"):
            with self.subTest(line=line):
                inst = GEO["device"](line, {}, "spice")
                self.assertEqual([p["name"] for p in inst["pins"]], ["P", "N"])
                self.assertEqual(inst["master"], "rppoly")
        expr = GEO["device"]("R1 A B 10k + 2", {}, "spice")
        self.assertEqual((len(expr["pins"]), expr["params"]), (2, {"r": "10k + 2"}))

    def test_ldmos_five_terminal_spice_and_cdl_forms(self):
        nodes = "SW HGATE BST BST VSS"
        for pins in (nodes, f"({nodes})"):
            for master in ("nldmos_20v", "$[nldmos_20v]"):
                for tail in ("", " 2 OFF"):
                    line = f"MM1 {pins} {master}{tail} W=100u L=0.5u"
                    with self.subTest(line=line):
                        inst = GEO["device"](line, {}, "spice")
                        self.assertEqual(inst["master"], "nldmos_20v")
                        params = dict(model="nldmos_20v", w="100u", l="0.5u")
                        if tail:
                            params.update(m="2", off="OFF")
                        self.assertEqual(inst["params"], params)
                        self.assertEqual([p["net"] for p in inst["pins"]], nodes.split())
                        self.assertEqual([p["name"] for p in inst["pins"]], ["D", "G", "S", "B", "SUB"])

    def test_mos_tails_and_spectre_blocks_are_not_substrates(self):
        for nodes, model in (("d g s", "nch"), ("d g s b", "nch"), ("d g s 0", "nch"),
                             ("d g s b", "$[nch]")):
            for tail in ("2 OFF", "OFF", "{scale * 2} OFF"):
                line = f"M1 {nodes} {model} {tail}"
                with self.subTest(line=line):
                    inst = GEO["device"](line, {}, "spice")
                    self.assertEqual([p["net"] for p in inst["pins"]], nodes.split())
                    self.assertEqual(inst["master"], "nch")
                    self.assertEqual(inst["params"]["off"], "OFF")
                    self.assertEqual(inst["params"].get("m"), tail[:-4] if tail != "OFF" else None)
        with redirect_stderr(StringIO()):
            for tail in ("EXTRA UNKNOWN", "EXTRA 2 3", "+ 2 OFF"):
                inst = GEO["device"](f"M1 d g s b nch {tail}", {}, "spice")
                self.assertEqual((inst["master"], len(inst["pins"])), ("nch", 4))
            inst = GEO["device"]("M_DRV EN IN VDD mp_gate 0 buck_drv_logic", {}, "spectre")
        self.assertEqual(inst["master"], "buck_drv_logic")
        self.assertEqual([p["name"] for p in inst["pins"]], ["P1", "P2", "P3", "P4", "P5"])

    def test_bjt_and_diode_pin_lists_preserve_model_area_multiplier_and_off(self):
        for name, nets, model, pins in (
                ("Q1", "c b e", "npn", ["C", "B", "E"]),
                ("Q1", "c b e [sub]", "5vpnp", ["C", "B", "E", "SUB"]),
                ("D1", "a b", "diode_5v", ["P", "N"])):
            ports = nets.replace("[sub]", "sub")
            for area, tail in (("2", ""), ("2.5e-3", " M=3 OFF"), ("{scale * 2}", " M=3 OFF")):
                for fields in (nets, f"({nets})"):
                    line = f"{name} {fields} {model} {area}{tail}"
                    with self.subTest(line=line):
                        deck = f".subckt example {ports}\n{line}\n.ends\n"
                        data = GEO["netlist"](Path("demo.sp"), deck.encode(), "example", 100)
                        inst, = data["schematic"]["instances"]
                        self.assertEqual(inst["master"], model)
                        params = dict(model=model, area=area)
                        if tail:
                            params.update(m="3", off="OFF")
                        self.assertEqual(inst["params"], params)
                        self.assertEqual([p["name"] for p in inst["pins"]], pins)
                        self.assertEqual([p["net"] for p in inst["pins"]], ports.split())

    def test_explicit_substrate_and_numeric_model_are_unambiguous(self):
        inst = GEO["device"]("Q1 (c b e 0) 2k 3", {}, "spice")
        self.assertEqual(inst["params"], dict(model="2k", area="3"))
        self.assertEqual(inst["pins"][-1], dict(name="SUB", net="0"))

    def test_named_area_retains_precedence_and_off_is_not_an_area(self):
        for line in ("Q1 (c b e) npn", "D1 (a b) diode_5v"):
            with self.subTest(line=line):
                dev = GEO["device"](line + " 2 area=4", {}, "spice")
                self.assertEqual(dev["params"]["area"], "4")
                dev = GEO["device"](line + " OFF", {}, "spice")
                self.assertNotIn("area", dev["params"])
                self.assertEqual(dev["params"]["off"], "OFF")


if __name__ == "__main__":
    unittest.main()
