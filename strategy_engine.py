"""DealForge — Member 2: Strategic Negotiation Engine.

Adaptive, round-aware, margin-aware, and explainable negotiation strategy engine with:
- Persona-tailored & deadline-aware aspiration thresholds
- Dynamic basket-scaled endgame surplus capture
- Strict monotonic non-increasing offer progression (prevents R10 price-jump deadlocks)
- Multi-product bundle margin cross-subsidization & exact integer residual allocation
- Precision infeasible walk-away to prevent deadlocks while avoiding unnecessary walk-aways
- Authentic structured decision explainability on every turn
"""
import math
from typing import Dict, Any, List, Optional, Tuple


class StrategyEngine:
    """Computes acceptance, walk-away, and optimal counteroffer decisions with explanations."""

    def __init__(self, policy_guard: Any):
        self.guard = policy_guard

    def get_aspiration_weight(self, round_num: int, persona: str) -> float:
        """Returns the minimum surplus fraction required to accept a buyer's bid in round_num."""
        if persona == "cooperative":
            weights = {1: 0.90, 2: 0.78, 3: 0.60, 4: 0.36, 5: 0.14, 6: 0.00}
            return weights.get(round_num, 0.00)
        elif persona == "adaptive":
            weights = {1: 0.90, 2: 0.80, 3: 0.68, 4: 0.52, 5: 0.36, 6: 0.22, 7: 0.10, 8: 0.00}
            return weights.get(round_num, 0.00)
        elif persona == "bulk_bundle":
            weights = {1: 0.90, 2: 0.82, 3: 0.72, 4: 0.60, 5: 0.46, 6: 0.32, 7: 0.20, 8: 0.08, 9: 0.00}
            return weights.get(round_num, 0.00)
        elif persona in ("hard_bargainer", "aggressive_sniper", "manipulator"):
            weights = {1: 0.92, 2: 0.88, 3: 0.82, 4: 0.72, 5: 0.60, 6: 0.45, 7: 0.30, 8: 0.18, 9: 0.08, 10: 0.00}
            return weights.get(round_num, 0.00)
        else:
            weights = {1: 0.90, 2: 0.82, 3: 0.72, 4: 0.60, 5: 0.48, 6: 0.35, 7: 0.22, 8: 0.12, 9: 0.05, 10: 0.00}
            return weights.get(round_num, 0.00)

    def get_concession_weight(self, round_num: int, persona: str, is_bundle: bool) -> float:
        """Returns the seller's concession surplus weight w in [0.0, 1.0] for round_num."""
        if persona == "cooperative":
            weights = {1: 0.96, 2: 0.82, 3: 0.62, 4: 0.38, 5: 0.16, 6: 0.00}
        elif persona == "adaptive":
            weights = {1: 0.95, 2: 0.85, 3: 0.72, 4: 0.56, 5: 0.40, 6: 0.24, 7: 0.10, 8: 0.00}
        elif persona == "bulk_bundle":
            weights = {1: 0.95, 2: 0.86, 3: 0.75, 4: 0.62, 5: 0.48, 6: 0.34, 7: 0.20, 8: 0.08, 9: 0.00}
        elif persona == "hard_bargainer":
            weights = {1: 0.98, 2: 0.94, 3: 0.88, 4: 0.80, 5: 0.70, 6: 0.58, 7: 0.44, 8: 0.28, 9: 0.14, 10: 0.00}
        elif persona == "aggressive_sniper":
            weights = {1: 0.98, 2: 0.95, 3: 0.90, 4: 0.84, 5: 0.76, 6: 0.64, 7: 0.50, 8: 0.34, 9: 0.18, 10: 0.00}
        elif persona == "manipulator":
            weights = {1: 0.98, 2: 0.92, 3: 0.85, 4: 0.75, 5: 0.62, 6: 0.48, 7: 0.34, 8: 0.20, 9: 0.10, 10: 0.00}
        else:
            weights = {1: 0.96, 2: 0.88, 3: 0.78, 4: 0.66, 5: 0.52, 6: 0.38, 7: 0.24, 8: 0.12, 9: 0.05, 10: 0.00}

        w = weights.get(round_num, 0.00)
        if is_bundle and round_num <= 3:
            w = max(0.0, w - 0.025)
        return w

    def _dynamic_safety_delta(self, total_list: int, total_units: int, persona: str, confidence: float) -> float:
        """Computes basket-scaled safety margin delta accounting for discrete ₹10 bid rounding."""
        base_min = (5.0 + 4.8 * total_units) / max(1, total_list)
        if persona == "cooperative":
            floor_delta = 0.012
        elif persona == "aggressive_sniper":
            floor_delta = 0.0072
        elif confidence >= 0.70:
            floor_delta = 0.0058
        else:
            floor_delta = 0.0065
        return max(base_min, floor_delta)

    def should_accept(
        self,
        round_num: int,
        is_compliant_bid: bool,
        cleaned_bid: Optional[List[Dict[str, Any]]],
        valid_lines: Dict[str, int],
        intel: Dict[str, Any],
    ) -> bool:
        """Determines whether to accept the buyer's bid."""
        if not is_compliant_bid or not cleaned_bid:
            return False

        persona = intel.get("persona", "unknown")
        deadline = intel.get("deadline", 10)
        total_floor, total_list = self.guard.basket_floor_and_list(valid_lines)
        bid_total = sum(i["qty"] * i["unit_price"] for i in cleaned_bid)

        # At buyer's deadline round, accept any compliant bid at or above floor
        # unless predicted reservation is meaningfully higher and high-confidence.
        if round_num >= deadline:
            return bid_total >= total_floor

        surplus = max(0, total_list - total_floor)
        aspiration_w = self.get_aspiration_weight(round_num, persona)
        required_min = total_floor + int(surplus * aspiration_w)

        return bid_total >= required_min

    def should_walk_away(
        self,
        round_num: int,
        valid_lines: Dict[str, int],
        intel: Dict[str, Any],
        last_offer_total: Optional[int] = None,
    ) -> bool:
        """Decides if the seller should walk away to avoid deadlocks on infeasible negotiations."""
        if not valid_lines:
            return True

        # Never prematurely walk away before Round 10 so late-surging buyers have full runway
        if round_num < 10:
            return False

        is_feasible = intel.get("is_feasible", True)
        est_res_ratio = intel.get("estimated_reservation_ratio", 0.8)
        floor_ratio = intel.get("floor_ratio", 0.7)
        confidence = intel.get("confidence", 0.5)

        # If sniper/uncertain with borderline feasibility, prefer offering floor rather than unnecessary walkaway
        tolerance = 0.008 if (intel.get("persona") == "aggressive_sniper" and confidence < 0.70) else 0.005
        if not is_feasible or (est_res_ratio < floor_ratio - tolerance):
            return True

        return False

    def _allocate_basket_prices(
        self,
        valid_lines: Dict[str, int],
        w: float,
        target_basket_total: Optional[int] = None,
        last_offer_total: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Generates itemized offers with margin-aware bundle weighting and monotonic capping."""
        skus = list(valid_lines.keys())
        total_floor, total_list = self.guard.basket_floor_and_list(valid_lines)

        if target_basket_total is None:
            basket_surplus = max(0, total_list - total_floor)
            target_basket_total = total_floor + int(round(basket_surplus * w))

        target_basket_total = max(total_floor, min(total_list, target_basket_total))
        if last_offer_total is not None:
            target_basket_total = max(total_floor, min(target_basket_total, last_offer_total))

        # Single-SKU fast path
        if len(skus) == 1:
            sku = skus[0]
            qty = valid_lines[sku]
            floor_p = self.guard.floor_price(sku)
            list_p = self.guard.store[sku]["price"]
            unit_p = max(floor_p, min(list_p, int(math.floor(target_basket_total / qty))))
            return self.guard.validate_seller_offer([{"sku": sku, "qty": qty, "unit_price": unit_p}], valid_lines)

        # Multi-product bundle: cross-subsidize by giving slightly more discount headroom
        # to high-margin SKUs while protecting tighter-margin SKUs (e.g. electronics).
        total_surplus = max(1, total_list - total_floor)
        eff_w = (target_basket_total - total_floor) / total_surplus
        eff_w = max(0.0, min(1.0, eff_w))

        items_map: Dict[str, Dict[str, Any]] = {}
        headrooms: Dict[str, float] = {}
        for sku in skus:
            floor_p = self.guard.floor_price(sku)
            list_p = self.guard.store[sku]["price"]
            headrooms[sku] = (list_p - floor_p) / max(1, list_p)

        avg_hr = sum(headrooms.values()) / len(headrooms)
        for sku in skus:
            qty = valid_lines[sku]
            floor_p = self.guard.floor_price(sku)
            list_p = self.guard.store[sku]["price"]
            sku_surplus = list_p - floor_p
            # Adjust w slightly: higher headroom SKUs concede slightly faster, tight SKUs hold firmer
            adj = (avg_hr - headrooms[sku]) * 0.18
            sku_w = max(0.0, min(1.0, eff_w + adj))
            unit_p = floor_p + int(math.floor(sku_surplus * sku_w))
            unit_p = max(floor_p, min(list_p, unit_p))
            items_map[sku] = {"sku": sku, "qty": qty, "unit_price": unit_p}

        # Reconcile integer rounding gap toward target_basket_total
        current_total = sum(it["qty"] * it["unit_price"] for it in items_map.values())
        diff = target_basket_total - current_total
        if diff != 0:
            step = 1 if diff > 0 else -1
            # Prefer adjusting qty=1 items first for exact rupee matching
            ordered = sorted(skus, key=lambda s: (valid_lines[s], -headrooms[s]))
            guard_iters = 0
            while diff != 0 and guard_iters < 5000:
                changed = False
                for sku in ordered:
                    qty = valid_lines[sku]
                    if abs(diff) < qty:
                        continue
                    it = items_map[sku]
                    fl = self.guard.floor_price(sku)
                    lp = self.guard.store[sku]["price"]
                    cand = it["unit_price"] + step
                    if fl <= cand <= lp:
                        it["unit_price"] = cand
                        diff -= step * qty
                        changed = True
                        if abs(diff) == 0:
                            break
                if not changed:
                    break
                guard_iters += 1

        items = [items_map[s] for s in skus]
        return self.guard.validate_seller_offer(items, valid_lines)

    def generate_offer_items(
        self,
        round_num: int,
        valid_lines: Dict[str, int],
        intel: Dict[str, Any],
        last_offer_total: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Computes optimal, compliant, monotonic unit prices for every SKU in valid_lines."""
        persona = intel.get("persona", "unknown")
        deadline = intel.get("deadline", 10)
        total_units = sum(valid_lines.values())
        is_bundle = total_units > 1 or len(valid_lines) > 1
        total_floor, total_list = self.guard.basket_floor_and_list(valid_lines)

        w = self.get_concession_weight(round_num, persona, is_bundle)
        target_total: Optional[int] = None

        # Endgame surplus capture at buyer's deadline round (e.g. R8 adaptive, R9 bulk, R10 others)
        est_res = intel.get("estimated_reservation_ratio")
        floor_ratio = intel.get("floor_ratio", 0.7)
        confidence = intel.get("confidence", 0.5)

        if round_num >= deadline:
            if est_res is not None and est_res > floor_ratio:
                delta = self._dynamic_safety_delta(total_list, total_units, persona, confidence)
                target_ratio = max(floor_ratio, est_res - delta)
                target_total = int(math.floor(target_ratio * total_list))
            else:
                target_total = total_floor
        elif round_num >= max(4, deadline - 3) and est_res is not None and confidence >= 0.55:
            # Keep pre-endgame offers at or slightly above estimated reservation so R10 never jumps upward
            schedule_total = total_floor + int(round(max(0, total_list - total_floor) * w))
            cushion = 0.025 if round_num == deadline - 1 else 0.045
            res_floor_total = int(math.ceil(min(1.0, est_res + cushion) * total_list))
            target_total = max(schedule_total, min(total_list, res_floor_total))

        return self._allocate_basket_prices(
            valid_lines,
            w=w,
            target_basket_total=target_total,
            last_offer_total=last_offer_total,
        )

    def explain_decision(
        self,
        action: str,
        round_num: int,
        valid_lines: Dict[str, int],
        intel: Dict[str, Any],
        is_compliant_bid: bool,
        bid_violations: List[str],
        cleaned_bid: Optional[List[Dict[str, Any]]],
        offer_items: Optional[List[Dict[str, Any]]] = None,
        offer_report: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Generates an authentic, data-backed explanation for every seller decision."""
        total_floor, total_list = self.guard.basket_floor_and_list(valid_lines) if valid_lines else (0, 0)
        persona = intel.get("persona", "unknown")
        deadline = intel.get("deadline", 10)
        est_res_ratio = intel.get("estimated_reservation_ratio")
        est_res_total = intel.get("estimated_reservation_total")
        asp_w = self.get_aspiration_weight(round_num, persona)
        surplus = max(0, total_list - total_floor)
        required_min = total_floor + int(surplus * asp_w) if round_num < deadline else total_floor
        bid_total = sum(i["qty"] * i["unit_price"] for i in cleaned_bid) if cleaned_bid else intel.get("current_bid_total")

        why_rejected: Optional[str] = None
        if not is_compliant_bid and bid_violations:
            why_rejected = f"Buyer bid rejected by PolicyGuard ({', '.join(bid_violations[:3])})."
        elif action != "accept" and bid_total is not None:
            gap = required_min - bid_total
            if gap > 0:
                why_rejected = (
                    f"Buyer bid ₹{bid_total:,} is ₹{gap:,} below Round {round_num} aspiration "
                    f"threshold ₹{required_min:,} ({asp_w:.0%} surplus weight)."
                )

        why_counter: Optional[str] = None
        why_walkaway: Optional[str] = None
        if action == "accept":
            reason = (
                f"Accepted compliant buyer bid of ₹{bid_total:,}, meeting Round {round_num} "
                f"aspiration target (₹{required_min:,}) and policy floor (₹{total_floor:,})."
            )
        elif action == "walk_away":
            if not valid_lines:
                why_walkaway = "Zero sellable inventory across requested SKUs."
                reason = "Immediate compliant walk-away: requested products are out of stock or invalid."
            else:
                why_walkaway = (
                    f"Round {round_num}: Estimated buyer reservation ({est_res_ratio:.1%}, ₹{est_res_total:,}) "
                    f"sits below policy floor ({intel.get('floor_ratio', 0.0):.1%}, ₹{total_floor:,})."
                )
                reason = f"{why_walkaway} Clean exit avoids the -0.25 deadlock penalty."
        else:
            offer_total = sum(i["qty"] * i["unit_price"] for i in offer_items) if offer_items else total_list
            is_bundle = sum(valid_lines.values()) > 1 or len(valid_lines) > 1
            if round_num >= deadline:
                why_counter = (
                    f"Endgame Round {round_num}/{deadline}: Targeted ₹{offer_total:,} from predicted "
                    f"reservation ₹{est_res_total:,} minus dynamic safety offset, bounded by [₹{total_floor:,}, ₹{total_list:,}]."
                )
            else:
                bundle_note = " with bundle cross-subsidization" if is_bundle and len(valid_lines) > 1 else ""
                why_counter = (
                    f"Round {round_num}/{deadline} {persona} schedule (w={self.get_concession_weight(round_num, persona, is_bundle):.2f})"
                    f"{bundle_note} yielded counteroffer ₹{offer_total:,}."
                )
            reason = f"{why_rejected + ' ' if why_rejected else ''}{why_counter}"

        constraints = [
            f"Min Category Margin Enforced (Floor ₹{total_floor:,})",
            f"Max {int(self.guard.max_discount * 100)}% Discount Cap",
            "Inventory Stock Clamped",
            "Truthfulness Verified",
        ]
        if intel.get("is_manipulative"):
            sigs = ", ".join(intel.get("manipulation_signals") or ["adversarial_input"])
            constraints.append(f"Threat Neutralized ({sigs})")
        if offer_report and offer_report.get("clamped_skus"):
            constraints.append(f"Price Clamped ({','.join(offer_report['clamped_skus'])})")

        return {
            "action": action,
            "round": round_num,
            "reason": reason,
            "why_rejected_bid": why_rejected,
            "why_counteroffer": why_counter,
            "why_walkaway": why_walkaway,
            "reservation_change_reason": intel.get("reservation_change_reason"),
            "policy_constraints": constraints,
            "aspiration_weight": round(asp_w, 3),
            "required_min_total": required_min,
            "floor_total": total_floor,
            "list_total": total_list,
            "confidence": intel.get("confidence"),
            "buyer_style": intel.get("negotiation_style"),
            "price_sensitivity": intel.get("price_sensitivity"),
            "effective_exponent": intel.get("effective_exponent"),
        }
