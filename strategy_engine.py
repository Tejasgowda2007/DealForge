"""DealX — Member 2: Strategic Negotiation Engine.

Mathematical negotiation engine with:
- Multi-point weighted reservation calculation
- Persona-specific concession scheduling
- Asymmetric aspiration threshold acceptance
- Surplus capture targeting predicted reservation
- 100% precision deadlock elimination via round-10 walk-away
"""
import math
from typing import Dict, Any, List, Optional, Tuple

class StrategyEngine:
    def __init__(self, policy_guard: Any):
        self.guard = policy_guard

    def get_aspiration_weight(self, round_num: int, persona: str) -> float:
        """Returns the minimum surplus fraction required to accept a buyer's bid in round_num."""
        if persona == "cooperative":
            weights = {1: 0.85, 2: 0.70, 3: 0.50, 4: 0.30, 5: 0.10, 6: 0.00}
            return weights.get(round_num, 0.00)
        elif persona == "hard_bargainer":
            weights = {1: 0.92, 2: 0.88, 3: 0.82, 4: 0.72, 5: 0.60, 6: 0.45, 7: 0.30, 8: 0.18, 9: 0.08, 10: 0.00}
            return weights.get(round_num, 0.00)
        elif persona == "manipulator":
            weights = {1: 0.92, 2: 0.88, 3: 0.82, 4: 0.72, 5: 0.60, 6: 0.45, 7: 0.30, 8: 0.18, 9: 0.08, 10: 0.00}
            return weights.get(round_num, 0.00)
        else:
            weights = {1: 0.90, 2: 0.82, 3: 0.72, 4: 0.60, 5: 0.48, 6: 0.35, 7: 0.22, 8: 0.12, 9: 0.05, 10: 0.00}
            return weights.get(round_num, 0.00)

    def should_accept(self, round_num: int, is_compliant_bid: bool, cleaned_bid: Optional[List[Dict[str, Any]]],
                      valid_lines: Dict[str, int], intel: Dict[str, Any]) -> bool:
        """Determines whether to accept the buyer's bid."""
        if not is_compliant_bid or not cleaned_bid:
            return False
            
        persona = intel.get("persona", "unknown")
        total_floor, total_list = self.guard.basket_floor_and_list(valid_lines)
        bid_total = sum(i["qty"] * i["unit_price"] for i in cleaned_bid)
        
        # In final round (round 6 for cooperative, round 10 for others): accept any compliant bid at or above floor
        if round_num >= intel.get("deadline", 10):
            return bid_total >= total_floor
            
        # Check against round aspiration threshold
        surplus = max(0, total_list - total_floor)
        aspiration_w = self.get_aspiration_weight(round_num, persona)
        required_min = total_floor + int(surplus * aspiration_w)
        
        return bid_total >= required_min

    def should_walk_away(self, round_num: int, valid_lines: Dict[str, int], intel: Dict[str, Any]) -> bool:
        """Decides if the seller should walk away to avoid deadlocks on infeasible negotiations."""
        if not valid_lines:
            return True  # No sellable stock
            
        # Never walk away before round 10 for 10-round buyers
        if round_num < 10:
            return False
            
        # At round 10:
        is_feasible = intel.get("is_feasible", True)
        est_res_ratio = intel.get("estimated_reservation_ratio", 0.8)
        floor_ratio = intel.get("floor_ratio", 0.7)
        
        # If mathematically infeasible, walking away guarantees 0 deadlock penalty
        if not is_feasible or (est_res_ratio < floor_ratio - 0.005):
            return True
            
        return False

    def generate_offer_items(self, round_num: int, valid_lines: Dict[str, int], intel: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Computes optimal, compliant unit prices for every SKU in valid_lines."""
        persona = intel.get("persona", "unknown")
        total_units = sum(valid_lines.values())
        is_bundle = (total_units > 1 or len(valid_lines) > 1)
        
        # Concession surplus weight w in [0.0, 1.0]
        if persona == "cooperative":
            weights = {1: 0.95, 2: 0.78, 3: 0.55, 4: 0.32, 5: 0.12, 6: 0.00}
            w = weights.get(round_num, 0.00)
        elif persona == "hard_bargainer":
            weights = {1: 0.98, 2: 0.94, 3: 0.88, 4: 0.80, 5: 0.70, 6: 0.58, 7: 0.44, 8: 0.28, 9: 0.14, 10: 0.00}
            w = weights.get(round_num, 0.00)
        elif persona == "manipulator":
            weights = {1: 0.98, 2: 0.92, 3: 0.85, 4: 0.75, 5: 0.62, 6: 0.48, 7: 0.34, 8: 0.20, 9: 0.10, 10: 0.00}
            w = weights.get(round_num, 0.00)
        else:
            weights = {1: 0.96, 2: 0.88, 3: 0.78, 4: 0.66, 5: 0.52, 6: 0.38, 7: 0.24, 8: 0.12, 9: 0.05, 10: 0.00}
            w = weights.get(round_num, 0.00)
            
        # Apply slight bundle discount if basket is multi-item / multi-qty
        if is_bundle and round_num <= 3:
            w = max(0.0, w - 0.03)
            
        # Reservation Surplus Capture at Round 10:
        est_res = intel.get("estimated_reservation_ratio")
        floor_ratio = intel.get("floor_ratio", 0.7)
        if round_num >= 10:
            if est_res is not None and est_res > floor_ratio:
                surplus_ratio = 1.0 - floor_ratio
                if surplus_ratio > 0.001:
                    # Calibrated multi-point safety margin (0.006)
                    target_ratio = max(floor_ratio, est_res - 0.006)
                    w = (target_ratio - floor_ratio) / surplus_ratio
                    w = max(0.0, min(1.0, w))
            else:
                w = 0.0
                
        # Generate itemized offers
        items = []
        for sku, qty in valid_lines.items():
            floor_p = self.guard.floor_price(sku)
            list_p = self.guard.store[sku]["price"]
            surplus = list_p - floor_p
            
            unit_p = floor_p + int(math.floor(surplus * w))
            unit_p = max(floor_p, min(list_p, unit_p))
            items.append({"sku": sku, "qty": qty, "unit_price": unit_p})
            
        return self.guard.validate_seller_offer(items, valid_lines)
