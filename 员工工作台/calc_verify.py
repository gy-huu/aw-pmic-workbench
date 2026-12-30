"""Deterministic, unit-agnostic verification of a small decimal arithmetic language."""

from decimal import Context, Decimal, DivisionByZero, InvalidOperation, Overflow, ROUND_HALF_EVEN
from fractions import Fraction
import math
import re

__all__ = ["verify_rows"]

MAX_ROWS = 128
MAX_EXPRESSION = 512
MAX_TOKENS = 128
MAX_DEPTH = 16
MAX_POWER = 24
MAX_BITS = 2048
MAX_LITERAL = 64
MAX_DIGITS = 50
MAX_EXPONENT = 100
_MAX = 10**MAX_EXPONENT
_MIN = Fraction(1, _MAX)
_LIMITS = {"label": 80, "expression": MAX_EXPRESSION, "claimed": MAX_LITERAL,
           "unit": 32, "tolerance": MAX_LITERAL}
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\u2028\u2029\u202a-\u202e\u2066-\u2069]")
_DECIMAL = r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_SCALAR = re.compile(r"[+-]?" + _DECIMAL)
_TOKEN = re.compile(_DECIMAL + r"|\*\*|[()+*/^-]")
_SYMBOLS = str.maketrans({"×": "*", "÷": "/", "−": "-"})


class _Invalid(ValueError):
    """Only these controlled messages may be returned to a caller."""


def _field(value, name):
    # Check exact JSON scalar types before conversion. In particular bool is not a number.
    if type(value) is str:
        s = value
    elif type(value) is int and value.bit_length() <= 4 * MAX_LITERAL:
        s = str(value)
    elif type(value) is float and math.isfinite(value):
        s = str(value)
    else:
        raise _Invalid(f"{name} 只接受字符串或有限数字")
    if len(s) > _LIMITS[name] or _CONTROL.search(s):
        raise _Invalid(f"{name} 过长或含不支持的控制字符")
    s = s.strip()
    if not s and name != "unit":
        raise _Invalid(f"{name} 不能为空")
    return s


def _bounded(value):
    if max(value.numerator.bit_length(), value.denominator.bit_length()) > MAX_BITS:
        raise _Invalid("中间分数精度超出限制")
    if value and not _MIN <= abs(value) <= _MAX:
        raise _Invalid("非零数值须在 1e-100 至 1e100 的绝对值范围内")
    return value


def _number(s):
    if len(s) > MAX_LITERAL or not _SCALAR.fullmatch(s):
        raise _Invalid("须为有限十进制数或科学计数，不能含单位或公式")
    coefficient, _, exponent = s.lower().partition("e")
    if len(coefficient.lstrip("+-").replace(".", "").lstrip("0")) > MAX_DIGITS:
        raise _Invalid("数值尾数超过 50 位有效数字")
    if exponent and abs(int(exponent)) > MAX_EXPONENT:
        raise _Invalid("科学计数的指数绝对值不能超过 100")
    return _bounded(Fraction(Decimal(s)))


def _tokens(expression):
    if "××" in expression or "×*" in expression or "*×" in expression:
        raise _Invalid("连续乘号无效，乘方请用 ** 或 ^")
    s = expression.translate(_SYMBOLS)
    tokens = []
    pos = 0
    while pos < len(s):
        if s[pos] == " ":
            pos += 1
            continue
        token = _TOKEN.match(s, pos)
        if token is None:
            raise _Invalid(f"表达式第 {pos + 1} 个字符不在允许范围")
        tokens.append(token.group())
        if len(tokens) > MAX_TOKENS:
            raise _Invalid("表达式超过 128 个记号")
        pos = token.end()
    return tokens + [""]


class _Parser:
    """Recursive descent with bounded nesting. Binary chains are iterative."""

    def __init__(self, expression):
        self.tokens = _tokens(expression)
        self.index = 0

    def peek(self):
        return self.tokens[self.index]

    def take(self):
        part = self.peek()
        self.index += 1
        return part

    def parse(self):
        result = self.sum(0)
        if self.peek():
            raise _Invalid("多余记号或缺少运算符，不支持隐式乘法")
        return result

    def sum(self, depth):
        left = self.product(depth)
        while self.peek() in ("+", "-"):
            op = self.take()
            right = self.product(depth)
            left = _bounded(left + right if op == "+" else left - right)
        return left

    def product(self, depth):
        left = self.factor(depth)
        while self.peek() in ("*", "/"):
            op = self.take()
            right = self.factor(depth)
            if op == "/" and not right:
                raise _Invalid("除数不能为零")
            left = _bounded(left * right if op == "*" else left / right)
        return left

    def factor(self, depth):
        if depth > MAX_DEPTH:
            raise _Invalid("括号和一元符号嵌套超过 16 层")
        if self.peek() in ("+", "-"):
            sign = self.take()
            n = self.factor(depth + 1)
            return -n if sign == "-" else n
        if self.peek() == "(":
            self.take()
            n = self.sum(depth + 1)
            if self.peek() != ")":
                raise _Invalid("缺少右括号")
            self.take()
        elif self.peek() and self.peek()[0] in "0123456789.":
            n = _number(self.take())
        else:
            raise _Invalid("缺少数值或左括号")
        if self.peek() in ("**", "^"):
            self.take()
            power = self.integer_power(depth)
            if not n and power <= 0:
                raise _Invalid("零的零次幂或负次幂无效")
            # Check each multiplication before growing a near-one rational further.
            if power < 0:
                n = _bounded(1 / n)
            base = n
            n = Fraction(1)
            for _ in range(abs(power)):
                n = _bounded(n * base)
        return n

    def integer_power(self, depth):
        wrapped = self.peek() == "("
        if wrapped:
            if depth >= MAX_DEPTH:
                raise _Invalid("幂指数括号嵌套超限")
            self.take()
        sign = self.take() if self.peek() in ("+", "-") else ""
        if not re.fullmatch(r"[0-9]{1,2}", self.peek()):
            raise _Invalid("幂指数仅支持 −24 至 24 的整数常量")
        power = int(sign + self.take())
        if abs(power) > MAX_POWER:
            raise _Invalid("幂指数绝对值不能超过 24")
        if wrapped:
            if self.peek() != ")":
                raise _Invalid("幂指数只允许一个整数常量")
            self.take()
        if self.peek() in ("**", "^"):
            raise _Invalid("不支持连续幂运算")
        return power


def _display(value):
    # Only rendering rounds. Neither precision nor rounding depends on the hosting thread.
    ctx = Context(prec=50, rounding=ROUND_HALF_EVEN, Emin=-9999, Emax=9999,
                  capitals=1, clamp=0, flags=[], traps=[InvalidOperation, Overflow, DivisionByZero])
    number = ctx.normalize(ctx.divide(Decimal(value.numerator), Decimal(value.denominator)))
    return format(number, "f" if -12 <= number.adjusted() <= 20 else "E")


def _verify(row, index):
    out = dict(label=f"第 {index} 行", expression="", claimed="", unit="", tolerance="",
               computed=None, status="invalid", message="")
    try:
        if type(row) is not dict or len(row) > len(_LIMITS) or any(type(k) is not str for k in row):
            raise _Invalid("每行须且仅须包含 label、expression、claimed、unit、tolerance")
        # Preserve the other bounded fields when one cell is malformed.
        errors = []
        for key in _LIMITS:
            try:
                if key not in row:
                    raise _Invalid(f"缺少字段 {key}")
                out[key] = _field(row[key], key)
            except _Invalid as exc:
                errors.append(str(exc))
        if errors:
            raise _Invalid(errors[0])
        def scalar(k):
            try:
                return _number(out[k].replace("−", "-"))
            except _Invalid as exc:
                raise _Invalid(f"{k} {exc}") from None

        claimed = scalar("claimed")
        tolerance = scalar("tolerance")
        if tolerance < 0:
            raise _Invalid("绝对容差不能为负")
        result = _Parser(out["expression"]).parse()
        gap = abs(result - claimed)
        passed = gap <= tolerance
        out.update(computed=_display(result), status="pass" if passed else "mismatch",
                   message=f"绝对差 {_display(gap)}，{'未超过' if passed else '超过'}绝对容差")
    except _Invalid as exc:
        out["message"] = str(exc)
    return out


def verify_rows(rows: list[dict]) -> list[dict]:
    """Return one JSON-safe record per input, or raise ValueError for a malformed batch.

    Inputs are JSON scalars. Numeric fields are returned as text. Failed parses have
    computed=None. Unit is a display label only. The caller owns all unit conversions.
    """
    if type(rows) is not list or len(rows) > MAX_ROWS:
        raise ValueError(f"rows 须为列表，单批最多 {MAX_ROWS} 行")
    return [_verify(row, i) for i, row in enumerate(rows, 1)]
