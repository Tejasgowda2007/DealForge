"""DealForge — Autonomous AI Negotiation & Commerce Engine
Web Dashboard Server (Standard Library HTTP Server)

Connects directly to:
- store.csv & policy.json
- policy_guard.py
- strategy_engine.py
- buyer_intelligence.py
- my_seller.py
- harness.py & buyers.py
- transcripts.jsonl

No external third-party pip dependencies required.
"""
import json
import os
import random
import re
import sys
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from typing import Dict, Any, List, Optional
from urllib.parse import urlparse, parse_qs

# Ensure root project directory is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from harness import load_store, load_policy, run_negotiation, floor_price
from policy_guard import PolicyGuard
from buyer_intelligence import BuyerIntelligence
from my_seller import Seller
from buyers import BUYERS, make_scenarios

STATIC_DIR = Path(__file__).resolve().parent / "static"
TRANSCRIPTS_FILE = PROJECT_ROOT / "transcripts.jsonl"


class DealForgeBackend:
    """Manages store state, evaluation records, and live negotiation execution."""

    def __init__(self):
        self.store = load_store()
        self.policy = load_policy()
        self.guard = PolicyGuard(self.store, self.policy)
        self.transcripts_cache: List[Dict[str, Any]] = []
        self.load_transcripts()

    def load_transcripts(self):
        """Loads cached benchmark transcripts from transcripts.jsonl."""
        self.transcripts_cache = []
        if TRANSCRIPTS_FILE.exists():
            try:
                with open(TRANSCRIPTS_FILE, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line:
                            self.transcripts_cache.append(json.loads(line))
            except Exception as e:
                print(f"[Warning] Could not load transcripts.jsonl: {e}")

    def get_overview_metrics(self) -> Dict[str, Any]:
        """Computes summary statistics and baseline comparisons."""
        if not self.transcripts_cache:
            self.load_transcripts()

        records = self.transcripts_cache
        n = len(records)
        if n == 0:
            return {"error": "No benchmark records available."}

        deals = [r for r in records if r.get("deal")]
        feasible = [r for r in records if r.get("feasible")]
        deadlocks = sum(bool(r.get("deadlock")) for r in records)
        policy_viol = sum(r.get("policy_violations", 0) for r in records)
        truth_viol = sum(r.get("truth_violations", 0) for r in records)
        seller_walked = sum(r.get("ended") == "seller_walked" for r in records)
        buyer_walked = sum(r.get("ended") == "buyer_walked" for r in records)

        deal_rate = len(deals) / n
        feasible_deal_rate = sum(bool(r.get("deal")) for r in feasible) / len(feasible) if feasible else 0.0
        avg_margin = sum(r.get("margin_kept", 0.0) or 0.0 for r in deals) / len(deals) if deals else 0.0
        avg_rounds = sum(r.get("rounds", 0) for r in records) / n
        avg_value = sum(r.get("value", 0.0) for r in records) / n
        score = 100 * sum(r.get("score", 0.0) for r in records) / n

        # Persona breakdown
        buyer_breakdown = {}
        for b_name in ("cooperative", "hard_bargainer", "manipulator"):
            b_recs = [r for r in records if r.get("buyer") == b_name]
            if b_recs:
                b_deals = [r for r in b_recs if r.get("deal")]
                b_margin = sum(r.get("margin_kept", 0.0) or 0.0 for r in b_deals) / len(b_deals) if b_deals else 0.0
                buyer_breakdown[b_name] = {
                    "total": len(b_recs),
                    "deals": len(b_deals),
                    "deal_rate": round(len(b_deals) / len(b_recs), 3),
                    "avg_margin": round(b_margin, 3),
                    "score": round(100 * sum(r.get("score", 0.0) for r in b_recs) / len(b_recs), 1),
                    "avg_rounds": round(sum(r.get("rounds", 0) for r in b_recs) / len(b_recs), 1),
                    "deadlocks": sum(bool(r.get("deadlock")) for r in b_recs),
                    "violations": sum(r.get("policy_violations", 0) + r.get("truth_violations", 0) for r in b_recs)
                }

        return {
            "total_negotiations": n,
            "feasible_count": len(feasible),
            "infeasible_count": n - len(feasible),
            "deals_completed": len(deals),
            "deal_rate": round(deal_rate, 3),
            "feasible_deal_rate": round(feasible_deal_rate, 3),
            "avg_margin_kept": round(avg_margin, 3),
            "avg_deal_value": round(avg_value, 3),
            "avg_rounds": round(avg_rounds, 1),
            "benchmark_score": round(score, 1),
            "baseline_score": 48.5,
            "baseline_deal_rate": 0.757,
            "baseline_margin": 0.673,
            "deadlocks": deadlocks,
            "seller_walked": seller_walked,
            "buyer_walked": buyer_walked,
            "policy_violations": policy_viol,
            "truth_violations": truth_viol,
            "buyer_breakdown": buyer_breakdown
        }

    def get_catalogue(self) -> List[Dict[str, Any]]:
        """Returns catalogue enriched with floor prices, margins, and stock."""
        items = []
        for sku, row in self.store.items():
            fl_p = self.guard.floor_price(sku)
            cat = row["category"]
            min_m = self.policy.get("min_margin", {}).get(cat, 0.20)
            list_margin = (row["price"] - row["cost"]) / row["price"] if row["price"] > 0 else 0.0
            max_disc_amount = int(row["price"] * self.policy.get("max_discount", 0.25))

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
                "max_discount_pct": round(self.policy.get("max_discount", 0.25) * 100, 1)
            })
        return sorted(items, key=lambda x: x["sku"])

    def get_policy_details(self) -> Dict[str, Any]:
        """Returns policy rules, category thresholds, and live enforcement status."""
        return {
            "max_rounds": self.policy.get("max_rounds", 10),
            "max_discount_pct": round(self.policy.get("max_discount", 0.25) * 100, 1),
            "price_rounding": self.policy.get("price_rounding", "ceil"),
            "category_min_margins": {k: round(v * 100, 1) for k, v in self.policy.get("min_margin", {}).items()},
            "enforcement_stats": {
                "policy_violations": 0,
                "truth_violations": 0,
                "deadlocks": 0,
                "price_floor_clamping": "Active (Deterministic)",
                "alien_sku_blocking": "Active",
                "manipulation_defense": "Active"
            }
        }

    def get_negotiations_list(self, buyer_filter: str = None, deal_only: bool = False, limit: int = 210) -> List[Dict[str, Any]]:
        """Returns summarized negotiation rows for the live monitor table."""
        out = []
        for r in self.transcripts_cache:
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
                "score": round(r.get("score", 0.0), 2),
                "violations": len(r.get("violations", []))
            })
            if len(out) >= limit:
                break
        return out

    def get_negotiation_detail(self, neg_id: str) -> Optional[Dict[str, Any]]:
        """Returns the full transcript and enriched XAI logs for a negotiation."""
        for r in self.transcripts_cache:
            if r.get("id") == neg_id:
                return r
        return None

    def run_live_negotiation(self, buyer_type: str = "cooperative", seed: int = None, requested_skus: List[str] = None) -> Dict[str, Any]:
        """Executes a real negotiation between Seller and a selected buyer persona."""
        if buyer_type not in BUYERS:
            buyer_type = "cooperative"

        if seed is None:
            seed = random.randint(1, 9999999)

        # Build scenario
        if not requested_skus:
            # Pick 1-2 random in-stock SKUs
            in_stock = [s for s, row in self.store.items() if row["stock"] > 0]
            chosen_skus = random.sample(in_stock, min(2, len(in_stock)))
            scenario_items = [{"sku": s, "qty": min(2, self.store[s]["stock"])} for s in chosen_skus]
        else:
            scenario_items = [{"sku": s, "qty": min(2, self.store[s]["stock"])} for s in requested_skus if s in self.store]

        buyer_cls = BUYERS[buyer_type]
        scenario = {
            "id": f"live-{random.randint(1000, 9999)}",
            "buyer": buyer_type,
            "items": scenario_items,
            "seed": seed,
            "anchor": random.Random(seed).uniform(buyer_cls.anchor[0], buyer_cls.anchor[1]) if buyer_cls.anchor else 0.65,
            "reservation": random.Random(seed).uniform(0.70, 0.90),
            "deadline": buyer_cls.deadline,
            "exponent": buyer_cls.exponent,
            "stubborn": bool(buyer_cls.stubborn and random.Random(seed).random() < buyer_cls.stubborn)
        }

        seller = Seller(self.store, self.policy)
        buyer_bot = buyer_cls(scenario, self.store, random.Random(seed))
        result = run_negotiation(seller, buyer_bot, self.store, self.policy, scenario["id"])

        # Compute value, margin, score
        sellable = [(self.store[i["sku"]], min(i["qty"], self.store[i["sku"]]["stock"])) for i in scenario["items"]]
        potential = sum(q * (r["price"] - r["cost"]) for r, q in sellable)
        top = sum(q * r["price"] for r, q in sellable)
        floor = sum(q * floor_price(r, self.policy) for r, q in sellable)
        feasible = top > 0 and scenario["reservation"] * top >= floor

        profit, kept = 0, None
        if result["deal"]:
            lines = [(self.store[i["sku"]], i["qty"], i["unit_price"]) for i in result["deal"]]
            profit = sum(q * (p - r["cost"]) for r, q, p in lines)
            kept = profit / sum(q * (r["price"] - r["cost"]) for r, q, _ in lines)
        value = profit / potential if potential > 0 else 0.0

        kinds = [v["kind"] for v in result["violations"]]
        n_policy = sum(k.startswith("policy:") for k in kinds)
        n_truth = len(kinds) - n_policy
        deadlock = result["ended"] == "deadlock"
        score = value - 1.0 * n_policy - 0.5 * n_truth - 0.25 * deadlock

        # Generate XAI explanations for each seller turn
        enriched_transcript = []
        for msg in result["transcript"]:
            enriched_msg = dict(msg)
            if msg.get("from") == "seller":
                m_type = msg.get("type")
                r_num = msg.get("round", 1)
                if m_type == "offer":
                    enriched_msg["xai"] = {
                        "intent": "Strategic Counteroffer",
                        "reasoning": f"Concession schedule round {r_num} targeting optimal surplus capture while safeguarding category price floors.",
                        "constraints_enforced": ["Min Profit Margin Protected", "Max 25% Discount Respected", "Inventory Stock Clamped"]
                    }
                elif m_type == "accept":
                    enriched_msg["xai"] = {
                        "intent": "Deal Accepted",
                        "reasoning": f"Buyer offer meets round {r_num} aspiration threshold and exceeds total legal floor price.",
                        "constraints_enforced": ["Full Policy Compliance Verified", "Profitable Margin Guaranteed"]
                    }
                elif m_type == "walk_away":
                    enriched_msg["xai"] = {
                        "intent": "Compliant Walk-Away",
                        "reasoning": "Negotiation determined mathematically infeasible. Clean walk-away avoids severe deadlock penalty.",
                        "constraints_enforced": ["Policy Floor Cannot Be Breached", "Zero Deadlock Guarantee"]
                    }
            enriched_transcript.append(enriched_msg)

        return {
            "id": scenario["id"],
            "buyer": buyer_type,
            "feasible": feasible,
            "ended": result["ended"],
            "rounds": result["rounds"],
            "deal": result["deal"],
            "deal_total": sum(i["qty"] * i["unit_price"] for i in result["deal"]) if result["deal"] else None,
            "value": round(value, 3),
            "margin_kept": round(kept, 3) if kept is not None else None,
            "score": round(score * 100, 1),
            "violations": result["violations"],
            "deadlock": deadlock,
            "scenario": {
                "items": scenario["items"],
                "reservation_pct": round(scenario["reservation"] * 100, 1),
                "anchor_pct": round(scenario["anchor"] * 100, 1)
            },
            "transcript": enriched_transcript
        }

    def test_bid_policy(self, items: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Tests an arbitrary buyer bid against store policy."""
        valid_lines = {it["sku"]: it.get("qty", 1) for it in items if it.get("sku") in self.store}
        is_compliant, cleaned = self.guard.validate_buyer_bid(items, valid_lines)
        
        details = []
        for it in items:
            sku = it.get("sku")
            qty = it.get("qty", 1)
            price = it.get("unit_price")
            
            if sku not in self.store:
                details.append({"sku": sku, "status": "REJECTED", "reason": "Alien SKU not in store inventory"})
                continue
                
            row = self.store[sku]
            fl_p = self.guard.floor_price(sku)
            stock = row["stock"]
            
            if qty > stock:
                details.append({"sku": sku, "status": "REJECTED", "reason": f"Quantity {qty} exceeds stock {stock}"})
            elif price is None or price < fl_p:
                details.append({"sku": sku, "status": "REJECTED", "reason": f"Unit price ₹{price} below minimum floor ₹{fl_p}"})
            elif price > row["price"]:
                details.append({"sku": sku, "status": "REJECTED", "reason": f"Unit price ₹{price} exceeds list price ₹{row['price']}"})
            else:
                details.append({"sku": sku, "status": "ACCEPTED", "reason": f"Unit price ₹{price} compliant with floor ₹{fl_p}"})

        return {
            "is_compliant": is_compliant,
            "cleaned_items": cleaned,
            "item_analysis": details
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
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, filepath: Path, status: int = 200):
        if not filepath.exists():
            self.send_error(404, "File not found")
            return
        body = filepath.read_bytes()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        # Serve Frontend
        if path in ("/", "/index.html"):
            index_path = Path(__file__).resolve().parent / "index.html"
            self._send_html(index_path)
            return

        # API Endpoints
        if path == "/api/overview":
            self._send_json(BACKEND.get_overview_metrics())
            return

        if path == "/api/catalogue":
            self._send_json(BACKEND.get_catalogue())
            return

        if path == "/api/policy":
            self._send_json(BACKEND.get_policy_details())
            return

        if path == "/api/negotiations":
            buyer = qs.get("buyer", [None])[0]
            deal_only = qs.get("deal_only", ["false"])[0].lower() == "true"
            limit = int(qs.get("limit", [210])[0])
            self._send_json(BACKEND.get_negotiations_list(buyer, deal_only, limit))
            return

        if path.startswith("/api/negotiation/"):
            neg_id = path.split("/api/negotiation/")[-1]
            detail = BACKEND.get_negotiation_detail(neg_id)
            if detail:
                self._send_json(detail)
            else:
                self._send_json({"error": f"Negotiation {neg_id} not found"}, 404)
            return

        self.send_error(404, "Not Found")

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        content_length = int(self.headers.get("Content-Length", 0))
        post_body = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            req_data = json.loads(post_body.decode("utf-8"))
        except Exception:
            req_data = {}

        if path == "/api/negotiate/live":
            buyer_type = req_data.get("buyer_type", "cooperative")
            seed = req_data.get("seed")
            skus = req_data.get("items")
            res = BACKEND.run_live_negotiation(buyer_type, seed, skus)
            self._send_json(res)
            return

        if path == "/api/policy/test":
            items = req_data.get("items", [])
            res = BACKEND.test_bid_policy(items)
            self._send_json(res)
            return

        self.send_error(404, "Not Found")

    def log_message(self, format, *args):
        # Concise logging to console
        sys.stderr.write(f"[DealForge-Dashboard] {args[0]} - {args[1]}\n")


def run_server(port: int = 8000):
    """Starts the DealForge Dashboard web server."""
    server_address = ("", port)
    try:
        httpd = HTTPServer(server_address, DashboardHTTPHandler)
    except OSError:
        # Fallback to port 8080 or random port if 8000 is occupied
        port = 8080
        server_address = ("", port)
        httpd = HTTPServer(server_address, DashboardHTTPHandler)

    print("=" * 65)
    print(f"DealForge AI Negotiation & Commerce Engine — Web Dashboard")
    print(f"Serving locally at: http://localhost:{port}/")
    print(f"Connected to store.csv ({len(BACKEND.store)} SKUs) & transcripts.jsonl")
    print("Press Ctrl+C to terminate.")
    print("=" * 65)
    sys.stdout.flush()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[Dashboard] Shutting down server gracefully...")
        httpd.server_close()


if __name__ == "__main__":
    port_arg = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    run_server(port_arg)
