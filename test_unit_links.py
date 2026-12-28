"""Stock: explicit count ratios are not weights. No live API access."""
from decimal import Decimal as D
from unittest.mock import patch, Mock
import unittest

import farm_bridge
import market_allocation as allocation
import market_pricing as pricing
import shared_rules
from test_shared_rules import DIR, LOCAL, order_functions, frame


def link(a, b, n):
    return {"from": a, "to": b, "amount": n}


def shared(target="개", links=None, grams=None, sales=None):
    return shared_rules.parse(dict(enabled=True, version="count-v2", rules=[{
        "name": "테스트", "unit": target, "grams": grams, "sales": sales or {},
        "links": [link("박스", "개", 150)] if links is None else links,
    }]))


def matcher(text):
    return "테스트", True, None


class UnitLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = order_functions(DIR / "app.py")

    def calculate(self, rules, normal, small=(), allow_pack=True):
        state = self.app["st"].session_state
        state.update(product_total_normal_summary=frame(*[("테스트", *row) for row in normal]),
                     market_summary=frame(*[("테스트", *row) for row in small]))
        return self.app["combined_order_summary"](LOCAL, allow_pack, shared=rules)

    def check_result(self, rules, normal, small, unit, amount):
        data, issues = self.calculate(rules, normal, small)
        self.assertEqual(issues, [])
        self.assertEqual(data.attrs["rulesVersion"], "count-v2")
        detail = data.attrs["unit_total_details"][0]
        self.assertEqual(detail["최종 단위"], unit)
        self.assertEqual(D(detail["등록 수량"]), D(amount))
        self.assertEqual(D(farm_bridge.build_lines([detail])[0]["qty"]), D(amount))
        return detail

    def test_bidirectional_and_combined(self):
        detail = self.check_result(shared(), [("1BOX", 1)], [("1개", 30)], "개", "180")
        self.assertNotIn("g", detail["환산 내역"])
        detail = self.check_result(shared("박스"), [("1개", 30)], [], "박스", "0.2")
        self.assertNotIn("g", detail["환산 내역"])
        self.check_result(shared("박스"), [("1박스", 1)], [("2EA", 15)], "박스", "1.2")
        self.check_result(shared(), [("1개", 7)], [], "개", "7")
        self.check_result(shared("박스"), [("1EA", 149)], [("1개", 1)], "박스", "1")

    def test_count_chain_and_partial_pack(self):
        chain = [link("팩", "개", 10), link("박스", "팩", 15)]
        self.check_result(shared("개", chain), [("1BOX", 1), ("1팩", 2)], [("1개", 3)], "개", "173")
        self.check_result(shared("팩", chain), [("1개", 3)], [], "팩", "0.3")
        _, issues = self.calculate(shared("팩", chain), [("1개", 3)], allow_pack=False)
        self.assertTrue(issues)
        _, issues = self.calculate(shared("개", chain), [("0.05팩", 1)])
        self.assertTrue(issues)

    def test_weight_anchor(self):
        chain = [link("박스", "팩", 9)]
        # The source sale weight may be on either side of a count link.
        for s in [shared("팩", chain, 500), shared("팩", chain, None, {"박스": 4500})]:
            self.check_result(s, [("1BOX", 1), ("500g", 1)], [("1팩", 1)], "팩", "11")
        self.check_result(shared("kg", chain, 1000, {"팩": 500}), [("1BOX", 1)], [("1팩", 1)], "kg", "5")
        self.check_result(shared("개", grams=10, sales={"통": 50}), [("1BOX", 1)], [("1통", 2)], "개", "160")

    def test_weighted_repeating_factors_do_not_lose_a_piece(self):
        s = shared("개", [link("박스", "개", 6)], None, {"박스": 1000})
        self.check_result(s, [("1BOX", 1)], [("500g", 1)], "개", "9")
        expr, sale, errors = shared_rules.merge(LOCAL, s, self.app["read_total_unit_rules"])
        factors = pricing.conversion_factors("테스트", expr, sale, errors)
        _, sizes = allocation.common_sizes(["1BOX", "1kg", "6개"], factors)
        self.assertEqual(len(set(sizes)), 1)

    def test_unsupported_or_blank_spec(self):
        for spec in ["", "-", "1kg", "100g", "1통", "1단", "3팩", "2묶음"]:
            result, errors = self.calculate(shared(), [(spec, 1)], [("1개", 1)])
            self.assertTrue(errors, spec)
            self.assertIsNone(result.attrs["unit_total_results"]["테스트"]["register"])

    def test_bad_rules_rejected(self):
        for links in [
            [link("봉", "통", 2)], [link("개", "개", 1)], [link("박스", "개", 0)],
            [link("박스", "g", 10)], [link("박스", "팩", 3), link("팩", "개", 2), link("박스", "개", 7)],
            [link("박스", "개", 150), link("박스", "개", 150)], [None], [link("박스", "개", 1)] * 6,
        ]:
            with self.assertRaises(ValueError):
                shared(links=links)
        with self.assertRaises(ValueError):
            shared("팩", [link("박스", "팩", 9)], 500, {"박스": 9000})
        with self.assertRaises(ValueError):
            shared(sales={"팩": 500})

    def context(self):
        return shared_rules.merge(LOCAL, shared("박스"), self.app["read_total_unit_rules"])

    def test_market_pricing(self):
        expr, sale, errors = self.context()
        option = dict(label="테스트 1개", category="채소", product="12", id="21", price=0)
        normal = dict(title="테스트 1BOX", product="88", price=150000, issue="")
        def calculate(row):
            return pricing.calculate([row], [normal], {"12": 1000}, {"rules":[]}, matcher,
                                     expression=expr, sale=sale, conversion_errors=errors)[0]
        self.assertEqual(calculate(option)["comparison"], 1000)
        self.assertIsNone(calculate(dict(option, label="테스트 1g"))["comparison"])

    def test_market_allocation(self):
        expr, sale, errors = self.context()
        factors = pricing.conversion_factors("테스트", expr, sale, errors)
        self.assertEqual(allocation.common_sizes(["1BOX", "30개"], factors), ("개", [150, 30]))
        with self.assertRaises(ValueError):
            allocation.common_sizes(["1g", "1개"], factors)
        option = dict(label="테스트 1개", category="채소", product="12", id="21", enabled=True, stock=0)
        cfg = {"products": [dict(name="테스트", allocation=dict(enabled=True, rate=20, cap=300, binding=allocation.binding(option)))]}
        changes = [{"상품명":"테스트 1BOX", "원천상품":"테스트", "증감":5, "기존재고":0}]
        ctx = matcher, expr, sale, errors
        rows, inc, notes = allocation.plan(cfg, {"options":[option]}, [option], changes, {"테스트":5}, ctx)
        self.assertEqual(inc, {("12","21"):150}, notes)
        self.assertEqual(rows[0]["증감"], 4)
        opt = dict(option, stock=30)
        self.assertEqual(allocation.combined_display(cfg, {"테스트":"1박스"}, [opt], ctx), ({"테스트":"1.2박스"}, []))
        self.assertTrue(allocation.combined_display(cfg, {"테스트":"1kg"}, [opt], ctx)[1])

    def test_bridge_header(self):
        response = Mock(status_code=200)
        response.json.return_value = {"enabled": False}
        with patch.object(farm_bridge, "URL", "https://test.invalid"), patch.object(farm_bridge, "TOKEN", "x"*32), \
             patch.object(farm_bridge.requests, "request", return_value=response) as http:
            farm_bridge.api("unit-rules")
            self.assertEqual(http.call_args.kwargs["headers"]["X-Unit-Rules"], "2")
            farm_bridge.api("stock")
            self.assertNotIn("X-Unit-Rules", http.call_args.kwargs["headers"])


if __name__ == "__main__":
    unittest.main()
