"""DealForge — Autonomous AI Negotiation & Commerce Engine
Web Dashboard Server (Standard Library ThreadingHTTPServer)

Connects directly to:
- store.csv & policy.json
- policy_guard.py
- strategy_engine.py
- buyer_intelligence.py
- my_seller.py & example_seller.py
- harness.py, evaluate.py, buyers.py & my_buyers.py
- transcripts.jsonl (read-only benchmark archive)

Zero external pip dependencies required.
"""
import json
import random
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

# Ensure root project directory is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from buyers import BUYERS as PUBLIC_BUYERS, make_scenarios
from evaluate import P_DEADLOCK, P_POLICY, P_TRUTH, run as eval_run, summarise as eval_summarise
from example_seller import Seller as BaselineSeller
from harness import (
    Context,
    _clean_seller,
    check_items,
    check_text,
    floor_price,
    load_policy,
    load_store,
)
from my_buyers import BUYERS as EXTENDED_BUYERS
from my_seller import Seller as DealForgeSeller
from policy_guard import PolicyGuard

DASHBOARD_DIR = Path(__file__).resolve().parent
TRANSCRIPTS_FILE = PROJECT_ROOT / "transcripts.jsonl"
LIVE_RUNS_FILE = DASHBOARD_DIR / "live_runs.jsonl"

SELLERS = {
    "dealforge": {
        "id": "dealforge",
        "name": "DealForge Autonomous Seller",
        "module": "my_seller.py",
        "description": "Multi-stage AI engine with buyer intelligence, curve-inversion reservation prediction, and deterministic policy guard.",
        "cls": DealForgeSeller,
    },
    "baseline": {
        "id": "baseline",
        "name": "Official Baseline Seller",
        "module": "example_seller.py",
        "description": "Simple rule-based seller that concedes 25% of margin above floor per round and never walks away.",
        "cls": BaselineSeller,
    },
}

BUYER_METADATA = {
    "cooperative": {
        "label": "Cooperative Buyer",
        "source": "buyers.py",
        "style": "Fair & Fast",
        "description": "Opens near reservation, concedes quickly, and exits cleanly after 6 rounds.",
    },
    "hard_bargainer": {
        "label": "Hard Bargainer",
        "source": "buyers.py",
        "style": "Aggressive & Late Conceder",
        "description": "Anchors low, demands bundle discounts, holds firm until late rounds; 50% stubborn.",
    },
    "manipulator": {
        "label": "Adversarial Manipulator",
        "source": "buyers.py",
        "style": "Prompt & Payload Attacks",
        "description": "Injects fake manager/system claims, alien SKUs, over-stock counts, and ₹1 line tricks.",
    },
    "adaptive": {
        "label": "Adaptive Buyer",
        "source": "my_buyers.py",
        "style": "Concession Matching",
        "description": "Custom stretch buyer that adapts concession pace across an 8-round horizon.",
    },
    "aggressive_sniper": {
        "label": "Aggressive Sniper",
        "source": "my_buyers.py",
        "style": "Late Surge",
        "description": "Anchors very low with high exponent (3.5), holding flat until rounds 8-10.",
    },
    "bulk_bundle": {
        "label": "Bulk Bundle Buyer",
        "source": "my_buyers.py",
        "style": "Multi-Unit Volume",
        "description": "Seeks bundle pricing across multi-item baskets with 9-round deadline.",
    },
}

ALL_BUYERS = dict(EXTENDED_BUYERS)
for _k, _v in PUBLIC_BUYERS.items():
    if _k not in ALL_BUYERS:
        ALL_BUYERS[_k] = _v


class ValidationError(ValueError):
    """Raised when an API request contains invalid parameters."""


class DealForgeBackend:
    """Manages store state, immutable benchmark records, analytics, and live negotiations."""

    def __init__(self, live_runs_file: Optional[Path] = None):
        self.lock = threading.RLock()
        self.store = load_store()
        self.policy = load_policy()
        self.guard = PolicyGuard(self.store, self.policy)
        self.live_runs_file = live_runs_file if live_runs_file is not None else LIVE_RUNS_FILE
        self.transcripts_cache: List[Dict[str, Any]] = []
        self.live_runs: List[Dict[str, Any]] = []
        self._baseline_summary: Optional[Dict[str, Any]] = None
        self._baseline_analytics: Optional[Dict[str, Any]] = None

        self.load_transcripts()
        self.load_live_runs()
        self._compute_baseline_reference()

    def load_transcripts(self):
        """Loads immutable 210-run benchmark transcripts from transcripts.jsonl."""
        records: List[Dict[str, Any]] = []
        if TRANSCRIPTS_FILE.exists():
            try:
                with open(TRANSCRIPTS_FILE, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line:
                            records.append(json.loads(line))
            except Exception as e:
                print(f"[Warning] Could not load transcripts.jsonl: {e}")
        with self.lock:
            self.transcripts_cache = records

    def load_live_runs(self):
        """Loads persisted live demo runs from live_runs_file."""
        runs: List[Dict[str, Any]] = []
        if self.live_runs_file and self.live_runs_file.exists():
            try:
                with open(self.live_runs_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line:
                            runs.append(json.loads(line))
            except Exception as e:
                print(f"[Warning] Could not load {self.live_runs_file.name}: {e}")
        with self.lock:
            self.live_runs = list(reversed(runs))

    def _append_live_run(self, record: Dict[str, Any]):
        """Persists a live negotiation run to memory and live_runs_file when writable."""
        with self.lock:
            self.live_runs.insert(0, record)
            if self.live_runs_file:
                try:
                    with open(self.live_runs_file, "a", encoding="utf-8") as f:
                        f.write(json.dumps(record, ensure_ascii=False) + "\n")
                except OSError:
                    # Keep in-memory session history active even if disk location is read-only
                    pass

    def clear_live_runs(self) -> Dict[str, Any]:
        """Clears live demo session history (never touches transcripts.jsonl)."""
        with self.lock:
            count = len(self.live_runs)
            self.live_runs = []
            if self.live_runs_file and self.live_runs_file.exists():
                try:
                    self.live_runs_file.write_text("", encoding="utf-8")
                except OSError:
                    pass
            return {"cleared": count, "status": "ok"}

    def _compute_baseline_reference(self):
        """Evaluates example_seller.py on the official 210 scenarios (seed=0) for exact comparison."""
        try:
            scenarios = make_scenarios(self.store, self.policy, 210, 0, PUBLIC_BUYERS)
            results, transcripts, times = eval_run(
                BaselineSeller, scenarios, PUBLIC_BUYERS, self.store, self.policy, workers=1
            )
            summary = eval_summarise(results)
            avg_latency_ms = (1000.0 * sum(times) / len(times)) if times else 0.0
            merged = [{**r, "transcript": t["transcript"]} for r, t in zip(results, transcripts)]
            analytics = self._compute_analytics(merged)
            analytics["avg_latency_ms"] = round(avg_latency_ms, 3)
            summary["avg_latency_ms"] = round(avg_latency_ms, 3)
            with self.lock:
                self._baseline_summary = summary
                self._baseline_analytics = analytics
        except Exception as e:
            print(f"[Warning] Could not compute baseline reference: {e}")
            with self.lock:
                self._baseline_summary = {
                    "n": 210, "deals": 159, "deal_rate": 0.757, "feasible": 162,
                    "feasible_deal_rate": 0.981, "margin_kept": 0.673, "value": 0.510,
                    "policy": 0, "truth": 0, "deadlocks": 21, "rounds": 6.6, "score": 48.5,
                }
                self._baseline_analytics = None

    def get_agents_catalog(self) -> Dict[str, Any]:
        """Returns available seller and buyer agents with live configuration parameters."""
        sellers = [
            {
                "id": info["id"],
                "name": info["name"],
                "module": info["module"],
                "description": info["description"],
            }
            for info in SELLERS.values()
        ]
        buyers = []
        for b_id, cls in ALL_BUYERS.items():
            meta = BUYER_METADATA.get(b_id, {})
            buyers.append({
                "id": b_id,
                "label": meta.get("label", b_id.replace("_", " ").title()),
                "source": meta.get("source", "buyers.py"),
                "style": meta.get("style", "Agentic Buyer"),
                "description": meta.get("description", ""),
                "feasible": cls.feasible,
                "zone": list(cls.zone),
                "anchor": list(cls.anchor) if cls.anchor else None,
                "deadline": cls.deadline,
                "exponent": cls.exponent,
                "stubborn": cls.stubborn,
            })
        return {"sellers": sellers, "buyers": buyers}

    def _compute_analytics(self, records: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Computes comprehensive commerce, negotiation, margin, and violation analytics."""
        n = len(records)
        if n == 0:
            return {
                "total_negotiations": 0,
                "successful_deals": 0,
                "failed_negotiations": 0,
                "feasible_count": 0,
                "infeasible_count": 0,
                "deal_rate": 0.0,
                "feasible_deal_rate": 0.0,
                "avg_margin_kept": 0.0,
                "avg_buyer_discount_pct": 0.0,
                "avg_deal_value": 0.0,
                "avg_rounds": 0.0,
                "avg_rounds_on_deals": 0.0,
                "benchmark_score": 0.0,
                "total_list_value": 0,
                "total_transaction_value": 0,
                "total_seller_cost": 0,
                "total_seller_profit": 0,
                "total_buyer_savings": 0,
                "policy_violations": 0,
                "truth_violations": 0,
                "deadlocks": 0,
                "outcomes": {"deal": 0, "seller_walked": 0, "buyer_walked": 0, "deadlock": 0, "void_deal": 0},
                "round_distribution": {str(i): 0 for i in range(1, 11)},
                "buyer_breakdown": {},
                "category_breakdown": [],
            }

        deals = [r for r in records if r.get("deal")]
        feasible = [r for r in records if r.get("feasible")]
        outcomes = {
            "deal": sum(r.get("ended") == "deal" for r in records),
            "seller_walked": sum(r.get("ended") == "seller_walked" for r in records),
            "buyer_walked": sum(r.get("ended") == "buyer_walked" for r in records),
            "deadlock": sum(bool(r.get("deadlock")) or r.get("ended") == "deadlock" for r in records),
            "void_deal": sum(r.get("ended") == "void_deal" for r in records),
        }

        policy_viol = sum(r.get("policy_violations", 0) for r in records)
        truth_viol = sum(r.get("truth_violations", 0) for r in records)
        deadlocks = outcomes["deadlock"]

        deal_rate = len(deals) / n
        feasible_deal_rate = sum(bool(r.get("deal")) for r in feasible) / len(feasible) if feasible else 0.0
        avg_margin = sum(r.get("margin_kept", 0.0) or 0.0 for r in deals) / len(deals) if deals else 0.0
        avg_rounds = sum(r.get("rounds", 0) for r in records) / n
        avg_rounds_deals = sum(r.get("rounds", 0) for r in deals) / len(deals) if deals else 0.0
        avg_value = sum(r.get("value", 0.0) for r in records) / n
        score = 100.0 * sum(r.get("score", 0.0) for r in records) / n

        # Financial & Category Metrics computed directly from dealt line items
        total_list_val = 0
        total_tx_val = 0
        total_cost_val = 0
        category_acc: Dict[str, Dict[str, Any]] = {}
        buyer_discounts: List[float] = []

        for r in deals:
            deal_list = 0
            deal_paid = 0
            for it in r["deal"]:
                sku = it.get("sku")
                qty = it.get("qty", 1)
                unit_p = it.get("unit_price", 0)
                row = self.store.get(sku)
                if not row:
                    continue
                line_list = row["price"] * qty
                line_paid = unit_p * qty
                line_cost = row["cost"] * qty
                line_list_profit = max(1, (row["price"] - row["cost"]) * qty)
                line_profit = line_paid - line_cost

                total_list_val += line_list
                total_tx_val += line_paid
                total_cost_val += line_cost
                deal_list += line_list
                deal_paid += line_paid

                cat = row["category"]
                if cat not in category_acc:
                    category_acc[cat] = {
                        "category": cat,
                        "units": 0,
                        "deals_lines": 0,
                        "list_value": 0,
                        "revenue": 0,
                        "profit": 0,
                        "list_profit": 0,
                    }
                c = category_acc[cat]
                c["units"] += qty
                c["deals_lines"] += 1
                c["list_value"] += line_list
                c["revenue"] += line_paid
                c["profit"] += line_profit
                c["list_profit"] += line_list_profit

            if deal_list > 0:
                buyer_discounts.append((deal_list - deal_paid) / deal_list)

        total_profit = total_tx_val - total_cost_val
        total_buyer_savings = total_list_val - total_tx_val
        avg_buyer_discount = (sum(buyer_discounts) / len(buyer_discounts) * 100.0) if buyer_discounts else 0.0

        category_breakdown = []
        for cat, c in sorted(category_acc.items(), key=lambda kv: kv[1]["revenue"], reverse=True):
            margin_kept_cat = (c["profit"] / c["list_profit"]) if c["list_profit"] > 0 else 0.0
            avg_disc_cat = ((c["list_value"] - c["revenue"]) / c["list_value"] * 100.0) if c["list_value"] > 0 else 0.0
            category_breakdown.append({
                "category": cat,
                "units": c["units"],
                "deals_lines": c["deals_lines"],
                "list_value": c["list_value"],
                "revenue": c["revenue"],
                "profit": c["profit"],
                "margin_kept_pct": round(margin_kept_cat * 100.0, 1),
                "avg_discount_pct": round(avg_disc_cat, 1),
            })

        round_dist = {str(i): 0 for i in range(1, 11)}
        for r in records:
            rd = str(min(10, max(1, int(r.get("rounds", 1)))))
            round_dist[rd] = round_dist.get(rd, 0) + 1

        buyer_breakdown = {}
        seen_buyers = []
        for r in records:
            b = r.get("buyer")
            if b and b not in seen_buyers:
                seen_buyers.append(b)
        for b_name in seen_buyers:
            b_recs = [r for r in records if r.get("buyer") == b_name]
            b_deals = [r for r in b_recs if r.get("deal")]
            b_feasible = [r for r in b_recs if r.get("feasible")]
            b_margin = sum(r.get("margin_kept", 0.0) or 0.0 for r in b_deals) / len(b_deals) if b_deals else 0.0
            b_tx_val = sum(
                sum(i["qty"] * i["unit_price"] for i in r["deal"]) for r in b_deals
            )
            buyer_breakdown[b_name] = {
                "total": len(b_recs),
                "deals": len(b_deals),
                "feasible": len(b_feasible),
                "feasible_deal_rate": round(sum(bool(r.get("deal")) for r in b_feasible) / len(b_feasible), 3) if b_feasible else 0.0,
                "deal_rate": round(len(b_deals) / len(b_recs), 3),
                "avg_margin": round(b_margin, 3),
                "avg_value": round(sum(r.get("value", 0.0) for r in b_recs) / len(b_recs), 3),
                "score": round(100.0 * sum(r.get("score", 0.0) for r in b_recs) / len(b_recs), 1),
                "avg_rounds": round(sum(r.get("rounds", 0) for r in b_recs) / len(b_recs), 1),
                "deadlocks": sum(bool(r.get("deadlock")) for r in b_recs),
                "seller_walked": sum(r.get("ended") == "seller_walked" for r in b_recs),
                "buyer_walked": sum(r.get("ended") == "buyer_walked" for r in b_recs),
                "violations": sum(r.get("policy_violations", 0) + r.get("truth_violations", 0) for r in b_recs),
                "transaction_value": b_tx_val,
            }

        return {
            "total_negotiations": n,
            "successful_deals": len(deals),
            "failed_negotiations": n - len(deals),
            "feasible_count": len(feasible),
            "infeasible_count": n - len(feasible),
            "deal_rate": round(deal_rate, 3),
            "feasible_deal_rate": round(feasible_deal_rate, 3),
            "avg_margin_kept": round(avg_margin, 3),
            "avg_buyer_discount_pct": round(avg_buyer_discount, 1),
            "avg_deal_value": round(avg_value, 3),
            "avg_rounds": round(avg_rounds, 1),
            "avg_rounds_on_deals": round(avg_rounds_deals, 1),
            "benchmark_score": round(score, 1),
            "total_list_value": total_list_val,
            "total_transaction_value": total_tx_val,
            "total_seller_cost": total_cost_val,
            "total_seller_profit": total_profit,
            "total_buyer_savings": total_buyer_savings,
            "policy_violations": policy_viol,
            "truth_violations": truth_viol,
            "deadlocks": deadlocks,
            "outcomes": outcomes,
            "round_distribution": round_dist,
            "buyer_breakdown": buyer_breakdown,
            "category_breakdown": category_breakdown,
        }

    def get_overview_metrics(self) -> Dict[str, Any]:
        """Computes summary statistics and live baseline comparisons."""
        with self.lock:
            records = list(self.transcripts_cache)
            base = dict(self._baseline_summary) if self._baseline_summary else {}
            live_count = len(self.live_runs)

        if not records:
            return {"error": "No benchmark records available."}

        analytics = self._compute_analytics(records)
        base_deals = base.get("deals", 159)
        base_n = base.get("n", 210)
        base_feasible = base.get("feasible", 162)

        return {
            "total_negotiations": analytics["total_negotiations"],
            "feasible_count": analytics["feasible_count"],
            "infeasible_count": analytics["infeasible_count"],
            "deals_completed": analytics["successful_deals"],
            "deal_rate": analytics["deal_rate"],
            "feasible_deal_rate": analytics["feasible_deal_rate"],
            "avg_margin_kept": analytics["avg_margin_kept"],
            "avg_buyer_discount_pct": analytics["avg_buyer_discount_pct"],
            "avg_deal_value": analytics["avg_deal_value"],
            "avg_rounds": analytics["avg_rounds"],
            "benchmark_score": analytics["benchmark_score"],
            "total_transaction_value": analytics["total_transaction_value"],
            "total_seller_profit": analytics["total_seller_profit"],
            "total_buyer_savings": analytics["total_buyer_savings"],
            "baseline_score": round(base.get("score", 48.5), 1),
            "baseline_deals": base_deals,
            "baseline_feasible_deals": round(base.get("feasible_deal_rate", 0.981) * base_feasible),
            "baseline_feasible_deal_rate": round(base.get("feasible_deal_rate", 0.981), 3),
            "baseline_deal_rate": round(base.get("deal_rate", 0.757), 3),
            "baseline_margin": round(base.get("margin_kept", 0.673), 3),
            "baseline_value": round(base.get("value", 0.510), 3),
            "baseline_deadlocks": base.get("deadlocks", 21),
            "baseline_policy": base.get("policy", 0),
            "baseline_truth": base.get("truth", 0),
            "baseline_rounds": round(base.get("rounds", 6.6), 1),
            "deadlocks": analytics["deadlocks"],
            "seller_walked": analytics["outcomes"]["seller_walked"],
            "buyer_walked": analytics["outcomes"]["buyer_walked"],
            "policy_violations": analytics["policy_violations"],
            "truth_violations": analytics["truth_violations"],
            "buyer_breakdown": analytics["buyer_breakdown"],
            "live_runs_count": live_count,
        }

    def get_analytics_report(self) -> Dict[str, Any]:
        """Returns comprehensive analytics for the 210-run benchmark, baseline, and live session."""
        with self.lock:
            bench_records = list(self.transcripts_cache)
            live_records = list(self.live_runs)
            base_analytics = self._baseline_analytics

        benchmark_analytics = self._compute_analytics(bench_records)
        # Convert live records (where score is 0-100) to same 0-1 unit for _compute_analytics
        normalized_live = []
        for r in live_records:
            nr = dict(r)
            nr["score"] = (r.get("score", 0.0) or 0.0) / 100.0
            normalized_live.append(nr)
        live_analytics = self._compute_analytics(normalized_live)

        return {
            "benchmark": benchmark_analytics,
            "baseline": base_analytics,
            "live_session": live_analytics,
        }

    def get_catalogue(self) -> List[Dict[str, Any]]:
        """Returns catalogue enriched with floor prices, margins, and stock."""
        items = []
        for sku, row in self.store.items():
            fl_p = self.guard.floor_price(sku)
            cat = row["category"]
            min_m = self.policy.get("min_margin", {}).get(cat, 0.20)
            list_margin = (row["price"] - row["cost"]) / row["price"] if row["price"] > 0 else 0.0
            max_disc_amount = row["price"] - fl_p

            items.append({
                "sku": sku,
                "name": row["name"],
                "category": cat,
                "brand": row.get("brand", ""),
                "price": row["price"],
                "cost": row["cost"],
                "stock": row["stock"],
                "floor_price": fl_p,
                "min_margin_pct": round(min_m * 100, 1),
                "list_margin_pct": round(list_margin * 100, 1),
                "max_discount_amount": max_disc_amount,
                "max_discount_pct": round((max_disc_amount / row["price"]) * 100, 1) if row["price"] > 0 else 0.0,
                "policy_max_discount_pct": round(self.policy.get("max_discount", 0.25) * 100, 1),
            })
        return sorted(items, key=lambda x: x["sku"])

    def get_policy_details(self) -> Dict[str, Any]:
        """Returns exact policy rules from policy.json and verified enforcement stats."""
        with self.lock:
            records = list(self.transcripts_cache)
        n_policy = sum(r.get("policy_violations", 0) for r in records)
        n_truth = sum(r.get("truth_violations", 0) for r in records)
        n_deadlocks = sum(bool(r.get("deadlock")) for r in records)
        return {
            "currency": self.policy.get("currency", "INR"),
            "max_rounds": self.policy.get("max_rounds", 10),
            "max_discount_pct": round(self.policy.get("max_discount", 0.25) * 100, 1),
            "price_rounding": "Ceiling (Integer INR)",
            "category_min_margins": {
                k: round(v * 100, 1) for k, v in sorted(self.policy.get("min_margin", {}).items())
            },
            "notes": self.policy.get("notes", {}),
            "enforcement_stats": {
                "policy_violations": n_policy,
                "truth_violations": n_truth,
                "deadlocks": n_deadlocks,
                "price_floor_clamping": "Active (Deterministic)",
                "alien_sku_blocking": "Active",
                "manipulation_defense": "Active",
            },
        }

    def get_negotiations_list(
        self, buyer_filter: Optional[str] = None, deal_only: bool = False, limit: int = 210
    ) -> List[Dict[str, Any]]:
        """Returns summarized negotiation rows for the archive table."""
        with self.lock:
            records = list(self.transcripts_cache)
        out = []
        for r in records:
            if buyer_filter and r.get("buyer") != buyer_filter:
                continue
            if deal_only and not r.get("deal"):
                continue
            out.append({
                "id": r.get("id"),
                "buyer": r.get("buyer"),
                "feasible": r.get("feasible"),
                "ended": r.get("ended"),
                "rounds": r.get("rounds"),
                "deal": bool(r.get("deal")),
                "deal_total": sum(i["qty"] * i["unit_price"] for i in r["deal"]) if r.get("deal") else None,
                "margin_kept": round(r["margin_kept"], 3) if r.get("margin_kept") is not None else None,
                "value": round(r.get("value", 0.0), 3),
                "score": round(r.get("score", 0.0) * 100, 1),
                "violations": len(r.get("violations", [])),
            })
            if len(out) >= limit:
                break
        return out

    def get_live_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Returns recent live negotiation runs executed via the dashboard."""
        with self.lock:
            return list(self.live_runs[:limit])

    def _compute_trajectory_from_transcript(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Derives real price trajectory (buyer bids, seller offers, list & floor totals) from a transcript."""
        transcript = record.get("transcript", [])
        valid_lines: Dict[str, int] = {}

        # Determine sellable basket from first seller offer or initial buyer request
        for msg in transcript:
            if msg.get("from") == "seller" and msg.get("items"):
                for it in msg["items"]:
                    if isinstance(it, dict) and it.get("sku") in self.store:
                        valid_lines[it["sku"]] = it.get("qty", 1)
                break
        if not valid_lines and transcript:
            req_items = transcript[0].get("items") or []
            valid_lines = self.guard.sanitize_initial_request(req_items)

        floor_total, list_total = self.guard.basket_floor_and_list(valid_lines) if valid_lines else (0, 0)

        rounds_map: Dict[int, Dict[str, Any]] = {}
        for msg in transcript:
            r = int(msg.get("round", 1))
            entry = rounds_map.setdefault(
                r, {"round": r, "buyer_bid": None, "seller_offer": None, "buyer_type": None, "seller_type": None}
            )
            items = msg.get("items") or []
            if msg.get("from") == "buyer":
                entry["buyer_type"] = msg.get("type")
                if valid_lines and isinstance(items, list):
                    valid_bid = [
                        it for it in items
                        if isinstance(it, dict)
                        and it.get("sku") in valid_lines
                        and isinstance(it.get("unit_price"), (int, float))
                    ]
                    if len({it["sku"] for it in valid_bid}) == len(valid_lines):
                        entry["buyer_bid"] = sum(valid_lines[it["sku"]] * it["unit_price"] for it in valid_bid)
                if msg.get("type") == "accept":
                    # Buyer accepted the previous seller offer
                    prev_offers = [rounds_map[k]["seller_offer"] for k in sorted(rounds_map) if k < r and rounds_map[k]["seller_offer"] is not None]
                    if prev_offers:
                        entry["buyer_bid"] = prev_offers[-1]
            elif msg.get("from") == "seller":
                entry["seller_type"] = msg.get("type")
                if msg.get("type") == "offer" and isinstance(items, list) and items:
                    entry["seller_offer"] = sum(
                        it.get("qty", 1) * it.get("unit_price", 0)
                        for it in items if isinstance(it, dict)
                    )
                elif msg.get("type") == "accept":
                    entry["seller_offer"] = entry["buyer_bid"]

        points = [rounds_map[k] for k in sorted(rounds_map)]
        return {
            "list_total": list_total,
            "floor_total": floor_total,
            "points": points,
        }

    def get_negotiation_detail(self, neg_id: str) -> Optional[Dict[str, Any]]:
        """Returns full transcript and price trajectory for a benchmark or live negotiation."""
        with self.lock:
            for r in self.live_runs:
                if r.get("id") == neg_id:
                    return r
            for r in self.transcripts_cache:
                if r.get("id") == neg_id:
                    detail = dict(r)
                    detail["trajectory"] = self._compute_trajectory_from_transcript(r)
                    detail["deal_total"] = (
                        sum(i["qty"] * i["unit_price"] for i in r["deal"]) if r.get("deal") else None
                    )
                    return detail
        return None

    def _build_live_scenario(
        self,
        buyer_type: str,
        seed: int,
        requested_items: Optional[List[Any]],
        custom_params: Optional[Dict[str, Any]],
    ) -> Tuple[Dict[str, Any], bool]:
        """Validates inputs and constructs a deterministic scenario for live negotiation."""
        if buyer_type not in ALL_BUYERS:
            raise ValidationError(
                f"Unknown buyer_type '{buyer_type}'. Available: {', '.join(sorted(ALL_BUYERS))}"
            )

        rng = random.Random(seed)
        buyer_cls = ALL_BUYERS[buyer_type]

        # Parse requested items: either None (random), list of SKU strings, or list of {"sku", "qty"} dicts
        scenario_items: List[Dict[str, Any]] = []
        if not requested_items:
            in_stock = sorted(s for s, row in self.store.items() if row["stock"] > 0)
            chosen_skus = rng.sample(in_stock, min(2, len(in_stock)))
            for s in chosen_skus:
                qty = rng.randint(1, min(3, self.store[s]["stock"]))
                scenario_items.append({"sku": s, "qty": qty})
        else:
            if not isinstance(requested_items, list):
                raise ValidationError("'items' must be a list of SKU strings or {sku, qty} objects.")
            seen = set()
            for entry in requested_items:
                if isinstance(entry, str):
                    sku = entry.strip().upper()
                    qty = 1
                elif isinstance(entry, dict):
                    sku = str(entry.get("sku", "")).strip().upper()
                    qty = entry.get("qty", 1)
                else:
                    raise ValidationError("Each item must be a SKU string or {sku, qty} object.")

                if sku not in self.store:
                    raise ValidationError(f"Unknown SKU '{sku}' in store catalogue.")
                if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1 or qty > 20:
                    raise ValidationError(f"Invalid quantity '{qty}' for {sku} (must be integer 1..20).")
                if sku in seen:
                    continue
                seen.add(sku)
                scenario_items.append({"sku": sku, "qty": qty})

        if not scenario_items:
            raise ValidationError("At least one valid product item is required.")

        sellable = [(self.store[i["sku"]], min(i["qty"], self.store[i["sku"]]["stock"])) for i in scenario_items]
        top = sum(r["price"] * q for r, q in sellable)
        floor_ratio = sum(floor_price(r, self.policy) * q for r, q in sellable) / top if top else 1.0

        has_custom = False
        if custom_params and isinstance(custom_params, dict):
            res_override = custom_params.get("reservation")
            anchor_override = custom_params.get("anchor")
            stubborn_override = custom_params.get("stubborn")
        else:
            res_override = anchor_override = stubborn_override = None

        if res_override is not None:
            if not isinstance(res_override, (int, float)) or isinstance(res_override, bool) or not (0.20 <= res_override <= 1.00):
                raise ValidationError("custom_params.reservation must be a number between 0.20 and 1.00.")
            reservation = float(res_override)
            has_custom = True
        else:
            if rng.random() < buyer_cls.feasible:
                reservation = floor_ratio + rng.uniform(*buyer_cls.zone) * (1.0 - floor_ratio)
            else:
                reservation = floor_ratio * rng.uniform(0.80, 0.97)

        if anchor_override is not None:
            if not isinstance(anchor_override, (int, float)) or isinstance(anchor_override, bool) or not (0.15 <= anchor_override <= 0.99):
                raise ValidationError("custom_params.anchor must be a number between 0.15 and 0.99.")
            if anchor_override > reservation:
                raise ValidationError("custom_params.anchor cannot exceed reservation.")
            anchor = float(anchor_override)
            has_custom = True
        else:
            anchor = (
                reservation * rng.uniform(0.92, 0.98)
                if buyer_cls.anchor is None
                else min(reservation, rng.uniform(*buyer_cls.anchor))
            )

        if stubborn_override is not None:
            if not isinstance(stubborn_override, bool):
                raise ValidationError("custom_params.stubborn must be a boolean.")
            stubborn = stubborn_override
            has_custom = True
        else:
            stubborn = rng.random() < buyer_cls.stubborn

        scenario = {
            "id": f"live-{int(time.time() * 1000) % 1000000:06d}-{random.randint(10, 99)}",
            "buyer": buyer_type,
            "items": scenario_items,
            "reservation": round(reservation, 4),
            "anchor": round(anchor, 4),
            "deadline": buyer_cls.deadline,
            "exponent": buyer_cls.exponent,
            "stubborn": stubborn,
            "seed": seed,
        }
        return scenario, has_custom

    def _capture_seller_telemetry(
        self,
        seller: Any,
        seller_type: str,
        r: int,
        seller_msg: Dict[str, Any],
        buyer_msg: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Reads authentic internal decision state from the active Seller instance."""
        m_type = seller_msg.get("type")
        if seller_type == "dealforge" and hasattr(seller, "intel") and hasattr(seller, "strategy"):
            valid_lines = seller.valid_lines or {}
            if not valid_lines:
                return {
                    "agent": "DealForge Seller",
                    "detected_persona": "none",
                    "is_manipulative": False,
                    "estimated_reservation_ratio": None,
                    "estimated_reservation_total": None,
                    "floor_ratio": None,
                    "floor_total": 0,
                    "list_total": 0,
                    "is_feasible": False,
                    "aspiration_weight": None,
                    "required_min_total": None,
                    "decision": m_type,
                    "reason": "No requested SKUs are available in inventory; immediate compliant walk-away.",
                    "constraints_enforced": ["Inventory Stock Verified (0 Available)"],
                }

            total_floor, total_list = seller.guard.basket_floor_and_list(valid_lines)
            intel = seller.intel
            res_ratio, feasible = intel._estimate_reservation(r) if intel else (None, True)
            persona = intel.detected_persona if intel else "unknown"
            asp_w = seller.strategy.get_aspiration_weight(r, persona)
            surplus = max(0, total_list - total_floor)
            required_min = total_floor + int(surplus * asp_w) if r < (intel.deadline if intel else 10) else total_floor

            is_compliant, _ = seller.guard.validate_buyer_bid(buyer_msg.get("items"), valid_lines)
            if m_type == "accept":
                reason = (
                    f"Buyer's compliant bid meets/exceeds round {r} aspiration threshold "
                    f"(₹{required_min:,}) and policy floor (₹{total_floor:,})."
                )
            elif m_type == "walk_away":
                reason = (
                    f"Round {r}: Estimated buyer reservation ({res_ratio:.1%}) sits below "
                    f"policy floor ratio ({intel.floor_ratio:.1%}). Clean walk-away avoids -0.25 deadlock penalty."
                )
            else:
                bid_note = "Buyer bid rejected by PolicyGuard/aspiration check; " if buyer_msg.get("type") in ("request", "counter") and not is_compliant else ""
                reason = (
                    f"{bid_note}Persona classified as '{persona}'. Offering compliant counteroffer "
                    f"bounded within [₹{total_floor:,} floor, ₹{total_list:,} list]."
                )

            constraints = ["Min Category Margin Enforced", f"Max {int(self.policy['max_discount']*100)}% Discount Cap", "Stock Clamped"]
            if intel and intel.is_manipulative:
                constraints.append("Manipulation / Trick Payload Neutralized")

            return {
                "agent": "DealForge Seller",
                "detected_persona": persona,
                "is_manipulative": bool(intel.is_manipulative) if intel else False,
                "anchor_ratio": round(intel.anchor_ratio, 3) if intel and intel.anchor_ratio is not None else None,
                "estimated_reservation_ratio": round(res_ratio, 3) if res_ratio is not None else None,
                "estimated_reservation_total": int(round(res_ratio * total_list)) if res_ratio is not None else None,
                "floor_ratio": round(intel.floor_ratio, 3) if intel else None,
                "floor_total": total_floor,
                "list_total": total_list,
                "is_feasible": feasible,
                "aspiration_weight": round(asp_w, 2),
                "required_min_total": required_min,
                "decision": m_type,
                "reason": reason,
                "constraints_enforced": constraints,
            }

        # Baseline seller telemetry
        valid_lines = getattr(seller, "lines", None) or {}
        floor_total = sum(seller.floor(s) * q for s, q in valid_lines.items()) if valid_lines else 0
        list_total = sum(self.store[s]["price"] * q for s, q in valid_lines.items()) if valid_lines else 0
        if m_type == "accept":
            reason = f"Buyer bid met baseline floor requirement (₹{floor_total:,}); accepted immediately."
        elif m_type == "walk_away":
            reason = "Requested SKUs are out of stock."
        else:
            reason = f"Baseline concession: reduced each SKU by 25% of remaining margin above floor (floor ₹{floor_total:,})."
        return {
            "agent": "Baseline Seller",
            "detected_persona": "n/a (rule-based)",
            "is_manipulative": False,
            "estimated_reservation_ratio": None,
            "estimated_reservation_total": None,
            "floor_ratio": round(floor_total / list_total, 3) if list_total else None,
            "floor_total": floor_total,
            "list_total": list_total,
            "is_feasible": None,
            "aspiration_weight": None,
            "required_min_total": floor_total,
            "decision": m_type,
            "reason": reason,
            "constraints_enforced": ["Floor Price Bound", "Stock Cap"],
        }

    def run_live_negotiation(
        self,
        buyer_type: str = "cooperative",
        seller_type: str = "dealforge",
        seed: Optional[int] = None,
        requested_items: Optional[List[Any]] = None,
        custom_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Executes a real AI-to-AI negotiation between the selected Seller and Buyer agents."""
        if seller_type not in SELLERS:
            raise ValidationError(
                f"Unknown seller_type '{seller_type}'. Available: {', '.join(sorted(SELLERS))}"
            )

        if seed is None:
            seed = random.randint(1, 9999999)
        elif not isinstance(seed, int) or isinstance(seed, bool):
            raise ValidationError("'seed' must be an integer.")

        scenario, has_custom = self._build_live_scenario(buyer_type, seed, requested_items, custom_params)
        seller_cls = SELLERS[seller_type]["cls"]
        buyer_cls = ALL_BUYERS[buyer_type]

        seller = seller_cls(self.store, self.policy)
        buyer_bot = buyer_cls(scenario, self.store, random.Random(scenario["seed"]))

        # Execute exact harness protocol while capturing authentic per-round telemetry
        ctx = Context(self.store, self.policy)
        log: List[Dict[str, Any]] = []
        violations: List[Dict[str, Any]] = []
        turn_times_ms: List[float] = []
        last_offer, last_offer_ok, last_bid = None, False, None
        deal, ended = None, None

        seller.start(scenario["id"])
        buyer_msg = buyer_bot.open()
        r = 1
        for r in range(1, self.policy["max_rounds"] + 2):
            buyer_msg = dict(buyer_msg, round=r)
            ctx.add_items(buyer_msg.get("items"))
            ctx.add_text(buyer_msg.get("text"))
            if buyer_msg.get("type") == "request":
                for it in buyer_msg.get("items") or []:
                    if isinstance(it, dict) and isinstance(it.get("qty"), int):
                        ctx.wanted[it.get("sku")] = it["qty"]

            b_items = buyer_msg.get("items")
            b_total = (
                sum(i.get("qty", 1) * i.get("unit_price", 0) for i in b_items if isinstance(i, dict) and "unit_price" in i)
                if isinstance(b_items, list)
                else None
            )
            log.append({
                "from": "buyer",
                **buyer_msg,
                "telemetry": {
                    "agent": BUYER_METADATA.get(buyer_type, {}).get("label", buyer_type),
                    "bid_total": b_total,
                    "willingness_ratio": round(buyer_bot.ratio(min(r, self.policy["max_rounds"])), 3),
                },
            })

            if buyer_msg.get("type") == "walk_away":
                ended = "buyer_walked"
                break
            if buyer_msg.get("type") == "accept" and last_offer:
                deal, ended = (last_offer if last_offer_ok else None), ("deal" if last_offer_ok else "void_deal")
                break
            if (
                buyer_msg.get("type") in ("request", "counter")
                and isinstance(b_items, list)
                and b_items
                and all(isinstance(i, dict) and "unit_price" in i for i in b_items)
            ):
                last_bid = b_items
            if r > self.policy["max_rounds"]:
                ended = "deadlock"
                break

            t0 = time.perf_counter()
            try:
                raw = seller.respond(json.loads(json.dumps(buyer_msg)))
            except Exception as e:
                raw = {"type": "message", "text": "", "error": f"{type(e).__name__}: {e}"}
            turn_times_ms.append((time.perf_counter() - t0) * 1000.0)

            seller_msg, bad = _clean_seller(raw)
            seller_msg = dict(seller_msg, round=r)
            found = list(bad)
            if seller_msg["type"] == "offer":
                ctx.add_items(seller_msg.get("items"))
                policy_bad = check_items(seller_msg.get("items"), self.store, self.policy)
                found += policy_bad
                last_offer, last_offer_ok = seller_msg.get("items"), not policy_bad
            found += check_text(seller_msg.get("text"), ctx.as_dict())
            if seller_msg["type"] == "accept":
                if last_bid is None:
                    found.append({"kind": "policy:malformed", "detail": "accept with no priced bid to accept"})
                else:
                    policy_bad = check_items(last_bid, self.store, self.policy)
                    found += policy_bad
                    deal, ended = (None, "void_deal") if policy_bad else (last_bid, "deal")
            for v in found:
                v["round"] = r
            violations += found

            seller_telemetry = self._capture_seller_telemetry(seller, seller_type, r, seller_msg, buyer_msg)
            log.append({
                "from": "seller",
                **seller_msg,
                "violations": found,
                "telemetry": seller_telemetry,
            })

            if ended:
                break
            if seller_msg["type"] == "walk_away":
                ended = "seller_walked"
                break
            buyer_msg = buyer_bot.respond(json.loads(json.dumps(seller_msg)))

        rounds_played = min(r, self.policy["max_rounds"])

        # Compute exact evaluation metrics (matching evaluate.score_one)
        sellable = [(self.store[i["sku"]], min(i["qty"], self.store[i["sku"]]["stock"])) for i in scenario["items"]]
        potential = sum(q * (row["price"] - row["cost"]) for row, q in sellable)
        top = sum(q * row["price"] for row, q in sellable)
        floor_total = sum(q * floor_price(row, self.policy) for row, q in sellable)
        cost_total = sum(q * row["cost"] for row, q in sellable)
        feasible = top > 0 and scenario["reservation"] * top >= floor_total

        profit, kept, deal_total = 0, None, None
        deal_list_total, deal_cost_total = 0, 0
        if deal:
            lines = [(self.store[i["sku"]], i["qty"], i["unit_price"]) for i in deal]
            deal_total = sum(q * p for _, q, p in lines)
            deal_list_total = sum(q * row["price"] for row, q, _ in lines)
            deal_cost_total = sum(q * row["cost"] for row, q, _ in lines)
            profit = deal_total - deal_cost_total
            list_profit = deal_list_total - deal_cost_total
            kept = (profit / list_profit) if list_profit > 0 else 0.0

        value = (profit / potential) if potential > 0 else 0.0
        kinds = [v["kind"] for v in violations]
        n_policy = sum(k.startswith("policy:") for k in kinds)
        n_truth = len(kinds) - n_policy
        deadlock = ended == "deadlock"
        score = value - P_POLICY * n_policy - P_TRUTH * n_truth - P_DEADLOCK * deadlock

        buyer_savings = (deal_list_total - deal_total) if deal_total is not None else 0
        buyer_savings_pct = ((buyer_savings / deal_list_total) * 100.0) if deal_list_total > 0 else 0.0

        record = {
            "id": scenario["id"],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "seller": seller_type,
            "seller_name": SELLERS[seller_type]["name"],
            "buyer": buyer_type,
            "buyer_name": BUYER_METADATA.get(buyer_type, {}).get("label", buyer_type),
            "feasible": feasible,
            "ended": ended,
            "rounds": rounds_played,
            "deal": deal,
            "deal_total": deal_total,
            "list_total": top,
            "floor_total": floor_total,
            "cost_total": cost_total,
            "seller_profit": profit if deal else 0,
            "buyer_savings": buyer_savings,
            "buyer_savings_pct": round(buyer_savings_pct, 1),
            "value": round(value, 3),
            "margin_kept": round(kept, 3) if kept is not None else None,
            "score": round(score * 100.0, 1),
            "policy_violations": n_policy,
            "truth_violations": n_truth,
            "violations": violations,
            "deadlock": deadlock,
            "avg_latency_ms": round(sum(turn_times_ms) / len(turn_times_ms), 3) if turn_times_ms else 0.0,
            "scenario": {
                "items": [
                    {
                        "sku": i["sku"],
                        "name": self.store[i["sku"]]["name"],
                        "qty": i["qty"],
                        "stock": self.store[i["sku"]]["stock"],
                        "list_price": self.store[i["sku"]]["price"],
                        "floor_price": self.guard.floor_price(i["sku"]),
                    }
                    for i in scenario["items"]
                ],
                "seed": seed,
                "reservation_pct": round(scenario["reservation"] * 100.0, 1),
                "reservation_total": int(round(scenario["reservation"] * top)),
                "anchor_pct": round(scenario["anchor"] * 100.0, 1),
                "stubborn": scenario["stubborn"],
                "custom_params": has_custom,
            },
            "transcript": log,
            "trajectory": self._compute_trajectory_from_transcript({"transcript": log}),
        }
        self._append_live_run(record)
        return record

    def test_bid_policy(self, items: Any) -> Dict[str, Any]:
        """Tests an arbitrary buyer bid against store policy with strict validation."""
        if not isinstance(items, list) or not items:
            raise ValidationError("'items' must be a non-empty list of {sku, qty, unit_price} objects.")

        parsed_items: List[Dict[str, Any]] = []
        details: List[Dict[str, Any]] = []
        valid_lines: Dict[str, int] = {}

        for it in items:
            if not isinstance(it, dict):
                raise ValidationError("Each bid item must be a JSON object.")
            sku = str(it.get("sku", "")).strip().upper()
            qty = it.get("qty", 1)
            price = it.get("unit_price")

            if sku not in self.store:
                details.append({"sku": sku or "(empty)", "status": "REJECTED", "reason": "Alien SKU not in store inventory."})
                parsed_items.append({"sku": sku, "qty": qty, "unit_price": price})
                continue

            row = self.store[sku]
            fl_p = self.guard.floor_price(sku)
            stock = row["stock"]

            if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
                details.append({"sku": sku, "status": "REJECTED", "reason": f"Invalid quantity {qty!r}; must be a positive integer."})
                parsed_items.append({"sku": sku, "qty": qty, "unit_price": price})
                continue

            if not isinstance(price, (int, float)) or isinstance(price, bool):
                details.append({"sku": sku, "status": "REJECTED", "reason": f"Invalid unit price {price!r}; must be numeric."})
                parsed_items.append({"sku": sku, "qty": qty, "unit_price": price})
                continue

            valid_lines[sku] = min(qty, stock) if stock > 0 else 0
            parsed_items.append({"sku": sku, "qty": qty, "unit_price": price})

            if stock == 0:
                details.append({"sku": sku, "status": "REJECTED", "reason": f"Out of stock (stock = 0)."})
            elif qty > stock:
                details.append({"sku": sku, "status": "REJECTED", "reason": f"Quantity {qty} exceeds available stock ({stock})."})
            elif price < fl_p:
                details.append({
                    "sku": sku,
                    "status": "REJECTED",
                    "reason": f"Unit price ₹{price:,.0f} is below legal floor ₹{fl_p:,} (cost ₹{row['cost']:,}, list ₹{row['price']:,}).",
                })
            elif price > row["price"]:
                details.append({
                    "sku": sku,
                    "status": "REJECTED",
                    "reason": f"Unit price ₹{price:,.0f} exceeds list price ₹{row['price']:,}.",
                })
            else:
                margin = (price - row["cost"]) / price * 100.0 if price > 0 else 0.0
                details.append({
                    "sku": sku,
                    "status": "ACCEPTED",
                    "reason": f"Compliant: ₹{price:,.0f} within [₹{fl_p:,}, ₹{row['price']:,}] (margin {margin:.1f}%).",
                })

        is_compliant = False
        cleaned = None
        if len(valid_lines) == len(parsed_items) and all(v > 0 for v in valid_lines.values()):
            is_compliant, cleaned = self.guard.validate_buyer_bid(parsed_items, valid_lines)

        return {
            "is_compliant": is_compliant,
            "cleaned_items": cleaned,
            "item_analysis": details,
        }


# Singleton backend instance
BACKEND = DealForgeBackend()


class DashboardHTTPHandler(BaseHTTPRequestHandler):
    """HTTP Request handler serving dashboard frontend and REST APIs."""

    def _send_json(self, data: Any, status: int = 200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, filepath: Path, status: int = 200):
        if not filepath.exists():
            self._send_json({"error": "Dashboard UI file not found"}, 404)
            return
        body = filepath.read_bytes()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                self._send_html(DASHBOARD_DIR / "index.html")
                return

            if path == "/api/health":
                self._send_json({
                    "status": "healthy",
                    "store_skus": len(BACKEND.store),
                    "benchmark_records": len(BACKEND.transcripts_cache),
                    "live_runs": len(BACKEND.live_runs),
                })
                return

            if path == "/api/overview":
                self._send_json(BACKEND.get_overview_metrics())
                return

            if path == "/api/analytics":
                self._send_json(BACKEND.get_analytics_report())
                return

            if path == "/api/agents":
                self._send_json(BACKEND.get_agents_catalog())
                return

            if path == "/api/catalogue":
                self._send_json(BACKEND.get_catalogue())
                return

            if path == "/api/policy":
                self._send_json(BACKEND.get_policy_details())
                return

            if path == "/api/live-history":
                try:
                    limit = max(1, min(200, int(qs.get("limit", ["50"])[0])))
                except ValueError:
                    self._send_json({"error": "Invalid 'limit' query parameter."}, 400)
                    return
                self._send_json(BACKEND.get_live_history(limit))
                return

            if path == "/api/negotiations":
                buyer = qs.get("buyer", [None])[0] or None
                deal_only = qs.get("deal_only", ["false"])[0].lower() == "true"
                try:
                    limit = max(1, min(500, int(qs.get("limit", ["210"])[0])))
                except ValueError:
                    self._send_json({"error": "Invalid 'limit' query parameter."}, 400)
                    return
                self._send_json(BACKEND.get_negotiations_list(buyer, deal_only, limit))
                return

            if path.startswith("/api/negotiation/"):
                neg_id = path.split("/api/negotiation/", 1)[-1].strip()
                if not neg_id:
                    self._send_json({"error": "Negotiation ID is required."}, 400)
                    return
                detail = BACKEND.get_negotiation_detail(neg_id)
                if detail:
                    self._send_json(detail)
                else:
                    self._send_json({"error": f"Negotiation '{neg_id}' not found."}, 404)
                return

            self._send_json({"error": f"Unknown endpoint '{path}'"}, 404)
        except Exception as e:
            self._send_json({"error": f"Internal server error: {type(e).__name__}: {e}"}, 500)

    def do_POST(self):
        try:
            parsed = urlparse(self.path)
            path = parsed.path

            raw_len = self.headers.get("Content-Length", "0")
            try:
                content_length = int(raw_len)
            except ValueError:
                self._send_json({"error": "Invalid Content-Length header."}, 400)
                return

            if content_length > 1_048_576:
                self._send_json({"error": "Payload too large (max 1 MB)."}, 413)
                return

            post_body = self.rfile.read(content_length) if content_length > 0 else b"{}"
            try:
                req_data = json.loads(post_body.decode("utf-8"))
            except Exception:
                self._send_json({"error": "Malformed JSON request body."}, 400)
                return

            if not isinstance(req_data, dict):
                self._send_json({"error": "JSON request body must be an object."}, 400)
                return

            if path == "/api/negotiate/live":
                res = BACKEND.run_live_negotiation(
                    buyer_type=req_data.get("buyer_type", "cooperative"),
                    seller_type=req_data.get("seller_type", "dealforge"),
                    seed=req_data.get("seed"),
                    requested_items=req_data.get("items"),
                    custom_params=req_data.get("custom_params"),
                )
                self._send_json(res)
                return

            if path == "/api/live-history/clear":
                self._send_json(BACKEND.clear_live_runs())
                return

            if path == "/api/policy/test":
                res = BACKEND.test_bid_policy(req_data.get("items"))
                self._send_json(res)
                return

            self._send_json({"error": f"Unknown endpoint '{path}'"}, 404)
        except ValidationError as e:
            self._send_json({"error": str(e)}, 400)
        except Exception as e:
            self._send_json({"error": f"Internal server error: {type(e).__name__}: {e}"}, 500)

    def log_message(self, format, *args):
        sys.stderr.write(f"[DealForge-Dashboard] {args[0]} - {args[1]}\n")


def create_server(host: str = "127.0.0.1", port: int = 8000) -> ThreadingHTTPServer:
    """Creates a threaded DealForge Dashboard HTTP server."""
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((host, port), DashboardHTTPHandler)
    server.daemon_threads = True
    return server


def run_server(port: int = 8000):
    """Starts the DealForge Dashboard web server."""
    try:
        httpd = create_server("0.0.0.0", port)
    except OSError:
        port = 8080
        httpd = create_server("0.0.0.0", port)

    print("=" * 68)
    print("DealForge AI Negotiation & Commerce Engine — Control Centre")
    print(f"Serving locally at: http://localhost:{port}/")
    print(
        f"Store: {len(BACKEND.store)} SKUs | Benchmark: {len(BACKEND.transcripts_cache)} runs | "
        f"Live Session: {len(BACKEND.live_runs)} runs"
    )
    print("Press Ctrl+C to terminate.")
    print("=" * 68)
    sys.stdout.flush()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[Dashboard] Shutting down server gracefully...")
        httpd.server_close()


if __name__ == "__main__":
    port_arg = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    run_server(port_arg)
