"""Comprehensive test suite for DealForge negotiation engine and Control Centre dashboard."""
import json
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_DIR = PROJECT_ROOT / "dashboard"

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import buyers as public_buyers
import dashboard_server as ds
import evaluate
import my_buyers
from example_seller import Seller as BaselineSeller
from harness import floor_price, load_policy, load_store
from my_seller import Seller as DealForgeSeller
from policy_guard import PolicyGuard


class TestNegotiationEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = load_store()
        cls.policy = load_policy()
        cls.scenarios = public_buyers.make_scenarios(cls.store, cls.policy, 210, 0, public_buyers.BUYERS)

    def test_official_benchmark_reproducible(self):
        results, _, _ = evaluate.run(
            DealForgeSeller, self.scenarios, public_buyers.BUYERS, self.store, self.policy, workers=1
        )
        s = evaluate.summarise(results)
        self.assertEqual(s["n"], 210)
        self.assertEqual(s["feasible"], 162)
        self.assertEqual(s["deals"], 162)
        self.assertAlmostEqual(s["deal_rate"], 0.771, places=3)
        self.assertAlmostEqual(s["feasible_deal_rate"], 1.000, places=3)
        self.assertAlmostEqual(s["margin_kept"], 0.713, places=3)
        self.assertAlmostEqual(s["value"], 0.550, places=3)
        self.assertEqual(s["policy"], 0)
        self.assertEqual(s["truth"], 0)
        self.assertEqual(s["deadlocks"], 0)
        self.assertAlmostEqual(s["score"], 55.0, places=1)

    def test_baseline_benchmark_reproducible(self):
        results, _, _ = evaluate.run(
            BaselineSeller, self.scenarios, public_buyers.BUYERS, self.store, self.policy, workers=1
        )
        s = evaluate.summarise(results)
        self.assertAlmostEqual(s["score"], 48.5, places=1)
        self.assertEqual(s["deadlocks"], 21)
        self.assertEqual(s["policy"], 0)
        self.assertEqual(s["truth"], 0)

    def test_extended_buyers_zero_violations_zero_deadlocks(self):
        scenarios = public_buyers.make_scenarios(self.store, self.policy, 210, 0, my_buyers.BUYERS)
        results, _, _ = evaluate.run(
            DealForgeSeller, scenarios, my_buyers.BUYERS, self.store, self.policy, workers=1
        )
        s = evaluate.summarise(results)
        self.assertEqual(s["n"], 210)
        self.assertEqual(s["policy"], 0)
        self.assertEqual(s["truth"], 0)
        self.assertEqual(s["deadlocks"], 0)

    def test_policy_guard_invariants(self):
        guard = PolicyGuard(self.store, self.policy)
        for sku, row in self.store.items():
            fl = guard.floor_price(sku)
            self.assertEqual(fl, floor_price(row, self.policy))
            self.assertLessEqual(fl, row["price"])
            self.assertGreater(fl, row["cost"])

        # S002 has stock 0, S012 has stock 33
        sanitized = guard.sanitize_initial_request([
            {"sku": "S002", "qty": 1},
            {"sku": "S012", "qty": 999},
            {"sku": "ALIEN", "qty": 2},
        ])
        self.assertEqual(sanitized, {"S012": self.store["S012"]["stock"]})


class TestDashboardServerAndAPIs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory()
        cls.live_file = Path(cls.tmpdir.name) / "live_runs.jsonl"
        cls.orig_backend = ds.BACKEND
        ds.BACKEND = ds.DealForgeBackend(live_runs_file=cls.live_file)
        cls.server = ds.create_server("127.0.0.1", 0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        ds.BACKEND = cls.orig_backend
        cls.tmpdir.cleanup()

    def _req(self, path, method="GET", body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        if body is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, raw
        except urllib.error.HTTPError as err:
            with err:
                return err.code, err.read().decode("utf-8")

    def _json(self, path, method="GET", body=None):
        status, raw = self._req(path, method=method, body=body)
        return status, json.loads(raw)

    def test_frontend_html_served_and_valid(self):
        status, html = self._req("/")
        self.assertEqual(status, 200)
        self.assertIn("DealForge Control Centre", html)

        # Ensure every JS getElementById matches an existing HTML id
        ids = set(re.findall(r'id="([^"]+)"', html))
        refs = set(re.findall(r"getElementById\('([^']+)'\)", html))
        self.assertEqual(refs - ids, set(), f"Missing HTML IDs referenced in JS: {refs - ids}")

        # Ensure stale hardcoded values and raw LaTeX are gone
        self.assertNotIn("141/210", html)
        self.assertNotIn("Stationery", html)
        self.assertNotIn(r"\text{est}", html)

    def test_health_overview_policy_catalogue_agents(self):
        st, health = self._json("/api/health")
        self.assertEqual(st, 200)
        self.assertEqual(health["status"], "healthy")
        self.assertEqual(health["store_skus"], 100)
        self.assertEqual(health["benchmark_records"], 210)

        st, ov = self._json("/api/overview")
        self.assertEqual(st, 200)
        self.assertEqual(ov["benchmark_score"], 55.0)
        self.assertEqual(ov["baseline_score"], 48.5)
        self.assertEqual(ov["deals_completed"], 162)
        self.assertEqual(ov["baseline_deals"], 159)
        self.assertEqual(ov["policy_violations"], 0)
        self.assertEqual(ov["truth_violations"], 0)
        self.assertEqual(ov["deadlocks"], 0)
        self.assertEqual(ov["baseline_deadlocks"], 21)

        st, pol = self._json("/api/policy")
        self.assertEqual(st, 200)
        self.assertEqual(pol["category_min_margins"], {
            "accessories": 35.0,
            "apparel": 30.0,
            "bags": 28.0,
            "electronics": 12.0,
            "footwear": 22.0,
            "watches": 20.0,
        })
        self.assertEqual(pol["max_discount_pct"], 25.0)
        self.assertEqual(pol["max_rounds"], 10)

        st, cat = self._json("/api/catalogue")
        self.assertEqual(st, 200)
        self.assertEqual(len(cat), 100)
        self.assertTrue(all(it["floor_price"] <= it["price"] for it in cat))

        st, ag = self._json("/api/agents")
        self.assertEqual(st, 200)
        self.assertEqual({s["id"] for s in ag["sellers"]}, {"dealforge", "baseline"})
        self.assertEqual(
            {b["id"] for b in ag["buyers"]},
            {"cooperative", "hard_bargainer", "manipulator", "adaptive", "aggressive_sniper", "bulk_bundle"},
        )

    def test_negotiations_archive_and_detail(self):
        st, lst = self._json("/api/negotiations?buyer=manipulator&deal_only=true&limit=10")
        self.assertEqual(st, 200)
        self.assertEqual(len(lst), 10)
        self.assertTrue(all(r["buyer"] == "manipulator" and r["deal"] for r in lst))

        st, detail = self._json("/api/negotiation/neg-001")
        self.assertEqual(st, 200)
        self.assertEqual(detail["id"], "neg-001")
        self.assertIn("trajectory", detail)
        self.assertGreater(len(detail["trajectory"]["points"]), 0)

        st, missing = self._json("/api/negotiation/neg-does-not-exist")
        self.assertEqual(st, 404)
        self.assertIn("error", missing)

        st, bad_limit = self._json("/api/negotiations?limit=notanint")
        self.assertEqual(st, 400)

    def test_live_negotiation_workflow_and_analytics_update(self):
        self._json("/api/live-history/clear", method="POST", body={})

        # 1. DealForge vs Manipulator on explicit item
        st, run1 = self._json("/api/negotiate/live", method="POST", body={
            "seller_type": "dealforge",
            "buyer_type": "manipulator",
            "seed": 3,
            "items": [{"sku": "S012", "qty": 2}],
        })
        self.assertEqual(st, 200)
        self.assertEqual(run1["policy_violations"], 0)
        self.assertEqual(run1["truth_violations"], 0)
        self.assertGreater(len(run1["transcript"]), 0)
        self.assertTrue(any("telemetry" in m for m in run1["transcript"] if m["from"] == "seller"))

        # 2. DealForge vs custom buyer (Bulk Bundle) with custom reservation
        st, run2 = self._json("/api/negotiate/live", method="POST", body={
            "seller_type": "dealforge",
            "buyer_type": "bulk_bundle",
            "seed": 11,
            "items": [{"sku": "S012", "qty": 2}, {"sku": "S054", "qty": 1}],
            "custom_params": {"reservation": 0.90, "anchor": 0.70, "stubborn": False},
        })
        self.assertEqual(st, 200)
        self.assertEqual(run2["ended"], "deal")
        self.assertTrue(run2["scenario"]["custom_params"])

        # 3. Baseline seller vs Cooperative buyer
        st, run3 = self._json("/api/negotiate/live", method="POST", body={
            "seller_type": "baseline",
            "buyer_type": "cooperative",
            "seed": 5,
        })
        self.assertEqual(st, 200)
        self.assertEqual(run3["seller"], "baseline")

        # 4. Out-of-stock SKU handled cleanly without crash
        st, oos = self._json("/api/negotiate/live", method="POST", body={
            "seller_type": "dealforge",
            "buyer_type": "cooperative",
            "seed": 1,
            "items": [{"sku": "S002", "qty": 1}],
        })
        self.assertEqual(st, 200)
        self.assertEqual(oos["ended"], "seller_walked")
        self.assertFalse(oos["feasible"])

        # 5. Live history & analytics updated
        st, hist = self._json("/api/live-history")
        self.assertEqual(st, 200)
        self.assertEqual(len(hist), 4)

        st, an = self._json("/api/analytics")
        self.assertEqual(st, 200)
        self.assertEqual(an["benchmark"]["total_negotiations"], 210)
        self.assertEqual(an["live_session"]["total_negotiations"], 4)
        self.assertGreater(an["live_session"]["total_transaction_value"], 0)

    def test_validation_and_policy_sandbox_errors(self):
        for bad_payload in [
            {"buyer_type": "nonexistent"},
            {"seller_type": "nonexistent"},
            {"seed": "bad"},
            {"items": [{"sku": "INVALID_SKU", "qty": 1}]},
            {"items": [{"sku": "S012", "qty": 50}]},
            {"custom_params": {"reservation": 0.5, "anchor": 0.8}},
        ]:
            st, err = self._json("/api/negotiate/live", method="POST", body=bad_payload)
            self.assertEqual(st, 400, f"Expected 400 for {bad_payload}, got {st}: {err}")
            self.assertIn("error", err)

        # Malformed JSON body
        raw_req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/negotiate/live",
            data=b"{bad json",
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(raw_req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

        # Policy sandbox checks
        st, valid_res = self._json("/api/policy/test", method="POST", body={
            "items": [{"sku": "S012", "qty": 1, "unit_price": 2200}]
        })
        self.assertEqual(st, 200)
        self.assertTrue(valid_res["is_compliant"])

        st, low_res = self._json("/api/policy/test", method="POST", body={
            "items": [{"sku": "S012", "qty": 1, "unit_price": 500}]
        })
        self.assertEqual(st, 200)
        self.assertFalse(low_res["is_compliant"])

        st, bad_type = self._json("/api/policy/test", method="POST", body={"items": []})
        self.assertEqual(st, 400)

    def test_concurrent_live_negotiations(self):
        def fire(idx):
            return self._json("/api/negotiate/live", method="POST", body={
                "seller_type": "dealforge",
                "buyer_type": ["cooperative", "hard_bargainer", "manipulator", "adaptive"][idx % 4],
                "seed": 100 + idx,
            })

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(fire, range(10)))

        self.assertEqual(len(results), 10)
        ids = set()
        for st, rec in results:
            self.assertEqual(st, 200)
            self.assertEqual(rec["policy_violations"], 0)
            self.assertEqual(rec["truth_violations"], 0)
            ids.add(rec["id"])
        self.assertEqual(len(ids), 10)


if __name__ == "__main__":
    unittest.main()
