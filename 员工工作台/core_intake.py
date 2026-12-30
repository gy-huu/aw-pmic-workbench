"""Conservative offline suggestions for one fragment and one project's CoreStore.view cards.

No model, persistence or state transition. Relevance is lexical, never verification.
"""

import re
import unicodedata

__all__ = ["suggest", "validate_candidate", "analyze_knowledge", "incomplete_quantity"]

_KINDS = {
    "note": "记录",
    "rule": "规则",
    "target": "设计指标",
    "decision": "决定",
    "evidence": "证据",
    "lesson": "经验",
    "counterexample": "反例",
    "question": "问题",
}
_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\u202a-\u202e\u2066-\u2069]")
_MAX_TEXT = 32000
_MAX_CARDS = 3000
_QUERY = 1024
_BODY = 512
_MAX_RELATED = 5
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")

# Compose aliases once. ASCII boundaries prevent PG matching JPG, or VIA matching aviation.
_TOPICS = {
    "PG": r"电源良好|电源正常指示|pg(?:ood)?|power[_ -]?good",
    "FB": r"反馈引脚|反馈端|fb",
    "限流": r"限流|电流限制|ilim|current limit",
    "过流保护": r"过流保护|ocp",
    "过压保护": r"过压保护|ovp",
    "欠压锁定": r"欠压锁定|uvlo",
    "软启动": r"软启动|soft[- ]?start",
    "电感": r"电感|inductor",
    "纹波": r"纹波|ripple",
    "过零": r"过零|zero crossing",
    "稳压": r"稳压|ldo",
    "环路": r"环路|相位裕[量度]|补偿网络",
    "PWM": r"pwm",
    "PFM": r"pfm",
    "VIN": r"输入电压|vin",
    "VOUT": r"输出电压|vout",
    "负载": r"满载|重载|轻载|空载|负载|iout|iload",
    "开关频率": r"开关频率|fsw",
    "开关节点": r"开关节点|sw",
    "启动": r"上电|冷启动|热启动|启动阶段",
    "迟滞": r"迟滞|滞回",
    "阈值": r"阈值|门限",
    "短路": r"短路|打嗝|hiccup",
    "复位": r"复位|reset",
    "锁存": r"锁存|锁断|latch[- ]?off",
    "电源": r"电源|供电|降压|buck|电压轨",
    "温度": r"温度|高温|低温|温漂",
    "DRC": r"drc|设计规则检查",
    "LVS": r"lvs|版图与原理图一致性",
    "PEX": r"pex|寄生提取|寄生抽取",
    "过孔": r"过孔|通孔|vias?",
    "电迁移": r"电迁移|em",
    "IR 压降": r"ir[- ]?drop|ir[- ]?压降|电阻压降",
    "走线": r"走线|布线|绕线|线宽",
    "间距": r"间距|spacing",
    "隔离": r"隔离环|保护环|护环|guard ring",
    "匹配": r"共质心|器件匹配|差分对|对称布局",
    "版图": r"版图|金属层|布局|layout",
    "幂等": r"幂等|去重|防重复",
    "并发": r"并发|并行|多线程|单写|互斥",
    "调度": r"调度|派工|派发",
    "队列": r"队列|消息总线|消息中间件|queue",
    "状态机": r"状态机|fsm",
    "接口": r"接口|协议|api|rpc",
    "缓存": r"缓存|cache",
    "重试": r"重试|重发|重放|retry",
    "数据库": r"数据库|sqlite|postgresql",
    "架构": r"架构|微服务|单体服务|分层设计|模块边界",
    "回滚": r"回滚|回退",
    "交接": r"交接|移交|签收|交付前",
    "评审": r"评审|会审|审核|复核|复审",
    "审批": r"审批|批准|签字|会签",
    "版本": r"版本|版号|改版|修订|冻结",
    "归档": r"归档|存档|留档|留版",
    "验收": r"验收|签核|放行",
    "原理图": r"原理图|schematic",
    "回归": r"回归测试|回归用例|回归验证",
    "汇报": r"周报|日报|汇报|例会|会议纪要",
    "备份": r"备份|备援",
    "合并": r"代码合并|合并前|合并请求|合并分支",
    "命名": r"命名规则|命名规范|文件名",
    "证据": r"证据|原始记录|原始波形",
    "文档": r"文档|手册|资料来源",
    "超时": r"超时|timeout",
    "单写": r"单写|单一写入|唯一写入",
    "仿真": r"仿真|前仿|后仿|pvt",
    "实测": r"实测|测得|台架|样片测试",
}


# Use word boundaries for Latin aliases only, so Chinese text may follow a signal immediately.
def _compile_topic(pattern):
    return re.compile(
        "|".join(
            r"(?<![a-z0-9_])(?:" + part + r")(?![a-z0-9_])" if part[0].isascii() else part
            for part in pattern.split("|")
        )
    )


_PATTERNS = {key: _compile_topic(v) for key, v in _TOPICS.items()}
_BROAD = set(
    "电源 温度 版图 架构 阈值 接口 并发 版本 评审 审批 归档 验收 仿真 实测 交接 负载 文档 证据".split()
)
_QUESTION = re.compile(
    r"[?？]|是否|能否|可否|要不要|行不行|能不能|该不该|需不需要|如何|为何|为什么|怎么办|待(?:核实|核对|核验|定|证|澄清|讨论|确认|复核|验证|补充|决定)"
    r"|尚无定论|有待|尚待|待核(?!心)|待审|等待确认|未定[稿案]?|未确定|未决|未明确|不确定|不清楚|未经(?:确认|验证|批准)|需(?:要)?(?:再|进一步)?(?:确认|核实|验证)"
    r"|(?:尚未|还没|没有|未)(?:最终|正式)?(?:决定|确认|批准|验证|核实|实测|定稿)|[吗呢么][。.!！]?$"
)
_TENTATIVE = re.compile(
    r"暂定|暂时|暂不|暂用|暂按|暂行|临时|初步|可能|考虑|建议|倾向|打算|希望|计划|拟采用|预计|最好|似乎|或许|试着"
    r"|上周|本周|上次|本阶段|尚在|只是一条意见|个人意见|我的看法|个人看法|设想|想法|暂作|暂作参考|短期内|原型阶段|本批|早期|现有版本|试用期|曾经|此前|讨论中|之前要求|上个版本|上一版|这轮|试行|暂且"
    r"|先(?:按|用|试|采用|保留|不|只|做|看)|本轮|这一?版|本版|这次|本次|当前|目前|现阶段|迄今|截至|今天|昨天|仅供|阶段性"
)
_NEGATED = re.compile(
    r"并不|并非|不一定|不是|不代表|不等于|不再|不认同|不能(?:认为|证明|说明|据此|视为|算作)|不能说"
    r"|不(?:需要|建议|要求|应该|应当|强制|必|用|成立|适用|算|确定|意味着|表示|能确定)|无须|无需|未必|没(?:有)?(?:说|要求|规定|同意|打算)"
    r"|取消(?:了)?(?:规定|要求|限制|强制)|不作(?:为)?|未(?:要求|规定|通过|采用|达标)|尚未|没有|不曾|反对|撤销|否决|作废"
    r"|不(?:认为|觉得|希望|能把|等同|要把|要将|主张|支持|强求|见得|要认为|禁止|算作)|非强制|非必须|非必选|并非要求|不算作|谈不上|并无|未曾|免于|尚无|撤回|不构成|已取消|取消了|已废止|不生效|不作为|不算正式|未生效"
)
_COUNTER = re.compile(
    r"反例|反证|推翻|与(?:原)?(?:结论|假设|预期|预测|推导|模型|实测).{0,12}(?:相反|不符|矛盾|不一致)|本应.{1,30}却"
)
_LESSON = re.compile(r"经验|教训|复盘|踩坑|上次.{1,50}(?:漏|导致|出错|失败|返工|忘)|曾因|曾经因|吃过亏")
_EVIDENCE = re.compile(
    r"(?:实测|测得|测量结果|实验证明|观测到|复现了|数据表明|波形显示|日志显示|记录显示|报告显示|结果显示|仿真得到|仿真显示)"
    r"|(?:仿真|台架|测试|测量|仿真结果|测试结果).{0,16}(?:为|得到|显示|出现|通过|失败|发现|表明|[0-9])"
    r"|(?:手册|规格书|数据表|原文).{0,24}(?:第?\s*[0-9]+页|p\.\s*[0-9]+|明确写|列出|给出|表\s*[0-9])"
)
_DECISION = re.compile(
    r"(?:已|最终|正式|一致|会上|会议|评审|团队)(?:经)?(?:决定|选定|敲定|决议|拍板|确定采用|确认采用|定稿)"
    r"|(?:^|[，,。；; ])(?:决定|决议)(?:[:：]|采用|使用|改用|选择|保留|取消|不再|不用|改为)|确定选用|最终采用|最终选择|确定采用|已定稿"
)
_RULE = re.compile(
    r"必须|务必|一律|均须|需遵守|应当|强制要求|统一要求|规范要求|规定[：:]|严禁|禁止|不得|不允许|方可|统一(?:采用|使用|执行)|才允许"
)
_UNCERTAIN_SOURCE = re.compile(
    r"据说|听说|传闻|有人说|引述|转述|“|”|「|」|[\"“]|假设|假如|如果|若是|例如|举例|草案|拟定|原先规定|过去要求"
)
_SKIP_EVIDENCE = re.compile(
    r"(?:未|没|无|非|不是|还需|计划|准备|建议|待|无需|需要|尚缺|缺少).{0,6}(?:实测|仿真|日志|报告|试验|测试|测量)"
)
_TOPIC_HINT = re.compile(r"(?<![a-z0-9_])[a-z][a-z0-9_]{1,29}(?![a-z0-9_])")
_GENERIC = set(
    "检查 提交 问题 是否 需要 不能 不要 禁止 必须 统一 目前 确认 可以 项目 方案 测试 使用 要求 建议 通过 处理 结果 采用 相关 进行 "
    "保持 注意 决定 本次 规定 数据 工作 对于 任务 依据 判断 还是 条件 不得 允许 记录 系统 设计 应当 提供 支持 可能 发现 之前".split()
)
_UNITS = set(
    "ma mv mw mhz khz hz ua uv nf pf uf uh ns ms us mm um ohm vin vout vdd vcc iout iload fsw temp ir drop current limit power good and the for with not".split()
)
_HAN = re.compile(r"[\u3400-\u9fff]{2,}")
_SI_COMPOUND = r"(?:hz|ohms?|ω)"
_SI_BASE = rf"(?:{_SI_COMPOUND}|[vawsfhm])"
_UNIT = rf"(?:[pnuμmkMg]?{_SI_BASE}|°c/w|k/w|°c|deg|°|%|db|ppm/°c)(?![a-z0-9_])"
# A standalone MHz or MΩ is unambiguous. Short forms like Ms need a value or unit marker.
_MEGA = re.compile(
    rf"((?<![A-Za-z0-9_])M(?=(?i:{_SI_COMPOUND}(?![a-z0-9_])))"
    rf"|(?:(?<=[\d|(:\[【/=])|单位(?:\s*:)?)\s*M(?=(?i:{_SI_BASE}(?![a-z0-9_]))))"
)
_NUMBER = r"[−+-]?(?:\d{1,20}(?:\.\d{1,20})?|\.\d{1,20})(?:[eE][−+-]?\d{1,6})?"
_POINT = re.compile(
    r"(?<![a-z0-9_])(VIN|VOUT|VDD|VCC|IOUT|ILOAD|FSW|TEMP|TJ|TA|输入电压|输出电压|供电电压|负载电流|负载|开关频率|温度|结温|环境温度|电感值|最小间距|线宽|功率|功耗|电阻值?|阻抗|建立时间)"
    rf"\s*(?:(?:[=:：]|为|取|设为|是)\s*)?({_NUMBER})\s*"
    rf"({_UNIT}|℃)",
    re.I,
)
_SCOPE = re.compile(
    r"(?:仅(?:限于?|适用于|用于|针对)|只(?:限于?|用于|适用于|针对)|适用范围\s*[:：]|适用于)[^。！？?!，,；;\n]{1,44}"
)
_PHASE = re.compile(
    r"冷启动|热启动|启动阶段|稳态|轻载|满载|空载|重载|高温|低温|常温|上电时|掉电时|提交前|合并前|签核前|交付前|发布前|归档前|部署前|本轮|现阶段|本次|前仿|后仿|原型阶段|试用期"
)
_REGIME = (
    ("轻载", "空载", "满载", "重载"),
    ("高温", "低温", "常温"),
    ("冷启动", "热启动", "稳态"),
    ("前仿", "后仿"),
    ("上升", "下降"),
    ("pwm", "pfm"),
    ("ccm", "dcm"),
)
_POINT_ALIASES = {
    "输入电压": "vin",
    "输出电压": "vout",
    "负载电流": "iout",
    "负载": "iout",
    "iload": "iout",
    "开关频率": "fsw",
    "温度": "temp",
    "结温": "tj",
    "环境温度": "ta",
    "电阻值": "电阻",
}
_UNIT_SCALE = {
    **{
        prefix + base: (dimension, power)
        for prefix, power in (("p", -12), ("n", -9), ("u", -6), ("m", -3),
                              ("", 0), ("k", 3), ("M", 6), ("g", 9))
        for base, dimension in (("v", "V"), ("a", "A"), ("w", "W"), ("hz", "Hz"),
                                ("s", "s"), ("f", "F"), ("h", "H"), ("m", "m"),
                                ("ω", "Ω"), ("ohm", "Ω"), ("ohms", "Ω"))
    },
    "°c": ("°C", 0),
    "°c/w": ("K/W", 0),
    "k/w": ("K/W", 0),
    "deg": ("°", 0),
    "°": ("°", 0),
    "%": ("%", 0),
    "db": ("dB", 0),
    "ppm/°c": ("ppm/°C", 0),
}


def _normal(value):
    text = unicodedata.normalize("NFKC", value).replace("−", "-")
    # Fold prose and signal names, but keep the SI mega prefix distinct from milli.
    if "M" not in text:
        return text.casefold()
    parts = _MEGA.split(text)
    return "".join(part if i % 2 else part.casefold() for i, part in enumerate(parts))


def _compact(value):
    # Do not erase negations, comparison symbols, decimal points or signal separators.
    return re.sub(r"\s+", " ", value).strip().rstrip("。！!")


def _classify(s):
    unclear = _QUESTION.search(s)
    temporary = _TENTATIVE.search(s)
    neg = _NEGATED.search(s)
    quote = _UNCERTAIN_SOURCE.search(s)
    if unclear:
        return "question", "含疑问或待核措辞，请补充确认依据，暂不作为规则。"
    if _COUNTER.search(s) and not re.search(
        r"无反例|(?:未|没有|不是|找不到|不能).{0,4}(?:反例|反证|推翻|不符)", s
    ):
        return "counterexample", "疑似反例，请核对原主张与复现条件。"
    if _LESSON.search(s) and not re.search(r"没有经验|无经验|不是经验", s):
        return "lesson", "经验只在相似条件下参考，请核对能否复现。"
    if (
        _EVIDENCE.search(s)
        and not _SKIP_EVIDENCE.search(s)
        and not quote
        and not neg
        and not _RULE.search(s)
        and not _DECISION.search(s)
    ):
        return "evidence", "仅识别到证据描述，尚未核验原件、测点与工况。"
    if neg:
        return "note", "存在否定、例外或撤销表述，请先核对原意，不作正式要求。"
    if temporary or quote:
        return "note", "含建议、阶段限定或转述，请核对适用期限和来源，不自动推广。"
    if _DECISION.search(s):
        return "decision", "疑似决定，请核对决策人、依据及适用版本。"
    if _RULE.search(s):
        return "rule", "只识别到约束措辞，是否生效及适用范围仍需确认。"
    if re.search(r"(?:不采用|不要|不需|不该|还没|不赞同|不推荐|先别|不使用)", s):
        return "note", "含否定或保留意见，需核对指代对象和条件。"
    return "note", ""


def _unit_key(unit):
    key = _normal(unit).replace("μ", "u")
    return "M" + key[1:] if unit.startswith("M") and len(unit) > 1 else key


def _scaled(num, unit):
    dim, power = _UNIT_SCALE[_unit_key(unit)] if unit else ("", 0)
    mantissa, _, exponent = num.replace("−", "-").lower().partition("e")
    integer, _, fraction = mantissa.partition(".")
    # Integer coefficient paired with its decimal exponent avoids binary rounding.
    coefficient = int(integer + fraction)
    power += int(exponent or 0) - len(fraction)
    while coefficient and coefficient % 10 == 0:
        coefficient //= 10
        power += 1
    return dim, (coefficient, power if coefficient else 0)


def _points(raw):
    for m in _POINT.finditer(raw):
        if re.search(r"(?:不(?:是|在|用)|排除|并非)\s*$", raw[max(0, m.start() - 6) : m.start()]):
            continue
        if re.match(
            r"\s*(?:至|到|[-~～–—/]|或|、\s*[+-]?[0-9]|以上|以下|以内|±|[<>])", raw[m.end() : m.end() + 12]
        ):
            continue
        key, num, unit = m.groups()
        key = _POINT_ALIASES.get(key.lower(), key.lower())
        if _unit_key(unit) not in _UNIT_SCALE:
            continue
        dim, value = _scaled(num, unit)
        yield m[0], (key, dim), value


def _conditions(s):
    params = {}
    for _, key, val in _points(s):
        params.setdefault(key, set()).add(val)
    return {k: next(iter(v)) for k, v in params.items() if len(v) == 1}


def _scope(s):
    parts = []

    def add(value):
        value = " ".join(value.split())
        if value and all(value not in existing for existing in parts):
            parts.append(value)

    for match in _SCOPE.finditer(s):
        if not re.search(
            r"不(?:仅|只|适用)|并非|不再|取消", s[max(match.start() - 4, 0) : match.start() + 4]
        ):
            add(match[0])
    for m in re.finditer(r"(?:仅在|只在)[^。！？?!，,；;\n]{1,24}?(?:时|阶段|场景|工况|条件下|环境下)", s):
        if not re.search(r"不|并非", s[max(0, m.start() - 2) : m.start()]):
            add(m[0])
    for point, _, _ in _points(s):
        add(point)
    for m in re.finditer(
        r"(?<![a-z0-9.])([−+-]?[0-9]{1,6}(?:\.[0-9]{1,8})?\s*(?:mV|V|mA|A|℃|°C))"
        r"\s*(?:输入|供电|负载|满载|工况下|条件下|时|下)",
        s,
        re.I,
    ):
        before = s[max(0, m.start() - 18) : m.start()]
        if not re.search(r"(?:[=：:至到~～±/–—]|不是|不在|非|小于|大于|超过)\s*$", before) and not any(
            m[1] in x for x in parts
        ):
            add(m[0])
    for m in _PHASE.finditer(s):
        if not re.search(r"不|非|排除", s[max(0, m.start() - 2) : m.start()]):
            add(m[0])
    return " · ".join(parts[:5])[:140]


def _topic_names(s):
    hits = []
    for name, pattern in _PATTERNS.items():
        match = pattern.search(s)
        if match:
            hits.append((match.start(), name))
    return [name for _, name in sorted(hits)]


def _signals(s):
    return {x for x in _TOPIC_HINT.findall(s) if x not in _UNITS}


def _grams(s):
    terms = {}
    for word in _HAN.findall(s):
        for i in range(len(word) - 1):
            token = word[i : i + 2]
            if token not in _GENERIC:
                terms[token] = None
                if len(terms) == 42:
                    return tuple(terms)
    return tuple(terms)


# A polarity warning requires the same remaining proposition, not just two opposing words.
_MODAL = re.compile(
    r"不允许|禁止|严禁|不得|不应当|不能|不可|无需|不必|不需要|不要|不采用|不使用"
    r"|不建议|不开启|不启用|禁用|停用|关闭|不再|必须|务必|应当|需要|允许|可以|建议|启用|开启|采用|使用|要求"
)
_MODAL_POS = set("必须 务必 应当 需要 允许 可以 建议 启用 开启 采用 使用 要求".split())
_TOGGLE = set("开启 启用 关闭 停用 禁用 不启用 不开启".split())


def _direction(s, *, min_length=3):
    if _QUESTION.search(s) or re.search(
        r"[。!?;]|不是|并非|未必|不一定|没有|不代表|不禁止|并不|不必禁止|不要求", s
    ):
        return None
    s = re.sub(r"^(?:已决定|最终决定|决定|团队规范|规定|规则|要求)[: ]*", "", s)
    matches = list(_MODAL.finditer(s))
    if not matches:
        return None
    m = matches[0]
    if len(matches) > 1 and not (
        len(matches) == 2
        and m.end() == matches[1].start()
        and matches[1][0] in {"开启", "启用", "采用", "使用", "关闭", "禁用"}
    ):
        return None
    replacement = (
        "启用" if m[0] in _TOGGLE else ("使用" if m[0] in {"采用", "使用", "不采用", "不使用"} else "")
    )
    core = s[: m.start()] + replacement + s[m.end() :]
    core = core.replace("开启", "启用").replace("采用", "使用")
    core = re.sub(r"[\s,:]+", "", core)
    if len(core) < min_length or re.search(r"不|无|禁止|否|除非|例外", core):
        return None
    return core, m[0] in _MODAL_POS


def _read(card, key, limit):
    value = card.get(key, "")
    if type(value) is not str or _BAD.search(value[:limit]):
        return ""
    return value[:limit].strip()


def _heads(cards, *, limit=_MAX_CARDS):
    heads = {}
    projects = set()
    skipped = False
    for idx, card in enumerate(cards[:limit]):
        if type(card) is not dict:
            skipped = True
            continue
        pid = card.get("projectId")
        if pid is not None:
            if type(pid) is not str or not pid or len(pid) > 80:
                skipped = True
                continue
            # Personal heads may accompany one project only when both fields agree.
            if pid in ("__personal__", "P-" + "0" * 32):
                if card.get("library") != "personal":
                    return {}, True, True
            else:
                projects.add(pid)
        else:
            projects.add(None)
        key = card.get("id")
        rev = card.get("rev", 1)
        if not (type(key) is str and _ID.fullmatch(key) and type(rev) is int and 0 < rev < 2**53):
            skipped = True
            continue
        if key not in heads or rev > heads[key][0]:
            heads[key] = (rev, idx, card)
        elif heads[key][0] == rev:
            # Ambiguous duplicate heads are never resolved by input order.
            heads[key] = (rev, idx, None)
            skipped = True
    # An unspecified project (None) is ambiguous when mixed with a named project.
    return heads, len(projects) > 1, skipped


def _rank(card, query):
    title = _read(card, "title", 160)
    body = _read(card, "body", _BODY)
    scope = _read(card, "scope", 160)
    tags = card.get("tags", [])
    tags = (
        " ".join(t for t in tags[:12] if type(t) is str and len(t) <= 40 and not _BAD.search(t))
        if type(tags) is list
        else ""
    )
    if not (title or body):
        return None
    src = _compact(_normal(body or title))
    complete = type(card.get("body", "")) is str and len(card.get("body", "")) <= _BODY
    duplicate = complete and bool(body) and src == query["full"] and len(src) >= 4
    _old = " ".join((title, body, scope))
    main = _normal(_old)
    full = main + " " + _normal(tags)
    gram_hits = sum(k in main for k in query["grams"])
    if not gram_hits and not duplicate and not query["direction"] and len(query["signals"]) < 2:
        return None
    signals = query["signals"] & _signals(main) if query["signals"] else set()
    hit = [k for k in query["topics"] if _PATTERNS[k].search(full)]
    specific = [k for k in hit if k not in _BROAD]
    similar = bool(specific or signals)
    old_polarity = _direction(src) if complete and query["direction"] else None
    opposite = bool(
        old_polarity
        and old_polarity[0] == query["direction"][0]
        and old_polarity[1] != query["direction"][1]
    )
    # A voltage, a broad category or one acronym on its own is insufficient.
    if not (
        duplicate
        or opposite
        or gram_hits >= 4
        or (similar and gram_hits >= 2)
        or (len(specific) >= 2 and (gram_hits or signals))
        or (signals and gram_hits and specific)
        or len(signals) >= 2
        or (len(hit) >= 2 and gram_hits >= 2)
    ):
        return None
    old_points = _conditions(main)
    points = query["points"]
    changed = sorted(k[0] for k in points.keys() & old_points.keys() if points[k] != old_points[k])
    phase_diff = any(
        any(p in query["full"] for p in group)
        and any(p in main for p in group)
        and not any(p in query["full"] and p in main for p in group)
        for group in _REGIME
    )
    state = card.get("state", "draft")
    if state not in ("active", "draft", "retired"):
        return None
    if state == "retired" or card.get("stale") or card.get("staleReasons"):
        return "obsolete"
    if changed or phase_diff:
        tier = 1
        reason = "、".join(k.upper() for k in changed[:2]) + " 数值不同" if changed else "阶段或工况不同"
        reason += "，先核对适用范围"
    elif opposite:
        tier = 5
        reason = "同一事项的要求可能相反，请核对原意"
    elif duplicate:
        tier = 4
        reason = "正文疑似重复，核对出处和范围"
    else:
        tier = 3 if card.get("kind") in ("decision", "rule", "target", "counterexample", "lesson") else 2
        names = hit[:2] or [s.upper() for s in sorted(signals)[:1]]
        reason = ("、".join(names) + " 相关" if names else "多处短语相同") + "，核对适用条件"
    kind = card.get("kind", "note")
    kind = _KINDS.get(kind, "记录") if type(kind) is str else "记录"
    prefix = ("现行" if state == "active" else "待核") + kind
    title = " ".join(title.split()) or "未命名" + kind
    if len(title) > 42:
        title = title[:41] + "…"
    item = {"id": card["id"], "title": title, "why": prefix + " · " + reason}
    rank = (
        tier,
        int(state == "active"),
        min(12, gram_hits) + 3 * len(hit) + len(signals),
        int(card.get("pinned") is True),
    )
    return rank, item


def suggest(text, cards):
    """Suggest editable fields only. The caller supplies same-project card heads, newest first.

    Reject invalid fragments without echoing them. Bound matching to an excerpt; report
    ambiguity and likely overlap without returning the old bodies or any state mutation.
    """
    if type(text) is not str or len(text) > _MAX_TEXT or _BAD.search(text) or not text.strip():
        raise ValueError("请提供 1 至 32000 字的有效意见。")
    if type(cards) is not list:
        raise ValueError("请提供同一项目的知识卡列表。")
    raw = text.strip()
    fragment = raw[:_QUERY]
    normalized = _compact(_normal(fragment))
    long = len(raw) > _QUERY
    kind, warning = _classify(normalized)
    if long:
        kind, warning = "note", "长文本只分析开头 1024 字，建议拆成单条意见后核对。"
    head = " ".join(raw.splitlines()[0].split()).strip("#•· ")
    head = re.sub(r"^[-*]\s+", "", head) or "待整理意见"
    if len(head) > 46:
        head = head[:45] + "…"
    if kind == "question" and not _QUESTION.search(_normal(head)):
        head = "待确认 · " + head
    elif kind == "note" and warning and (long or "\n" in raw or "…" in head):
        head = "待核 · " + head
    topics = _topic_names(normalized)
    signals = _signals(normalized)
    tags = topics[:5]
    if len(tags) < 5:
        for s in _TOPIC_HINT.findall(normalized):
            if s in signals and len(s) <= 16 and not any(_PATTERNS[t].search(s) for t in topics):
                if s.upper() not in tags:
                    tags.append(s.upper())
                if len(tags) >= 5:
                    break
    sc = _scope(fragment)
    notices = [warning] if warning else []
    related = []
    if len(cards) > _MAX_CARDS:
        notices.append(f"仅筛查前 {_MAX_CARDS} 张卡。")
    heads, mixed, skipped = _heads(cards)
    if mixed:
        notices.append("卡片涉及多个项目，已暂停关联，请按项目筛选。")
    else:
        if skipped:
            notices.append("部分卡片字段异常或版本重复，已跳过。")
        query = dict(
            full=normalized if not long else "",
            topics=topics[:12],
            signals=signals,
            grams=_grams(normalized),
            points=_conditions(normalized),
            direction=None if long else _direction(normalized),
        )
        hits = []
        obsolete = False
        for rev, idx, card in heads.values():
            if card is None:
                continue
            latest = card.get("revisions", rev)
            if type(latest) is not int or latest != rev:
                continue
            match = _rank(card, query)
            if match == "obsolete":
                obsolete = True
            elif match:
                rank, item = match
                hits.append((rank, -idx, item))
        hits.sort(key=lambda entry: entry[:2], reverse=True)
        selected = hits[:_MAX_RELATED]
        related = [item for _, _, item in selected]
        levels = {rank[0] for rank, _, _ in selected}
        if 5 in levels:
            notices.append("存在方向可能相反的旧表述，不能自动覆盖。")
        if 4 in levels:
            notices.append("发现疑似重复，请先检查旧卡。")
        if 1 in levels:
            notices.append("同一主题可能对应不同条件或数值。")
        if obsolete:
            notices.append("已略过可能相关的撤回或失效卡。")
    return {
        "kind": kind,
        "title": head,
        "tags": tags,
        "scope": sc,
        "warning": "".join(notices),
        "related": related,
    }


# The explicit audit covers the entire snapshot and body, unlike the live typing suggestion.
_CANDIDATE = {"body", "title", "scope", "source", "kind", "tags", "targetId", "library"}
_PERSONAL = re.compile(r"个人备忘|本人习惯|个人习惯|私人笔记|仅自己|仅供自己|跨项目通用备忘|自己用|个人随手记")
_UNCERTAIN = re.compile(r"据说|听说|猜测|不确定|传闻")
_BOUNDARY = re.compile(r"[仅只](?:限于?|适用于?|针对|在|用于)|例外|排除|除外|(?:测试)?工况下?|条件下|适用于")
_RAIL = re.compile(
    r"(?<![a-z0-9])(?:(buck|boost|ldo|ch(?:annel)?|sw|vout)\s*(\d+)(?![a-z0-9]|\.\d)"
    r"|rail\s*([a-z0-9]+)|通道\s*([一二三四五六七八九十]|\d+))"
)
_CHANNEL_NUMBERS = {ch: str(i) for i, ch in enumerate("一二三四五六七八九十", 1)}
_METRIC_ALIAS = {
    **_POINT_ALIASES,
    "启动过冲": "过冲", "相位裕量": "相位裕度", "增益裕量": "增益裕度", "最小间距": "间距",
    "rds(on)": "rdson", "rds_on": "rdson", "导通电阻": "rdson", "rθja": "rthja", "热阻": "rthja",
    "静态电流": "iq", "关断电流": "isd", "欠压锁定": "uvlo", "过压保护": "ovp", "过流保护": "ocp",
    "热关断": "otp", "热关断温度": "otp", "软启动时间": "tss", "反馈电压": "vfb", "限流": "ilim",
}
_VALUE_OR_RANGE = rf"({_NUMBER})(?:\s*(?:({_UNIT})\s*)?(?:至|到|to|[-~～–—])\s*({_NUMBER}))?\s*(?P<unit>{_UNIT})"
_METRIC_LABEL = (
    r"((?:启动)?过冲|纹波|相位裕[度量]|增益裕[度量]|限流|压降|效率|建立时间|线宽|(?:最小)?间距|失调|温漂"
    r"|输入电压|输出电压|供电电压|负载电流|负载|开关频率|结温|环境温度|温度|电感值|功率|功耗|电阻值?|阻抗"
    r"|静态电流|关断电流|导通电阻|欠压锁定|过压保护|过流保护|热关断(?:温度)?|软启动时间|反馈电压|热阻"
    r"|(?<![a-z0-9_])(?:vin|vout|vdd|vcc|iout|iload|fsw|temp|tj|ta|vref|uvlo|ovp|ocp|otp|ilim|iq|isd"
    r"|rdson|rds\(on\)|rds_on|tss|vfb|vpg|rthja|rθja)(?:\d+(?![\d.]))?)"
)
_METRIC_NAME = re.compile(_METRIC_LABEL + r"(?![a-z0-9_])")
_QUALIFIERS = {
    alias: key
    for key, aliases in (
        ("typ", ("典型值", "典型", "typical", "typ")), ("min", ("最小值", "最小", "minimum", "min")),
        ("max", ("最大值", "最大", "maximum", "max")), ("nom", ("标称值", "标称", "nominal", "nom")),
    )
    for alias in aliases
}
_QUALIFIER = "(?:" + "|".join(_QUALIFIERS) + ")"
_COLUMN_QUALIFIER = re.compile(rf"^({_QUALIFIER})(?![a-z])")
_METRIC_PREFIX = (
    rf"(?:\s*(?:上升|下降|峰值|稳态|目标值?|阈值|指标|必须|要求|电压|范围|值|:|({_QUALIFIER})\.?)){{0,3}}"
    r"(?:[ \t]*\|)?"  # Imported table rows keep the separator between parameter and quantity.
    r"\s*(<=|>=|<|>|≤|≥|=|不得超过|不超过|不高于|不低于|不小于|不大于|上限|下限|小于|大于)?"
    r"(?:\s*(?:设为|为|取|是|:|=))?\s*"
)
_METRIC_TARGET = (
    _METRIC_PREFIX + _VALUE_OR_RANGE
    + rf"(?:\s*(?:±|\+/-)\s*({_NUMBER})\s*({_UNIT}))?"
    rf"(?:[ \t]*({_QUALIFIER})\.?(?=\s*(?:$|[,;、。@|])))?"
)
_METRIC = re.compile(_METRIC_LABEL + _METRIC_TARGET)
_MORE_PREFIX = rf"[ \t]*(?:[,;、/][ \t]*)?(?={_QUALIFIER})"
_MORE_TARGET = re.compile(_MORE_PREFIX + _METRIC_TARGET)
_MORE_LABEL = re.compile(_MORE_PREFIX)
_TARGET_CELL = re.compile(_METRIC_TARGET)
_TARGET_PREFIX = re.compile(_METRIC_PREFIX)
_QUANTITY_START = re.compile(r"[−+-]?(?:\d|\.\d)|±|\+/-")
_UNFINISHED = re.compile(r"\s*(?:±|\+/-|[~～–—]|(?:-|至|到|to\b)(?=\s*(?:[+\-.\d@]|$)))")
_SHARED_TOLERANCE = re.compile(
    rf"(?<![a-z0-9_.])({_NUMBER})\s*(?:±|\+/-)\s*({_NUMBER})\s*({_UNIT})"
)
_TABLE_HEADER = re.compile(
    rf"(?:参数|电气参数|指标项?|项目|规格|名称|符号|parameter|symbol|item|metric)(?:名称|名)?(?:\s*[(\[]{_UNIT}[\])])?"
)
_IMPORTED_HEADER = re.compile(r"^\s*\[[^\]]+\]\s*表头\s+")
_CONDITION_HEADER = re.compile(r"工况|条件|condition|备注|序号|编号|^(?:vin|vdd|vcc|ta|tj|iout|iload|temp)(?![a-z])")
_COLUMN_UNIT = re.compile(rf"(?:^|[\s(\[]|(?:单位|units?)\s*:?\s*)({_UNIT})[\])]?$")
_OPERATOR = {
    "<=": "≤", "不超过": "≤", "不得超过": "≤", "不高于": "≤", "不大于": "≤", "上限": "≤",
    ">=": "≥", "不低于": "≥", "不小于": "≥", "下限": "≥", "小于": "<", "大于": ">",
}
_SPEC_FIELDS = re.compile(r"^[ \t]*指标项[ \t]*:([^\r\n]+)\r?\n[ \t]*目标规格[ \t]*:([^\r\n]+)", re.M)
_SPEC_LABELS = re.compile(r"指标项|目标规格|测试工况|核对提示|原文未注明完整工况")
_SPEC_ALIAS = re.compile("|".join(map(re.escape, sorted(_METRIC_ALIAS, key=len, reverse=True))))
_SPEC_SYMBOLS = "|".join(sorted({v for v in _METRIC_ALIAS.values() if v.isascii()}))
_SPEC_PARENS = re.compile(rf"\(({_SPEC_SYMBOLS})\)")
_SPEC_REPEAT = re.compile(rf"({_SPEC_SYMBOLS})\1+")
_SPEC_VALUE = re.compile(_VALUE_OR_RANGE)
_SPEC_UNIT_SUFFIX = re.compile(rf"(?:\({_UNIT}\)|\[{_UNIT}\])$")


def _quantity_text(text):
    # Expand 1.8±0.1V before extracting scalars so both numbers use the same SI scale.
    text = _normal(text)
    if "±" in text or "+/-" in text:
        text = _SHARED_TOLERANCE.sub(r"\1\3±\2\3", text).replace("+/-", "±")
    return text


def _spec_signature(name, target):
    # Retain qualifiers (e.g. rising vs falling) and all min/typ/max values,
    # including text the single-metric parser cannot interpret.
    def quantity(number, unit):
        unit, (coefficient, power) = _scaled(number, unit)
        return f"{coefficient}e{power}{unit}"

    def value_or_range(match):
        lo, lo_unit, hi, unit = match.groups()
        first = quantity(lo, lo_unit or unit)
        return first + "~" + quantity(hi, unit) if hi else first

    item = _SPEC_UNIT_SUFFIX.sub("", re.sub(r"\s+", "", _normal(name)))
    item = _SPEC_ALIAS.sub(lambda m: _METRIC_ALIAS[m[0]], item)
    # Collapse bilingual labels after aliasing, preserving qualifiers such as 高侧.
    item = _SPEC_REPEAT.sub(r"\1", _SPEC_PARENS.sub(r"\1", item))
    value = _SPEC_VALUE.sub(value_or_range, _normal(target))
    value = re.sub(r"\s+", "", value).replace("<=", "≤").replace(">=", "≥")
    return item, value.removeprefix("=")


def validate_candidate(candidate):
    """Return a validated copy without accepting arbitrary card metadata as model input."""
    if type(candidate) is not dict or not candidate.keys() <= _CANDIDATE:
        raise ValueError("请提交有效的知识候选字段。")
    data = candidate.copy()
    for key, maximum in (("body", _MAX_TEXT), ("title", 160), ("scope", 2000), ("source", 2000)):
        value = data.get(key, "")
        if type(value) is not str or len(value) > maximum or _BAD.search(value):
            raise ValueError(f"候选字段 {key} 应为不超过 {maximum} 字的有效文本。")
        if key == "body" and not value.strip():
            raise ValueError("请填写 1 至 32000 字的知识正文。")
        if key in data:
            data[key] = value.strip()
    if data.get("library", "project") not in ("project", "personal"):
        raise ValueError("知识库归属无效。")
    if "kind" in data and (type(data["kind"]) is not str or data["kind"] not in _KINDS):
        raise ValueError("知识类型无效。")
    target = data.get("targetId", "")
    if type(target) is not str or (target and not _ID.fullmatch(target)):
        raise ValueError("目标知识卡编号无效。")
    tags = data.get("tags", [])
    if type(tags) is not list or len(tags) > 24 or any(
        type(t) is not str or not t.strip() or len(t) > 40 or _BAD.search(t) for t in tags
    ):
        raise ValueError("标签应为最多 24 个、每个 1 至 40 字的文本列表。")
    if "tags" in data:
        data["tags"] = list(dict.fromkeys(t.strip() for t in tags))
    return data


def _metric_symbol(label):
    base = label.rstrip("0123456789")
    return _METRIC_ALIAS.get(base, base) + label[len(base):]


def _metric_key(label):
    if match := _METRIC_NAME.search(label):
        return _metric_symbol(match[0])


def _entry(qualifier, op, lo, lo_unit, hi, unit, tolerance, tolerance_unit, suffix, *, column=None):
    first = _scaled(lo, lo_unit or unit)
    entry = ("区间", first, _scaled(hi, unit)) if hi else (_OPERATOR.get(op, op or "="), first)
    if qualifier or suffix or column:
        entry += (_QUALIFIERS[qualifier or suffix or column],)
    if tolerance:
        entry += ("±", _scaled(tolerance, tolerance_unit))
    return entry


def _series(entries):
    # Keep positions when two columns have the same value or trade places.
    return set(enumerate(entries)) if len(entries) > 1 else set(entries)


def _target_cells(cells, header=(), *, unresolved=None):
    """Pair only target cells with the first column. A condition is not a bare quantity."""
    targets = []
    qualifiers = {i: m[1] for i, label in enumerate(header[1:], 1) if (m := _COLUMN_QUALIFIER.match(label))}
    shared = _COLUMN_UNIT.search(cells[0]) or (header and _COLUMN_UNIT.search(header[0]))
    unit = shared[1] if shared else ""
    if header and (separate := _COLUMN_UNIT.fullmatch(header[-1])):
        unit = separate[1]
    for i, cell in enumerate(cells[1:], 1):
        label = header[i] if i < len(header) else ""
        if not cell or _CONDITION_HEADER.search(label):
            continue
        if separate := _COLUMN_UNIT.fullmatch(cell):
            unit = separate[1]
            continue
        column = _COLUMN_UNIT.search(label)
        match = _TARGET_CELL.fullmatch(cell)
        if match and not unit:
            unit = match["unit"]
        targets.append((i, cell, match, column[1] if column else ""))
    matches = {}
    for i, cell, match, column in targets:
        if not match and (column or unit):
            match = _TARGET_CELL.fullmatch(cell + " " + (column or unit))
        if match:
            matches[i] = match
        elif unresolved is not None and _quantity_declared(cell, 0):
            unresolved.append(cell)
    if not matches and qualifiers:
        # Even an incomplete export can identify the column. Never infer a physical unit.
        return _series([("=", _scaled(cell, None), _QUALIFIERS[qualifiers[i]])
                        for i, cell, _, _ in targets if i in qualifiers and re.fullmatch(_NUMBER, cell)])
    # Dense rows use the same ordered series as headerless tables. In a sparse
    # row, dropping empty cells would otherwise turn Typ and Max into the same limit.
    if len(matches) > 1 and qualifiers.keys() <= matches.keys():
        qualifiers = {}
    return _series([_entry(*match.groups(), column=qualifiers.get(i)) for i, match in matches.items()])


def _table_metrics(text, values, *, unresolved=None):
    header = ()
    prose = []
    rows = []

    def flush(labels):
        for line, cells in rows:
            key = _metric_key(cells[0])
            if key and (entries := _target_cells(cells, labels, unresolved=unresolved)):
                values.setdefault(key, set()).update(entries)
            else:
                prose.append(line)
        rows.clear()

    for line in text.splitlines():
        if "|" not in line:
            flush(header)
            header = ()
            prose.append(line)
            continue
        # Imported cards append the located source header after the data rows.
        content, trailing = _IMPORTED_HEADER.subn("", line)
        cells = [_compact(cell) for cell in content.strip().strip("|").split("|")]
        if trailing:
            flush(header or cells)
            header = ()
        elif _TABLE_HEADER.fullmatch(cells[0]):
            flush(header)
            header = cells
        else:
            rows.append((line, cells))
    flush(header)
    return _compact(" ".join(prose))


def _metrics(text):
    values = {}
    if "|" in text:
        text = _table_metrics(text, values)
    for match in _METRIC.finditer(text):
        if re.search(r"(?:不是|排除|并非)\s*$", text[max(0, match.start() - 6):match.start()]):
            continue
        name, *target = match.groups()
        key = _metric_symbol(name)
        entries = [_entry(*target)]
        while more := _MORE_TARGET.match(text, match.end()):
            entries.append(_entry(*more.groups()))
            match = more
        values.setdefault(key, set()).update(_series(entries))
    return values


def _standalone_metrics(body):
    # Engineers may append an independent threshold on its own line. Never
    # compare numbers inside labelled test conditions or review hints here.
    return _metrics("\n".join(line for line in _quantity_text(body).splitlines() if _METRIC.fullmatch(line.strip())))


def _quantity_declared(text, start):
    prefix = _TARGET_PREFIX.match(text, start)
    return bool(prefix[2] or "=" in prefix[0] or _QUANTITY_START.match(text, prefix.end()))


def _incomplete_prose(text, *, heading=False):
    text = _compact(text)
    for label in _METRIC_NAME.finditer(text):
        start = label.end()
        if match := _TARGET_CELL.match(text, start):
            while more := _MORE_TARGET.match(text, match.end()):
                match = more
            if _UNFINISHED.match(text, match.end()):
                return True
            more = _MORE_LABEL.match(text, match.end())
            if more and _quantity_declared(text, more.end()):
                return True
            continue
        # A numbered rail in a heading is an identifier, not an incomplete specification.
        if heading and label[0] == "vout" and re.match(r"\s+\d+(?![\d.])", text[start:]):
            continue
        if _quantity_declared(text, start):
            return True
    return False


def incomplete_quantity(body, title=""):
    """Treat a claimed but unreadable value as unresolved, even next to a valid condition."""
    raw, heading = _quantity_text(body), _quantity_text(title)
    if match := _SPEC_FIELDS.search(raw):
        name, target = map(_compact, match.groups())
        if _metric_key(name) or _metric_key(heading):
            # Do not borrow a unit from VIN in e.g. "10 @ VIN=5 V".
            target = target.partition("@")[0].strip()
            cells = re.split(r"[,;、|]|/(?=\s*(?:\d|" + _QUALIFIER + r"))", target)
            if not _target_cells([name, *map(str.strip, cells)]):
                return _incomplete_prose(name + " " + target) or not _SPEC_VALUE.search(target)
        return False
    if "|" in raw:
        # Header units and separate unit columns must be resolved before checking prose.
        unresolved = []
        raw = _table_metrics(raw, {}, unresolved=unresolved)
        if unresolved:
            return True
    if _incomplete_prose(raw) or _incomplete_prose(heading, heading=True):
        return True
    if _METRIC_NAME.fullmatch(heading) and _QUANTITY_START.match(raw.strip()):
        return _incomplete_prose(heading + " " + raw)
    return False


_CLAUSES = re.compile(r"[。!;\r\n,]|并(?=记录|保留|注明|标注|登记|通知)")
_BARE_ACTIONS = set(
    "下拉 上拉 拉高 拉低 反相 短接 浮空 悬空 接地 开启 关闭 打开 关断 导通 截止 旁路 使能 禁用".split()
)


def _directives(raw, title=""):
    result = set()
    title_subject = re.sub(r"[\s,:]+", "", _normal(title))
    if not 2 <= len(title_subject) <= 24 or _MODAL.search(title_subject):
        title_subject = ""
    for clause in _CLAUSES.split(raw):
        clause = re.sub(r"^(?:设计|团队|会议|评审|项目|架构)?(?:已经?|最终|正式)?(?:决定|决议)[: ]*", "", clause.strip())
        direction = _direction(clause, min_length=2)
        if direction:
            subject, positive = direction
            # Treat “禁止开启 PG” and “PG 必须开启” as opposite claims about PG.
            subject = subject.replace("使用", "").replace("启用", "")
            subject = re.sub(r"^(上拉|下拉|拉高|拉低|反相|短接)([a-z][a-z0-9_]+)$", r"\2\1", subject)
            # A short title can supply the missing object of “必须启用” or “禁止下拉”.
            if title_subject and len(subject) < 2:
                subject = title_subject
            elif title_subject and subject in _BARE_ACTIONS and title_subject not in subject:
                subject = title_subject + subject
            if len(subject) >= 2:
                result.add((subject, positive))
    return result


def _rails(title, scope):
    """Only explicit rail labels in the title or scope establish a boundary."""
    labels = set()
    for text in (title, scope):
        for match in _RAIL.finditer(text):
            prefix, index, rail, channel = match.groups()
            if prefix and re.match(rf"\s*{_UNIT}", text[match.end():]):
                # "Buck 5 V" and "VOUT 2 V" specify values, not rail indices.
                continue
            if rail:
                prefix, index = "rail", rail
            elif channel:
                prefix, index = "ch", _CHANNEL_NUMBERS.get(channel, channel)
            elif prefix == "channel":
                prefix = "ch"
            labels.add((prefix, index.lstrip("0") or "0"))
    return labels


def _distinct_scope(scope, old_scope, old_text, *, rails=None, old_title=""):
    if rails is None:
        rails = _rails("", _normal(scope))
    if rails and (other := _rails(_normal(old_title), _normal(old_scope))) and rails.isdisjoint(other):
        return True
    if not scope or scope == old_scope or _QUESTION.search(scope) or _UNCERTAIN.search(scope):
        return False
    scope, old_scope, old_text = (
        s.replace("上电", "启动").replace("室温", "常温") for s in (scope, old_scope, old_text)
    )
    for phases in _REGIME + (("启动", "稳态", "掉电"), ("瞬态", "稳态")):
        new = {p for p in phases if p in scope}
        old = {p for p in phases if p in old_scope} or {p for p in phases if p in old_text}
        if new and old and new.isdisjoint(old):
            return True
    new_points, old_points = _conditions(scope), _conditions(old_text) | _conditions(old_scope)
    if any(new_points[k] != old_points[k] for k in new_points.keys() & old_points.keys()):
        return True
    # Merely prefixing an existing condition with “仅限” is not a new boundary.
    compact = re.sub(r"\s+", "", scope)
    if len(compact) < 6 or not _BOUNDARY.search(compact):
        return False
    if new_points and new_points.items() <= old_points.items():
        compact = re.sub(r"\s+", "", _POINT.sub("", scope))
    boundary = _BOUNDARY.sub("", compact).strip(":,;、·").removesuffix("下")
    return (boundary not in ("", "时", "及", "与", "和", "或")
            and boundary not in re.sub(r"\s+", "", old_scope + "\n" + old_text))


def _profile(body, title, scope=""):
    raw = _quantity_text(body)
    body = _compact(raw)
    title = _compact(_quantity_text(title))
    text = _SPEC_LABELS.sub(" ", title + "\n" + body)
    metrics = _metrics(title)
    spec_target = None

    def add_metrics(fragment):
        for key, values in _metrics(fragment).items():
            metrics.setdefault(key, set()).update(values)

    if match := _SPEC_FIELDS.search(raw):
        name, target = map(_compact, match.groups())
        if name and target:
            spec_target = _spec_signature(name, target)
            # The title can repeat the test setup. Prefer the actual target, using
            # its canonical symbol for parenthesized aliases such as 静态电流 (IQ).
            key = _metric_key(name) or _metric_key(spec_target[0]) or _metric_key(title)
            target = target.partition("@")[0].strip()
            cells = re.split(r"[,;、|]|/(?=\s*(?:\d|" + _QUALIFIER + r"))", target)
            entries = _target_cells([name, *map(str.strip, cells)])
            if key and not entries:
                entries = _series([_entry(*m.groups()) for m in _TARGET_CELL.finditer(target)])
            if key and entries:
                metrics = {key: entries}
            else:
                metrics = _metrics(target) or metrics
    if not spec_target:
        if title and len(title) <= 32 and not metrics:
            # A named condition on a separate line must not mask a title-only metric.
            for part in _CLAUSES.split(raw):
                clause = _compact(part)
                if clause and not _metrics(clause):
                    add_metrics(f"{title} {clause}")
        add_metrics(raw if "|" in raw else body)
    return {
        "body": body, "title": title, "metrics": metrics, "directives": _directives(raw, title) | _directives(title),
        "rails": _rails(title, _normal(scope)),
        "spec_item": spec_target[0] if spec_target else "", "spec_target": spec_target,
        "terms": set(_grams(text)) | _signals(text),
    }


def _similarity(new, old):
    if new["spec_item"] and old["spec_item"] and new["spec_item"] != old["spec_item"]:
        return 0
    # Shared wording or test conditions cannot merge distinct numbered channels.
    channels = {k for k in new["metrics"] if k[-1].isdigit()}
    previous = {k for k in old["metrics"] if k[-1].isdigit()}
    if channels and previous and channels.isdisjoint(previous):
        return 0
    a, b = new["body"], old["body"]
    if a == b:
        return 5
    if min(len(a), len(b)) >= 5 and (a in b or b in a):
        return 4
    if new["title"] == old["title"] and len(new["title"]) >= 4:
        # A common heading can cover independent limits and wiring rules.
        if (new["metrics"] or old["metrics"]) and new["metrics"].keys().isdisjoint(old["metrics"]):
            heading = _directives(new["title"])
            left, right = (p["directives"] - heading for p in (new, old))
            if (new["metrics"] or left) and (old["metrics"] or right) and left.isdisjoint(right):
                return 0
        return 3
    if new["directives"] & old["directives"]:
        return 2
    if new["spec_target"] and new["spec_target"] == old["spec_target"]:
        return 2
    if new["metrics"].keys() & old["metrics"].keys():
        # A shared test setting (e.g. VIN=5 V) alone does not make two tests the same.
        left, right = (_METRIC.sub("", text).strip() for text in (a, b))
        if new["metrics"] == old["metrics"] and (not left or not right or left == right):
            return 2
    shared = new["terms"] & old["terms"]
    return int(len(shared) >= 4 and len(shared) >= 0.6 * min(len(new["terms"]), len(old["terms"])))


def _combine(original, addition, limit=_MAX_TEXT) -> str:
    return _combine_checked(original, addition, limit)[0]


def _combine_checked(original, addition, limit=_MAX_TEXT) -> tuple[str, bool]:
    """Keep the original intact and append only distinct supplemental sentences."""
    def signature(line):
        return _compact(_normal(line)).rstrip(";,")

    original = (original or "").strip()[:limit]
    parts = [original] if original else []
    sentences = r"(?<=[。；;！!？?])|\n"
    seen = {signature(line) for line in re.split(sentences, original)}
    extensions = (original + "，", original + ",")
    remaining = limit - len(original)
    for line in re.split(sentences, addition or ""):
        line = line.strip()
        key = signature(line)
        if not key or key in seen:
            continue
        seen.add(key)
        # A direct extension can reuse the full original as a prefix. A shared
        # introductory clause alone (e.g. “VIN=5V时，”) must stay on both lines.
        extends = original and parts[0] == original and line.startswith(extensions)
        extra = len(line) - len(original) if extends else len(line) + bool(parts)
        if extra > remaining:
            # Later conclusions may depend on the first omitted qualifier.
            return "\n".join(parts), True
        remaining -= extra
        if extends:
            parts[0] = line
        else:
            parts.append(line)
    return "\n".join(parts), False


def _active_profile(card, profile_cache):
    # Scope this cache to one batch. A collaboration reconciliation can replace
    # a head without changing its revision, so the text is part of its identity.
    body = _read(card, "body", _MAX_TEXT)
    if not body:
        return None
    title = _read(card, "title", 160)
    scope = _read(card, "scope", 2000)
    key = card["id"], card.get("rev", 1), title, body, scope
    if profile_cache is not None and key in profile_cache:
        return profile_cache[key]
    profile = _profile(body, title, scope)
    profile["scope"] = _compact(_normal(scope))
    profile["text"] = _normal(title + "\n" + body)
    profile["extra"] = _standalone_metrics(body) if profile["spec_item"] else {}
    if profile_cache is not None:
        profile_cache[key] = profile
    return profile


def analyze_knowledge(candidate, cards, profile_cache=None):
    """Audit a candidate against current knowledge in its own library."""
    data = validate_candidate(candidate)
    target_lib = data.get("library", "project")
    if type(cards) is not list:
        raise ValueError("请提供同一项目的知识卡列表。")
    heads, mixed, _ = _heads(cards, limit=None)
    if mixed:
        raise ValueError("请仅提供同一项目的知识卡。")
    body = data["body"]
    scope = _compact(_normal(data.get("scope", "")))
    new = _profile(body, data.get("title", ""), scope)
    extra = _standalone_metrics(body) if new["spec_item"] else {}
    text = new["title"] + "\n" + new["body"]
    fields = suggest(body, [])
    kind, warning = _classify(new["body"])
    if kind == "note" and not warning:
        kind = "target" if new["metrics"] else data.get("kind", "note")
    if _PERSONAL.search(text):
        library, reason = "personal", "含个人习惯或私人备忘标记，建议保留在本人知识。"
    elif new["metrics"] or kind not in ("note", "question") or re.search(
        r"项目|模块|接口|团队|规范|设计决定|指标|统一要求", text
    ):
        library, reason = "project", "涉及项目指标、接口或团队工程结论，建议纳入项目知识。"
    else:
        library, reason = "personal", "尚未形成明确的项目结论，建议先作为本人备忘。"
    tags = list(dict.fromkeys(data.get("tags", []) + fields["tags"] + [k.upper() for k in new["metrics"]]))
    conflicts, questions = [], []
    if incomplete_quantity(body, data.get("title", "")):
        questions.append("请补全指标的明确数值、单位、范围或容差，并核对测试工况。")
    best, top = 0, None
    for _, _, card in heads.values():
        if (not card or card.get("state") != "active" or card.get("stale")
                or card.get("library", "project") != target_lib or card["id"] == data.get("targetId")):
            continue
        if not _read(card, "code", 16):
            continue
        old = _active_profile(card, profile_cache)
        if not old or _distinct_scope(scope, old["scope"], old["text"],
                                     rails=new["rails"], old_title=old["title"]):
            continue
        structured = bool(new["spec_item"] and old["spec_item"])
        if structured and new["spec_item"] != old["spec_item"]:
            continue
        issues = []
        if any((subject, not sign) in old["directives"] for subject, sign in new["directives"]):
            issues.append("同一事项的允许与禁止要求相反")
        if structured:
            old_extra = old["extra"]
            if (new["metrics"] != old["metrics"] or new["spec_target"] != old["spec_target"]
                    or any(extra[key] != old_extra[key] for key in extra.keys() & old_extra.keys())):
                display_item = new["spec_item"].upper()
                issues.append(f"{display_item} 的目标规格或阈值不一致")
        else:
            changed = [k.upper() for k, v in new["metrics"].items() if k in old["metrics"] and old["metrics"][k] != v]
            if changed:
                issues.append("、".join(changed) + " 的数值、区间或比较阈值不一致")
        if issues:
            code = card["code"]
            detail = f"请补充本条与 {code} 的适用工况差异、例外边界或测试条件，或选择与原卡合并修订。"
            issue = "，".join(issues)
            conflicts.append({
                "id": card["id"], "code": code, "title": card.get("title", ""), "kind": card.get("kind", "note"),
                "issue": issue, "requiredDetail": detail,
            })
            questions.append(f"与 {code} 存在冲突，{issue}。{detail}")
        elif not data.get("targetId"):
            score = _similarity(new, old)
            if score > best:
                best, top = score, card
    if target_lib == "project" and (_QUESTION.search(body) or _UNCERTAIN.search(body)):
        questions.append("请补充确定结论、实测或仿真依据与适用范围，再纳入项目知识。")
    combined = None
    if conflicts:
        verdict = "conflict"
    elif questions:
        verdict = "needs_detail"
    elif top:
        merged_body, body_omitted = _combine_checked(top["body"], body)
        merged_scope, scope_omitted = _combine_checked(_read(top, "scope", 2000), data.get("scope", ""), 2000)
        if body_omitted or scope_omitted:
            verdict = "needs_detail"
            questions.append(f"与 {top['code']} 主题重合，但合并后超出字段长度上限无法完整保留新增适用范围或补充条款，请精简后手动合并修订。")
        else:
            verdict = "merge"
            old_tags = top.get("tags")
            if type(old_tags) is not list:
                old_tags = []
            valid_tags = [t.strip() for t in old_tags[:24]
                          if type(t) is str and t.strip() and len(t) <= 40 and not _BAD.search(t)]
            combined = {
                "targetId": top["id"], "targetCode": top["code"], "targetRev": top.get("rev", 1),
                "title": _read(top, "title", 160) or data.get("title") or fields["title"],
                "body": merged_body, "scope": merged_scope,
                "tags": list(dict.fromkeys(valid_tags + data.get("tags", [])))[:24],
                "summary": f"与现行 {top['code']} 主题重合且无矛盾，建议结合升级为新版。",
            }
    else:
        verdict = "clean"
    return {
        "suggestedKind": kind, "suggestedLibrary": library, "libraryReason": reason,
        "suggestedTitle": data.get("title") or fields["title"], "suggestedScope": data.get("scope") or fields["scope"],
        "suggestedTags": tags[:24], "verdict": verdict, "conflicts": conflicts, "questions": questions,
        "combined": combined,
    }
