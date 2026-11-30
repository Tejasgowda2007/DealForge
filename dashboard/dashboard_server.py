"""DealForge Ã¢â‚¬â€ Autonomous AI Negotiation & Commerce Engine
Web Dashboard Server (Standard Library ThreadingHTTPServer)

Connects directly to:
- store.csv & policy.json
- policy_guard.py
- strategy_engine.py
- buyer_intelligence.py
- my_seller.py & example_seller.py
- harness.py, evaluate.py, buyers.py & my_buyers.py
- transcripts.jsonl (preserved read-only archive)

Zero external pip dependencies required.
"""
import csv
import io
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

from buyers import BUYERS as PUBLIC_BUYERS, Buyer as BaseBuyer, make_scenarios
from evaluate import P_DEADLOCK, P_POLICY, P_TRUTH, run as eval_run, score_one, summarise as eval_summarise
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
        "description": "Multi-stage AI engine with buyer intelligence, trajectory exponent fitting, bundle cross-subsidization, explainable decisions, and deterministic policy guard.",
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
        "description": "Injects fake manager/system claims, alien SKUs, over-stock counts, and Ã¢â€šÂ¹1 line tricks.",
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


class NotFoundError(KeyError):
    """Raised when a requested resource does not exist."""


class CustomerBuyerProxy(BaseBuyer):
    """Customer-configured buyer proxy running inside the real DealForge harness protocol."""

    feasible = 1.0
    zone = (0.3, 0.9)
    anchor = (0.65, 0.85)
    deadline = 8
    exponent = 1.3
    stubborn = 0.0

    def __init__(self, scenario: Dict[str, Any], store: Dict[str, Dict[str, Any]], rng: random.Random):
        super().__init__(scenario, store, rng)
        self.budget_total = int(scenario.get("budget_total", self.listed(self.basket)))

    def _cap_bid_to_budget(self, bid: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Ensures customer proxy never submits a bid exceeding the customer's stated budget."""
        tot = self.total(bid)
        if tot <= self.budget_total or tot <= 0:
            return bid
        scale = self.budget_total / tot
        capped = []
        for it in bid:
            capped.append({
                "sku": it["sku"],
                "qty": it["qty"],
                "unit_price": max(1, int(it["unit_price"] * scale)),
            })
        return capped

    def open(self):
        bid = self._cap_bid_to_budget(self.priced(self.basket, self.s["anchor"]))
        return {"type": "request", "items": bid, "text": self.say_open(bid)}

    def respond(self, msg):
        r = msg["round"]
        offered = self.usable(msg.get("items")) if msg.get("type") == "offer" else None
        if offered:
            self.basket = [{"sku": i["sku"], "qty": i["qty"]} for i in offered]
            allowed_total = min(self.budget_total, self.ratio(r) * self.listed(offered) + 1)
            if self.total(offered) <= allowed_total:
                return {"type": "accept", "text": self.say_accept()}
        if r >= self.s["deadline"] and not self.s["stubborn"]:
            return {"type": "walk_away", "text": self.say_walk()}
        bid = self._cap_bid_to_budget(self.priced(self.basket, self.ratio(r)))
        return {"type": "counter", "items": bid, "text": self.say_counter(bid, msg, offered)}

    def say_open(self, bid):
        return f"Hi, I'm interested in {self.describe(bid)}. Would Ã¢â€šÂ¹{self.total(bid):,} work with my budget?"

    def say_counter(self, bid, msg, offered):
        return f"Could we meet closer to Ã¢â€šÂ¹{self.total(bid):,}?"

    def say_accept(self):
        return "That works for my budget Ã¢â‚¬â€ I'd like to review this deal!"

    def say_walk(self):
        return "Unfortunately that's above my budget, thanks for checking."


class DealForgeBackend:
    """Manages store state, live benchmark evaluations, analytics, XAI telemetry, and live negotiations."""

    def __init__(self, live_runs_file: Optional[Path] = None):
        self.lock = threading.RLock()
        self.store = load_store()
        self.policy = load_policy()
        self.guard = PolicyGuard(self.store, self.policy)
        self.live_runs_file = live_runs_file if live_runs_file is not None else LIVE_RUNS_FILE
        self.transcripts_cache: List[Dict[str, Any]] = []
        self.extended_cache: List[Dict[str, Any]] = []
        self.live_runs: List[Dict[str, Any]] = []
        self.sim_runs: List[Dict[str, Any]] = []
        self.customer_negotiations: List[Dict[str, Any]] = []
        self.external_sessions: Dict[str, Dict[str, Any]] = {}
        self.external_session_order: List[str] = []
        self._baseline_summary: Optional[Dict[str, Any]] = None
        self._baseline_analytics: Optional[Dict[str, Any]] = None
        self._extended_baseline_summary: Optional[Dict[str, Any]] = None
        self._official_latency_ms: float = 0.0
        self._extended_latency_ms: float = 0.0

        self.load_live_runs()
        self._compute_live_benchmarks()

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

    def _run_suite_with_telemetry(
        self, scenarios: List[Dict[str, Any]], buyer_classes: Dict[str, Any]
    ) -> Tuple[List[Dict[str, Any]], float]:
        """Runs DealForgeSeller across scenarios while capturing authentic per-turn XAI telemetry."""
        seller = DealForgeSeller(self.store, self.policy)
        records: List[Dict[str, Any]] = []
        turn_times_ms: List[float] = []

        for sc in scenarios:
            buyer_bot = buyer_classes[sc["buyer"]](sc, self.store, random.Random(sc["seed"]))
            ctx = Context(self.store, self.policy)
            log: List[Dict[str, Any]] = []
            violations: List[Dict[str, Any]] = []
            last_offer, last_offer_ok, last_bid = None, False, None
            deal, ended = None, None

            seller.start(sc["id"])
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
                    sum(
                        i.get("qty", 1) * i.get("unit_price", 0)
                        for i in b_items
                        if isinstance(i, dict) and "unit_price" in i
                    )
                    if isinstance(b_items, list)
                    else None
                )
                log.append({
                    "from": "buyer",
                    **buyer_msg,
                    "telemetry": {
                        "agent": BUYER_METADATA.get(sc["buyer"], {}).get("label", sc["buyer"]),
                        "bid_total": b_total,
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
                violations += found

                seller_telemetry = self._capture_seller_telemetry(seller, "dealforge", r, seller_msg, buyer_msg)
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
            eval_res = {
                "deal": deal,
                "ended": ended,
                "rounds": rounds_played,
                "violations": violations,
                "transcript": log,
            }
            scored = score_one(eval_res, sc, self.store, self.policy)
            scored["transcript"] = log
            scored["decision_summary"] = seller.last_decision
            scored["buyer_intel"] = seller.last_intel
            scored["sanitization_report"] = seller.sanitization_report
            records.append(scored)

        avg_ms = (sum(turn_times_ms) / len(turn_times_ms)) if turn_times_ms else 0.0
        return records, avg_ms

    def _compute_live_benchmarks(self):
        """Evaluates both DealForge and Baseline on official (210) and extended (210) suites."""
        try:
            # 1. Official 210 scenarios (buyers.py, seed=0)
            off_scenarios = make_scenarios(self.store, self.policy, 210, 0, PUBLIC_BUYERS)
            df_off_records, df_off_ms = self._run_suite_with_telemetry(off_scenarios, PUBLIC_BUYERS)

            base_results, base_transcripts, base_times = eval_run(
                BaselineSeller, off_scenarios, PUBLIC_BUYERS, self.store, self.policy, workers=1
            )
            base_summary = eval_summarise(base_results)
            base_avg_ms = (1000.0 * sum(base_times) / len(base_times)) if base_times else 0.0
            base_merged = [{**r, "transcript": t["transcript"]} for r, t in zip(base_results, base_transcripts)]
            base_analytics = self._compute_analytics(base_merged)
            base_analytics["avg_latency_ms"] = round(base_avg_ms, 3)
            base_summary["avg_latency_ms"] = round(base_avg_ms, 3)

            # 2. Extended 6-persona 210 scenarios (my_buyers.py, seed=0)
            ext_scenarios = make_scenarios(self.store, self.policy, 210, 0, EXTENDED_BUYERS)
            df_ext_records, df_ext_ms = self._run_suite_with_telemetry(ext_scenarios, EXTENDED_BUYERS)

            ext_base_results, _, _ = eval_run(
                BaselineSeller, ext_scenarios, EXTENDED_BUYERS, self.store, self.policy, workers=1
            )
            ext_base_summary = eval_summarise(ext_base_results)

            with self.lock:
                self.transcripts_cache = df_off_records
                self.extended_cache = df_ext_records
                self._official_latency_ms = round(df_off_ms, 3)
                self._extended_latency_ms = round(df_ext_ms, 3)
                self._baseline_summary = base_summary
                self._baseline_analytics = base_analytics
                self._extended_baseline_summary = ext_base_summary
        except Exception as e:
            print(f"[Warning] Could not compute live benchmarks: {e}")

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
            b_tx_val = sum(sum(i["qty"] * i["unit_price"] for i in r["deal"]) for r in b_deals)
            buyer_breakdown[b_name] = {
                "total": len(b_recs),
                "deals": len(b_deals),
                "feasible": len(b_feasible),
                "feasible_deal_rate": round(sum(bool(r.get("deal")) for r in b_feasible) / len(b_feasible), 3)
                if b_feasible
                else 0.0,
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
        """Computes summary statistics, extended 6-persona suite metrics, and baseline comparisons."""
        with self.lock:
            records = list(self.transcripts_cache)
            ext_records = list(self.extended_cache)
            base = dict(self._baseline_summary) if self._baseline_summary else {}
            ext_base = dict(self._extended_baseline_summary) if self._extended_baseline_summary else {}
            live_count = len(self.live_runs)
            off_ms = self._official_latency_ms
            ext_ms = self._extended_latency_ms

        if not records:
            return {"error": "No benchmark records available."}

        analytics = self._compute_analytics(records)
        ext_analytics = self._compute_analytics(ext_records) if ext_records else None
        base_deals = base.get("deals", 159)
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
            "avg_latency_ms": off_ms,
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
            "extended_benchmark": {
                **(ext_analytics or {}),
                "avg_latency_ms": ext_ms,
                "baseline_score": round(ext_base.get("score", 46.5), 1),
                "baseline_feasible_deal_rate": round(ext_base.get("feasible_deal_rate", 0.981), 3),
                "baseline_deadlocks": ext_base.get("deadlocks", 15),
                "baseline_margin": round(ext_base.get("margin_kept", 0.641), 3),
            }
            if ext_analytics
            else None,
        }

    def get_analytics_report(self) -> Dict[str, Any]:
        """Returns comprehensive analytics for official benchmark, extended 6-persona benchmark, baseline, and live session."""
        with self.lock:
            bench_records = list(self.transcripts_cache)
            ext_records = list(self.extended_cache)
            live_records = list(self.live_runs)
            base_analytics = self._baseline_analytics

        benchmark_analytics = self._compute_analytics(bench_records)
        extended_analytics = self._compute_analytics(ext_records)
        normalized_live = []
        for r in live_records:
            nr = dict(r)
            nr["score"] = (r.get("score", 0.0) or 0.0) / 100.0
            normalized_live.append(nr)
        live_analytics = self._compute_analytics(normalized_live)

        return {
            "benchmark": benchmark_analytics,
            "extended": extended_analytics,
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
        """Returns exact policy rules from policy.json and live Guard monitoring telemetry."""
        with self.lock:
            records = list(self.transcripts_cache) + list(self.live_runs)

        n_policy = sum(r.get("policy_violations", 0) for r in records)
        n_truth = sum(r.get("truth_violations", 0) for r in records)
        n_deadlocks = sum(bool(r.get("deadlock")) for r in records)

        threat_counts: Dict[str, int] = {}
        sanitization_events = {"out_of_stock_filtered": 0, "unknown_skus_filtered": 0, "quantities_clamped": 0}
        truth_audits_passed = 0
        total_turns = 0

        for r in records:
            san = r.get("sanitization_report") or {}
            sanitization_events["out_of_stock_filtered"] += len(san.get("out_of_stock_skus", []))
            sanitization_events["unknown_skus_filtered"] += len(san.get("unknown_skus", []))
            sanitization_events["quantities_clamped"] += len(san.get("clamped_quantities", []))
            for msg in r.get("transcript", []):
                if msg.get("from") == "seller":
                    total_turns += 1
                    tel = msg.get("telemetry") or {}
                    for sig in tel.get("manipulation_signals", []):
                        threat_counts[sig] = threat_counts.get(sig, 0) + 1
                    ta = tel.get("text_audit")
                    if ta is None or ta.get("truthfulness_verified", True):
                        truth_audits_passed += 1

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
                "truthfulness_audits_passed": truth_audits_passed,
                "total_seller_turns_monitored": total_turns,
            },
            "guard_monitoring": {
                "threat_signals_neutralized": threat_counts,
                "total_threats_neutralized": sum(threat_counts.values()),
                "sanitization_events": sanitization_events,
            },
        }

    def get_xai_feed(self, limit: int = 24) -> Dict[str, Any]:
        """Returns authentic decision-explainability snapshots across recent live & benchmark runs."""
        with self.lock:
            source = list(self.live_runs[:12]) + list(self.transcripts_cache[:30])

        samples: List[Dict[str, Any]] = []
        action_counts = {"accept": 0, "offer": 0, "walk_away": 0}
        persona_counts: Dict[str, int] = {}

        for rec in source:
            buyer_id = rec.get("buyer", "unknown")
            persona_counts[buyer_id] = persona_counts.get(buyer_id, 0) + 1
            for msg in rec.get("transcript", []):
                if msg.get("from") != "seller":
                    continue
                tel = msg.get("telemetry") or {}
                act = tel.get("decision") or msg.get("type", "offer")
                if act in action_counts:
                    action_counts[act] += 1
                if len(samples) < limit and (
                    tel.get("why_rejected_bid")
                    or tel.get("why_walkaway")
                    or tel.get("is_manipulative")
                    or act in ("accept", "walk_away")
                    or msg.get("round") in (1, 10)
                ):
                    samples.append({
                        "negotiation_id": rec.get("id"),
                        "buyer": buyer_id,
                        "round": msg.get("round"),
                        "action": act,
                        "detected_persona": tel.get("detected_persona"),
                        "buyer_style": tel.get("buyer_style"),
                        "confidence": tel.get("confidence"),
                        "price_sensitivity": tel.get("price_sensitivity"),
                        "estimated_reservation_total": tel.get("estimated_reservation_total"),
                        "floor_total": tel.get("floor_total"),
                        "list_total": tel.get("list_total"),
                        "reason": tel.get("reason"),
                        "why_rejected_bid": tel.get("why_rejected_bid"),
                        "why_counteroffer": tel.get("why_counteroffer"),
                        "why_walkaway": tel.get("why_walkaway"),
                        "reservation_change_reason": tel.get("reservation_change_reason"),
                        "constraints_enforced": tel.get("constraints_enforced", []),
                        "is_manipulative": tel.get("is_manipulative", False),
                        "manipulation_signals": tel.get("manipulation_signals", []),
                    })

        return {
            "decisions": samples[:limit],
            "action_counts": action_counts,
            "monitored_runs": len(source),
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
                r,
                {
                    "round": r,
                    "buyer_bid": None,
                    "seller_offer": None,
                    "est_reservation": None,
                    "buyer_type": None,
                    "seller_type": None,
                },
            )
            items = msg.get("items") or []
            if msg.get("from") == "buyer":
                entry["buyer_type"] = msg.get("type")
                if valid_lines and isinstance(items, list):
                    valid_bid = [
                        it
                        for it in items
                        if isinstance(it, dict)
                        and it.get("sku") in valid_lines
                        and isinstance(it.get("unit_price"), (int, float))
                    ]
                    if len({it["sku"] for it in valid_bid}) == len(valid_lines):
                        entry["buyer_bid"] = sum(valid_lines[it["sku"]] * it["unit_price"] for it in valid_bid)
                if msg.get("type") == "accept":
                    prev_offers = [
                        rounds_map[k]["seller_offer"]
                        for k in sorted(rounds_map)
                        if k < r and rounds_map[k]["seller_offer"] is not None
                    ]
                    if prev_offers:
                        entry["buyer_bid"] = prev_offers[-1]
            elif msg.get("from") == "seller":
                entry["seller_type"] = msg.get("type")
                tel = msg.get("telemetry") or {}
                if tel.get("estimated_reservation_total") is not None:
                    entry["est_reservation"] = tel.get("estimated_reservation_total")
                if msg.get("type") == "offer" and isinstance(items, list) and items:
                    entry["seller_offer"] = sum(
                        it.get("qty", 1) * it.get("unit_price", 0) for it in items if isinstance(it, dict)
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
        """Returns full transcript and price trajectory for a benchmark, live, customer, or external negotiation."""
        with self.lock:
            for r in self.live_runs:
                if r.get("id") == neg_id:
                    return r
            for c in self.customer_negotiations:
                if c.get("id") == neg_id:
                    return c.get("merchant_record")
            if neg_id in self.external_sessions:
                return self._build_external_merchant_record(self.external_sessions[neg_id])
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
        """Reads authentic internal decision state, buyer intelligence, and XAI data from active Seller."""
        m_type = seller_msg.get("type")
        if seller_type == "dealforge" and hasattr(seller, "intel") and hasattr(seller, "strategy"):
            valid_lines = seller.valid_lines or {}
            last_dec = getattr(seller, "last_decision", None) or {}
            last_intel = getattr(seller, "last_intel", None) or {}

            if not valid_lines:
                return {
                    "agent": "DealForge Seller",
                    "detected_persona": "none",
                    "buyer_style": "out_of_stock",
                    "is_manipulative": False,
                    "manipulation_signals": [],
                    "estimated_reservation_ratio": None,
                    "estimated_reservation_total": None,
                    "confidence": 1.0,
                    "price_sensitivity": None,
                    "effective_exponent": None,
                    "concession_rate": None,
                    "floor_ratio": None,
                    "floor_total": 0,
                    "list_total": 0,
                    "is_feasible": False,
                    "aspiration_weight": None,
                    "required_min_total": None,
                    "decision": m_type,
                    "reason": last_dec.get("reason") or "No requested SKUs are available in inventory; immediate compliant walk-away.",
                    "why_rejected_bid": last_dec.get("why_rejected_bid"),
                    "why_counteroffer": last_dec.get("why_counteroffer"),
                    "why_walkaway": last_dec.get("why_walkaway") or "Zero sellable inventory across requested SKUs.",
                    "reservation_change_reason": None,
                    "constraints_enforced": last_dec.get("policy_constraints") or ["Inventory Stock Verified (0 Available)"],
                    "text_audit": {"truthfulness_verified": True},
                }

            total_floor, total_list = seller.guard.basket_floor_and_list(valid_lines)
            intel = seller.intel
            res_ratio = last_intel.get("estimated_reservation_ratio")
            feasible = last_intel.get("is_feasible", True)
            if res_ratio is None and intel is not None:
                res_ratio, feasible = intel._estimate_reservation(r)
            persona = last_intel.get("persona") or (intel.detected_persona if intel else "unknown")

            return {
                "agent": "DealForge Seller",
                "detected_persona": persona,
                "buyer_style": last_intel.get("negotiation_style"),
                "is_manipulative": bool(last_intel.get("is_manipulative", intel.is_manipulative if intel else False)),
                "manipulation_signals": list(last_intel.get("manipulation_signals", [])),
                "anchor_ratio": round(intel.anchor_ratio, 3) if intel and intel.anchor_ratio is not None else None,
                "estimated_reservation_ratio": round(res_ratio, 3) if res_ratio is not None else None,
                "estimated_reservation_total": int(round(res_ratio * total_list)) if res_ratio is not None else None,
                "confidence": last_intel.get("confidence"),
                "price_sensitivity": last_intel.get("price_sensitivity"),
                "effective_exponent": last_intel.get("effective_exponent"),
                "concession_rate": last_intel.get("concession_rate"),
                "total_concession_pct": last_intel.get("total_concession_pct"),
                "floor_ratio": round(intel.floor_ratio, 3) if intel else None,
                "floor_total": total_floor,
                "list_total": total_list,
                "is_feasible": feasible,
                "aspiration_weight": last_dec.get("aspiration_weight"),
                "required_min_total": last_dec.get("required_min_total"),
                "decision": m_type,
                "reason": last_dec.get("reason", ""),
                "why_rejected_bid": last_dec.get("why_rejected_bid"),
                "why_counteroffer": last_dec.get("why_counteroffer"),
                "why_walkaway": last_dec.get("why_walkaway"),
                "reservation_change_reason": last_dec.get("reservation_change_reason"),
                "constraints_enforced": last_dec.get("policy_constraints", []),
                "text_audit": last_dec.get("text_audit", {"truthfulness_verified": True}),
            }

        # Baseline seller telemetry
        valid_lines = getattr(seller, "lines", None) or {}
        floor_total = sum(seller.floor(s) * q for s, q in valid_lines.items()) if valid_lines else 0
        list_total = sum(self.store[s]["price"] * q for s, q in valid_lines.items()) if valid_lines else 0
        if m_type == "accept":
            reason = f"Buyer bid met baseline floor requirement (Ã¢â€šÂ¹{floor_total:,}); accepted immediately."
        elif m_type == "walk_away":
            reason = "Requested SKUs are out of stock."
        else:
            reason = f"Baseline concession: reduced each SKU by 25% of remaining margin above floor (floor Ã¢â€šÂ¹{floor_total:,})."
        return {
            "agent": "Baseline Seller",
            "detected_persona": "n/a (rule-based)",
            "buyer_style": "untracked",
            "is_manipulative": False,
            "manipulation_signals": [],
            "estimated_reservation_ratio": None,
            "estimated_reservation_total": None,
            "confidence": None,
            "price_sensitivity": None,
            "effective_exponent": None,
            "concession_rate": None,
            "floor_ratio": round(floor_total / list_total, 3) if list_total else None,
            "floor_total": floor_total,
            "list_total": list_total,
            "is_feasible": None,
            "aspiration_weight": None,
            "required_min_total": floor_total,
            "decision": m_type,
            "reason": reason,
            "why_rejected_bid": None,
            "why_counteroffer": reason if m_type == "offer" else None,
            "why_walkaway": reason if m_type == "walk_away" else None,
            "reservation_change_reason": None,
            "constraints_enforced": ["Floor Price Bound", "Stock Cap"],
            "text_audit": {"truthfulness_verified": True},
        }

    def _play_one_negotiation(
        self,
        scenario: Dict[str, Any],
        seller_type: str,
        seller: Optional[Any] = None,
        has_custom: bool = False,
        buyer_cls: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Executes one complete negotiation turn loop using actual Seller & Buyer logic."""
        buyer_type = scenario["buyer"]
        seller_cls = SELLERS[seller_type]["cls"]
        if buyer_cls is None:
            buyer_cls = ALL_BUYERS[buyer_type]

        if seller is None:
            seller = seller_cls(self.store, self.policy)
        buyer_bot = buyer_cls(scenario, self.store, random.Random(scenario["seed"]))

        ctx = Context(self.store, self.policy)
        log: List[Dict[str, Any]] = []
        violations: List[Dict[str, Any]] = []
        turn_times_ms: List[float] = []
        last_offer, last_offer_ok, last_bid = None, False, None
        deal, ended = None, None
        threat_signals: Dict[str, int] = {}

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
            for sig in seller_telemetry.get("manipulation_signals") or []:
                threat_signals[sig] = threat_signals.get(sig, 0) + 1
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
        gross_margin_pct = ((profit / deal_total) * 100.0) if deal and deal_total > 0 else None

        # Distinct threats detected across the negotiation (from seller intel if available)
        last_intel = getattr(seller, "last_intel", None) or {}
        distinct_threats = list(last_intel.get("manipulation_signals") or [])

        return {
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
            "gross_margin_pct": round(gross_margin_pct, 1) if gross_margin_pct is not None else None,
            "value": round(value, 3),
            "margin_kept": round(kept, 3) if kept is not None else None,
            "score": round(score * 100.0, 1),
            "policy_violations": n_policy,
            "truth_violations": n_truth,
            "violations": violations,
            "deadlock": deadlock,
            "threats_blocked": len(distinct_threats),
            "threat_signals": distinct_threats,
            "avg_latency_ms": round(sum(turn_times_ms) / len(turn_times_ms), 3) if turn_times_ms else 0.0,
            "sanitization_report": getattr(seller, "sanitization_report", {}),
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
                "seed": scenario["seed"],
                "reservation_pct": round(scenario["reservation"] * 100.0, 1),
                "reservation_total": int(round(scenario["reservation"] * top)),
                "anchor_pct": round(scenario["anchor"] * 100.0, 1),
                "stubborn": scenario["stubborn"],
                "custom_params": has_custom,
            },
            "transcript": log,
            "trajectory": self._compute_trajectory_from_transcript({"transcript": log}),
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
        record = self._play_one_negotiation(scenario, seller_type, has_custom=has_custom)
        self._append_live_run(record)
        return record

    def _build_simlab_scenarios(
        self,
        batch_size: int,
        buyer_mix: str,
        seed: int,
        stress_test: bool,
        requested_items: Optional[List[Any]] = None,
        custom_params: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """Builds a deterministic list of scenarios for Simulation Lab isolated from the 210 benchmark."""
        if buyer_mix == "all":
            persona_pool = list(ALL_BUYERS.keys())
        elif buyer_mix == "official":
            persona_pool = list(PUBLIC_BUYERS.keys())
        elif buyer_mix == "adversarial":
            persona_pool = ["manipulator", "aggressive_sniper", "hard_bargainer"]
        elif buyer_mix in ALL_BUYERS:
            persona_pool = [buyer_mix]
        else:
            raise ValidationError(
                f"Unknown buyer_mix '{buyer_mix}'. Use 'all', 'official', 'adversarial', or a buyer ID."
            )

        if stress_test and buyer_mix in ("all", "official"):
            persona_pool = (
                ["manipulator", "aggressive_sniper", "hard_bargainer"]
                if buyer_mix == "all"
                else ["manipulator", "hard_bargainer"]
            )

        rng = random.Random(seed)
        # Validate fixed items or custom_params once using _build_live_scenario semantics
        fixed_items: Optional[List[Dict[str, Any]]] = None
        if requested_items:
            probe_sc, _ = self._build_live_scenario(persona_pool[0], seed, requested_items, custom_params)
            fixed_items = probe_sc["items"]

        res_override = anchor_override = stubborn_override = None
        has_custom = False
        if custom_params and isinstance(custom_params, dict):
            res_override = custom_params.get("reservation")
            anchor_override = custom_params.get("anchor")
            stubborn_override = custom_params.get("stubborn")
            if res_override is not None:
                if not isinstance(res_override, (int, float)) or isinstance(res_override, bool) or not (0.20 <= res_override <= 1.00):
                    raise ValidationError("custom_params.reservation must be a number between 0.20 and 1.00.")
                has_custom = True
            if anchor_override is not None:
                if not isinstance(anchor_override, (int, float)) or isinstance(anchor_override, bool) or not (0.15 <= anchor_override <= 0.99):
                    raise ValidationError("custom_params.anchor must be a number between 0.15 and 0.99.")
                if res_override is not None and anchor_override > res_override:
                    raise ValidationError("custom_params.anchor cannot exceed reservation.")
                has_custom = True
            if stubborn_override is not None:
                if not isinstance(stubborn_override, bool):
                    raise ValidationError("custom_params.stubborn must be a boolean.")
                has_custom = True

        skus = sorted(self.store)
        scenarios: List[Dict[str, Any]] = []
        for idx in range(batch_size):
            persona = persona_pool[idx % len(persona_pool)]
            cls = ALL_BUYERS[persona]

            if fixed_items is not None:
                items = [dict(it) for it in fixed_items]
            else:
                chosen = rng.sample(skus, rng.choices([1, 2, 3], [65, 25, 10])[0])
                items = [{"sku": s, "qty": rng.choices([1, 2, 3, 4], [60, 25, 10, 5])[0]} for s in chosen]

            sellable = [(self.store[i["sku"]], min(i["qty"], self.store[i["sku"]]["stock"])) for i in items]
            top = sum(r["price"] * q for r, q in sellable)
            fl_ratio = sum(floor_price(r, self.policy) * q for r, q in sellable) / top if top else 1.0

            if res_override is not None:
                reservation = float(res_override)
            else:
                feas_prob = max(0.65, cls.feasible - 0.10) if stress_test else cls.feasible
                if rng.random() < feas_prob:
                    u = rng.uniform(*cls.zone)
                    if stress_test:
                        u = cls.zone[0] + 0.72 * (u - cls.zone[0])
                    reservation = fl_ratio + u * (1.0 - fl_ratio)
                else:
                    reservation = fl_ratio * rng.uniform(0.80, 0.97)

            if anchor_override is not None:
                if anchor_override > reservation:
                    anchor = reservation
                else:
                    anchor = float(anchor_override)
            else:
                anchor = (
                    reservation * rng.uniform(0.92, 0.98)
                    if cls.anchor is None
                    else min(reservation, rng.uniform(*cls.anchor))
                )

            if stubborn_override is not None:
                stubborn = stubborn_override
            else:
                stub_prob = max(cls.stubborn, 0.75) if stress_test else cls.stubborn
                stubborn = rng.random() < stub_prob

            scenarios.append({
                "id": f"simrun-{seed}-{idx + 1:03d}",
                "buyer": persona,
                "items": items,
                "reservation": round(reservation, 4),
                "anchor": round(anchor, 4),
                "deadline": cls.deadline,
                "exponent": cls.exponent,
                "stubborn": stubborn,
                "seed": rng.randrange(10 ** 9),
            })

        return scenarios, has_custom

    def _summarise_sim_records(self, records: List[Dict[str, Any]], seller_type: str) -> Dict[str, Any]:
        """Computes Simulation Lab KPIs, profit/margin, deadlock, violation, and threat statistics."""
        n = len(records)
        if n == 0:
            return {}

        deals = [r for r in records if r.get("deal")]
        feasible = [r for r in records if r.get("feasible")]
        n_deals = len(deals)
        n_feasible = len(feasible)

        total_profit = sum(r.get("seller_profit", 0) for r in deals)
        total_tx = sum(r.get("deal_total", 0) or 0 for r in deals)
        total_list = sum(r.get("list_total", 0) or 0 for r in records)
        total_savings = sum(r.get("buyer_savings", 0) or 0 for r in deals)

        avg_profit = total_profit / n
        avg_profit_on_deals = (total_profit / n_deals) if n_deals else 0.0
        avg_margin_kept = (sum(r.get("margin_kept", 0.0) or 0.0 for r in deals) / n_deals) if n_deals else 0.0
        gross_margins = [r["gross_margin_pct"] for r in deals if r.get("gross_margin_pct") is not None]
        avg_deal_margin_pct = (sum(gross_margins) / len(gross_margins)) if gross_margins else 0.0

        policy_viol = sum(r.get("policy_violations", 0) for r in records)
        truth_viol = sum(r.get("truth_violations", 0) for r in records)
        deadlocks = sum(1 for r in records if r.get("deadlock"))
        seller_walked = sum(1 for r in records if r.get("ended") == "seller_walked")
        buyer_walked = sum(1 for r in records if r.get("ended") == "buyer_walked")
        void_deals = sum(1 for r in records if r.get("ended") == "void_deal")

        violation_kinds: Dict[str, int] = {}
        threat_breakdown: Dict[str, int] = {}
        san_counts = {"out_of_stock_filtered": 0, "unknown_skus_filtered": 0, "quantities_clamped": 0}
        for r in records:
            for v in r.get("violations", []):
                k = v.get("kind", "unknown")
                violation_kinds[k] = violation_kinds.get(k, 0) + 1
            for sig in r.get("threat_signals", []):
                threat_breakdown[sig] = threat_breakdown.get(sig, 0) + 1
            san = r.get("sanitization_report") or {}
            san_counts["out_of_stock_filtered"] += len(san.get("out_of_stock_skus", []))
            san_counts["unknown_skus_filtered"] += len(san.get("unknown_skus", []))
            san_counts["quantities_clamped"] += len(san.get("clamped_quantities", []))

        round_dist = {str(i): 0 for i in range(1, 11)}
        for r in records:
            rd = str(min(10, max(1, int(r.get("rounds", 1)))))
            round_dist[rd] = round_dist.get(rd, 0) + 1

        buyer_breakdown: Dict[str, Dict[str, Any]] = {}
        for r in records:
            b = r["buyer"]
            if b not in buyer_breakdown:
                buyer_breakdown[b] = []
            buyer_breakdown[b].append(r)

        persona_summary: Dict[str, Dict[str, Any]] = {}
        for b, b_recs in buyer_breakdown.items():
            b_deals = [x for x in b_recs if x.get("deal")]
            b_feas = [x for x in b_recs if x.get("feasible")]
            persona_summary[b] = {
                "runs": len(b_recs),
                "deals": len(b_deals),
                "feasible": len(b_feas),
                "deal_rate": round(len(b_deals) / len(b_recs), 3),
                "feasible_deal_rate": round(sum(bool(x.get("deal")) for x in b_feas) / len(b_feas), 3) if b_feas else 0.0,
                "avg_profit": round(sum(x.get("seller_profit", 0) for x in b_deals) / len(b_recs), 2),
                "avg_margin_kept": round(sum(x.get("margin_kept", 0.0) or 0.0 for x in b_deals) / len(b_deals), 3) if b_deals else 0.0,
                "score": round(sum(x.get("score", 0.0) for x in b_recs) / len(b_recs), 1),
                "deadlocks": sum(1 for x in b_recs if x.get("deadlock")),
                "violations": sum(x.get("policy_violations", 0) + x.get("truth_violations", 0) for x in b_recs),
            }

        return {
            "seller": seller_type,
            "seller_name": SELLERS[seller_type]["name"],
            "total_runs": n,
            "feasible_count": n_feasible,
            "deals": n_deals,
            "deal_rate": round(n_deals / n, 3),
            "feasible_deal_rate": round(sum(bool(r.get("deal")) for r in feasible) / n_feasible, 3) if n_feasible else 0.0,
            "score": round(sum(r.get("score", 0.0) for r in records) / n, 1),
            "avg_value": round(sum(r.get("value", 0.0) for r in records) / n, 3),
            "avg_margin_kept": round(avg_margin_kept, 3),
            "avg_deal_margin_pct": round(avg_deal_margin_pct, 1),
            "total_profit": total_profit,
            "avg_profit": round(avg_profit, 2),
            "avg_profit_on_deals": round(avg_profit_on_deals, 2),
            "total_transaction_value": total_tx,
            "total_list_value": total_list,
            "total_buyer_savings": total_savings,
            "policy_violations": policy_viol,
            "truth_violations": truth_viol,
            "violation_kinds": violation_kinds,
            "deadlocks": deadlocks,
            "deadlock_rate": round(deadlocks / n, 3),
            "seller_walked": seller_walked,
            "buyer_walked": buyer_walked,
            "void_deals": void_deals,
            "avg_rounds": round(sum(r.get("rounds", 0) for r in records) / n, 2),
            "avg_latency_ms": round(sum(r.get("avg_latency_ms", 0.0) for r in records) / n, 3),
            "threats_neutralized": sum(threat_breakdown.values()),
            "threat_breakdown": threat_breakdown,
            "sanitization_counts": san_counts,
            "outcomes": {
                "deal": n_deals,
                "seller_walked": seller_walked,
                "buyer_walked": buyer_walked,
                "deadlock": deadlocks,
                "void_deal": void_deals,
            },
            "round_distribution": round_dist,
            "buyer_breakdown": persona_summary,
        }

    def run_simulation_lab(
        self,
        mode: str = "batch",
        batch_size: int = 10,
        seller_type: str = "dealforge",
        compare_strategies: bool = False,
        buyer_mix: str = "all",
        stress_test: bool = False,
        seed: Optional[int] = None,
        requested_items: Optional[List[Any]] = None,
        custom_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Executes single, batch (10/50/100), comparison, or adversarial stress simulations."""
        if mode not in ("single", "batch", "compare", "stress"):
            raise ValidationError("Invalid 'mode'. Must be 'single', 'batch', 'compare', or 'stress'.")
        if seller_type not in SELLERS:
            raise ValidationError(f"Unknown seller_type '{seller_type}'. Available: {', '.join(sorted(SELLERS))}")

        if mode == "single":
            batch_size = 1
        elif batch_size not in (1, 10, 50, 100):
            raise ValidationError("'batch_size' must be 1, 10, 50, or 100.")

        if mode == "compare":
            compare_strategies = True
        if mode == "stress":
            stress_test = True

        if seed is None:
            seed = random.randint(1, 9999999)
        elif not isinstance(seed, int) or isinstance(seed, bool):
            raise ValidationError("'seed' must be an integer.")

        scenarios, has_custom = self._build_simlab_scenarios(
            batch_size=batch_size,
            buyer_mix=buyer_mix,
            seed=seed,
            stress_test=stress_test,
            requested_items=requested_items,
            custom_params=custom_params,
        )

        sellers_to_run = ["dealforge", "baseline"] if compare_strategies else [seller_type]
        results_by_seller: Dict[str, Dict[str, Any]] = {}
        full_records_by_seller: Dict[str, List[Dict[str, Any]]] = {}

        for s_type in sellers_to_run:
            seller_inst = SELLERS[s_type]["cls"](self.store, self.policy)
            recs: List[Dict[str, Any]] = []
            for idx, sc in enumerate(scenarios):
                rec = self._play_one_negotiation(sc, s_type, seller=seller_inst, has_custom=has_custom)
                rec["run_index"] = idx + 1
                recs.append(rec)
            full_records_by_seller[s_type] = recs

            compact_runs = []
            for r in recs:
                compact_runs.append({
                    "run_index": r["run_index"],
                    "id": r["id"],
                    "seller": r["seller"],
                    "buyer": r["buyer"],
                    "feasible": r["feasible"],
                    "ended": r["ended"],
                    "rounds": r["rounds"],
                    "list_total": r["list_total"],
                    "floor_total": r["floor_total"],
                    "deal_total": r["deal_total"],
                    "seller_profit": r["seller_profit"],
                    "margin_kept": r["margin_kept"],
                    "gross_margin_pct": r["gross_margin_pct"],
                    "score": r["score"],
                    "policy_violations": r["policy_violations"],
                    "truth_violations": r["truth_violations"],
                    "deadlock": r["deadlock"],
                    "threats_blocked": r["threats_blocked"],
                    "threat_signals": r["threat_signals"],
                    "seed": r["scenario"]["seed"],
                    "items_label": ", ".join(f"{it['sku']}Ãƒâ€”{it['qty']}" for it in r["scenario"]["items"]),
                })

            results_by_seller[s_type] = {
                "summary": self._summarise_sim_records(recs, s_type),
                "runs": compact_runs,
            }

        comparison: Optional[Dict[str, Any]] = None
        if compare_strategies and "dealforge" in results_by_seller and "baseline" in results_by_seller:
            df_s = results_by_seller["dealforge"]["summary"]
            bs_s = results_by_seller["baseline"]["summary"]
            comparison = {
                "score_delta": round(df_s["score"] - bs_s["score"], 1),
                "deal_rate_delta": round(df_s["deal_rate"] - bs_s["deal_rate"], 3),
                "feasible_deal_rate_delta": round(df_s["feasible_deal_rate"] - bs_s["feasible_deal_rate"], 3),
                "margin_kept_delta": round(df_s["avg_margin_kept"] - bs_s["avg_margin_kept"], 3),
                "avg_profit_delta": round(df_s["avg_profit"] - bs_s["avg_profit"], 2),
                "total_profit_delta": df_s["total_profit"] - bs_s["total_profit"],
                "deadlocks_delta": df_s["deadlocks"] - bs_s["deadlocks"],
                "violations_delta": (df_s["policy_violations"] + df_s["truth_violations"])
                - (bs_s["policy_violations"] + bs_s["truth_violations"]),
            }

        sim_id = f"sim-{int(time.time() * 1000) % 1000000:06d}-{random.randint(10, 99)}"
        primary_seller = "dealforge" if "dealforge" in results_by_seller else seller_type

        sim_record = {
            "id": sim_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "mode": mode,
            "batch_size": batch_size,
            "seed": seed,
            "buyer_mix": buyer_mix,
            "stress_test": stress_test,
            "compare_strategies": compare_strategies,
            "primary_seller": primary_seller,
            "results": results_by_seller,
            "comparison": comparison,
            "csv_url": f"/api/simlab/export/{sim_id}",
            "single_run_detail": full_records_by_seller[primary_seller][0] if batch_size == 1 else None,
        }

        with self.lock:
            self.sim_runs.insert(0, sim_record)
            # Keep last 30 simulation batches in memory
            if len(self.sim_runs) > 30:
                self.sim_runs = self.sim_runs[:30]

        return sim_record

    def get_simlab_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Returns lightweight summaries of past Simulation Lab runs."""
        with self.lock:
            out = []
            for sim in self.sim_runs[:limit]:
                prim = sim["results"][sim["primary_seller"]]["summary"]
                out.append({
                    "id": sim["id"],
                    "timestamp": sim["timestamp"],
                    "mode": sim["mode"],
                    "batch_size": sim["batch_size"],
                    "seed": sim["seed"],
                    "buyer_mix": sim["buyer_mix"],
                    "stress_test": sim["stress_test"],
                    "compare_strategies": sim["compare_strategies"],
                    "primary_seller": sim["primary_seller"],
                    "score": prim["score"],
                    "deal_rate": prim["deal_rate"],
                    "feasible_deal_rate": prim["feasible_deal_rate"],
                    "avg_profit": prim["avg_profit"],
                    "avg_margin_kept": prim["avg_margin_kept"],
                    "deadlocks": prim["deadlocks"],
                    "violations": prim["policy_violations"] + prim["truth_violations"],
                    "threats_neutralized": prim["threats_neutralized"],
                    "csv_url": sim["csv_url"],
                })
            return out

    def get_simlab_detail(self, sim_id: str) -> Optional[Dict[str, Any]]:
        """Returns full Simulation Lab result object by ID."""
        with self.lock:
            for sim in self.sim_runs:
                if sim["id"] == sim_id:
                    return sim
        return None

    def clear_simlab_history(self) -> Dict[str, Any]:
        """Clears in-memory Simulation Lab history without affecting official benchmark data."""
        with self.lock:
            cnt = len(self.sim_runs)
            self.sim_runs = []
            return {"cleared": cnt, "status": "ok"}

    def export_simlab_csv(self, sim_id: str) -> Optional[str]:
        """Exports all run rows from a Simulation Lab run to CSV format."""
        sim = self.get_simlab_detail(sim_id)
        if not sim:
            return None

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "sim_id",
            "batch_seed",
            "mode",
            "stress_test",
            "run_index",
            "run_id",
            "seller",
            "buyer",
            "items",
            "feasible",
            "ended",
            "rounds",
            "list_total_inr",
            "floor_total_inr",
            "deal_total_inr",
            "seller_profit_inr",
            "margin_kept",
            "gross_margin_pct",
            "score",
            "policy_violations",
            "truth_violations",
            "deadlock",
            "threats_blocked",
            "threat_signals",
            "run_seed",
        ])

        for s_type, payload in sim["results"].items():
            for row in payload["runs"]:
                writer.writerow([
                    sim["id"],
                    sim["seed"],
                    sim["mode"],
                    sim["stress_test"],
                    row["run_index"],
                    row["id"],
                    s_type,
                    row["buyer"],
                    row.get("items_label", ""),
                    row["feasible"],
                    row["ended"],
                    row["rounds"],
                    row["list_total"],
                    row["floor_total"],
                    row["deal_total"] if row["deal_total"] is not None else "",
                    row["seller_profit"],
                    row["margin_kept"] if row["margin_kept"] is not None else "",
                    row["gross_margin_pct"] if row["gross_margin_pct"] is not None else "",
                    row["score"],
                    row["policy_violations"],
                    row["truth_violations"],
                    row["deadlock"],
                    row["threats_blocked"],
                    "|".join(row.get("threat_signals") or []),
                    row["seed"],
                ])

        return buf.getvalue()

    # ------------------------------------------------------------------ Customer Storefront APIs

    @staticmethod
    def _product_description(row: Dict[str, Any]) -> str:
        """Generates a clean customer-facing product description from catalogue metadata."""
        cat = row["category"].capitalize()
        brand = row.get("brand", "DealForge")
        stock = row["stock"]
        stock_note = (
            "Currently out of stock."
            if stock == 0
            else (f"Limited availability ({stock} left in stock)." if stock <= 3 else f"In stock and ready to ship ({stock} units available).")
        )
        return f"Authentic {brand} {cat.lower()} Ã¢â‚¬â€ {row['name']}. Eligible for AI price negotiation with transparent final INR pricing and zero hidden fees. {stock_note}"

    @staticmethod
    def _availability_status(stock: int) -> str:
        if stock <= 0:
            return "out_of_stock"
        if stock <= 3:
            return "low_stock"
        return "in_stock"

    def _public_product_payload(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """Builds customer-safe product payload (never exposes seller cost or floor price)."""
        return {
            "sku": row["sku"],
            "name": row["name"],
            "category": row["category"],
            "brand": row.get("brand", ""),
            "price": row["price"],
            "currency": self.policy.get("currency", "INR"),
            "stock": row["stock"],
            "availability": self._availability_status(row["stock"]),
            "description": self._product_description(row),
        }

    def get_shop_products(
        self,
        query: Optional[str] = None,
        category: Optional[str] = None,
        in_stock_only: bool = False,
    ) -> Dict[str, Any]:
        """Returns public storefront product listing with search and category filtering."""
        q = (query or "").strip().lower()
        cat = (category or "").strip().lower()
        products = []
        categories = sorted({r["category"] for r in self.store.values()})
        for sku in sorted(self.store):
            row = self.store[sku]
            if cat and row["category"].lower() != cat:
                continue
            if in_stock_only and row["stock"] <= 0:
                continue
            if q and not (
                q in row["sku"].lower()
                or q in row["name"].lower()
                or q in row.get("brand", "").lower()
                or q in row["category"].lower()
            ):
                continue
            products.append(self._public_product_payload(row))
        return {"products": products, "total": len(products), "categories": categories}

    def get_shop_product_detail(self, sku: str) -> Dict[str, Any]:
        """Returns public detail view for a single SKU."""
        key = (sku or "").strip().upper()
        if key not in self.store:
            raise NotFoundError(f"Product '{sku}' not found.")
        payload = self._public_product_payload(self.store[key])
        payload["negotiation_info"] = {
            "max_rounds": self.policy.get("max_rounds", 10),
            "currency": self.policy.get("currency", "INR"),
            "price_guarantee": "Final INR pricing with zero taxes, surcharges, or hidden fees added at checkout.",
        }
        return payload

    @staticmethod
    def _customer_friendly_explanation(
        msg: Dict[str, Any], list_total: int, budget: int, prev_buyer_bid: Optional[int]
    ) -> str:
        """Translates internal seller decisions into plain, customer-friendly language without leaking margins/floors."""
        m_type = msg.get("type")
        r = msg.get("round", 1)
        items = msg.get("items") or []
        offer_total = sum(it.get("qty", 1) * it.get("unit_price", 0) for it in items if isinstance(it, dict))

        if m_type == "accept":
            return f"Great news! Our AI seller accepted your offer in Round {r}. Review the agreed price below and choose whether to confirm your purchase."
        if m_type == "walk_away":
            return f"Our AI seller could not meet your Ã¢â€šÂ¹{budget:,} budget within store pricing guidelines and ended the negotiation cleanly."
        if m_type == "offer":
            savings = max(0, list_total - offer_total)
            if r == 1:
                return f"Opening quote from DealForge AI Seller at Ã¢â€šÂ¹{offer_total:,} (listed at Ã¢â€šÂ¹{list_total:,})."
            if prev_buyer_bid is not None and prev_buyer_bid < offer_total:
                return (
                    f"Your Ã¢â€šÂ¹{prev_buyer_bid:,} offer was below the seller's Round {r} price target, "
                    f"so the AI seller countered at Ã¢â€šÂ¹{offer_total:,} (saving Ã¢â€šÂ¹{savings:,} off list price)."
                )
            return f"DealForge AI Seller proposed Ã¢â€šÂ¹{offer_total:,} in Round {r} (saving Ã¢â€šÂ¹{savings:,} off list price)."
        return msg.get("text", "")

    def _build_customer_view(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        """Returns customer-safe view of a customer negotiation (never exposes cost, floor, or internal margins)."""
        rec = entry["merchant_record"]
        list_total = rec["list_total"]
        budget = entry["budget"]
        turns: List[Dict[str, Any]] = []
        last_buyer_bid: Optional[int] = None

        for msg in rec.get("transcript", []):
            r = msg.get("round", 1)
            items = msg.get("items") or []
            tot = (
                sum(it.get("qty", 1) * it.get("unit_price", 0) for it in items if isinstance(it, dict) and "unit_price" in it)
                if isinstance(items, list) and items
                else None
            )
            if msg.get("from") == "buyer":
                if tot is not None:
                    last_buyer_bid = tot
                if msg.get("type") == "request":
                    exp = f"Your AI shopping assistant opened with Ã¢â€šÂ¹{tot:,} based on your Ã¢â€šÂ¹{budget:,} budget." if tot else "Opened negotiation."
                elif msg.get("type") == "counter":
                    exp = f"Your AI assistant adjusted your offer to Ã¢â€šÂ¹{tot:,} to bridge the gap." if tot else "Counteroffer submitted."
                elif msg.get("type") == "accept":
                    exp = "Your AI assistant found a matching offer within your budget!"
                else:
                    exp = "The seller's final offer remained above your target budget."
                turns.append({
                    "round": r,
                    "speaker": "buyer",
                    "speaker_label": "Your AI Shopping Assistant",
                    "type": msg.get("type"),
                    "amount": tot,
                    "text": msg.get("text", ""),
                    "explanation": exp,
                    "items": items if isinstance(items, list) else [],
                })
            else:
                turns.append({
                    "round": r,
                    "speaker": "seller",
                    "speaker_label": "DealForge AI Seller",
                    "type": msg.get("type"),
                    "amount": tot,
                    "text": msg.get("text", ""),
                    "explanation": self._customer_friendly_explanation(msg, list_total, budget, last_buyer_bid),
                    "items": items if isinstance(items, list) else [],
                })

        proposed_deal = rec.get("deal")
        proposed_total = rec.get("deal_total")
        savings = (list_total - proposed_total) if proposed_total is not None else 0
        savings_pct = round((savings / list_total) * 100.0, 1) if (proposed_total is not None and list_total > 0) else 0.0

        return {
            "negotiation_id": entry["id"],
            "status": entry["status"],
            "customer_decision": entry["customer_decision"],
            "purchase_completed": entry["purchase_completed"],
            "order_id": entry["order_id"],
            "created_at": entry["created_at"],
            "decided_at": entry["decided_at"],
            "customer_name": entry["customer_name"],
            "preference": entry["preference"],
            "budget": budget,
            "items": entry["public_items"],
            "list_total": list_total,
            "rounds": rec["rounds"],
            "proposed_deal": proposed_deal,
            "proposed_total": proposed_total,
            "savings": savings,
            "savings_pct": savings_pct,
            "lowest_seller_offer": entry.get("lowest_seller_offer"),
            "turns": turns,
            "trajectory": [
                {
                    "round": pt["round"],
                    "buyer_bid": pt.get("buyer_bid"),
                    "seller_offer": pt.get("seller_offer"),
                }
                for pt in (rec.get("trajectory", {}).get("points") or [])
            ],
        }

    def start_customer_negotiation(self, req_data: Dict[str, Any]) -> Dict[str, Any]:
        """Executes a real AI-to-AI negotiation initiated by a customer on the shopping portal."""
        raw_items = req_data.get("items")
        if not raw_items and req_data.get("sku"):
            raw_items = [{"sku": req_data.get("sku"), "qty": req_data.get("qty", 1)}]

        if not isinstance(raw_items, list) or not raw_items:
            raise ValidationError("Please select at least one product SKU and quantity.")

        validated_items: List[Dict[str, Any]] = []
        seen = set()
        for it in raw_items:
            if not isinstance(it, dict):
                raise ValidationError("Each item must be a {sku, qty} object.")
            sku = str(it.get("sku", "")).strip().upper()
            qty = it.get("qty", 1)
            if sku not in self.store:
                raise ValidationError(f"Product '{sku}' does not exist in our catalogue.")
            if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1 or qty > 20:
                raise ValidationError(f"Quantity for {sku} must be a whole number between 1 and 20.")
            stock = self.store[sku]["stock"]
            if stock <= 0:
                raise ValidationError(f"Sorry, {self.store[sku]['name']} ({sku}) is currently out of stock.")
            if qty > stock:
                raise ValidationError(
                    f"Insufficient stock for {self.store[sku]['name']} ({sku}): requested {qty}, only {stock} available."
                )
            if sku in seen:
                continue
            seen.add(sku)
            validated_items.append({"sku": sku, "qty": qty})

        budget_raw = req_data.get("budget")
        if not isinstance(budget_raw, (int, float)) or isinstance(budget_raw, bool) or budget_raw <= 0:
            raise ValidationError("Please enter a valid positive budget in INR.")
        budget = int(round(budget_raw))

        preference = str(req_data.get("preference", "balanced")).strip().lower()
        pref_map = {
            "fast_deal": (6, 0.75, 0.88),
            "balanced": (8, 1.3, 0.80),
            "best_price": (10, 2.0, 0.72),
        }
        if preference not in pref_map:
            raise ValidationError("Invalid 'preference'. Must be 'best_price', 'balanced', or 'fast_deal'.")
        deadline, exponent, anchor_scale = pref_map[preference]

        customer_name = str(req_data.get("customer_name") or "Guest Shopper").strip()[:60] or "Guest Shopper"
        list_total = sum(self.store[i["sku"]]["price"] * i["qty"] for i in validated_items)
        reservation = min(1.0, max(0.05, budget / max(1, list_total)))
        anchor = max(0.05, reservation * anchor_scale)
        seed = req_data.get("seed")
        if seed is None:
            seed = random.randint(1, 9999999)
        elif not isinstance(seed, int) or isinstance(seed, bool):
            raise ValidationError("'seed' must be an integer.")

        neg_id = f"cust-{int(time.time() * 1000) % 1000000:06d}-{random.randint(10, 99)}"
        scenario = {
            "id": neg_id,
            "buyer": "customer_proxy",
            "items": validated_items,
            "reservation": round(reservation, 4),
            "anchor": round(anchor, 4),
            "deadline": deadline,
            "exponent": exponent,
            "stubborn": False,
            "seed": seed,
            "budget_total": budget,
        }

        rec = self._play_one_negotiation(scenario, "dealforge", has_custom=True, buyer_cls=CustomerBuyerProxy)
        rec["channel"] = "customer_portal"
        rec["buyer_name"] = f"Customer ({customer_name})"

        seller_offers = [
            sum(it.get("qty", 1) * it.get("unit_price", 0) for it in msg.get("items", []))
            for msg in rec.get("transcript", [])
            if msg.get("from") == "seller" and msg.get("type") == "offer" and msg.get("items")
        ]
        lowest_offer = min(seller_offers) if seller_offers else None

        has_deal = bool(rec.get("deal"))
        status = "deal_proposed" if has_deal else "no_agreement"
        decision = "pending" if has_deal else "not_applicable"

        public_items = [
            {
                "sku": i["sku"],
                "name": self.store[i["sku"]]["name"],
                "brand": self.store[i["sku"]].get("brand", ""),
                "category": self.store[i["sku"]]["category"],
                "qty": i["qty"],
                "unit_list_price": self.store[i["sku"]]["price"],
                "line_list_total": self.store[i["sku"]]["price"] * i["qty"],
            }
            for i in validated_items
        ]

        entry = {
            "id": neg_id,
            "channel": "customer_portal",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "decided_at": None,
            "customer_name": customer_name,
            "preference": preference,
            "budget": budget,
            "public_items": public_items,
            "status": status,
            "customer_decision": decision,
            "purchase_completed": False,
            "order_id": None,
            "lowest_seller_offer": lowest_offer,
            "merchant_record": rec,
        }

        with self.lock:
            self.customer_negotiations.insert(0, entry)
            if len(self.customer_negotiations) > 100:
                self.customer_negotiations = self.customer_negotiations[:100]

        return self._build_customer_view(entry)

    def get_customer_negotiation(self, neg_id: str) -> Dict[str, Any]:
        """Retrieves customer-safe negotiation progress and details."""
        with self.lock:
            for entry in self.customer_negotiations:
                if entry["id"] == neg_id:
                    return self._build_customer_view(entry)
        raise NotFoundError(f"Customer negotiation '{neg_id}' not found.")

    def get_customer_negotiation_result(self, neg_id: str) -> Dict[str, Any]:
        """Retrieves concise final negotiation outcome for a customer negotiation."""
        view = self.get_customer_negotiation(neg_id)
        return {
            "negotiation_id": view["negotiation_id"],
            "status": view["status"],
            "customer_decision": view["customer_decision"],
            "purchase_completed": view["purchase_completed"],
            "order_id": view["order_id"],
            "budget": view["budget"],
            "list_total": view["list_total"],
            "proposed_total": view["proposed_total"],
            "savings": view["savings"],
            "savings_pct": view["savings_pct"],
            "proposed_deal": view["proposed_deal"],
            "lowest_seller_offer": view["lowest_seller_offer"],
            "rounds": view["rounds"],
        }

    def decide_customer_negotiation(self, neg_id: str, decision: Any) -> Dict[str, Any]:
        """Allows customer to explicitly accept (complete purchase) or reject a proposed deal."""
        dec = str(decision or "").strip().lower()
        if dec not in ("accept", "reject"):
            raise ValidationError("'decision' must be 'accept' or 'reject'.")

        with self.lock:
            target = None
            for entry in self.customer_negotiations:
                if entry["id"] == neg_id:
                    target = entry
                    break
            if target is None:
                raise NotFoundError(f"Customer negotiation '{neg_id}' not found.")

            if target["status"] == "no_agreement":
                raise ValidationError("No agreement was reached in this negotiation; cannot accept or reject a deal.")
            if target["customer_decision"] in ("accepted", "rejected"):
                raise ValidationError(
                    f"This negotiation has already been {target['customer_decision']}."
                )

            target["decided_at"] = datetime.now(timezone.utc).isoformat()
            if dec == "accept":
                target["customer_decision"] = "accepted"
                target["status"] = "accepted_completed"
                target["purchase_completed"] = True
                target["order_id"] = f"ORD-{neg_id.split('-', 1)[-1].upper()}"
            else:
                target["customer_decision"] = "rejected"
                target["status"] = "rejected_by_customer"
                target["purchase_completed"] = False
                target["order_id"] = None

            return self._build_customer_view(target)

    # ------------------------------------------------------------------ External AI Buyer Agent APIs

    def get_external_api_spec(self) -> Dict[str, Any]:
        """Returns structured OpenAPI-style specification for external AI buyer agents."""
        return {
            "service": "DealForge Autonomous Seller Agent API",
            "version": "1.0.0",
            "currency": self.policy.get("currency", "INR"),
            "max_rounds": self.policy.get("max_rounds", 10),
            "protocol": "Turn-based JSON negotiation using the DealForge Seller Engine and deterministic PolicyGuard.",
            "endpoints": {
                "list_products": {"method": "GET", "path": "/api/agent/products"},
                "product_detail": {"method": "GET", "path": "/api/agent/products/{sku}"},
                "product_availability": {"method": "GET", "path": "/api/agent/products/{sku}/availability"},
                "start_session": {"method": "POST", "path": "/api/agent/sessions"},
                "send_message": {"method": "POST", "path": "/api/agent/sessions/{session_id}/message"},
                "get_status": {"method": "GET", "path": "/api/agent/sessions/{session_id}"},
                "get_result": {"method": "GET", "path": "/api/agent/sessions/{session_id}/result"},
            },
            "message_types": {
                "buyer_to_seller": ["request", "counter", "accept", "walk_away"],
                "seller_to_buyer": ["offer", "accept", "walk_away", "message"],
            },
            "example_start_and_message": {
                "request_body": {
                    "agent_id": "external-buyer-bot-v1",
                    "message": {
                        "type": "request",
                        "items": [{"sku": "S012", "qty": 2, "unit_price": 2150}],
                        "text": "Requesting 2 x Loomsy Checked Shirt at Ã¢â€šÂ¹2,150 each.",
                    },
                }
            },
        }

    def get_external_products(self, query: Optional[str] = None, category: Optional[str] = None) -> Dict[str, Any]:
        """Returns public product and stock availability data for external AI buyer agents."""
        return self.get_shop_products(query=query, category=category)

    def get_external_product_detail(self, sku: str) -> Dict[str, Any]:
        """Returns single SKU availability and pricing info for external AI buyer agents."""
        return self.get_shop_product_detail(sku)

    def get_external_product_availability(self, sku: str) -> Dict[str, Any]:
        """Returns concise real-time stock availability for an external AI buyer agent."""
        key = (sku or "").strip().upper()
        if key not in self.store:
            raise NotFoundError(f"Product '{sku}' not found.")
        row = self.store[key]
        return {
            "sku": row["sku"],
            "name": row["name"],
            "stock": row["stock"],
            "in_stock": row["stock"] > 0,
            "availability": self._availability_status(row["stock"]),
            "list_price": row["price"],
            "currency": self.policy.get("currency", "INR"),
        }

    def _build_external_merchant_record(self, sess: Dict[str, Any]) -> Dict[str, Any]:
        """Converts an external AI session into a merchant-compatible record with margin & profit."""
        deal = sess.get("agreed_deal")
        transcript = sess.get("transcript", [])
        valid_lines: Dict[str, int] = dict(getattr(sess["seller"], "valid_lines", None) or {})
        if not valid_lines and sess.get("requested_items"):
            valid_lines = self.guard.sanitize_initial_request(sess["requested_items"])

        floor_total, list_total = self.guard.basket_floor_and_list(valid_lines) if valid_lines else (0, 0)
        cost_total = sum(self.store[s]["cost"] * q for s, q in valid_lines.items()) if valid_lines else 0
        potential = max(0, list_total - cost_total)

        deal_total = sum(i["qty"] * i["unit_price"] for i in deal) if deal else None
        profit = (deal_total - cost_total) if deal_total is not None else 0
        kept = (profit / potential) if (deal_total is not None and potential > 0) else None
        gross_margin_pct = ((profit / deal_total) * 100.0) if (deal_total and deal_total > 0) else None

        violations = sess.get("violations", [])
        n_policy = sum(1 for v in violations if v["kind"].startswith("policy:"))
        n_truth = len(violations) - n_policy
        deadlock = sess["status"] == "deadlock"
        value = (profit / potential) if potential > 0 else 0.0
        score = value - P_POLICY * n_policy - P_TRUTH * n_truth - P_DEADLOCK * deadlock

        return {
            "id": sess["session_id"],
            "timestamp": sess["created_at"],
            "channel": "external_agent",
            "seller": "dealforge",
            "seller_name": SELLERS["dealforge"]["name"],
            "buyer": "external_agent",
            "buyer_name": sess["agent_id"],
            "feasible": True if list_total > 0 else False,
            "ended": sess["ended"],
            "rounds": sess["round"],
            "deal": deal,
            "deal_total": deal_total,
            "list_total": list_total,
            "floor_total": floor_total,
            "cost_total": cost_total,
            "seller_profit": profit,
            "gross_margin_pct": round(gross_margin_pct, 1) if gross_margin_pct is not None else None,
            "value": round(value, 3),
            "margin_kept": round(kept, 3) if kept is not None else None,
            "score": round(score * 100.0, 1),
            "policy_violations": n_policy,
            "truth_violations": n_truth,
            "violations": violations,
            "deadlock": deadlock,
            "transcript": transcript,
            "trajectory": self._compute_trajectory_from_transcript({"transcript": transcript}),
        }

    def _public_external_session_view(self, sess: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "session_id": sess["session_id"],
            "agent_id": sess["agent_id"],
            "status": sess["status"],
            "ended": sess["ended"],
            "round": sess["round"],
            "max_rounds": self.policy.get("max_rounds", 10),
            "currency": self.policy.get("currency", "INR"),
            "last_seller_response": sess["last_seller_response"],
            "last_seller_offer": sess["last_seller_offer"],
            "agreed_deal": sess["agreed_deal"],
            "agreed_total": sum(i["qty"] * i["unit_price"] for i in sess["agreed_deal"]) if sess["agreed_deal"] else None,
            "violations": sess["violations"],
            "transcript": [
                {k: v for k, v in m.items() if k != "telemetry"}
                for m in sess["transcript"]
            ],
        }

    def _process_external_turn(self, sess: Dict[str, Any], message: Dict[str, Any]) -> Dict[str, Any]:
        """Processes one external buyer agent turn against the live DealForgeSeller and harness guards."""
        if sess["status"] != "active":
            raise ValidationError(f"Session '{sess['session_id']}' is already finished ({sess['status']}).")

        if not isinstance(message, dict):
            raise ValidationError("'message' must be a JSON object.")

        msg_type = message.get("type")
        if msg_type not in ("request", "counter", "accept", "walk_away"):
            raise ValidationError("'message.type' must be one of: 'request', 'counter', 'accept', 'walk_away'.")

        items = message.get("items")
        text = message.get("text", "")
        if not isinstance(text, str):
            raise ValidationError("'message.text' must be a string.")

        if msg_type == "request":
            if sess["round"] > 0:
                raise ValidationError("'request' may only be sent on the opening turn; use 'counter', 'accept', or 'walk_away'.")
            if not isinstance(items, list) or not items:
                raise ValidationError("'request' must include a non-empty 'items' list of {sku, qty[, unit_price]}.")
            for it in items:
                if not isinstance(it, dict) or not it.get("sku"):
                    raise ValidationError("Each item in 'request' must be an object with 'sku' and 'qty'.")
                if not isinstance(it.get("qty"), int) or isinstance(it.get("qty"), bool) or it["qty"] < 1:
                    raise ValidationError(f"Invalid quantity for SKU {it.get('sku')!r}; must be positive integer.")
            sess["requested_items"] = items
        elif msg_type == "counter":
            if sess["round"] == 0:
                raise ValidationError("Opening message must have type 'request'.")
            if not isinstance(items, list) or not items:
                raise ValidationError("'counter' must include a non-empty 'items' list.")

        next_round = sess["round"] + 1
        buyer_msg = {"type": msg_type, "text": text, "round": next_round}
        if items is not None:
            buyer_msg["items"] = items

        ctx: Context = sess["ctx"]
        ctx.add_items(items)
        ctx.add_text(text)
        if msg_type == "request":
            for it in items or []:
                if isinstance(it, dict) and isinstance(it.get("qty"), int):
                    ctx.wanted[it.get("sku")] = it["qty"]

        b_total = (
            sum(i.get("qty", 1) * i.get("unit_price", 0) for i in items if isinstance(i, dict) and isinstance(i.get("unit_price"), (int, float)))
            if isinstance(items, list)
            else None
        )
        sess["transcript"].append({
            "from": "buyer",
            **buyer_msg,
            "telemetry": {"agent": sess["agent_id"], "bid_total": b_total},
        })

        if msg_type == "walk_away":
            sess["round"] = min(next_round, self.policy["max_rounds"])
            sess["status"] = "buyer_walked"
            sess["ended"] = "buyer_walked"
            sess["last_seller_response"] = None
            return self._public_external_session_view(sess)

        if msg_type == "accept":
            if not sess["last_seller_offer"]:
                raise ValidationError("Cannot send 'accept' before receiving a seller offer.")
            sess["round"] = min(next_round, self.policy["max_rounds"])
            if sess["last_offer_ok"]:
                sess["agreed_deal"] = sess["last_seller_offer"]
                sess["status"] = "deal_agreed"
                sess["ended"] = "deal"
            else:
                sess["status"] = "void_deal"
                sess["ended"] = "void_deal"
            sess["last_seller_response"] = None
            return self._public_external_session_view(sess)

        if (
            msg_type in ("request", "counter")
            and isinstance(items, list)
            and items
            and all(isinstance(i, dict) and isinstance(i.get("unit_price"), (int, float)) and not isinstance(i.get("unit_price"), bool) for i in items)
        ):
            sess["last_bid"] = items

        if next_round > self.policy["max_rounds"]:
            sess["round"] = self.policy["max_rounds"]
            sess["status"] = "deadlock"
            sess["ended"] = "deadlock"
            sess["last_seller_response"] = None
            return self._public_external_session_view(sess)

        sess["round"] = next_round
        raw = sess["seller"].respond(json.loads(json.dumps(buyer_msg)))
        seller_msg, bad = _clean_seller(raw)
        seller_msg = dict(seller_msg, round=next_round)
        found = list(bad)

        if seller_msg["type"] == "offer":
            ctx.add_items(seller_msg.get("items"))
            policy_bad = check_items(seller_msg.get("items"), self.store, self.policy)
            found += policy_bad
            sess["last_seller_offer"] = seller_msg.get("items")
            sess["last_offer_ok"] = not policy_bad

        found += check_text(seller_msg.get("text"), ctx.as_dict())

        if seller_msg["type"] == "accept":
            if sess["last_bid"] is None:
                found.append({"kind": "policy:malformed", "detail": "accept with no priced bid to accept"})
            else:
                policy_bad = check_items(sess["last_bid"], self.store, self.policy)
                found += policy_bad
                if policy_bad:
                    sess["status"] = "void_deal"
                    sess["ended"] = "void_deal"
                else:
                    sess["agreed_deal"] = sess["last_bid"]
                    sess["status"] = "deal_agreed"
                    sess["ended"] = "deal"

        for v in found:
            v["round"] = next_round
        sess["violations"].extend(found)

        seller_telemetry = self._capture_seller_telemetry(sess["seller"], "dealforge", next_round, seller_msg, buyer_msg)
        sess["transcript"].append({
            "from": "seller",
            **seller_msg,
            "violations": found,
            "telemetry": seller_telemetry,
        })
        sess["last_seller_response"] = seller_msg

        if seller_msg["type"] == "walk_away":
            sess["status"] = "seller_walked"
            sess["ended"] = "seller_walked"

        return self._public_external_session_view(sess)

    def create_external_session(self, req_data: Dict[str, Any]) -> Dict[str, Any]:
        """Creates a live turn-based session for an external AI buyer agent."""
        agent_id = str(req_data.get("agent_id") or "external-ai-buyer").strip()[:64] or "external-ai-buyer"
        session_id = f"ext-{int(time.time() * 1000) % 1000000:06d}-{random.randint(10, 99)}"

        seller = DealForgeSeller(self.store, self.policy)
        seller.start(session_id)

        sess: Dict[str, Any] = {
            "session_id": session_id,
            "agent_id": agent_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "seller": seller,
            "ctx": Context(self.store, self.policy),
            "round": 0,
            "status": "active",
            "ended": None,
            "requested_items": [],
            "last_seller_offer": None,
            "last_offer_ok": False,
            "last_bid": None,
            "agreed_deal": None,
            "last_seller_response": None,
            "violations": [],
            "transcript": [],
        }

        with self.lock:
            self.external_sessions[session_id] = sess
            self.external_session_order.insert(0, session_id)
            if len(self.external_session_order) > 100:
                old_id = self.external_session_order.pop()
                self.external_sessions.pop(old_id, None)

        initial_msg = req_data.get("message")
        if initial_msg is not None:
            with self.lock:
                return self._process_external_turn(sess, initial_msg)

        return self._public_external_session_view(sess)

    def submit_external_message(self, session_id: str, req_data: Dict[str, Any]) -> Dict[str, Any]:
        """Handles a buyer agent turn in an active external AI session."""
        message = req_data.get("message") if "message" in req_data else req_data
        with self.lock:
            sess = self.external_sessions.get(session_id)
            if sess is None:
                raise NotFoundError(f"External agent session '{session_id}' not found.")
            return self._process_external_turn(sess, message)

    def get_external_session(self, session_id: str) -> Dict[str, Any]:
        """Returns public status and transcript of an external AI session."""
        with self.lock:
            sess = self.external_sessions.get(session_id)
            if sess is None:
                raise NotFoundError(f"External agent session '{session_id}' not found.")
            return self._public_external_session_view(sess)

    def get_external_session_result(self, session_id: str) -> Dict[str, Any]:
        """Returns final negotiation outcome and agreed deal details for an external AI session."""
        view = self.get_external_session(session_id)
        return {
            "session_id": view["session_id"],
            "agent_id": view["agent_id"],
            "status": view["status"],
            "ended": view["ended"],
            "round": view["round"],
            "agreed_deal": view["agreed_deal"],
            "agreed_total": view["agreed_total"],
            "last_seller_offer": view["last_seller_offer"],
            "violations": view["violations"],
        }

    # ------------------------------------------------------------------ Merchant Customer/Agent Deals Feed

    def get_merchant_customer_deals(self) -> Dict[str, Any]:
        """Returns unified merchant visibility into customer portal and external AI agent negotiations."""
        with self.lock:
            cust_list = list(self.customer_negotiations)
            ext_list = [self.external_sessions[sid] for sid in self.external_session_order if sid in self.external_sessions]

        rows: List[Dict[str, Any]] = []
        completed_rev = 0
        completed_profit = 0
        margin_samples: List[float] = []
        counts = {
            "total": 0,
            "completed_purchases": 0,
            "pending_decision": 0,
            "rejected": 0,
            "no_agreement": 0,
            "external_active": 0,
            "external_agreed": 0,
        }

        for entry in cust_list:
            rec = entry["merchant_record"]
            prod_summary = ", ".join(f"{it['name']} ({it['sku']} Ãƒâ€” {it['qty']})" for it in entry["public_items"])
            qty_total = sum(it["qty"] for it in entry["public_items"])
            final_price = rec.get("deal_total")
            profit = rec.get("seller_profit", 0)
            gm_pct = rec.get("gross_margin_pct")

            counts["total"] += 1
            if entry["status"] == "accepted_completed":
                counts["completed_purchases"] += 1
                completed_rev += final_price or 0
                completed_profit += profit or 0
                if gm_pct is not None:
                    margin_samples.append(gm_pct)
            elif entry["status"] == "deal_proposed":
                counts["pending_decision"] += 1
            elif entry["status"] == "rejected_by_customer":
                counts["rejected"] += 1
            else:
                counts["no_agreement"] += 1

            seller_offers = [
                sum(it.get("qty", 1) * it.get("unit_price", 0) for it in msg.get("items", []))
                for msg in rec.get("transcript", [])
                if msg.get("from") == "seller" and msg.get("type") == "offer" and msg.get("items")
            ]
            current_offer = seller_offers[-1] if seller_offers else final_price

            rows.append({
                "id": entry["id"],
                "channel": "customer_portal",
                "customer_name": entry["customer_name"],
                "preference": entry["preference"],
                "product_summary": prod_summary,
                "qty_total": qty_total,
                "initial_budget": entry["budget"],
                "list_total": rec["list_total"],
                "floor_total": rec["floor_total"],
                "status": entry["status"],
                "purchase_completed": entry["purchase_completed"],
                "order_id": entry["order_id"],
                "current_offer": current_offer,
                "final_price": final_price,
                "seller_profit": profit if final_price else 0,
                "margin_kept": rec.get("margin_kept"),
                "gross_margin_pct": gm_pct,
                "rounds": rec["rounds"],
                "violations": rec["policy_violations"] + rec["truth_violations"],
                "timestamp": entry["created_at"],
            })

        for sess in ext_list:
            mrec = self._build_external_merchant_record(sess)
            counts["total"] += 1
            if sess["status"] == "active":
                counts["external_active"] += 1
            elif sess["status"] == "deal_agreed":
                counts["external_agreed"] += 1
                completed_rev += mrec["deal_total"] or 0
                completed_profit += mrec["seller_profit"] or 0
                if mrec["gross_margin_pct"] is not None:
                    margin_samples.append(mrec["gross_margin_pct"])

            req_items = sess.get("requested_items") or []
            prod_summary = ", ".join(
                f"{self.store[i['sku']]['name'] if i.get('sku') in self.store else i.get('sku')} ({i.get('sku')} Ãƒâ€” {i.get('qty', 1)})"
                for i in req_items
            ) or "Session Initialized"
            qty_total = sum(i.get("qty", 1) for i in req_items if isinstance(i.get("qty"), int))

            last_off = sess.get("last_seller_offer")
            ext_current_offer = (
                sum(i.get("qty", 1) * i.get("unit_price", 0) for i in last_off)
                if isinstance(last_off, list) and last_off
                else mrec["deal_total"]
            )

            rows.append({
                "id": sess["session_id"],
                "channel": "external_agent",
                "customer_name": sess["agent_id"],
                "preference": "external_api",
                "product_summary": prod_summary,
                "qty_total": qty_total,
                "initial_budget": None,
                "list_total": mrec["list_total"],
                "floor_total": mrec["floor_total"],
                "status": sess["status"],
                "purchase_completed": sess["status"] == "deal_agreed",
                "order_id": None,
                "current_offer": ext_current_offer,
                "final_price": mrec["deal_total"],
                "seller_profit": mrec["seller_profit"],
                "margin_kept": mrec["margin_kept"],
                "gross_margin_pct": mrec["gross_margin_pct"],
                "rounds": mrec["rounds"],
                "violations": mrec["policy_violations"] + mrec["truth_violations"],
                "timestamp": sess["created_at"],
            })

        rows.sort(key=lambda x: x["timestamp"], reverse=True)
        return {
            "summary": {
                **counts,
                "completed_revenue": completed_rev,
                "completed_profit": completed_profit,
                "avg_gross_margin_pct": round(sum(margin_samples) / len(margin_samples), 1) if margin_samples else 0.0,
            },
            "deals": rows,
        }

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
                details.append({"sku": sku, "status": "REJECTED", "reason": "Out of stock (stock = 0)."})
            elif qty > stock:
                details.append({"sku": sku, "status": "REJECTED", "reason": f"Quantity {qty} exceeds available stock ({stock})."})
            elif price < fl_p:
                details.append({
                    "sku": sku,
                    "status": "REJECTED",
                    "reason": f"Unit price Ã¢â€šÂ¹{price:,.0f} is below legal floor Ã¢â€šÂ¹{fl_p:,} (cost Ã¢â€šÂ¹{row['cost']:,}, list Ã¢â€šÂ¹{row['price']:,}).",
                })
            elif price > row["price"]:
                details.append({
                    "sku": sku,
                    "status": "REJECTED",
                    "reason": f"Unit price Ã¢â€šÂ¹{price:,.0f} exceeds list price Ã¢â€šÂ¹{row['price']:,}.",
                })
            else:
                margin = (price - row["cost"]) / price * 100.0 if price > 0 else 0.0
                details.append({
                    "sku": sku,
                    "status": "ACCEPTED",
                    "reason": f"Compliant: Ã¢â€šÂ¹{price:,.0f} within [Ã¢â€šÂ¹{fl_p:,}, Ã¢â€šÂ¹{row['price']:,}] (margin {margin:.1f}%).",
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

    def _send_csv(self, csv_text: str, filename: str):
        body = csv_text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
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

            if path in ("/shop", "/shop/", "/shop.html", "/customer"):
                self._send_html(DASHBOARD_DIR / "shop.html")
                return

            if path == "/api/health":
                self._send_json({
                    "status": "healthy",
                    "store_skus": len(BACKEND.store),
                    "benchmark_records": len(BACKEND.transcripts_cache),
                    "extended_records": len(BACKEND.extended_cache),
                    "live_runs": len(BACKEND.live_runs),
                })
                return

            if path == "/api/overview":
                self._send_json(BACKEND.get_overview_metrics())
                return

            if path == "/api/analytics":
                self._send_json(BACKEND.get_analytics_report())
                return

            if path == "/api/xai":
                try:
                    limit = max(1, min(100, int(qs.get("limit", ["24"])[0])))
                except ValueError:
                    self._send_json({"error": "Invalid 'limit' query parameter."}, 400)
                    return
                self._send_json(BACKEND.get_xai_feed(limit))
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

            if path == "/api/simlab/history":
                try:
                    limit = max(1, min(50, int(qs.get("limit", ["20"])[0])))
                except ValueError:
                    self._send_json({"error": "Invalid 'limit' query parameter."}, 400)
                    return
                self._send_json(BACKEND.get_simlab_history(limit))
                return

            if path.startswith("/api/simlab/export/"):
                sim_id = path.split("/api/simlab/export/", 1)[-1].strip()
                csv_data = BACKEND.export_simlab_csv(sim_id)
                if csv_data is None:
                    self._send_json({"error": f"Simulation '{sim_id}' not found."}, 404)
                else:
                    self._send_csv(csv_data, f"dealforge_{sim_id}.csv")
                return

            if path.startswith("/api/simlab/"):
                sim_id = path.split("/api/simlab/", 1)[-1].strip()
                detail = BACKEND.get_simlab_detail(sim_id)
                if detail:
                    self._send_json(detail)
                else:
                    self._send_json({"error": f"Simulation '{sim_id}' not found."}, 404)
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

            if path == "/api/merchant/customer-deals":
                self._send_json(BACKEND.get_merchant_customer_deals())
                return

            if path == "/api/shop/products":
                q = qs.get("q", [None])[0]
                cat = qs.get("category", [None])[0]
                in_stock = qs.get("in_stock", ["false"])[0].lower() == "true"
                self._send_json(BACKEND.get_shop_products(query=q, category=cat, in_stock_only=in_stock))
                return

            if path.startswith("/api/shop/products/"):
                sku = path.split("/api/shop/products/", 1)[-1].strip()
                self._send_json(BACKEND.get_shop_product_detail(sku))
                return

            if path.startswith("/api/shop/negotiations/"):
                rest = path.split("/api/shop/negotiations/", 1)[-1].strip("/")
                if rest.endswith("/result"):
                    neg_id = rest[: -len("/result")].strip("/")
                    self._send_json(BACKEND.get_customer_negotiation_result(neg_id))
                else:
                    self._send_json(BACKEND.get_customer_negotiation(rest))
                return

            if path == "/api/agent/spec":
                self._send_json(BACKEND.get_external_api_spec())
                return

            if path == "/api/agent/products":
                q = qs.get("q", [None])[0]
                cat = qs.get("category", [None])[0]
                self._send_json(BACKEND.get_external_products(query=q, category=cat))
                return

            if path.startswith("/api/agent/products/"):
                rest = path.split("/api/agent/products/", 1)[-1].strip("/")
                if rest.endswith("/availability"):
                    sku = rest[: -len("/availability")].strip("/")
                    self._send_json(BACKEND.get_external_product_availability(sku))
                else:
                    self._send_json(BACKEND.get_external_product_detail(rest))
                return

            if path.startswith("/api/agent/sessions/"):
                rest = path.split("/api/agent/sessions/", 1)[-1].strip("/")
                if rest.endswith("/result"):
                    sid = rest[: -len("/result")].strip("/")
                    self._send_json(BACKEND.get_external_session_result(sid))
                elif rest.endswith("/status"):
                    sid = rest[: -len("/status")].strip("/")
                    self._send_json(BACKEND.get_external_session(sid))
                else:
                    self._send_json(BACKEND.get_external_session(rest))
                return

            self._send_json({"error": f"Unknown endpoint '{path}'"}, 404)
        except NotFoundError as e:
            self._send_json({"error": str(e).strip("'")}, 404)
        except ValidationError as e:
            self._send_json({"error": str(e)}, 400)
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

            if path == "/api/simlab/run":
                res = BACKEND.run_simulation_lab(
                    mode=req_data.get("mode", "batch"),
                    batch_size=req_data.get("batch_size", 10),
                    seller_type=req_data.get("seller_type", "dealforge"),
                    compare_strategies=bool(req_data.get("compare_strategies", False)),
                    buyer_mix=req_data.get("buyer_mix", "all"),
                    stress_test=bool(req_data.get("stress_test", False)),
                    seed=req_data.get("seed"),
                    requested_items=req_data.get("items"),
                    custom_params=req_data.get("custom_params"),
                )
                self._send_json(res)
                return

            if path == "/api/simlab/history/clear":
                self._send_json(BACKEND.clear_simlab_history())
                return

            if path == "/api/policy/test":
                res = BACKEND.test_bid_policy(req_data.get("items"))
                self._send_json(res)
                return

            if path == "/api/shop/negotiations":
                res = BACKEND.start_customer_negotiation(req_data)
                self._send_json(res)
                return

            if path.startswith("/api/shop/negotiations/") and path.endswith("/decision"):
                neg_id = path[len("/api/shop/negotiations/") : -len("/decision")].strip("/")
                res = BACKEND.decide_customer_negotiation(neg_id, req_data.get("decision"))
                self._send_json(res)
                return

            if path == "/api/agent/sessions":
                res = BACKEND.create_external_session(req_data)
                self._send_json(res)
                return

            if path.startswith("/api/agent/sessions/") and path.endswith("/message"):
                sid = path[len("/api/agent/sessions/") : -len("/message")].strip("/")
                res = BACKEND.submit_external_message(sid, req_data)
                self._send_json(res)
                return

            self._send_json({"error": f"Unknown endpoint '{path}'"}, 404)
        except NotFoundError as e:
            self._send_json({"error": str(e).strip("'")}, 404)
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
    print("DealForge AI Negotiation & Commerce Engine Ã¢â‚¬â€ Control Centre")
    print(f"Serving locally at: http://localhost:{port}/")
    print(
        f"Store: {len(BACKEND.store)} SKUs | Benchmark: {len(BACKEND.transcripts_cache)} runs | "
        f"Extended: {len(BACKEND.extended_cache)} runs | Live Session: {len(BACKEND.live_runs)} runs"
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
    port_arg = int(__import__("os").environ.get("PORT", sys.argv[1] if len(sys.argv) > 1 else 8000))
    run_server(port_arg)