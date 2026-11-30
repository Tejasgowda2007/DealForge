"""DealForge — Autonomous AI Seller Agent for Techfest IIT Bombay 2026–27.

Master orchestration class integrating:
- Member 1: AI Reasoning & Buyer Intelligence (buyer_intelligence.py)
- Member 2: Strategic Negotiation & Dynamic Concession (strategy_engine.py)
- Member 3: Business Rules, Policy & Manipulation Guard (policy_guard.py)
- Member 4: State Machine & Evaluator Integration (my_seller.py)
"""
import sys
from pathlib import Path
from typing import Dict, Any, Optional, List

# Ensure local module directory is in sys.path
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from policy_guard import PolicyGuard
from buyer_intelligence import BuyerIntelligence
from strategy_engine import StrategyEngine


class Seller:
    """DealForge Autonomous Seller Agent."""

    def __init__(self, store: Dict[str, Dict[str, Any]], policy: Dict[str, Any]):
        self.store = store
        self.policy = policy
        self.guard = PolicyGuard(store, policy)
        self.strategy = StrategyEngine(self.guard)

        # Per-negotiation state (reset cleanly on start())
        self.negotiation_id: Optional[str] = None
        self.valid_lines: Optional[Dict[str, int]] = None
        self.sanitization_report: Dict[str, Any] = {}
        self.intel: Optional[BuyerIntelligence] = None
        self.round_num: int = 1
        self.last_offer_total: Optional[int] = None
        self.last_intel: Optional[Dict[str, Any]] = None
        self.last_decision: Optional[Dict[str, Any]] = None
        self.decision_log: List[Dict[str, Any]] = []

    def start(self, negotiation_id: str):
        """Initializes a new negotiation session with a fresh buyer."""
        self.negotiation_id = negotiation_id
        self.valid_lines = None
        self.sanitization_report = {}
        self.intel = None
        self.round_num = 1
        self.last_offer_total = None
        self.last_intel = None
        self.last_decision = None
        self.decision_log = []

    def respond(self, message: Dict[str, Any]) -> Dict[str, Any]:
        """Main turn-based decision engine responding to buyer messages."""
        r = message.get("round", self.round_num)
        self.round_num = r
        msg_type = message.get("type", "message")

        # 1. First Round / Initialization: Setup Sellable Basket
        if self.valid_lines is None:
            raw_items = message.get("items")
            self.valid_lines, self.sanitization_report = self.guard.sanitize_initial_request_with_report(raw_items)

            # If no requested items are in stock or sellable, walk away immediately
            if not self.valid_lines:
                walk_text = "Sorry, we do not have that in stock."
                self.last_decision = {
                    "action": "walk_away",
                    "round": r,
                    "reason": "Immediate compliant walk-away: zero sellable inventory across requested SKUs.",
                    "why_rejected_bid": None,
                    "why_counteroffer": None,
                    "why_walkaway": "All requested items are out of stock or unknown SKUs.",
                    "reservation_change_reason": None,
                    "policy_constraints": ["Inventory Stock Verified (0 Available)"],
                    "aspiration_weight": None,
                    "required_min_total": None,
                    "floor_total": 0,
                    "list_total": 0,
                    "confidence": 1.0,
                    "sanitization_report": self.sanitization_report,
                }
                self.decision_log.append(self.last_decision)
                return {
                    "type": "walk_away",
                    "text": walk_text,
                }

            total_floor, total_list = self.guard.basket_floor_and_list(self.valid_lines)
            self.intel = BuyerIntelligence(total_list, total_floor)

        # 2. Extract & Validate Buyer's Bid against Store Policy
        bid_items = message.get("items")
        is_compliant, cleaned_bid, bid_violations = self.guard.validate_buyer_bid_with_report(bid_items, self.valid_lines)

        # 3. Analyze Buyer Message & Update Intelligence Profile
        intel_data = self.intel.observe(r, message, self.valid_lines)
        self.last_intel = intel_data

        # 4. Acceptance Check
        if msg_type in ("request", "counter") and is_compliant:
            if self.strategy.should_accept(r, is_compliant, cleaned_bid, self.valid_lines, intel_data):
                accept_text = self.guard.generate_truthful_text([], "accept")
                decision = self.strategy.explain_decision(
                    "accept", r, self.valid_lines, intel_data, is_compliant, bid_violations, cleaned_bid
                )
                decision["text_audit"] = self.guard.verify_outgoing_text(accept_text)
                decision["sanitization_report"] = self.sanitization_report
                self.last_decision = decision
                self.decision_log.append(decision)
                return {
                    "type": "accept",
                    "text": accept_text,
                }

        # 5. Strategic Walk-Away Check (eliminates deadlocks on infeasible negotiations)
        if self.strategy.should_walk_away(r, self.valid_lines, intel_data, self.last_offer_total):
            walk_text = self.guard.generate_truthful_text([], "walk_away")
            decision = self.strategy.explain_decision(
                "walk_away", r, self.valid_lines, intel_data, is_compliant, bid_violations, cleaned_bid
            )
            decision["text_audit"] = self.guard.verify_outgoing_text(walk_text)
            decision["sanitization_report"] = self.sanitization_report
            self.last_decision = decision
            self.decision_log.append(decision)
            return {
                "type": "walk_away",
                "text": walk_text,
            }

        # 6. Generate Strategic Monotonic Counteroffer
        raw_offer_items = self.strategy.generate_offer_items(
            r, self.valid_lines, intel_data, last_offer_total=self.last_offer_total
        )
        offer_items, offer_report = self.guard.validate_seller_offer_with_report(raw_offer_items, self.valid_lines)
        self.last_offer_total = sum(it["qty"] * it["unit_price"] for it in offer_items)

        offer_text = self.guard.generate_truthful_text(offer_items, "offer")
        decision = self.strategy.explain_decision(
            "offer",
            r,
            self.valid_lines,
            intel_data,
            is_compliant,
            bid_violations,
            cleaned_bid,
            offer_items=offer_items,
            offer_report=offer_report,
        )
        decision["text_audit"] = self.guard.verify_outgoing_text(offer_text)
        decision["offer_report"] = offer_report
        decision["sanitization_report"] = self.sanitization_report
        self.last_decision = decision
        self.decision_log.append(decision)

        return {
            "type": "offer",
            "items": offer_items,
            "text": offer_text,
        }
