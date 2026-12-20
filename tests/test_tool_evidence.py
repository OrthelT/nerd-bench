import ast
from pathlib import Path
import unittest
from zipfile import ZipFile

from nerd_bench.recordings import tool_evidence
from nerd_bench.scorer import compact_tools


def evidence(name, /, **args):
    return tool_evidence({"tool": name, "arguments": args, "status": "completed"})


class EvidenceTest(unittest.TestCase):
    def test_different_queries_remain_distinct(self):
        calls = [
            evidence("get_market_item", type_name="Tritanium"),
            evidence("get_market_item", type_name="Isogen"),
            evidence("get_low_stock_items", max_days=2, min_daily_volume=1),
            evidence("get_low_stock_items", max_days=3, min_daily_volume=1),
            evidence("search_market_items", query="Rocket", descending=False),
        ]
        lines = compact_tools(calls + calls[:1]).splitlines()
        self.assertEqual(len(lines), len(calls))
        self.assertTrue(lines[0].startswith("2 × "))
        self.assertIn("Tritanium", lines[0])
        self.assertIn("Isogen", lines[1])

    def test_price_items_keeps_identifiers_and_quantities_only(self):
        batch = [{"type_name": "Isogen", "quantity": 2}, {"type_id": 34, "quantity": 10}]
        call = evidence(
            "price_items", items=[dict(item, token="private") for item in batch], password="private"
        )
        self.assertEqual(call["arguments"], {"items": batch})

    def test_all_frozen_tool_parameters_are_supported(self):
        # Read the bundled signatures without installing or running wcapi.
        tools = set()
        with ZipFile(Path(__file__).resolve().parents[1] / "wcapi.zip") as archive:
            for module in ("market", "doctrines", "freshness"):
                source = archive.read(f"wcapi/src/wcapi/mcp/tools/{module}.py")
                for fn in ast.walk(ast.parse(source)):
                    if not isinstance(fn, ast.AsyncFunctionDef) or fn.name.startswith("_"):
                        continue
                    tools.add(fn.name)
                    args = {a.arg: 1 for a in fn.args.args + fn.args.kwonlyargs}
                    if "items" in args:
                        args["items"] = [{"type_id": 34}]
                    with self.subTest(tool=fn.name):
                        self.assertEqual(evidence(fn.name, **args)["arguments"], args)
        self.assertEqual(len(tools), 16)
