"""Offline tests for purchase rule sync, combined aggregation and registration."""
import ast
import os
import re
import tempfile
import unittest
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP, localcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pandas as pd

import farm_bridge
import market
import market_allocation
import market_pricing
import shared_rules


DIR = Path(__file__).resolve().parent
LOCAL = (DIR / "initial_unit_rules.txt").read_text(encoding="utf-8-sig")
PAYLOAD = {
    "enabled": True, "version": "v1",
    "rules": [
        {"name": "통로메인", "unit": "박스", "grams": 2000, "sales": {"통": 200}},
        {"name": "방울토마토", "unit": "팩", "grams": 500, "sales": {}},
        {"name": "양송이", "unit": "팩", "grams": 500, "sales": {}},
        {"name": "청피망", "unit": "봉", "grams": 500, "sales": {"통": 100}},
        {"name": "아보카도", "unit": "개", "grams": None, "sales": {}},
        {"name": "엔다이브", "unit": "kg", "grams": 1000, "sales": {"통": 100}},
        {"name": "흙당근", "unit": "kg", "grams": 1000, "sales": {"개": 100}},
    ],
}
SHARED = shared_rules.parse(PAYLOAD)


def order_functions(path):
    """Exercise the app's actual calculation functions without launching the UI."""
    names = {
        "norm_type", "display_type", "rule_weight_g", "decimal_text", "read_total_unit_rules",
        "normalize_text", "summary_to_items", "parse_total_spec", "display_total_number",
        "calculate_unit_totals", "combined_order_summary", "extract_variant", "extract_total_variant",
        "_market_context", "load_rules_text",
    }
    constants = {"TOTAL_UNITS", "SALE_RULE_PREFIX", "UNIT_PATTERNS", "UNIT_RE"}
    body = [node for node in ast.parse(path.read_text(encoding="utf-8")).body if
            (isinstance(node, ast.FunctionDef) and node.name in names) or
            (isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in constants)]
    ns = dict(globals(), __file__=str(path), st=SimpleNamespace(session_state={}))
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), 'exec'), ns)
    return ns


def frame(*rows):
    return pd.DataFrame(rows, columns=["제품명", "구분", "수량"])


class Orders(unittest.TestCase):
    def setUp(self):
        self.app = order_functions(DIR / "app.py")
        self.state = self.app["st"].session_state
        self.read = self.app["read_total_unit_rules"]

    def test_combined_order_totals_and_unchanged_original(self):
        normal = frame(("통로메인", "1kg", 2), ("통로메인", "500g", 1), ("양송이", "2kg", 1),
                       ("방울토마토", "4.5kg", 1), ("아보카도", "1개", 7),
                       ("엔다이브", "500g", 1), ("흙당근", "1kg", 1), ("케일", "600g", 1))
        small = frame(("통로메인", "1통", 3), ("엔다이브", "1통", 2),
                      ("청피망", "1통", 5), ("흙당근", "1개", 3), ("깻잎", "1봉", 3))
        self.state.update(product_total_normal_summary=normal, market_summary=small)
        result, errors = self.app["combined_order_summary"](LOCAL, True, shared=SHARED)
        original, original_errors = self.app["combined_order_summary"](LOCAL, True)
        self.assertFalse(errors or original_errors)
        self.assertEqual(result.attrs["unit_total_results"], original.attrs["unit_total_results"])
        self.assertEqual(result.attrs["rulesVersion"], "v1")
        self.assertNotIn("rulesVersion", original.attrs)
        lines = farm_bridge.build_lines(result.attrs["unit_total_details"])
        self.assertEqual({r["name"]: (r["unit"], Decimal(r["qty"])) for r in lines}, {
            "통로메인": ("박스", Decimal("1.55")), "방울토마토": ("팩", 9), "양송이": ("팩", 4),
            "아보카도": ("개", 7), "청피망": ("봉", 1), "케일": ("박스", Decimal("0.3")),
            "엔다이브": ("kg", Decimal("0.7")), "흙당근": ("kg", Decimal("1.3")),
            "깻잎": ("kg", Decimal("0.3")),
        })
        self.assertEqual(normal.iloc[0]["구분"], "1kg")
        self.assertEqual(small.iloc[0]["구분"], "1통")

    def test_explicit_box_aliases(self):
        for raw, wanted in (("1BOX", "1박스"), ("2 pack", "2팩"), ("3EA", "3개"), ("0.5Box", "0.5박스")):
            self.assertEqual(self.app["extract_total_variant"]("제품 "+raw+" (2kg)"), wanted)
            self.assertEqual(market.option_fields("상품 골라담기 제품 "+raw)[2], wanted)
            self.assertEqual(market.spec_amount("제품 "+raw), self.app["parse_total_spec"](raw))
            self.assertEqual(market.spec_amount(raw), self.app["parse_total_spec"](raw))
            self.assertEqual(market.spec_amount("상품 골라담기 : 01. 제품 "+raw), self.app["parse_total_spec"](raw))
        self.state["excel_summary_df"] = frame(("통로메인", "1BOX", 1))
        self.state["market_summary"] = frame(("통로메인", "1통", 3))
        result, errors = self.app["combined_order_summary"](LOCAL, True, shared=SHARED)
        self.assertFalse(errors)
        self.assertEqual(result.attrs["unit_total_results"]["통로메인"]["display"], "1.3")

    def test_bad_orders_block_registration(self):
        for order in (("아보카도", "500g", 1), ("아보카도", "1BOX", 1),
                      ("양송이", "250g", 1), ("통로메인", "1봉", 1)):
            self.state["excel_summary_df"] = frame(order)
            result, errors = self.app["combined_order_summary"](LOCAL, False, shared=SHARED)
            self.assertTrue(errors)
            self.assertIsNone(result.attrs["unit_total_results"][order[0]]["register"])
        self.state["market_order_issues"] = pd.DataFrame([{"상품명": "미등록품목"}])
        _, errors = self.app["combined_order_summary"](LOCAL, True, shared=SHARED)
        self.assertIn("미등록품목", errors[-1])

    def test_overlay_only_and_removed_sales(self):
        old = LOCAL.replace("통,통로메인,200", "통,통로메인,300") + "# sale_unit: 개,통로메인,150\n"
        self.assertEqual(shared_rules.differences(LOCAL, SHARED, self.read), [])
        self.assertEqual(shared_rules.differences(old, SHARED, self.read), ["통로메인"])
        expr, sales, errors = shared_rules.merge(old, SHARED, self.read)
        self.assertFalse(errors)
        self.assertEqual(sales["통로메인"], {"통": 200})
        self.assertEqual(expr["케일"], {"박스": 2000})
        self.assertEqual(sales["깻잎"], {"봉": 100})
        self.assertEqual(self.read(old), shared_rules.merge(old, shared_rules.Snapshot(), self.read))

    def test_new_install_and_local_priority_for_pricing_and_allocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "rules.txt"
            self.app["RULES_FILE"] = str(file)
            self.assertEqual(self.app["load_rules_text"](), LOCAL)
            saved = "박스,통로메인,5\n# sale_unit: 통,통로메인,250\n"
            file.write_text(saved, encoding="utf8")
            self.assertEqual(self.app["load_rules_text"](), saved)
            self.app.update(_unit_snapshot=lambda: SHARED, build_mapping_matcher=lambda _: None,
                            load_mapping_rules=lambda: [])
            ctx = self.app["_market_context"]()
            self.assertIn("shared_version: v1", ctx["load_rules_text"]())
            _, expr, sales, errors = market_allocation.context(ctx)
            factors = market_pricing.conversion_factors("통로메인", expr, sales, errors)
            self.assertEqual(factors, {"박스": 2000, "통": 200})
            self.assertEqual(market_allocation.common_sizes(["1BOX", "1통"], factors), ("g", [2000, 200]))
            self.assertEqual(file.read_text(encoding="utf8"), saved)


class Sync(unittest.TestCase):
    def test_cache_recovery_and_rollback(self):
        b = SimpleNamespace(ENABLED=True, URL="https://example.test", api=Mock(return_value=PAYLOAD))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"SHARED_RULES_ENABLED":"1"}):
            b.api.side_effect = RuntimeError("offline")
            self.assertFalse(shared_rules.fetch(b, tmp).enabled)
            b.api.side_effect = None
            live = shared_rules.fetch(b, tmp)
            self.assertEqual(live, SHARED)
            b.api.assert_called_with("unit-rules")
            self.assertEqual(len(list(Path(tmp).iterdir())), 1)
            for error in (RuntimeError("offline"), ValueError("unavailable")):
                b.api.side_effect = error
                saved = shared_rules.fetch(b, tmp)
                self.assertTrue(saved.stale)
                self.assertEqual(saved.items, live.items)
            b.api.side_effect = None
            b.api.return_value = dict(PAYLOAD, version="new", rules=[{}, {}])
            self.assertEqual(shared_rules.fetch(b, tmp).version, "v1")
            b.URL = "https://other.example.test"
            self.assertFalse(shared_rules.fetch(b, tmp).enabled)
            b.URL = "https://example.test"
            with patch.dict(os.environ, {"SHARED_RULES_ENABLED": "0"}):
                b.api.reset_mock()
                self.assertFalse(shared_rules.fetch(b, tmp).enabled)
                b.api.assert_not_called()
            b.api.return_value = {"enabled": False}
            self.assertFalse(shared_rules.fetch(b, tmp).enabled)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_no_partial_or_conflicting_cache(self):
        valid = PAYLOAD["rules"][0]
        for altered in (dict(grams="NaN"), dict(grams=-1), dict(grams=None),
                        dict(sales={"박스": 100}), dict(unit="unknown"), dict(name=""), dict(sales={"통": -1})):
            with self.assertRaises(ValueError):
                shared_rules.parse(dict(PAYLOAD, rules=[dict(valid, **altered)]))
        with self.assertRaises(ValueError):
            shared_rules.parse(dict(PAYLOAD, rules=[valid, valid]))

    def test_registration_version_and_stale_guard(self):
        ui = Mock()
        ui.session_state = {"farm_file_id": "local-source"}
        ui.columns.return_value = [MagicMock(), MagicMock()]
        ui.columns.return_value[0].button.side_effect = [False, True, False, True]
        data = dict(active=True, date="2026-12-29", version=7, rows=[{"alias": "통로메인"}], blockers=[])
        summary = frame()
        summary.attrs.update(unit_total_details=[{"상품명":"통로메인", "최종 단위":"박스", "등록 수량":"1.55"}],
                             rulesVersion="v1", rulesStale=True)
        with patch.object(farm_bridge, "api", return_value=data) as api, patch.object(farm_bridge, "transmit") as send:
            register = lambda: farm_bridge.registration(ui, summary, "1차", False)
            register()
            api.assert_not_called()
            summary.attrs["rulesStale"] = False
            register()
            summary.attrs["rulesVersion"] = "v2"
            register()
            send.assert_not_called()
            register()
            register()
            posted = send.call_args.args[1]
            self.assertEqual(posted["rulesVersion"], "v2")
            self.assertEqual(posted["lines"][0], {"name":"통로메인","unit":"박스","qty":"1.55000000"})
            self.assertEqual(posted["w"], 0)


if __name__ == "__main__":
    unittest.main()
