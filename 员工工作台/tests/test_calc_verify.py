"""Offline synthetic tests for the numerical verifier. No model, service or database."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import decimal
import json
from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from calc_verify import verify_rows


def row(expression, claimed=0, tolerance="0", unit="V", label="合成计算"):
    return dict(label=label, expression=expression, claimed=claimed, unit=unit, tolerance=tolerance)


class CheckNumbers(unittest.TestCase):
    def check_one(self, data, status, computed=None):
        result = verify_rows([data])
        self.assertEqual(len(result), 1)
        item = result[0]
        self.assertEqual(set(item), {"label", "expression", "claimed", "unit", "tolerance",
                                     "computed", "status", "message"})
        self.assertEqual(item["status"], status, item)
        self.assertEqual(item["computed"], computed)
        self.assertTrue(item["message"])
        json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return item

    def test_finite_scalars_and_decimal_precision(self):
        for expr, claimed, expected in [
            ("0.1 + 0.2", .3, "0.3"),
            (0.625, "0.625", "0.625"),
            (5, 5, "5"),
            ("9007199254740993 - 9007199254740992", "1", "1"),
            ("1.000000000000000000000000000001 - 1", "1e-30", "1E-30"),
            ("1/3*3", "1", "1"),
            ("1e100 + 1 - 1e100", "0", None),  # the intermediate exceeds the range
            ("1e99 + 1 - 1e99", 1, "1"),
            ("0 / (-9)", "-0.0", "0"),
            (".5E+1 + 2.", "7.", "7"),
            ("1.2e-3 × 1000 ÷ 2", "0.6", "0.6"),
            ("−3.2e−9", "−3.2e−9", "-0.0000000032"),
        ]:
            with self.subTest(expr=expr):
                self.check_one(row(expr,claimed), "pass" if expected is not None else "invalid", expected)

    def test_precedence_and_associativity(self):
        for expr, result in [
            ("-2**2", -4), ("(-2)^2", 4), ("-(2+3)*-2", 10), ("5-2-1", 2),
            ("8/4/2", 1), ("2+3*4", 14), ("(2+3)*4", 20), ("2*3**2+1", 19),
            ("2**-3", .125), ("(1+1)^(-3)", .125), ("1 - -2", 3), ("++2", 2),
            ("3^0", 1), ("0**2", 0), ("(-2)**(-3)", -.125), ("2**24", 16777216),
            ("10^-24", "1E-24"), ("1/2 + 1/3 + 1/6", 1),
        ]:
            with self.subTest(expr=expr):
                self.check_one(row(expr,result), "pass", str(result))

    def test_absolute_boundary_and_sign(self):
        for claimed in ("0.9","1.1"):
            self.check_one(row("1",claimed,".1"), "pass", "1")
            self.check_one(row("1",claimed,".0999999999999999999999"), "mismatch", "1")
        self.check_one(row("0","-1e-100","1e-100"), "pass", "0")
        self.check_one(row("-1.001","-1",".0009"), "mismatch", "-1.001")
        self.check_one(row("4",4,-1), "invalid")
        self.check_one(row("4",4,"-0"), "pass", "4")

    def test_no_round_before_judgment(self):
        rounded = "0." + "3"*50
        self.check_one(row("1/3",rounded,0), "mismatch", rounded)
        self.check_one(row("1/3",rounded,"1e-50"), "pass", rounded)
        half = "(1 + 5e-50)"
        self.check_one(row(half,1,"4.999e-50"), "mismatch", "1")
        self.check_one(row(half,1,"5e-50"), "pass", "1")

    def test_unit_is_only_a_label(self):
        for unit in ("","µA","mA","MHz","°C","Ω","%","m/s²"):
            item = self.check_one(row("1 / 1000",1,0,unit), "mismatch", "0.001")
            self.assertEqual(item["unit"],unit)
        self.check_one(row("1 mA",1,0,"mA"), "invalid")
        self.check_one(row("100",105,"5%","%"), "invalid")

    def test_synthetic_engineering_formula(self):
        expr = "0.5 * 2.2e-6 * (3.3 ** 2) * 1e6"
        self.check_one(row(expr,"11.98","0.001","µJ"),"pass","11.979")
        self.check_one(row(expr,"11.98","0.00099","µJ"),"mismatch","11.979")

    def test_mixed_batch_is_ordered_immutable_and_json_safe(self):
        data = [row("0.1+0.2",.3,label="重复"),row("1/0",label="零除"),
                row("2*3",5,label="重复"),row("1+2",3,label=4)]
        original = deepcopy(data)
        out = verify_rows(data)
        self.assertEqual(data, original)
        self.assertEqual([i["label"] for i in out],["重复","零除","重复","4"])
        self.assertEqual([i["status"] for i in out],["pass","invalid","mismatch","pass"])
        self.assertEqual([i["computed"] for i in out],["0.3",None,"6","3"])
        self.assertEqual(json.loads(json.dumps(out,allow_nan=False)),out)
        self.assertEqual(verify_rows([]), [])

    def test_batch_limit(self):
        self.assertEqual(len(verify_rows([row("1",1)]*128)),128)
        for batch in (None,{},(),1,"rows",[row("1",1)]*129):
            with self.subTest(kind=type(batch)), self.assertRaises(ValueError):
                verify_rows(batch)

    def test_invalid_row_shapes(self):
        for failed in (None,True,42,"x",[],{},dict(row("2"), status="pass")):
            self.check_one(failed,"invalid")
        for k in row("1"):
            with self.subTest(k=k):
                partial=row("1")
                del partial[k]
                self.check_one(partial,"invalid")
                for bad in (None,True,False,{},[],complex(1,1),2**4096):
                    self.check_one(dict(row("1"),**{k:bad}),"invalid")
        self.assertEqual(self.check_one(row("2",float("nan"),".1","µA"),"invalid")["unit"],"µA")

    def test_no_implicit_object_protocols(self):
        class Unexpected:
            def __str__(self):
                raise AssertionError("unexpected object conversion")
            def __float__(self):
                raise AssertionError("unexpected numeric conversion")
        for bad in (Unexpected(),row(Unexpected()),row("1",Unexpected()),row("0",0,Unexpected())):
            self.check_one(bad,"invalid")

    def test_nonfinite_and_bad_literals(self):
        for field in ("expression","claimed","tolerance"):
            for bad in (float("nan"),float("-inf"),float("inf"),"NaN","-Inf","sNaN","Infinity",
                        "1e309","0e99999999999","1e-999","1_000","0x10","2j",".","1..0",
                        "1,000","1e+","1 2","", " ","1 + x", "1/0", "５"):
                with self.subTest(field=field,bad=bad):
                    self.check_one(dict(row("0"), **{field:bad}), "invalid")
        self.check_one(row("0","2-2"),"invalid")
        self.check_one(row("0",0,"2/3"),"invalid")

    def test_unsupported_syntax(self):
        for expr in ("v+1","pi","sqrt(9)","abs(-1)","round(1)","__import__('math')",
                     "(1).__class__", "1.real","obj.attr","(lambda:1)()","2[0]","[1][0]",
                     "{1:2}","'1'", "True", "1<2", "2//1", "2%1", "1<<2", "1|2", "1;2",
                     "2(3)", "(1)(2)", "2××3", "2×*3","2*×3","3!","1 # gap",
                     "1\n+2","1\t+2","1\u0000","1\u202e","1\ud800","()","(+)",
                     "(",")","(1","2+","1+)1(","1*/2","1 /** 1"):
            with self.subTest(expr=expr):
                self.check_one(row(expr),"invalid")

    def test_numerical_limits(self):
        for expr in ("1/0","1/(3-3)","0^0","0**-1","2**25","2^(-25)","2**(3+1)",
                     "2**2**3","2^2^3","2^0.5","2**(1/2)","2**1e9","1^999999999999",
                     "1e100*10","1e-100/2","1.1e100","9e-101","1e100/1e-100",
                     "1/(1e-100/10)","(1+1e-49)^24","7"*51,"0"*65):
            with self.subTest(expr=expr):
                self.check_one(row(expr),"invalid")
        self.check_one(row("1e100","1e100"),"pass","1E+100")
        self.check_one(row("1e-100","1e-100"),"pass","1E-100")
        self.check_one(row("9"*50,"9"*50),"pass","9."+"9"*49+"E+49")

    def test_size_and_nesting_limits(self):
        self.check_one(row("("*16+"2"+")"*16,2),"pass","2")
        self.check_one(row("("*17+"2"+")"*17),"invalid")
        self.check_one(row("-"*17+"2"),"invalid")
        self.check_one(row("1+"+" "*509+"1",2),"pass","2")
        self.check_one(row("1+"+" "*510+"1"),"invalid")
        self.check_one(row("+"+"1+"*63+"1",64),"pass","64")
        self.check_one(row("1+"*64+"1"),"invalid")
        self.check_one(row("1",label="x"*81),"invalid")
        self.check_one(row("1",unit="x"*33),"invalid")
        self.check_one(row("1",label="\udfff"),"invalid")
        self.check_one(row("1",unit="bad\nlabel"),"invalid")

    def test_thread_local_decimal_context_is_not_inherited(self):
        inputs=[row("1/7","0.1429","5e-5"),row("1e-70",1e-70),row("1e70","1e70")]
        expected=verify_rows(inputs)
        def with_precision(digits):
            with decimal.localcontext() as context:
                context.prec=digits
                context.Emax=3
                context.Emin=-3
                context.capitals=0
                context.rounding=decimal.ROUND_DOWN
                context.traps[decimal.Inexact]=True
                context.clear_flags()
                result=verify_rows(inputs)
                self.assertEqual(context.prec,digits)
                self.assertFalse(any(context.flags.values()))
                return result
        with ThreadPoolExecutor(max_workers=3) as pool:
            for actual in pool.map(with_precision,[1,2,3,4,5,28,64,100]):
                self.assertEqual(actual,expected)

    def test_deterministic_integer_oracle(self):
        rng=random.Random(147)
        data=[]
        expected=[]
        for _ in range(100):
            a,b,c=(rng.randint(-30,30) for _ in range(3))
            den=rng.randint(1,100)
            val=rng.randint(-10,10)
            tol=rng.randint(0,3)
            data.append(row(f"({a}*{b}+{c})/{den}",val,tol))
            expected.append("pass" if abs(a*b+c-val*den)<=tol*den else "mismatch")
        self.assertEqual([r["status"] for r in verify_rows(data)],expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
