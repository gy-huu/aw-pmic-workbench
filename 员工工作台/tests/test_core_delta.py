"""Synthetic material pairs only. No archive, simulator, database or model."""

from copy import deepcopy
import json
from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core_delta import compare


def schematic():
    return dict(
        unit="图面单位",
        bbox=[0, 0, 10, 10],
        instances=[
            dict(
                id="A",
                name="M0",
                master="synthetic",
                orient="R0",
                bbox=[0, 0, 3, 2],
                pins=[dict(name="G", net="IN", x=1, y=2), dict(name="D", net="OUT", x=2, y=3)],
                shapes=[dict(id="inside", type="line", points=[[0, 0], [1, 2]], layer="symbol")],
                params=dict(w="1u", l="100n", nf=2, model="sample"),
            ),
            dict(name="R0", master="testR", bbox=[3, 3, 4, 4], params={"r": 220}, pins=[]),
        ],
        terminals=[dict(name="OUT", dir="output", net="OUT", pins=1)],
        shapes=[dict(id="wire-a", type="line", points=[[0, 0], [4, 4]], net="OUT", layer="wire")],
    )


def layout():
    return dict(
        bbox=[0, 0, 25, 30],
        instances=[],
        terminals=[dict(name="IN", pins=1, net="IN"), dict(name="OUT", pins=0, net="OUT")],
        shapes=[
            dict(id="sA", type="rect", bbox=[0, 0, 1, 2], layer="M1", purpose="drawing"),
            dict(id="sB", type="path", points=[[0, 0], [1, 1]], width=0.15, layer="M2", purpose="pin"),
        ],
    )


def wave():
    return dict(
        schema="aw.core.wave.v1",
        unit="s",
        t=[0, 1, 2],
        count=3,
        digest="0" * 64,
        series=[dict(name="out", unit="V", min=0, max=2, atMin=0, atMax=1, final=1, values=[0, 2, 1])],
    )


def pair():
    base = dict(
        projectId="P-" + "1" * 32,
        id="D-" + "a" * 32,
        rev=2,
        major=1,
        subject="ＴｅＳＴ　模块",
        state="approved",
        sha="c" * 64,
        baseHash="",
        materialOnly=True,
        engineeringApproved=False,
        checks=[
            dict(name="电气核对", status="passed", detail="合成记录"),
            dict(name="资料核对", status="unverified", detail="无记录"),
        ],
        geometry=dict(
            schema="aw.design.geometry.v1", unit="µm", schematic=schematic(), layout=layout(), wave=wave()
        ),
    )
    current = dict(
        deepcopy(base),
        id="D-" + "b" * 32,
        subject="test 模块",
        state="proposed",
        sha="d" * 64,
        rev=1,
        major=2,
        baseHash=base["sha"],
    )
    return base, current


def values(result):
    return {(r["group"], r["name"]): (r["before"], r["after"], r["unit"]) for r in result["rows"]}


class MaterialDelta(unittest.TestCase):
    def check_output(self, d):
        self.assertEqual(
            set(d), {"baseMajor", "baseSha", "baseId", "changed", "omitted", "rows", "warnings"}
        )
        self.assertEqual(d["changed"], d["omitted"] + len(d["rows"]))
        self.assertLessEqual(len(d["rows"]), 120)
        self.assertTrue(any("工程" in note for note in d["warnings"]))
        for note in d["warnings"]:
            self.assertLessEqual(len(note), 180)
        for row in d["rows"]:
            self.assertEqual(set(row), {"group", "name", "before", "after", "unit"})
            for key, limit in (("group", 32), ("name", 100), ("before", 160), ("after", 160), ("unit", 24)):
                self.assertIs(type(row[key]), str)
                self.assertLessEqual(len(row[key]), limit)
            self.assertNotEqual(row["before"], row["after"])
        self.assertEqual(d, json.loads(json.dumps(d, allow_nan=False, ensure_ascii=False)))

    def test_positive_scope_and_identity_of_previous_approved_major(self):
        old, new = pair()
        new["changes"] = [dict(name="manual claim", before="a", after="b")]
        d = compare(old, new)
        self.check_output(d)
        self.assertEqual((d["baseMajor"], d["baseSha"], d["baseId"]), (1, old["sha"], old["id"]))
        self.assertEqual(d["changed"], 0)
        self.assertEqual(d["rows"], [])

    def test_declared_values_match_by_name_without_geometry_or_unit_conversion(self):
        old, new = pair()
        old.update(
            geometry=None,
            changes=[
                dict(name="M1.W", before="2", after="3", unit="µm"),
                dict(name="R", after=1, unit="kΩ"),
                dict(name="C", after="5", unit="pF"),
                dict(name="L", after="2", unit="µm"),
            ],
        )
        new.update(
            geometry=None,
            changes=[
                dict(name="R", after=1000, unit="Ω"),
                dict(name="C", after="5", unit="nF"),
                dict(name="M1.W", before="99", after="4", unit="µm"),
                dict(name="M", after="4"),
            ],
        )
        d = compare(old, new)
        self.check_output(d)
        rows = values(d)
        self.assertEqual(rows["申报参数", "M1.W"], ("3", "4", "µm"))
        self.assertEqual(rows["申报参数", "R"], ("1", "1000", "kΩ → Ω"))
        self.assertEqual(rows["申报参数", "C · 单位"][:2], ("pF", "nF"))
        self.assertNotIn(("申报参数", "C"), rows)
        self.assertEqual(rows["申报参数", "L"][:2], ("存在", "已移除"))
        self.assertEqual(rows["申报参数", "M"][:2], ("无此项", "已新增"))
        self.assertIn("不换算", "".join(d["warnings"]))

    def test_declarations_duplicate_missing_name_and_missing_value_fail_closed(self):
        old, new = pair()
        old["changes"] = [dict(name="X", after=1), dict(name="Y", after=0), dict(name="Z", after="")]
        new["changes"] = [
            dict(name="X", after=2),
            dict(name="X", after=1),
            dict(name="Z", after=3),
            dict(id=42, after=2),
        ]
        d = compare(old, new)
        self.assertEqual(d["rows"], [])
        for warning in ("重复标识", "缺少可用的唯一标识", "缺少有效本版值", "未注明单位"):
            self.assertIn(warning, "".join(d["warnings"]))

    def test_refuse_unapproved_wrong_subject_cross_project_or_wrong_hash(self):
        old, new = pair()
        for bad in (
            dict(state="returned"),
            dict(state="proposed"),
            dict(major=True),
            dict(major=0),
            dict(projectId=""),
            dict(id=""),
            dict(sha="not-a-digest"),
        ):
            with self.assertRaises(ValueError):
                compare(dict(old, **bad), new)
        for bad in (
            dict(projectId="P-" + "f" * 32),
            dict(subject="other"),
            dict(baseHash="b" * 64),
            dict(subject=""),
            dict(baseHash=None),
        ):
            with self.assertRaises(ValueError):
                compare(old, dict(new, **bad))
        with self.assertRaises(ValueError):
            compare(None, new)

    def test_top_level_parameter_map_and_rows_compare_by_name_value_and_unit(self):
        old, new = pair()
        old.update(geometry=None, parameters={"偏置": 0, "W": "1u"})
        new.update(geometry=None, parameters=[dict(label="W", value="1u"), dict(name="偏置", after=0)])
        self.assertEqual(compare(old, new)["changed"], 0)
        new["parameters"][0]["value"] = "2u"
        new["parameters"][1].update(unit="mA", before=42)
        result = compare(old, new)
        self.check_output(result)
        self.assertEqual(values(result)["设计参数", "W"], ("1u", "2u", ""))
        self.assertEqual(values(result)["设计参数", "偏置 · 单位"][:2], ("未提供", "mA"))
        new["parameters"] = {"偏置": 0, "W": "3u"}
        self.assertEqual(values(compare(old, new))["设计参数", "W"][:2], ("1u", "3u"))
        del new["parameters"]
        self.assertEqual(compare(old, new)["changed"], 2)

    def test_direct_device_fields_match_nested_values_and_keep_conflicting_fields(self):
        for field in ("W", "L", "w", "l", "m", "nf", "fingers", "r", "c", "mult", "wf", "wt"):
            with self.subTest(field=field):
                old, new = pair()
                a, b = [r["geometry"]["schematic"]["instances"][0] for r in (old, new)]
                a["params"] = {field.lower(): 1}
                b.pop("params")
                b[field] = 1
                self.assertEqual(compare(old, new)["changed"], 0)
                b[field] = 2
                name = field.upper() if field in "WwLl" else field
                detail = values(compare(old, new))
                self.assertEqual(detail["原理图参数", "A · " + name][:2], ("1", "2"))
                b["params"] = a["params"].copy()
                result = compare(old, new)
                self.assertEqual(result["changed"], 1)
                self.assertIn("冲突", "".join(result["warnings"]))

    def test_device_ids_pin_nets_params_and_name_only_device(self):
        old, new = pair()
        inst, resistor = new["geometry"]["schematic"]["instances"]
        inst.update(name="renamed", orient="MY", bbox=[0, 0, 5, 2])
        inst["pins"][0]["net"] = "VIN"
        inst["pins"][1]["x"] = 5
        inst["pins"].reverse()
        inst["params"] = {"W": "2u", "L": "110n", "nf": 4, "model": "sample"}
        inst["shapes"][0]["layer"] = "terminal"
        resistor["params"]["r"] = 330
        d = compare(old, new)
        self.check_output(d)
        diff = values(d)
        self.assertEqual(diff[("原理图实例", "A · 名称")][:2], ("M0", "renamed"))
        self.assertEqual(diff[("原理图参数", "A · W")][:2], ("1u", "2u"))
        self.assertEqual(diff[("原理图参数", "A · L")][:2], ("100n", "110n"))
        self.assertEqual(diff[("原理图参数", "A · nf")][:2], ("2", "4"))
        self.assertEqual(diff[("原理图参数", "R0 · r")][:2], ("220", "330"))
        self.assertEqual(diff[("原理图引脚", "A/G · 网络")][:2], ("IN", "VIN"))
        self.assertIn(("原理图引脚", "A/D · 位置"), diff)
        self.assertEqual(diff[("原理图图形", "A/inside · 图层")][:2], ("symbol", "terminal"))
        self.assertNotIn(("原理图参数", "A · model"), diff)

    def test_shape_layers_units_bbox_terminals_and_explicit_add_remove(self):
        old, new = pair()
        panel = new["geometry"]["layout"]
        panel["unit"] = "nm"
        panel["bbox"][2] = 27
        panel["terminals"][1]["pins"] = 2
        panel["shapes"][0].update(layer="M3", purpose="pin", bbox=[1, 0, 3, 4])
        panel["shapes"][1].update(width=0.21, points=[[1, 1], [2, 2], [3, 3]])
        panel["shapes"].append(dict(id="new", type="rect", bbox=[0, 0, 1, 1]))
        new["geometry"]["schematic"]["shapes"].clear()
        d = compare(old, new)
        self.check_output(d)
        diff = values(d)
        self.assertEqual(diff[("版图", "坐标单位")][:2], ("µm", "nm"))
        self.assertEqual(diff[("版图", "边界 bbox")][2], "µm → nm")
        self.assertEqual(diff[("版图端口", "OUT · pin 数")], ("0", "2", "个"))
        self.assertEqual(diff[("版图图形", "sA · 图层")][:2], ("M1", "M3"))
        self.assertIn(("版图图形", "sA · 用途"), diff)
        self.assertIn(("版图图形", "sA · 边界 bbox"), diff)
        self.assertIn(("版图图形", "sB · 顶点"), diff)
        self.assertEqual(diff[("版图图形", "sB · 线宽")][:2], ("0.15", "0.21"))
        self.assertIn(("版图图形", "new"), diff)
        self.assertIn(("原理图图形", "wire-a"), diff)
        self.assertTrue(any("单位改变" in msg for msg in d["warnings"]))

    def test_terminal_pin_positions_nets_and_layers_change_with_same_count(self):
        old, new = pair()
        pins = [dict(id="p1", net="IN", layer="M1", x=1, y=2), dict(name="p2", net="IN", x=2, y=3)]
        old["geometry"]["layout"]["terminals"][0]["pins"] = pins
        new["geometry"]["layout"]["terminals"][0]["pins"] = list(reversed(deepcopy(pins)))
        self.assertEqual(compare(old, new)["changed"], 0)
        new["geometry"]["layout"]["terminals"][0]["pins"][1].update(net="OUT", layer="M2", x=5)
        result = compare(old, new)
        self.check_output(result)
        self.assertEqual(result["changed"], 3)
        diff = values(result)
        self.assertEqual(diff["版图端口引脚", "IN/p1 · 位置"], ("[1,2]", "[5,2]", "µm"))
        self.assertEqual(diff["版图端口引脚", "IN/p1 · 网络"][:2], ("IN", "OUT"))
        self.assertEqual(diff["版图端口引脚", "IN/p1 · 图层"][:2], ("M1", "M2"))

    def test_nested_instance_parameters_distinguish_boolean_and_number(self):
        old, new = pair()
        left, right = (p["geometry"]["schematic"]["instances"][0]["params"] for p in (old, new))
        left.update(mask=[1], mode={"a": [0]}, flag=1, gain=[1, 2])
        right.update(mask=[True], mode={"a": [False]}, flag=True, gain=[1.0, 2])
        result = compare(old, new)
        self.check_output(result)
        self.assertEqual(result["changed"], 3)
        diff = values(result)
        self.assertEqual(diff["原理图参数", "A · mask"][:2], ("[1]", "[true]"))
        self.assertEqual(diff["原理图参数", "A · mode"][:2], ('{"a":[0]}', '{"a":[false]}'))
        self.assertEqual(diff["原理图参数", "A · flag"][:2], ("1", "true"))

    def test_missing_net_or_duplicate_id_never_implies_disconnection_or_deletion(self):
        old, new = pair()
        device = new["geometry"]["schematic"]["instances"][0]
        device["pins"][0].pop("net")
        shapes = new["geometry"]["layout"]["shapes"]
        shapes[1]["id"] = shapes[0]["id"]
        d = compare(old, new)
        self.assertEqual(d["changed"], 0)
        self.assertIn("未比较", str(d["warnings"]))
        self.assertIn("未推断新增或移除", str(d["warnings"]))

    def test_explicit_device_id_wins_over_a_name_shared_by_other_devices(self):
        old, new = pair()
        for record in (old, new):
            devices = record["geometry"]["schematic"]["instances"]
            devices.append(dict(deepcopy(devices[0]), id="B"))
        newer = new["geometry"]["schematic"]["instances"]
        newer[-1]["params"]["l"] = "250n"
        newer.reverse()
        d = compare(old, new)
        self.assertEqual(d["changed"], 1)
        self.assertEqual(d["rows"][0]["name"], "B · L")

    def test_reorder_by_itself_is_not_a_change(self):
        old, new = pair()
        for v in ("schematic", "layout"):
            data = new["geometry"][v]
            for key in ("instances", "shapes", "terminals"):
                data[key].reverse()
            for inst in data["instances"]:
                inst["pins"].reverse()
                inst["params"] = dict(reversed(list(inst["params"].items())))
        new["checks"].reverse()
        self.assertEqual(compare(old, new)["changed"], 0)

    def test_duplicate_missing_or_incompatible_ids_do_not_create_guesses(self):
        old, new = pair()
        panel = new["geometry"]["layout"]
        panel["shapes"] = [
            dict(id="sA", layer="set1"),
            dict(id="sA", layer="set2"),
            dict(name="sB", layer="set3"),
        ]
        panel["terminals"][0].pop("pins")
        inst = new["geometry"]["schematic"]["instances"]
        inst[0].pop("id")
        inst[0]["params"]["w"] = "changed"
        inst.append(dict(inst[-1], params={"r": 100}))
        d = compare(old, new)
        self.assertEqual(d["rows"], [])
        self.assertIn("重复", str(d["warnings"]))
        self.assertIn("缺少", str(d["warnings"]))
        self.assertIn("未比较", str(d["warnings"]))

    def test_ambiguous_pin_and_parameter_names_are_not_matched(self):
        old, new = pair()
        device = new["geometry"]["schematic"]["instances"][0]
        device["pins"].append(dict(name="G", net="wrong"))
        device["params"]["W"] = "unsupported duplicate"
        d = compare(old, new)
        self.assertEqual(d["changed"], 0)
        self.assertIn("重复标识", str(d["warnings"]))
        self.assertIn("重名", str(d["warnings"]))

    def test_waveform_digest_and_retained_samples_even_with_identical_stats(self):
        old, new = pair()
        wave = new["geometry"]["wave"]
        wave["digest"] = "e" * 64
        delta = compare(old, new)
        self.assertEqual(delta["changed"], 1)
        self.assertEqual(values(delta)["波形", "原始 CSV SHA-256"][:2], ("0" * 64, "e" * 64))
        for data in (old, new):
            current = data["geometry"]["wave"]
            current.update(digest="0" * 64, count=5, t=[-1, 0, 0.5, 1, 2])
            current["series"][0]["values"] = [0.5, 0, 1, 2, 1]
        wave["t"][0], wave["t"][-1] = -2, 3
        delta = compare(old, new)
        self.assertEqual(values(delta)["波形", "起始时刻"], ("-1", "-2", "s"))
        self.assertEqual(values(delta)["波形", "结束时刻"], ("2", "3", "s"))
        wave["t"] = [-1, 0, 0.6, 1, 2]
        wave["series"][0]["values"][2] = 0.8
        delta = compare(old, new)
        self.assertEqual(delta["changed"], 2)
        self.assertIn(("波形", "窗口内采样时刻"), values(delta))
        self.assertIn(("波形", "out · 采样值"), values(delta))

    def test_waveform_extrema_time_units_and_verification_records(self):
        old, new = pair()
        series = new["geometry"]["wave"]["series"][0]
        series.update(min=-1, atMin=1, max=3, atMax=2, final=3, values=[0, -1, 3])
        new["checks"][0].update(status="failed", detail="所述检查失败")
        new["checks"][1]["detail"] = "修改核对范围"
        d = compare(old, new)
        self.check_output(d)
        diff = values(d)
        self.assertEqual(diff[("波形", "out · 最小值")], ("0", "-1", "V"))
        self.assertEqual(diff[("波形", "out · 最大值")], ("2", "3", "V"))
        self.assertEqual(diff[("波形", "out · 最大值时刻")], ("1", "2", "s"))
        self.assertEqual(diff[("波形", "out · 最小值时刻")], ("0", "1", "s"))
        self.assertEqual(diff[("波形", "out · 末值")], ("1", "3", "V"))
        self.assertEqual(diff[("核验记录", "电气核对 · 状态")][:2], ("passed", "failed"))
        self.assertIn(("核验记录", "资料核对 · 说明"), diff)

    def test_absent_geometry_incomplete_stats_and_duplicate_checks_are_reported(self):
        old, new = pair()
        new["geometry"] = None
        new["checks"].append(dict(name="电气核对", status="failed", detail="重名"))
        d = compare(old, new)
        self.check_output(d)
        self.assertEqual(d["changed"], 0)
        self.assertIn("重复", str(d["warnings"]))
        self.assertIn("未比较几何", str(d["warnings"]))
        old, new = pair()
        new["geometry"]["wave"]["series"][0]["max"] = float("nan")
        new["geometry"]["layout"].pop("bbox")
        d = compare(old, new)
        self.assertEqual(d["changed"], 0)
        self.assertIn("统计量缺失", str(d["warnings"]))
        self.assertIn("边界数据不全", str(d["warnings"]))

    def test_at_most_120_bounded_rows_with_precise_omission_count(self):
        old, new = pair()
        for obj, layer in ((old, "M1"), (new, "M2")):
            obj["geometry"]["layout"]["shapes"] = [
                dict(id=f"G-{i:04d}", layer=layer, type="rect", bbox=[0, 0, 1, 1]) for i in range(500)
            ]
        new["checks"][0]["status"] = "failed"
        new["geometry"]["wave"]["series"][0]["max"] = 3
        before = deepcopy((old, new))
        report = compare(old, new)
        self.assertEqual((old, new), before)
        self.check_output(report)
        self.assertEqual((report["changed"], len(report["rows"]), report["omitted"]), (502, 120, 382))
        self.assertIn(("核验记录", "电气核对 · 状态"), values(report))
        self.assertIn(("波形", "out · 最大值"), values(report))
        random.Random(7).shuffle(new["geometry"]["layout"]["shapes"])
        self.assertEqual(report, compare(old, new))

    def test_distinct_long_values_are_bounded_deterministically(self):
        old, new = pair()
        prefix = "x" * 300
        for i, record in enumerate((old, new)):
            inst = record["geometry"]["schematic"]["instances"][0]
            inst["params"][prefix] = prefix + str(i)
        first = compare(old, new)
        self.check_output(first)
        self.assertEqual(first["changed"], 1)
        self.assertEqual(first, compare(old, new))


if __name__ == "__main__":
    unittest.main(verbosity=2)
