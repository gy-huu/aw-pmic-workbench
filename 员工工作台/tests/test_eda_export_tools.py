"""Offline regression cases for transient and single-level netlist exports."""
from contextlib import redirect_stderr, redirect_stdout
import errno
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


TOOLS = Path(__file__).resolve().parents[2] / "EDA导出工具"
WAVE = runpy.run_path(str(TOOLS / "spectre_to_aw_csv.py"))
GEO = runpy.run_path(str(TOOLS / "virtuoso_to_aw.py"))


class TraceDimensionTests(unittest.TestCase):
    def read(self, text, wanted=()):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "wave.txt"
            source.write_bytes(text.encode("utf-8"))
            return WAVE["read_wave"](source, "auto", wanted)[0]

    def test_unitless_columns_check_explicit_dimensions_across_rows(self):
        for first, second in (("mV", "mA"), ("A", "F"), ("ms", "Hz"), ("kΩ", "mH"),
                              ("W", "deg"), ("C", "V")):
            with self.subTest(first=first, second=second), self.assertRaisesRegex(ValueError, "量纲"):
                self.read(f"time,out\n0,1{first}\n1,2u\n2,3{second}\n")
        with self.assertRaisesRegex(ValueError, "量纲"):
            self.read('SWEEP\n"time" "sweep"\nVALUE\n"time" 0 "n" 1mA\n"time" 1 "n" 2mV\nEND\n')

    def test_prefixes_do_not_set_or_change_per_channel_dimension(self):
        v, i, r = self.read("time,v,i,r\n0,1m,1A,1kΩ\n1,2uV,2a,2Ohm\n2,3V,3uA,3\n3,4,4f,4m\n")
        self.assertEqual(list(v.y), [.001, 2e-6, 3, 4])
        self.assertEqual(list(i.y), [1, 2e-18, 3e-6, 4e-15])
        self.assertEqual(list(r.y), [1000, 2, 3, .004])
        phase, = self.read("time,phase\n0,2°\n1,3deg\n")
        self.assertEqual(list(phase.y), [2, 3])

    def test_viva_quantity_constrains_header_and_values_without_a_unit(self):
        for quantity, wrong in (("Voltage", "mA"), ("current", "V"), ("Power", "kHz"), ("Hz", "mV")):
            header = f";VOUT\n;X,Y\n;time,{quantity}\n;s,\n"
            for rows in (f"time [s],VOUT [{wrong}]\n0,1\n1,2\n", f"0,1{wrong}\n1,2\n"):
                with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, "VOUT.*量纲"):
                    self.read(header + rows)

    def test_viva_blank_units_keep_distinct_quantities_and_allow_header_scales(self):
        data = (";VOUT;ILOAD\n;X,Y;X,Y\n;time,Voltage;time,Current\n;s,;s,\n"
                "X [s],Y [mV],X [s],Y [uA]\n0,1V,0,1mA\n1,2,1,3\n")
        v, i = self.read(data)
        self.assertEqual((v.header, list(v.y)), ("VOUT [mV]", [1000, 2]))
        self.assertEqual((i.header, list(i.y)), ("ILOAD [uA]", [1000, 3]))
        with self.assertRaisesRegex(ValueError, "ILOAD.*量纲"):
            self.read(data.replace("[uA]", "[mV]"), ["VOUT"])

    def test_slew_uses_numerator_and_denominator_scales(self):
        for base in ("V", "A"):
            with self.subTest(base=base):
                trace, = self.read(f";rate\n;X,Y\n;time,{base}/s\n;s,{base}/us\n"
                                   f"0,1{base}/s\n1,2{base}/ms\n2,3{base}/μs\n3,4{base}/ns\n"
                                   f"4,5m{base}/ns\n5,500m\n6,7\n")
                self.assertEqual(trace.dimension, base.lower() + "/s")
                self.assertEqual(list(trace.y), [1e-6, .002, 3, 4000, 5, .5, 7])
        with self.assertRaisesRegex(ValueError, "量纲"):
            self.read("time,rate [V/us]\n0,1A/ms\n1,2\n")
        with self.assertRaisesRegex(ValueError, "不一致"):
            self.read(";rate\n;X,Y\n;time,V/s\n;s,V/us\ntime [s],rate [V/ms]\n0,1\n1,2\n")

    def test_viva_accepts_aliases_without_changing_column_labels(self):
        for quantity, unit, header, suffix, dimension in (
                ("Temperature", "°C", "C", "degC", "degc"), ("Temperature", "K", "K", "K", "k"),
                ("Voltage", "Vrms", "V", "Vrms", "v"),
                ("Voltage", "Vpp", "V", "Vpp", "v"), ("Resistance", "Ohms", "Ω", "ohm", "ohm"),
                ("dB", "dBV", "dB", "dBV", "db")):
            with self.subTest(unit=unit):
                trace, = self.read(f";out\n;X,Y\n;time,{quantity}\n;s,{unit}\n"
                                   f"time [s],out [{header}]\n0,1{suffix}\n1,2\n")
                self.assertEqual((trace.unit, trace.dimension, list(trace.y)), (unit, dimension, [1, 2]))
        with self.assertRaisesRegex(ValueError, "量纲"):
            self.read(";Tdie\n;X,Y\n;time,Temperature\n;s,degC\n0,27\n1,300K\n")


class DeviceParameterTests(unittest.TestCase):
    def test_jfet_area_and_mos_multiplier_off_and_named_values(self):
        for dialect in ("spice", "spectre"):
            for name, nodes, model, key in (("J1", "D G S", "njf", "area"),
                                            ("M1", "D G S B", "nch", "m")):
                for pins in (nodes, f"({nodes})"):
                    for tail, extra in (("2 OFF", {key: "2"}), ("OFF", {}),
                                        (f"2 {key}=4 off", {key: "4"})):
                        line = f"{name} {pins} {model} {tail}"
                        with self.subTest(dialect=dialect, line=line):
                            inst = GEO["device"](line, {}, dialect)
                            self.assertEqual(inst["params"], dict(model=model, off="OFF", **extra))
                            self.assertEqual([p["net"] for p in inst["pins"]], nodes.split())
                            self.assertEqual([p["name"] for p in inst["pins"]], nodes.split())

    def test_unknown_position_warns_without_discarding_known_parameters(self):
        for ext in (".sp", ".scs"):
            pins = b"d g s" if ext == ".sp" else b"(d g s)"
            deck = b"J1 " + pins + b" njf 2 UNUSED OFF\nM1 (d g s b) nch OFF UNKNOWN\n"
            with self.subTest(ext=ext), redirect_stderr(StringIO()) as stderr:
                data = GEO["netlist"](Path("test" + ext), deck, None, 100)
                jfet, mos = data["schematic"]["instances"]
                self.assertEqual(jfet["params"], dict(model="njf", area="2", off="OFF"))
                self.assertEqual(mos["params"], dict(model="nch", off="OFF"))
                for token in ("UNUSED", "UNKNOWN"):
                    self.assertTrue(any(token in w for w in data["warnings"]))
                    self.assertIn(token, stderr.getvalue())

    def test_spectre_mixed_tail_preserves_external_master_and_all_nets(self):
        for name, nets in (("M_DRV", "EN IN VDD mp_gate 0"), ("M2", "a b c d nch 0"),
                           ("J3", "a b c njf_gate 0")):
            with self.subTest(name=name), redirect_stderr(StringIO()) as warnings:
                inst = GEO["device"](f"{name} {nets} buck_drv_logic", {}, "spectre")
                self.assertEqual(inst["master"], "buck_drv_logic")
                self.assertEqual(inst["params"], {"model": "buck_drv_logic"})
                self.assertEqual([p["net"] for p in inst["pins"]], nets.split())
                self.assertIn("括号", warnings.getvalue())

    def test_unparenthesized_scs_unknown_token_cannot_reassign_jfet_model(self):
        with redirect_stderr(StringIO()):
            data = GEO["netlist"](Path("mixed.scs"), b"J1 d g s njf 2 UNUSED OFF\n", None, 100)
        inst, = data["schematic"]["instances"]
        self.assertEqual(inst["master"], "OFF")
        self.assertEqual([p["net"] for p in inst["pins"]], "d g s njf 2 UNUSED".split())
        self.assertTrue(any("UNUSED" in note for note in data["warnings"]))

    def test_custom_spectre_master_keeps_positional_pins_and_known_tail(self):
        for name, nodes, key in (("J1", "D G S", "area"), ("M1", "D G S B", "m")):
            inst = GEO["device"](f"{name} {nodes} custom_18 2 OFF", {}, "spectre")
            self.assertEqual(inst["params"], {"model": "custom_18", key: "2", "off": "OFF"})
            self.assertEqual([p["net"] for p in inst["pins"]], nodes.split())
            self.assertEqual(inst["pins"][0]["name"], "P1")

    def test_spectre_subckt_keeps_ground_model_like_nets_and_conditional_off(self):
        deck = (b"Mctl A B C D 0 bias_cell\nMaux A B C D 0 custom\n"
                b"Mlogic A B C nch bias_cell\nJctrl (A B C) logic state=en ? ON : OFF\n"
                b"subckt logic (en lo hi)\nends logic\n")
        with redirect_stderr(StringIO()):
            data = GEO["netlist"](Path("external.scs"), deck, None, 100)
        a, b, c, d = data["schematic"]["instances"]
        for inst, model, pins in ((a, "bias_cell", "A B C D 0"), (b, "custom", "A B C D 0"),
                                  (c, "bias_cell", "A B C nch")):
            self.assertEqual(inst["params"], {"model": model})
            self.assertEqual([p["net"] for p in inst["pins"]], pins.split())
        self.assertEqual(d["params"], {"state": "en ? ON : OFF", "model": "logic"})

    def test_ambiguous_mos_bulk_warns_and_explicit_pin_list_resolves_it(self):
        for dialect in ("spice", "spectre"):
            with self.subTest(dialect=dialect), redirect_stderr(StringIO()) as errors:
                GEO["device"]("M1 d g s nch EXTRA OFF", {}, dialect)
                self.assertIn("EXTRA", errors.getvalue())
                inst = GEO["device"]("M1 (d g s) nch EXTRA OFF", {}, dialect)
                self.assertEqual(inst["params"], {"model": "nch", "off": "OFF"})
                self.assertEqual(len(inst["pins"]), 3)

    def test_transient_sources_are_not_dc(self):
        for source in ("V1", "I1"):
            for pins in ("out 0", "(out 0)"):
                prefix = f"{source} {pins} "
                for value in ("PULSE(0 1 0 1n 1n 2n 5n)", "pwl(0 0 1m 2)", "Sin(0 1 1k)",
                              "EXP(0 1 1n 2n)", "sffm(0 1 1k 2 100)"):
                    for dialect in ("spice", "spectre"):
                        with self.subTest(line=prefix + value, dialect=dialect):
                            inst = GEO["device"](prefix + value, {}, dialect)
                            self.assertEqual(inst["params"], {"source": value})
                for dc in ("DC 1m", "1m"):
                    inst = GEO["device"](prefix + dc, {}, "spice")
                    self.assertEqual(inst["params"], {source[0].lower() + "dc": "1m"})


class PublicationFallbackTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.out = self.root / "result"
        self.side = self.root / "result.source.json"

    def publish(self, tool, error, exclusive_open=os.open):
        # Exercise POSIX publication on Windows without changing pathlib's OS.
        fs = SimpleNamespace(**vars(os))
        fs.name, fs.link, fs.open = "posix", Mock(side_effect=error), exclusive_open
        publish = tool["publish_new"]
        with patch.dict(publish.__globals__, os=fs):
            publish(self.out, b"data\n", self.side, b"{}" if tool is GEO else "{}")
        self.assertEqual(fs.link.call_count, 2)

    def test_shared_mount_without_links_publishes_both_files(self):
        for tool in (WAVE, GEO):
            for code in (errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV, errno.ENOSYS, errno.EACCES):
                with self.subTest(tool=tool["__file__"], code=code):
                    self.publish(tool, OSError(code, "links unavailable"))
                    self.assertEqual(self.out.read_bytes(), b"data\n")
                    self.assertEqual(self.side.read_bytes(), b"{}")
                    self.out.unlink()
                    self.side.unlink()

    def test_exclusive_copy_loses_race_without_overwriting_the_winner(self):
        def race(path, flags, mode):
            if path == self.out:
                path.write_bytes(b"other")
            return os.open(path, flags, mode)

        for tool in (WAVE, GEO):
            with self.subTest(tool=tool["__file__"]), self.assertRaises(FileExistsError):
                self.publish(tool, PermissionError(), race)
            self.assertEqual(self.out.read_bytes(), b"other")
            self.assertEqual(list(self.root.iterdir()), [self.out])
            self.out.unlink()

    def test_concurrent_replacement_of_copied_sidecar_is_preserved(self):
        def replace_side(path, flags, mode):
            if path == self.out:
                other = self.root / "other"
                other.write_bytes(b"other metadata")
                other.replace(self.side)
            return os.open(path, flags, mode)

        for tool in (WAVE, GEO):
            with self.subTest(tool=tool["__file__"]), self.assertRaises(FileExistsError):
                self.publish(tool, PermissionError(), replace_side)
            self.assertEqual(self.side.read_bytes(), b"other metadata")
            self.assertEqual(list(self.root.iterdir()), [self.side])
            self.side.unlink()

    def test_partial_copy_rolls_back_output_and_its_copied_sidecar(self):
        def fail(source, target):
            target.write(source.read(1))
            if self.side.exists() and self.out.exists():
                raise OSError("disk full")
            target.write(source.read())

        for tool in (WAVE, GEO):
            with self.subTest(tool=tool["__file__"]), patch("shutil.copyfileobj", fail):
                with self.assertRaisesRegex(OSError, "disk full"):
                    self.publish(tool, OSError("links unavailable"))
                self.assertEqual(list(self.root.iterdir()), [])

    def test_failed_stream_open_closes_descriptor_and_rolls_back_created_file(self):
        for tool in (WAVE, GEO):
            with self.subTest(tool=tool["__file__"]), patch.object(os, "fdopen", side_effect=OSError("failed")) as stream:
                with self.assertRaisesRegex(OSError, "failed"):
                    self.publish(tool, PermissionError())
                self.assertEqual(list(self.root.iterdir()), [])
                with self.assertRaises(OSError):
                    os.fstat(stream.call_args.args[0])


class SkillLocatorTests(unittest.TestCase):
    def test_design_path_truncation_respects_utf8_character_boundaries(self):
        # Static guard only. Cadence execution requires an authorized OA library.
        skill = (TOOLS / "virtuoso_export.il").read_text(encoding="utf-8")
        body = skill.split("procedure(awGeoSourceText(", 1)[1].split("\nprocedure(", 1)[0]
        self.assertIn("unless(byte >= 128 && byte <= 191 count = count + 1)", body)
        self.assertIn("when(count == limit - 3 cut = i)", body)
        self.assertIn("unless(limit == 512 error(", body)
        self.assertIn('warn("AW: designPath truncated', body)
        self.assertIn('strcat(substring(s 1 cut) "...")', body)
        self.assertIn('awGeoSourceText(buildString(reverse(paths) " | ") 512 esc)', skill)


class GeometryPublicationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "device.sp"
        self.source.write_bytes(b"R1 a b 1k\n")
        self.output = self.root / "device.json"
        self.side = self.root / "device.json.source.json"
        self.operation = "rename" if os.name == "nt" else "link"
        self.publish = getattr(os, self.operation)

    def export(self):
        args = ["geo", "--from-netlist", str(self.source), "--out", str(self.output), "--strip-source-meta"]
        with patch.object(sys, "argv", args), redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            GEO["main"]()

    def test_partial_staging_leaves_neither_output(self):
        write = Path.write_bytes

        def fail_side(path, payload):
            if path.name == "source.json":
                write(path, payload[:5])
                raise OSError("disk full")
            return write(path, payload)

        with patch.object(Path, "write_bytes", fail_side), self.assertRaises(SystemExit):
            self.export()
        self.assertEqual(list(self.root.iterdir()), [self.source])

    def test_geometry_publish_failure_rolls_back_sidecar_and_allows_retry(self):
        def fail_geometry(source, target):
            if target == self.output:
                self.assertEqual(json.loads(self.side.read_bytes())["geometryFile"], self.output.name)
                raise OSError("publication failed")
            return GEO["_publish_file"](source, target)

        with patch.dict(GEO["publish_new"].__globals__, _publish_file=fail_geometry), self.assertRaises(SystemExit):
            self.export()
        self.assertEqual(list(self.root.iterdir()), [self.source])
        self.export()
        self.assertNotIn("sourceMeta", json.loads(self.output.read_bytes()))
        self.assertIn("designPath", json.loads(self.side.read_bytes()))

    def test_concurrent_outputs_and_replaced_sidecar_survive_rollback(self):
        def race(source, target):
            if target == self.output:
                other = self.root / "other"
                other.write_bytes(b"other sidecar")
                other.replace(self.side)
                self.output.write_bytes(b"other geometry")
            return self.publish(source, target)

        with patch.object(os, self.operation, race), self.assertRaises(SystemExit):
            self.export()
        self.assertEqual(self.output.read_bytes(), b"other geometry")
        self.assertEqual(self.side.read_bytes(), b"other sidecar")
        self.assertEqual(set(self.root.iterdir()), {self.source, self.output, self.side})


if __name__ == "__main__":
    unittest.main()
