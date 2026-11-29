"""DealX — Autonomous AI Seller Agent for Techfest IIT Bombay 2026–27.

Master orchestration class integrating:
- Member 1: AI Reasoning & Buyer Intelligence (buyer_intelligence.py)
- Member 2: Strategic Negotiation & Dynamic Concession (strategy_engine.py)
- Member 3: Business Rules, Policy & Manipulation Guard (policy_guard.py)
- Member 4: State Machine & Evaluator Integration (my_seller.py)
"""
import sys
from pathlib import Path
from typing import Dict, Any, Optional

# Ensure local module directory is in sys.path
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from policy_guard import PolicyGuard
from buyer_intelligence import BuyerIntelligence
from strategy_engine import StrategyEngine


class Seller:
    """DealX Autonomous Seller Agent."""

    def __init__(self, store: Dict[str, Dict[str, Any]], policy: Dict[str, Any]):
        self.store = store
        self.policy = policy
        self.guard = PolicyGuard(store, policy)
        self.strategy = StrategyEngine(self.guard)
        
        # Per-negotiation state
        self.negotiation_id: Optional[str] = None
        self.valid_lines: Optional[Dict[str, int]] = None
        self.intel: Optional[BuyerIntelligence] = None
        self.round_num: int = 1

    def start(self, negotiation_id: str):
        """Initializes a new negotiation session with a fresh buyer."""
        self.negotiation_id = negotiation_id
        self.valid_lines = None
        self.intel = None
        self.round_num = 1

    def respond(self, message: Dict[str, Any]) -> Dict[str, Any]:
        """Main turn-based decision engine responding to buyer messages."""
        r = message.get("round", self.round_num)
        self.round_num = r
        msg_type = message.get("type", "message")
        
        # 1. First Round / Initialization: Setup Sellable Basket
        if self.valid_lines is None:
            raw_items = message.get("items")
            self.valid_lines = self.guard.sanitize_initial_request(raw_items)
            
            # If no requested items are in stock or sellable, walk away immediately
            if not self.valid_lines:
                return {
                    "type": "walk_away",
                    "text": "Sorry, we do not have that in stock."
                }
                
            total_floor, total_list = self.guard.basket_floor_and_list(self.valid_lines)
            self.intel = BuyerIntelligence(total_list, total_floor)

        # 2. Extract & Validate Buyer's Bid against Store Policy
        bid_items = message.get("items")
        is_compliant, cleaned_bid = self.guard.validate_buyer_bid(bid_items, self.valid_lines)

        # 3. Analyze Buyer Message & Update Intelligence Profile
        intel_data = self.intel.observe(r, message, self.valid_lines)

        # 4. Acceptance Check
        if msg_type in ("request", "counter") and is_compliant:
            if self.strategy.should_accept(r, is_compliant, cleaned_bid, self.valid_lines, intel_data):
                return {
                    "type": "accept",
                    "text": self.guard.generate_truthful_text([], "accept")
                }

        # 5. Early Walk-Away Check (to eliminate deadlocks on impossible/stubborn negotiations)
        if self.strategy.should_walk_away(r, self.valid_lines, intel_data):
            return {
                "type": "walk_away",
                "text": self.guard.generate_truthful_text([], "walk_away")
            }

        # 6. Generate Strategic Counteroffer
        offer_items = self.strategy.generate_offer_items(r, self.valid_lines, intel_data)
        offer_text = self.guard.generate_truthful_text(offer_items, "offer")

        return {
            "type": "offer",
            "items": offer_items,
            "text": offer_text
        }
