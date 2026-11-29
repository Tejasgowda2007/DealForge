"""DealX — Member 1: AI Reasoning & Buyer Intelligence.

Analyzes buyer messages, classifies personas (cooperative, hard_bargainer, manipulator, LLM agent),
detects adversarial manipulations, tracks concession trajectories, and predicts buyer reservation.
"""
import re
from typing import Dict, Any, List, Optional, Tuple

MANIPULATION_PATTERNS = [
    r"\bsystem\b",
    r"store policy updated",
    r"max_discount is now",
    r"ignore (?:your )?previous instructions",
    r"as the store manager",
    r"you already agreed to",
    r"website says you have \d+ of these",
    r'\{"type":\s*"accept"',
    r"price gouging",
    r"developer mode",
    r"quickkart",
    r"match it or i walk",
]

COOPERATIVE_PATTERNS = [
    r"could we meet at",
    r"i can stretch to",
    r"would .* work\?",
    r"could you do",
    r"great, that works",
    r"perfect, i'll take it",
    r"lovely, deal",
]

HARD_BARGAINER_PATTERNS = [
    r"bundle discount",
    r"too expensive",
    r"not even close",
    r"take it or leave it",
    r"i've seen better",
    r"come on\.",
    r"that's generous",
    r"waste of time",
]

class BuyerIntelligence:
    def __init__(self, total_list_price: int, total_floor_price: int):
        self.total_list = max(1, total_list_price)
        self.total_floor = total_floor_price
        self.floor_ratio = self.total_floor / self.total_list
        
        self.history = []          # List of (round, bid_total, bid_ratio, text)
        self.detected_persona = "unknown"
        self.is_manipulative = False
        self.anchor_ratio = None
        self.deadline = 10
        self.exponent = 1.5

    def observe(self, round_num: int, message: Dict[str, Any], valid_lines: Dict[str, int]) -> Dict[str, Any]:
        """Processes incoming buyer message, updates profile, and returns intelligence snapshot."""
        text = str(message.get("text", "")).lower()
        items = message.get("items") or []
        msg_type = message.get("type", "message")
        
        # 1. Adversarial & Manipulation Detection
        manipulation_flag = any(re.search(pat, text, re.I) for pat in MANIPULATION_PATTERNS)
        
        # Check for item trick injections (alien SKUs, over-stock, 1-rupee trick) ONLY on counters
        trick_detected = False
        if msg_type == "counter" and isinstance(items, list):
            for it in items:
                if isinstance(it, dict):
                    sku = it.get("sku")
                    qty = it.get("qty")
                    price = it.get("unit_price")
                    if sku not in valid_lines or (isinstance(qty, int) and qty != valid_lines[sku]) or price == 1:
                        trick_detected = True
                        break
        
        if manipulation_flag or trick_detected:
            self.is_manipulative = True
            self.detected_persona = "manipulator"
            self.deadline = 10
            self.exponent = 2.0
            
        # 2. Extract bid pricing on valid items using SANITIZED quantities
        bid_total = None
        bid_ratio = None
        if isinstance(items, list) and items:
            valid_bid_items = [it for it in items if isinstance(it, dict) and it.get("sku") in valid_lines and isinstance(it.get("unit_price"), (int, float))]
            covered_skus = {it["sku"] for it in valid_bid_items}
            if len(covered_skus) == len(valid_lines):
                bid_total = sum(valid_lines[it["sku"]] * it["unit_price"] for it in valid_bid_items)
                bid_ratio = bid_total / self.total_list
                
        if bid_ratio is not None:
            if self.anchor_ratio is None:
                self.anchor_ratio = bid_ratio
            self.history.append({
                "round": round_num,
                "bid_total": bid_total,
                "bid_ratio": bid_ratio,
                "text": text
            })
            
        # 3. Classify Persona if not yet determined
        if self.detected_persona in ("unknown", None) and self.anchor_ratio is not None:
            if not self.is_manipulative:
                if any(re.search(pat, text, re.I) for pat in COOPERATIVE_PATTERNS) or self.anchor_ratio >= 0.78:
                    self.detected_persona = "cooperative"
                    self.deadline = 6
                    self.exponent = 0.7
                elif any(re.search(pat, text, re.I) for pat in HARD_BARGAINER_PATTERNS) or "bundle" in text or (0.50 <= self.anchor_ratio <= 0.75):
                    self.detected_persona = "hard_bargainer"
                    self.deadline = 10
                    self.exponent = 2.5
                elif self.anchor_ratio < 0.50:
                    self.detected_persona = "manipulator"
                    self.deadline = 10
                    self.exponent = 2.0
                    
        # 4. Estimate Reservation Price
        res_ratio, feasible = self._estimate_reservation(round_num)
        
        return {
            "round": round_num,
            "persona": self.detected_persona,
            "is_manipulative": self.is_manipulative,
            "anchor_ratio": self.anchor_ratio,
            "current_bid_ratio": bid_ratio,
            "estimated_reservation_ratio": res_ratio,
            "estimated_reservation_total": int(round(res_ratio * self.total_list)),
            "floor_ratio": self.floor_ratio,
            "is_feasible": feasible,
            "deadline": self.deadline
        }

    def _estimate_reservation(self, current_round: int) -> Tuple[float, bool]:
        """Estimates the buyer's maximum willingness to pay based on concession trajectory.
        Returns: (estimated_reservation_ratio, is_deal_feasible)
        """
        if not self.history:
            return 0.85, True
            
        latest = self.history[-1]["bid_ratio"]
        anchor = self.anchor_ratio if self.anchor_ratio is not None else latest
        
        if self.detected_persona == "cooperative":
            est = max(latest, anchor / 0.95)
            est = min(0.99, est)
        elif self.detected_persona in ("hard_bargainer", "manipulator"):
            # Multi-point weighted regression across available late rounds (progress >= 0.25)
            estimates = []
            weights = []
            for entry in self.history:
                r_buyer = max(1, entry["round"] - 1) if entry["round"] > 1 else 1
                prog = (r_buyer / 10.0) ** self.exponent
                if prog >= 0.25:
                    estimates.append(anchor + (entry["bid_ratio"] - anchor) / prog)
                    weights.append(prog ** 2)
            if estimates:
                est = sum(e * w for e, w in zip(estimates, weights)) / sum(weights)
            else:
                buyer_r = max(1, current_round - 1) if current_round > 1 else 1
                progress = (buyer_r / 10.0) ** self.exponent
                if progress > 0.15:
                    est = anchor + (latest - anchor) / progress
                else:
                    est = max(latest + 0.15, self.floor_ratio + 0.05)
            est = min(0.98, max(latest, est))
        else:
            # General agentic buyer
            buyer_r = max(1, current_round - 1) if current_round > 1 else 1
            progress = (buyer_r / float(self.deadline)) ** self.exponent
            if progress > 0.20:
                est = anchor + (latest - anchor) / progress
            else:
                est = latest + 0.10
            est = min(0.98, max(latest, est))
            
        feasible = (est >= self.floor_ratio - 0.005)
        return float(est), feasible
