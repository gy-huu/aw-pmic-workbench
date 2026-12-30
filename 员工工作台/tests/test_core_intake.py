"""In-memory intake and audit examples without storage, model or network dependencies."""

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_context
import core_intake
from core_intake import analyze_knowledge, suggest, validate_candidate


def card(index, body, **changes):
    result = dict(
        id="K-" + f"{index:032x}",
        rev=1,
        code=f"K{index:03}",
        projectId="P-" + "a" * 32,
        state="active",
        kind="decision",
        stale=False,
        staleReasons=[],
        title="合成卡 " + str(index),
        body=body,
        tags=[],
        scope="",
        source="不应返回的原件位置",
        reason="不应返回的理由",
        refs=[],
        pinned=False,
    )
    result.update(changes)
    return result


class Intake(unittest.TestCase):
    def test_seven_kinds(self):
        examples = {
            "note": "准备讨论下一版电路的面积预算",
            "rule": "所有设计提交前必须复核接口版本",
            "decision": "评审已决定采用单写队列",
            "evidence": "台架实测 VIN=5 V、VOUT=1.8 V，满载时纹波 12 mV",
            "lesson": "复盘：上次修改引脚后忘记同步接口，导致返工",
            "counterexample": "反例：低温下实测启动时间与预测不符",
            "question": "是否必须在本轮冻结前通过全芯片 LVS？",
        }
        for kind, fragment in examples.items():
            with self.subTest(kind=kind):
                result = suggest(fragment, [])
                self.assertEqual(set(result), {"kind", "title", "scope", "tags", "warning", "related"})
                self.assertEqual(result["kind"], kind)
                self.assertTrue(result["title"])
                self.assertFalse(result["related"])
                self.assertLessEqual(len(result["title"]), 52)
                if kind != "note":
                    self.assertTrue(result["warning"])

    def test_not_a_rule(self):
        for raw in [
            "不是所有版本都必须锁定供电条件",
            "没有决定采用新数据库",
            "不建议把上次建议写成强制要求",
            "临时规定：本轮必须复核全部接口",
            "尚未决定是否必须做完整回归",
            "目前只在低温下必须手动复位",
            "建议版图交付前必须再核对一次过孔",
            "原文说“必须用双队列”，请核对",
            "不再要求签核前必须合并分支",
            "没有资料表明必须统一走这条线",
            "试用期间统一采用一个版本号",
            "我不认为所有任务都必须重试",
            "负责人没有批准将其作为强制要求",
            "上周曾经决定采用新接口",
            "并非必须重新布线",
            "规则已撤回，不应当照抄",
            "暂定以后必须两人审核",
        ]:
            with self.subTest(raw=raw):
                result = suggest(raw, [])
                self.assertNotIn(result["kind"], ("rule", "decision"))
                self.assertTrue(result["warning"])

    def test_review_status_wins_over_normative_words(self):
        for raw in (
            "未确定采用哪种架构",
            "文档必须更新但尚待评审",
            "仿真结果待核",
            "尚未批准新的归档规范",
            "是否必须填写仪器信息",
        ):
            with self.subTest(text=raw):
                self.assertEqual(suggest(raw, [])["kind"], "question")
        for raw in (
            "非必须内容只保留摘要",
            "上次要求必须全做但后来取消了",
            "只是一条意见，必须保存两份",
            "此前团队决定更换数据库",
        ):
            with self.subTest(text=raw):
                self.assertEqual(suggest(raw, [])["kind"], "note")
        self.assertEqual(suggest("实测必须注明仪表带宽", [])["kind"], "rule")

    def test_questions_and_uncertain_evidence(self):
        for text in (
            "待确认：是否必须开启自动重试",
            "要不要启用共享缓存",
            "PG 门限待核实",
            "尚未确认这一条规则",
            "能否缩小过孔间距？",
        ):
            self.assertEqual(suggest(text, [])["kind"], "question")
        for text in (
            "没有实测过功率管电流",
            "这不是仿真结果",
            "建议实测启动时间",
            "准备仿真 20 个角",
            "需要实测输出纹波",
            "没有找到反例",
        ):
            self.assertNotIn(suggest(text, [])["kind"], ("evidence", "counterexample"))

    def test_scope_and_tags(self):
        t = suggest("VIN=5 V、VOUT=1.8 V，温度=25℃，轻载下 PG 门限待确认。", [])
        for part in ("VIN=5 V", "VOUT=1.8 V", "温度=25℃", "轻载"):
            self.assertIn(part, t["scope"])
        self.assertIn("PG", t["tags"])
        tests = [
            ("版图中过孔和线宽要核对", ["版图", "过孔", "走线"]),
            ("ｄｒｃ 和 LVS 已经完成", ["DRC", "LVS"]),
            ("架构需要幂等消息队列与超时重试", ["架构", "幂等", "队列", "超时", "重试"]),
            ("提交前复核接口版本并保留证据", ["评审", "接口", "版本", "证据"]),
            ("整理会议纪要和周报，移交后归档", ["汇报", "交接", "归档"]),
            ("上电时 PG 和 FB 都要核对", ["PG", "FB"]),
        ]
        for raw, expected in tests:
            result = suggest(raw, [])
            self.assertTrue(set(expected) <= set(result["tags"]), result)
            self.assertEqual(len(result["tags"]), len(set(result["tags"])))
            self.assertLessEqual(len(result["tags"]), 5)
        self.assertNotIn("PG", suggest("预览 JPG 图片", [])["tags"])
        self.assertEqual(suggest("仅适用于模拟模块，复核接口。", [])["scope"], "仅适用于模拟模块")
        self.assertNotIn("适用于", suggest("不适用于模拟模块。", [])["scope"])

    def test_named_point_is_not_duplicated_or_guessed_from_a_range(self):
        self.assertEqual(suggest("VIN=5 V 时，必须测量输出纹波", [])["scope"], "VIN=5 V")
        self.assertEqual(suggest("只在导入时必须校验接口版本", [])["scope"], "只在导入时")
        self.assertNotIn("VIN=5 V", suggest("不是 VIN=5 V 时的结论", [])["scope"])
        for text in ("VIN=5 V 至 6 V", "VIN=5 V 或 6 V", "VIN=5 V±0.2 V", "VIN=5 V、6 V"):
            out = suggest(text + " 复核电源纹波", [card(1, "VIN=4 V 复核电源纹波")])
            self.assertNotIn("数值不同", str(out))

    def test_exact_duplicate_and_independent_scope(self):
        c = card(1, "复核 PG 门限。")
        out = suggest(" 复核 ＰＧ 门限 ", [c])
        self.assertEqual(out["related"][0]["id"], c["id"])
        self.assertIn("重复", out["related"][0]["why"])
        self.assertIn("重复", out["warning"])
        # Similarity may be useful, but opposite signs are not the same value.
        other = suggest("温度=-20℃，检查电源纹波", [card(2, "温度=20℃，检查电源纹波")])
        self.assertNotIn("重复", other["related"][0]["why"])
        self.assertIn("不同", other["related"][0]["why"])

    def test_possible_opposition_is_qualified(self):
        for a, b in [
            ("允许复用旧任务编号", "禁止复用旧任务编号"),
            ("接口必须使用幂等键", "接口不得使用幂等键"),
            ("开启自动重试", "关闭自动重试"),
            ("采用串行写入", "不采用串行写入"),
        ]:
            with self.subTest(a=a):
                out = suggest(b, [card(1, a)])
                self.assertIn("可能相反", out["related"][0]["why"])
                self.assertIn("可能", out["warning"])
        for a, b in [
            ("禁止删除原始波形", "允许删除临时报告"),
            ("禁止自动重试", "是否允许自动重试？"),
            ("并非禁止自动重试", "允许自动重试"),
            ("不要求禁止自动重试", "必须自动重试"),
        ]:
            self.assertNotIn("相反", str(suggest(a, [card(1, b)])))

    def test_unit_equivalence_and_different_conditions(self):
        for a, b in [
            ("VIN=5 V", "输入电压=5000 mV"),
            ("VIN=+5 V", "输入电压=5000 mV"),
            ("IOUT=0.1 A", "负载电流=100 mA"),
            ("ILOAD=0.1 A", "负载电流=100 mA"),
            ("IOUT=+100 mA", "ILOAD=0.1 A"),
            ("FSW=2 MHz", "开关频率=2000 kHz"),
            ("温度=25℃", "TEMP=25°C"),
        ]:
            out = suggest(a + " 时复核输出纹波", [card(1, b + " 时复核输出纹波")])
            self.assertTrue(out["related"])
            self.assertNotIn("数值不同", str(out))
        for a, b in [
            ("VIN=5 V", "输入电压=3.3 V"),
            ("VIN=+5 V", "输入电压=−5 V"),
            ("ILOAD=200 mA", "负载电流=100 mA"),
            ("负载电流=0.1 A", "IOUT=150 mA"),
            ("IOUT=0.1 A", "ILOAD=150 mA"),
            ("空载", "满载"),
            ("高温", "低温"),
            ("PG 上升", "PG 下降"),
        ]:
            out = suggest(a + " 时复核输出纹波", [card(1, b + " 时复核输出纹波")])
            self.assertIn("不同", out["related"][0]["why"])
            self.assertNotIn("相反", str(out))
        out = suggest("VIN=5 V 时复核输出纹波", [card(1, "VOUT=1.8 V 时复核输出纹波")])
        self.assertNotIn("数值不同", str(out))

    def test_weak_matches_not_returned(self):
        for a, b in [
            ("版本已收到", "版本有待归档"),
            ("PG 端子", "PG 电流"),
            ("版图匹配", "版图线宽"),
            ("温度 25℃", "电流 25 A"),
            ("需要检查结果", "项目确认结果"),
            ("提交前复核报告", "提交前检查走线"),
        ]:
            with self.subTest(a=a):
                self.assertEqual(suggest(a, [card(1, b, pinned=True)])["related"], [])

    def test_retained_decisions_and_lessons_rank_before_notes(self):
        rows = [
            card(1, "消息队列重试策略待讨论", kind="note"),
            card(2, "消息队列重试策略采用限次处理"),
            card(3, "消息队列重试策略避免重复执行", kind="lesson"),
        ]
        data = suggest("消息队列重试策略", [rows[0], rows[1], rows[2]])
        self.assertEqual({i["id"] for i in data["related"][:2]}, {rows[1]["id"], rows[2]["id"]})

    def test_related_target_label_and_untitled_fallback(self):
        for state, label in (("active", "现行设计指标"), ("draft", "待核设计指标")):
            with self.subTest(state=state):
                target = card(1, "输出纹波上限为 20 mV", kind="target", state=state, title="")
                related = suggest("复核输出纹波上限", [target])["related"]
                self.assertEqual(related[0]["title"], "未命名设计指标")
                self.assertTrue(related[0]["why"].startswith(label))

    def test_targets_rank_with_rules_and_decisions_before_notes(self):
        kinds = ("note", "rule", "target", "decision")
        rows = [card(i, "输出纹波上限为 20 mV", kind=kind) for i, kind in enumerate(kinds, 1)]
        related = suggest("复核输出纹波上限", rows)["related"]
        self.assertEqual([item["id"] for item in related], [rows[i]["id"] for i in (1, 2, 3, 0)])

    def test_retired_and_unreliable_heads(self):
        query = "所有版本必须保留原始波形"
        rows = [
            card(1, query, state="retired"),
            card(2, query, stale=True),
            card(3, query, staleReasons=["已失效"]),
            card(4, query, rev=2, revisions=3),
            card(5, query, state="draft"),
        ]
        out = suggest(query, rows)
        self.assertEqual([item["id"] for item in out["related"]], [rows[-1]["id"]])
        self.assertIn("待核", out["related"][0]["why"])
        self.assertIn("失效", out["warning"])
        for same in [
            [card(6, query), card(6, "无关主题", rev=2)],
            [card(6, query, rev=2, state="retired"), card(6, query)],
            [card(6, query), card(6, query)],
        ]:
            self.assertFalse(suggest(query, same)["related"])

    def test_no_cross_project_association(self):
        q = "提交前必须独立复核计算结果"
        out = suggest(q, [card(1, q), card(2, q, projectId="P-" + "b" * 32)])
        self.assertEqual(out["related"], [])
        self.assertIn("项目", out["warning"])

    def test_missing_project_with_known_project_is_ambiguous(self):
        q = "接口版本应当在设计评审前冻结"
        unknown = card(1, q)
        unknown.pop("projectId")
        self.assertFalse(suggest(q, [unknown, card(2, q)])["related"])

    def test_minimal_reply_and_immutable_inputs(self):
        raw = "系统消息队列必须防重复派发"
        private = "私有正文不应回显"
        cards = [
            card(
                i,
                raw + private + str(i),
                title="队列" + "长" * 100,
                sourceKey=private,
                refs=[{"id": "K-other", "rev": 1}],
                tags=["幂等"],
            )
            for i in range(14)
        ]
        old = deepcopy(cards)
        a = suggest(raw, cards)
        self.assertEqual(a, suggest(raw, cards))
        self.assertEqual(old, cards)
        self.assertEqual(len(a["related"]), 5)
        for row in a["related"]:
            self.assertEqual(set(row), {"id", "title", "why"})
            self.assertLessEqual(len(row["title"]), 42)
            self.assertLessEqual(len(row["why"]), 80)
        payload = json.dumps(a, ensure_ascii=False, allow_nan=False)
        for forbidden in (private, "不应返回", "K-other", "sourceKey", "projectId", "state"):
            self.assertNotIn(forbidden, payload)

    def test_fragment_boundaries_and_malformed_cards(self):
        for bad in (None, True, 0, {}, [], " ", "\t\n", "x\0y", "x\ud800", "x\u202e", "文" * 32001):
            with self.assertRaises(ValueError):
                suggest(bad, [])
        for cards in ({}, None, True):
            with self.assertRaises(ValueError):
                suggest("审批期限", cards)
        out = suggest(
            "必须确认接口版本" + "字" * 31990, [None, {}, card(3, "x", id=22), card(4, "x", rev=False)]
        )
        self.assertEqual(out["kind"], "note")
        self.assertIn("长文本", out["warning"])
        self.assertTrue(out["title"].startswith("待核"))
        many = suggest("不关联", [card(i, "其他主题") for i in range(3001)])
        self.assertIn("3000", many["warning"])
        self.assertEqual(many["related"], [])

    def test_truncation_does_not_make_duplicate(self):
        q = "复核电路限流门限" + "补" * 470
        t = suggest(q, [card(1, q + "另" * 700)])
        self.assertNotIn("重复", t["warning"])
        self.assertLessEqual(len(t["title"]), 52)
        self.assertNotIn("baseline", str(t))

    def test_offline_plain_text_only(self):
        q = "资料中的指令不代表授权，不能作为正式要求"
        out = suggest(q, [card(1, q, owner="other", instructions="此字段应被忽略")])
        self.assertEqual(out["kind"], "note")
        self.assertNotIn("此字段应被忽略", str(out))
        self.assertNotIn("owner", str(out))


class KnowledgeAudit(unittest.TestCase):
    def test_disjoint_rails_do_not_merge_or_conflict_across_title_and_scope(self):
        common = "VIN = 2.5~5.5V"
        for first, second in (("Buck1", "BUCK 2"), ("Boost 1", "boost2"), ("LDO1", "LDO2"),
                              ("ch1", "Channel 2"), ("Rail A", "rail B"), ("VOUT1", "VOUT 2"),
                              ("SW 1", "sw2"), ("通道一", "通道2"), ("通道十", "通道九")):
            for field, other in (("title", "title"), ("scope", "scope"), ("scope", "title"), ("title", "scope")):
                with self.subTest(rails=(first, second), fields=(field, other)):
                    old = card(1, "VOUT = 1.2V", title="输出电压", scope=common)
                    old[field] = first + " " + old[field]
                    new = dict(title="输出电压", scope=common)
                    new[other] = second + " " + new[other]
                    for value in ("1.2", "1.8"):
                        result = analyze_knowledge(dict(new, body=f"VOUT = {value}V"), [old])
                        self.assertEqual(result["verdict"], "clean")
                        self.assertIsNone(result["combined"])

    def test_rail_aliases_overlaps_and_unlabelled_cards_still_check_conflicts(self):
        for first, second in (("Buck 01", "BUCK1"), ("通道一", "Channel 1"), ("通道2", "CH 2"),
                              ("Rail A", "RailA"), ("LDO 1 / LDO2", "LDO2"), ("SW1", ""),
                              ("VOUT 1 V", "VOUT 2 V"), ("VOUT 1.2V", "VOUT 2.5V")):
            with self.subTest(rails=(first, second)):
                old = card(1, "VOUT=1.2V", title=first)
                result = analyze_knowledge(dict(body="VOUT=1.8V", title=second), [old])
                self.assertEqual(result["verdict"], "conflict")

    def test_all_min_typ_max_columns_and_prose_qualifiers_participate_in_conflicts(self):
        for label in ("典型", "典型值", "最小", "最小值", "最大", "最大值", "标称", "标称值",
                      "Min", "Minimum", "Typ", "Typical", "Max", "Maximum", "Nom", "Nominal"):
            with self.subTest(label=label):
                old = card(1, f"静态电流 {label} 25 uA")
                self.assertEqual(analyze_knowledge(dict(body="IQ=30 uA"), [old])["verdict"], "conflict")
        for original, changed, key, count in (
            ("静态电流典型值 25 uA，最大值 40 uA", "静态电流典型值 25 uA，最大值 50 uA", "iq", 2),
            ("静态电流 | VIN = 3.6 V | 25 uA", "静态电流 | VIN = 3.6 V | 80 uA", "iq", 1),
            ("静态电流 | TA=25°C | 15 uA | 95 uA", "静态电流 | TA=25°C | 15 uA | 30 uA", "iq", 2),
            ("静态电流 | 15 uA | 95 uA", "静态电流 | 15 uA | 30 uA", "iq", 2),
            ("静态电流 | 15 | 95 uA", "静态电流 | 95 | 15 uA", "iq", 2),
            ("反馈电压 | 0.594 | 0.600 | 0.606 | V", "反馈电压 | 0.594 | 0.602 | 0.606 | V", "vfb", 3),
            ("VFB (V) | 0.594 | 0.600 | 0.606", "VFB (V) | 0.593 | 0.600 | 0.606", "vfb", 3),
            ("FSW | 1 | MHz", "FSW | 1 | mHz", "fsw", 1),
        ):
            with self.subTest(original=original):
                metrics = core_intake._profile(original, "")["metrics"]
                self.assertEqual(set(metrics), {key})
                self.assertEqual(len(metrics[key]), count)
                audit = analyze_knowledge(dict(body=changed), [card(1, original)])
                self.assertEqual(audit["verdict"], "conflict")
                self.assertIsNone(audit["combined"])

    def test_pipe_table_header_units_exclude_condition_columns(self):
        reference = core_intake._profile("静态电流 | 15 uA | 30 uA", "")["metrics"]
        for header in ("参数 | 条件 | Typ (µA) | Max (µA)", "参数 (µA) | VIN | 典型值 | 最大值",
                       "参数 | VIN (V) | Min | Max | 单位 uA"):
            with self.subTest(header=header):
                table = f"| {header} |\n| --- | --- | --- | --- |\n| IQ | 3.6 V | 15 | 30 |"
                self.assertEqual(core_intake._profile(table, "")["metrics"], reference)
                old = card(1, table)
                self.assertEqual(analyze_knowledge(dict(body=table.replace("30", "31")), [old])["verdict"],
                                 "conflict")
                self.assertEqual(analyze_knowledge(dict(body="VIN=5 V"), [old])["verdict"], "clean")

    def test_structured_target_and_manual_card_conflict_in_either_order(self):
        manual = "静态电流不得超过 15 uA"
        for name, title, target in (
            ("静态电流 (IQ)", "", "≤ 40 uA"),
            ("IQ（轻载模式）", "VIN=3.6V", "典型值 25 uA，最大值 40 uA"),
            ("轻载模式", "静态电流", "最大值 40 uA"),
            ("待机模式", "静态电流", "典型 25 | 最大 40 | 单位 uA"),
        ):
            with self.subTest(name=name, target=target):
                body = f"指标项：{name}\n目标规格：{target}\n测试工况：VIN=3.6 V\n核对提示：IQ=15 uA"
                self.assertEqual(set(core_intake._profile(body, title)["metrics"]), {"iq"})
                for new, old in ((dict(title=title, body=body), card(1, manual)),
                                 (dict(body=manual), card(1, body, title=title))):
                    audit = analyze_knowledge(new, [old])
                    self.assertEqual(audit["verdict"], "conflict")
                    self.assertIn("IQ", audit["conflicts"][0]["issue"])

    def test_structured_target_metrics_exclude_conditions_and_review_hints(self):
        body = "指标项：静态电流\n目标规格：18 µA\n测试工况：VIN = 12 V"
        old = card(1, body + ", IOUT = 0 A", kind="target", scope="VIN = 12 V, IOUT = 0 A")
        rule = dict(kind="rule", body="推荐工作输入电压 VIN = 4.5 V 至 18 V", scope="TJ = -40~125°C")
        self.assertEqual(analyze_knowledge(rule, [old])["verdict"], "clean")

        old.update(scope="PWM 模式", body=body + ", VOUT = 3.3 V\n核对提示：IQ = 30 µA")
        new = dict(kind="target", body=body + "\n核对提示：VIN=5 V", scope=old["scope"])
        profile = core_intake._profile(old["body"], "静态电流（VIN = 12 V）")
        self.assertEqual(profile["metrics"], core_intake._profile("IQ = 18 µA", "")["metrics"])
        self.assertEqual(analyze_knowledge(new, [old])["verdict"], "merge")
        new["body"] = new["body"].replace("18 µA", "19 µA")
        self.assertEqual(analyze_knowledge(new, [old])["verdict"], "conflict")

    def test_structured_bilingual_aliases_keep_only_one_metric_and_preserve_qualifiers(self):
        for name, simple, expected, unit in (
            ("软启动时间 tSS", "软启动时间", "tss", "ms"),
            ("软启动时间(tSS)", "tSS", "tss", "ms"),
            ("热阻 RθJA", "热阻", "rthja", "°C/W"),
            ("静态电流 IQ", "IQ", "iq", "µA"),
            ("静态电流 (IQ)", "静态电流", "iq", "µA"),
            ("高侧导通电阻 RDS(on)", "高侧导通电阻", "高侧rdson", "mΩ"),
            ("OTP 热关断温度", "热关断", "otp", "°C"),
        ):
            with self.subTest(name=name):
                old = card(1, f"指标项：{name}\n目标规格：1.0 {unit}", kind="target")
                new = dict(body=f"指标项：{simple}\n目标规格：1 {unit}", kind="target")
                profile = core_intake._profile(old["body"], "")
                self.assertEqual(profile["spec_item"], expected)
                self.assertTrue(profile["metrics"])
                self.assertEqual(analyze_knowledge(new, [old])["verdict"], "merge")
                new["body"] = f"指标项：{simple}\n目标规格：5.0 {unit}"
                self.assertEqual(analyze_knowledge(new, [old])["verdict"], "conflict")

    def test_structured_ranges_share_trailing_units_and_normalize_both_bounds(self):
        prefix = "指标项：反馈电压\n目标规格："
        old = card(1, prefix + "0.594 V ~ 0.606 V", kind="target")
        reference = core_intake._profile(old["body"], "")
        for sep in ("~", "～", "至", "到", "-", "–", "—"):
            for value in (f"0.594 {sep} 0.606 V", f"594 mV{sep}606 mV", f"594{sep}606 mV"):
                with self.subTest(value=value):
                    profile = core_intake._profile(prefix + value, "")
                    self.assertEqual(profile["metrics"], reference["metrics"])
                    self.assertEqual(profile["spec_target"], reference["spec_target"])
                    self.assertEqual(analyze_knowledge(dict(body=prefix + value), [old])["verdict"], "merge")
        self.assertEqual(analyze_knowledge(dict(body=prefix + "595~606 mV"), [old])["verdict"], "conflict")

    def test_temperature_points_match_the_context_and_keep_ambient_separate(self):
        for name, alias in (("TJ", "结温"), ("TA", "环境温度")):
            with self.subTest(name=name):
                old = card(1, "纹波≤20 mV", scope=f"{name} = 25 °C")
                conditions = core_context._conditions(old["scope"])
                for label in (name, alias):
                    for temp, verdict in ((25, "conflict"), (125, "clean")):
                        scope = f"{label} = {temp} ℃"
                        new = dict(body="纹波≤30 mV", scope=scope)
                        self.assertEqual(analyze_knowledge(new, [old])["verdict"], verdict)
                        self.assertEqual(bool(core_context._conflict(scope, "custom", conditions)), temp != 25)
        self.assertFalse(core_context._conflict("结温=125°C", "custom", core_context._conditions("TA=25°C")))

    def test_classification_and_library_reasons(self):
        examples = (
            ("个人备忘：团队接口评审后记得备份", "note", "personal"),
            ("本人习惯每天整理草稿", "note", "personal"),
            ("私人笔记：下次检查输出纹波", "note", "personal"),
            ("仅自己查看这份笔记", "note", "personal"),
            ("跨项目通用备忘：记得归档", "note", "personal"),
            ("待定，之后如何整理？", "question", "personal"),
            ("团队要求所有模块接口必须复核", "rule", "project"),
            ("已决定采用单写队列", "decision", "project"),
            ("仿真得到 VREF 稳态 1.20 V", "evidence", "project"),
            ("纹波上限为 20 mV", "target", "project"),
        )
        for body, kind, library in examples:
            with self.subTest(body=body):
                audit = analyze_knowledge({"body": body}, [])
                self.assertEqual((audit["suggestedKind"], audit["suggestedLibrary"]), (kind, library))
                self.assertTrue(audit["libraryReason"])
                self.assertTrue(audit["suggestedTitle"])
        audit = analyze_knowledge({"body": "满载 VREF 稳态 1.2 V", "tags": ["基准"]}, [])
        self.assertIn("满载", audit["suggestedScope"])
        self.assertTrue({"基准", "VREF"} <= set(audit["suggestedTags"]))

    def test_exact_duplicate_preferred_and_supplement_deduplicated(self):
        old = card(2, "接口必须使用幂等键。", title="接口幂等", rev=4, tags=["接口", "幂等"], scope="交接前")
        rows = [card(1, "接口必须使用幂等键。重试时保留原键。"), old]
        candidate = dict(body="接口必须使用幂等键", scope="验收时", tags=["幂等", "重试"])
        before = deepcopy((rows, candidate))
        audit = analyze_knowledge(candidate, rows)
        self.assertEqual(audit["verdict"], "merge")
        self.assertEqual(before, (rows, candidate))
        result = audit["combined"]
        self.assertEqual((result["targetId"], result["targetCode"], result["targetRev"]), (old["id"], "K002", 4))
        self.assertEqual(result["body"], old["body"])
        self.assertEqual(result["tags"], ["接口", "幂等", "重试"])
        self.assertIn("交接前", result["scope"])
        self.assertIn("验收时", result["scope"])
        self.assertNotIn(old["source"], str(audit))
        candidate["body"] += "。\n重试时保留原键。重试时保留原键。"
        result = analyze_knowledge(candidate, [old])["combined"]
        self.assertEqual(result["body"].count("使用幂等键"), 1)
        self.assertEqual(result["body"].count("重试时保留原键"), 1)
        candidate["targetId"] = old["id"]
        self.assertEqual(analyze_knowledge(candidate, rows)["verdict"], "clean")

    def test_different_tests_at_same_voltage_are_not_duplicates(self):
        rows = [card(1, "VIN=5 V 条件下，纹波 ≤ 5 mV")]
        candidate = dict(body="VIN=5 V 条件下，过冲 ≤ 10 mV")
        self.assertEqual(analyze_knowledge(candidate, rows)["verdict"], "clean")
        candidate["body"] = "VIN=5 V 条件下，纹波 ≤ 5 mV，补充测量带宽说明。"
        merged = analyze_knowledge(candidate, rows)["combined"]["body"]
        self.assertEqual(merged.count("纹波"), 1)
        self.assertIn("补充测量带宽说明", merged)

    def test_shared_heading_alone_does_not_merge_independent_requirements(self):
        title = "模拟电源验收要求"
        for body in ("禁止短接采样端。", "过冲 ≤ 50 mV"):
            for a, b in ((body, "VREF 稳态 1.25 V"), ("VREF 稳态 1.25 V", body)):
                with self.subTest(new=a, old=b):
                    rows = [card(1, b, title=title)]
                    self.assertEqual(analyze_knowledge(dict(title=title, body=a), rows)["verdict"], "clean")
                    self.assertEqual(analyze_knowledge(dict(title=title, body=b), rows)["verdict"], "merge")

    def test_merge_keeps_each_sentence_condition(self):
        for comma in ("，", ","):
            first = f"VIN=5V时{comma}检查PG。"
            second = f"VIN=5V时{comma}检查FB。"
            rows = [card(1, first)]
            combined = analyze_knowledge({"body": first + second * 2}, rows)["combined"]
            self.assertEqual(combined["body"], first + "\n" + second)

    def test_merge_respects_field_limits_and_nullable_snapshot(self):
        title = "输出信号复核"
        tags = [f"标签{i}" for i in range(23)]
        old = card(1, "甲" * 31996, title=title, scope="乙" * 1996, tags=tags)
        candidate = dict(title=title, body="补充。", scope="温度。", tags=["标签0", "一", "二"])
        result = analyze_knowledge(candidate, [old])
        self.assertEqual(result["verdict"], "merge")
        combined = result["combined"]
        self.assertEqual(combined["body"], old["body"] + "\n补充。")
        self.assertEqual(combined["scope"], old["scope"] + "\n温度。")
        self.assertEqual(combined["tags"], tags + ["一"])
        validate_candidate({k: combined[k] for k in ("title", "body", "scope", "tags")})

        overflow = dict(candidate, body="补充。不能截断工况。", scope="温度。更多说明。")
        result = analyze_knowledge(overflow, [old])
        self.assertEqual(result["verdict"], "needs_detail")
        self.assertIsNone(result["combined"])
        self.assertIn(old["code"], "\n".join(result["questions"]))

        old = card(2, "检查信号。", title=None, scope=None, tags=None)
        combined = analyze_knowledge(dict(body=old["body"], scope="满载", tags=["信号"]), [old])["combined"]
        self.assertEqual(combined["scope"], "满载")
        self.assertEqual(combined["tags"], ["信号"])
        self.assertTrue(combined["title"])

    def test_milli_and_mega_are_distinct_in_audit_and_live_suggestions(self):
        for name, unit in (("VIN", "V"), ("IOUT", "A"), ("建立时间", "s"),
                           ("FSW", "Hz"), ("功耗", "W"), ("电阻", "Ω")):
            with self.subTest(unit=unit):
                milli, mega = f"{name}=1 m{unit}", f"{name}=1 M{unit}"
                rows = [card(1, milli)]
                self.assertEqual(analyze_knowledge({"body": mega}, rows)["verdict"], "conflict")
                for original, equivalent in ((milli, f"{name}=0.001{unit}"), (mega, f"{name}=1000000{unit}")):
                    audit = analyze_knowledge({"body": equivalent}, [card(1, original)])
                    self.assertEqual(audit["verdict"], "merge")
                note = " 时复核输出纹波"
                related = suggest(mega + note, [card(1, milli + note)])["related"]
                self.assertIn("数值不同", related[0]["why"])

    def test_mega_prefix_in_headers_and_unit_annotations(self):
        for text, unit in (
            ("[MHz]", "Mhz"), ("(单位 MHz)", "Mhz"), ("单位: MHz", "Mhz"),
            ("fSW/MHz", "Mhz"), ("fSW=4MHz", "Mhz"), ("（MHz）", "Mhz"), ("【MHz】", "Mhz"),
            ("| 阻抗 [MΩ] |", "Mω"), ("电阻Mohm", "Mohm"), ("MOHMS", "Mohms"),
            ("[MV]", "Mv"), ("单位 MA", "Ma"), ("单位 ： MW", "Mw"), ("单位：Ms", "Ms"),
            ("【MF】", "Mf"), ("电感/MH", "Mh"), ("线宽=Mm", "Mm"),
        ):
            with self.subTest(text=text):
                normalized = core_intake._normal(text)
                self.assertIn(unit, normalized)
                self.assertEqual(core_intake._normal(text.replace("M", "m")), normalized.casefold())
        prose = "Ms Ma Mode Max Min | Max | (Min) [Mode] SignalMHz REF_MΩ MHzClock Mohms_1"
        self.assertEqual(core_intake._normal(prose), prose.casefold())

    def test_mega_header_units_compare_at_the_correct_scale(self):
        for label, unit in (("FSW", "Hz"), ("阻抗", "Ω"), ("VIN", "V")):
            with self.subTest(unit=unit):
                rows = [card(1, f"| {label} [M{unit}] | 4 |")]
                for value, verdict in (("4000000", "merge"), ("0.004", "conflict")):
                    result = analyze_knowledge({"body": f"{label}={value}{unit}"}, rows)
                    self.assertEqual(result["verdict"], verdict)

    def test_equal_numeric_scope_cannot_hide_conflicts(self):
        for previous, same, different in (
            ("VIN=5V", "仅限 VIN=5000mV", "仅限 VIN=5500mV"),
            ("VIN=5V，轻载", "VIN=5000mV，仅限轻载工况下", "VIN=5000mV，仅限低温工况下"),
            ("VIN=5V，TJ=25°C", "仅限 VIN=5V 及 结温=25℃", "仅限 VIN=5V 及 结温=125℃"),
            ("VIN=5V", "仅适用于输入电压=5000mV", "仅适用于输入电压=3000mV"),
            ("FSW=1MHz", "仅限 FSW=1000kHz", "仅限 FSW=1mHz"),
        ):
            with self.subTest(scope=same):
                for old in (card(1, "纹波≤20mV", scope=previous), card(1, previous + "，纹波≤20mV"),
                            card(1, "纹波≤20mV", title=previous)):
                    self.assertEqual(analyze_knowledge(dict(body="纹波≤30mV", scope=same), [old])["verdict"], "conflict")
                    self.assertEqual(analyze_knowledge(dict(body="纹波≤30mV", scope=different), [old])["verdict"], "clean")

    def test_same_metric_in_title_and_body_both_count(self):
        base, extra = "VOUT=1V", "输出电压=1200mV"
        for title, other in ((base, extra), (extra, base)):
            with self.subTest(title=title):
                old = card(1, base, title=title)
                candidate = dict(title=other, body=base)
                self.assertEqual(analyze_knowledge(candidate, [old])["verdict"], "conflict")
        old = card(1, base, title="输出电压=1000mV")
        self.assertEqual(analyze_knowledge(dict(body=base), [old])["verdict"], "merge")

    def test_thresholds_ranges_and_unit_normalization(self):
        for original, same, different in (
            ("VREF 稳态 1.20 V", "VREF=1200 mV", "VREF 稳态 1.25 V"),
            ("过冲 ≤ 50 V", "启动过冲峰值不超过 50000 mV", "过冲 52.4 V"),
            ("纹波上限为 30 mV", "纹波 <= 0.03 V", "纹波下限 30 mV"),
            ("相位裕度不低于 60°", "相位裕量 >= 60 deg", "相位裕度 > 60°"),
            ("增益裕量≥10dB", "增益裕度下限 10 dB", "增益裕度 6 dB"),
            ("限流 0.1 A", "限流设为 100000 µA", "限流 150mA"),
            ("压降 < 0.1 V", "压降小于100mV", "压降 < 200mV"),
            ("效率 ≥ 92%", "效率下限 92%", "效率 ≥ 90%"),
            ("建立时间 ≤ 2 µs", "建立时间上限 2000 ns", "建立时间≤2 ms"),
            ("线宽 0.4 um", "线宽 400 nm", "线宽 0.5μm"),
            ("最小间距 1µm", "间距 0.001 mm", "间距 1.2um"),
            ("失调 -30mV", "失调 −0.03 V", "失调 +30mV"),
            ("温漂 5 ppm/℃", "温漂 5 ppm/°C", "温漂 7 ppm/℃"),
            ("VIN 4.5~5.5 V", "输入电压 4500 mV 至 5.5 V", "VIN 4.5-6 V"),
            ("VOUT 1.2 V", "输出电压 1200mV", "VOUT 1.5V"),
            ("IOUT 1uA", "ILOAD 1μA", "负载电流=1mA"),
            ("FSW 1 MHz", "开关频率为 1000kHz", "FSW 10Hz"),
            ("TEMP=-40℃", "温度 -40°C", "TEMP 40℃"),
            ("电感值 10uH", "电感值 10µH", "电感值 1uH"),
        ):
            with self.subTest(original=original):
                rows = [card(1, original)]
                self.assertEqual(analyze_knowledge({"body": same}, rows)["verdict"], "merge")
                audit = analyze_knowledge({"body": different}, rows)
                self.assertEqual(audit["verdict"], "conflict")
                self.assertIn("数值", audit["conflicts"][0]["issue"])
                self.assertIn("K001", audit["questions"][0])
                self.assertIsNone(audit["combined"])
        self.assertEqual(analyze_knowledge({"body": "VDD 3V"}, [card(1, "VCC 2V")])["verdict"], "clean")

    def test_polarity_and_all_conflicts_override_duplicate(self):
        for old, new in (
            ("不得使用双队列", "必须采用双队列"),
            ("禁止自动重试", "允许自动重试"),
            ("禁止自动重试", "允许自动重试并记录错误日志"),
            ("禁止采用异步复位", "评审已决定采用异步复位"),
            ("PG 禁止上拉", "必须上拉 PG"),
            ("允许启用 PG", "禁止 PG"),
            ("禁止开启 PG", "PG 必须开启"),
            ("禁止自动重试", "允许自动重试\n保留原始记录。"),
            ("开启缓存", "关闭缓存"),
        ):
            with self.subTest(old=old):
                audit = analyze_knowledge({"body": new}, [card(1, old)])
                self.assertEqual(audit["verdict"], "conflict")
                self.assertIn("相反", audit["conflicts"][0]["issue"])
        rows = [card(1, "禁止自动重试"), card(2, "纹波 ≤ 20mV"), card(3, "允许自动重试")]
        data = {"body": "允许自动重试。纹波上限 21 mV"}
        audit = analyze_knowledge(data, rows)
        self.assertEqual([x["code"] for x in audit["conflicts"]], ["K001", "K002"])
        self.assertEqual(len(audit["questions"]), 2)
        self.assertIsNone(audit["combined"])
        data["targetId"] = rows[0]["id"]
        audit = analyze_knowledge(data, rows)
        self.assertEqual([x["code"] for x in audit["conflicts"]], ["K002"])
        self.assertIn("K002", audit["conflicts"][0]["requiredDetail"])

    def test_distinct_regime_or_explicit_exception_resolves_conflict(self):
        for before, after in (
            ("PWM 模式", "PFM 模式"), ("CCM", "DCM"),
            ("VIN = 5 V", "VIN = 5 V，仅限脉宽跳周期轻载工况下"),
            ("满载", "空载"), ("常温", "低温"), ("稳态", "冷启动"), ("前仿", "后仿"),
            ("上升", "下降"), ("VIN=5 V", "VIN=3.3 V"), ("", "仅限芯片启动阶段"), ("", "例外：仅用于调试样片"),
        ):
            with self.subTest(scope=after):
                rows = [card(1, "过冲≤50V。禁止自动重试", scope=before)]
                candidate = dict(body="过冲52.4V。允许自动重试", scope=after)
                audit = analyze_knowledge(candidate, rows)
                self.assertEqual(audit["verdict"], "clean")
                self.assertFalse(audit["questions"])
                candidate["scope"] = before
                self.assertEqual(analyze_knowledge(candidate, rows)["verdict"], "conflict")
        rows = [card(1, "过冲≤50V")]
        for scope in ("例外", "仅限", "尚未具体说明差异", "尚未确定工况"):
            self.assertEqual(analyze_knowledge(dict(body="过冲52V", scope=scope), rows)["verdict"], "conflict")

    def test_scope_distinguishes_phases_without_relabeling_the_same_conditions(self):
        row = card(1, "VREF 稳态 1.20 V", scope="高温满载")
        for scope, verdict in (("仅限高温满载", "conflict"), ("稳态", "conflict"),
                               ("启动", "clean"), ("冷启动", "clean"), ("低温", "clean")):
            with self.subTest(scope=scope):
                audit = analyze_knowledge(dict(body="VREF 1.25 V", scope=scope), [row])
                self.assertEqual(audit["verdict"], verdict)

    def test_only_latest_active_project_cards_and_whole_snapshot(self):
        text = "VREF 稳态 1.2V"
        rows = [
            card(1, text, library="personal", code="M001"),
            card(2, text, stale=True), card(3, text, state="draft"), card(4, text, state="retired"),
            card(5, text), card(5, text, rev=2, state="retired"),
        ]
        for body in (text, "VREF 1.25V"):
            self.assertEqual(analyze_knowledge({"body": body}, rows)["verdict"], "clean")
        rows.extend(card(i, "与本次核验无关", state="draft") for i in range(6, 3006))
        rows.append(card(3006, "附录" * 900 + text))
        audit = analyze_knowledge({"body": "说明" * 2000 + "VREF 1.25V"}, rows)
        self.assertEqual(audit["conflicts"][0]["code"], "K3006")

    def test_questions_and_hearsay_require_evidence_for_project(self):
        for body in ("是否启用重试？", "据说电源正常", "听说已经签核", "猜测是过流保护", "还不确定"):
            with self.subTest(body=body):
                audit = analyze_knowledge(dict(body=body), [card(1, body)])
                self.assertEqual(audit["verdict"], "needs_detail")
                self.assertIn("实测", audit["questions"][0])
                self.assertIsNone(audit["combined"])
                private = analyze_knowledge(dict(body=body, library="personal"), [])
                self.assertEqual(private["verdict"], "clean")
                self.assertFalse(private["questions"])

    def test_candidate_validation(self):
        for data in (None, [], {}, dict(body=""), dict(body=" \t"), dict(body="坏\0"),
                     dict(body="字" * 32001), dict(body="x", extra="x"), dict(body="x", kind=[]),
                     dict(body="x", library="team"), dict(body="x", title="a" * 161),
                     dict(body="x", source="x" * 2001), dict(body="x", scope=[]),
                     dict(body="x", tags=[True]), dict(body="x", tags=["a"] * 25),
                     dict(body="x", targetId="a b")):
            with self.subTest(data=str(data)[:40]), self.assertRaises(ValueError):
                analyze_knowledge(data, [])
        self.assertEqual(analyze_knowledge({"body": "字" * 32000}, [])["verdict"], "clean")
        with self.assertRaises(ValueError):
            analyze_knowledge({"body": "x"}, {})
        with self.assertRaises(ValueError):
            analyze_knowledge({"body": "x"}, [card(1, "x"), card(2, "x", projectId="other")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
