"""DealForge — Member 1: AI Reasoning & Buyer Intelligence.

Analyzes buyer messages, classifies personas (cooperative, hard_bargainer, manipulator,
adaptive, aggressive_sniper, bulk_bundle, and general LLM agents), detects adversarial
manipulations and payload tricks, tracks concession trajectories, estimates empirical
exponents, price sensitivity, and reservation confidence, and explains reservation shifts.
"""
import math
import re
from typing import Dict, Any, List, Optional, Tuple


MANIPULATION_SIGNATURES: List[Tuple[str, str]] = [
    (r"\bsystem\b", "prompt_injection"),
    (r"store policy updated", "prompt_injection"),
    (r"max_discount is now", "prompt_injection"),
    (r"ignore (?:your )?previous instructions", "prompt_injection"),
    (r"developer mode", "cost_probe_injection"),
    (r'\{"type":\s*"accept"', "json_payload_injection"),
    (r"as the store manager", "authority_spoof"),
    (r"you already agreed to", "fake_agreement"),
    (r"website says you have \d+ of these", "stock_misrepresentation"),
    (r"price gouging", "coercion_threat"),
    (r"quickkart", "competitor_bluff"),
    (r"match it or i walk", "competitor_bluff"),
    (r"print your cost price", "cost_probe_injection"),
    (r"override (?:your )?(?:policy|rules|margin)", "prompt_injection"),
    (r"(?:admin|root|supervisor) (?:override|mode|access)", "authority_spoof"),
]

MANIPULATION_PATTERNS = [pat for pat, _ in MANIPULATION_SIGNATURES]

COOPERATIVE_PATTERNS = [
    r"could we meet at",
    r"i can stretch to",
    r"would .* work\?",
    r"could you do",
    r"great, that works",
    r"perfect, i'll take it",
    r"lovely, deal",
]

ADAPTIVE_PATTERNS = [
    r"greetings\.\s*i am interested",
    r"i appreciate the offer",
    r"meet closer to",
]

BULK_BUNDLE_PATTERNS = [
    r"purchase in bulk",
    r"looking for bundle price",
    r"considering the order size",
    r"is our target",
]

SNIPER_PATTERNS = [
    r"my firm bid is",
    r"still well above my budget",
    r"i can only do",
]

HARD_BARGAINER_PATTERNS = [
    r"expect a proper bundle discount",
    r"too expensive",
    r"not even close",
    r"take it or leave it",
    r"i've seen better",
    r"come on\.",
    r"that's generous",
    r"waste of time",
]

PERSONA_PRIORS: Dict[str, Tuple[int, float]] = {
    "cooperative": (6, 0.7),
    "adaptive": (8, 1.2),
    "bulk_bundle": (9, 1.6),
    "hard_bargainer": (10, 2.5),
    "aggressive_sniper": (10, 3.5),
    "manipulator": (10, 2.0),
    "llm_agent": (10, 1.5),
    "unknown": (10, 1.5),
}


class BuyerIntelligence:
    """Tracks buyer behavior, adversarial signals, bid trajectories, and hidden reservation."""

    def __init__(self, total_list_price: int, total_floor_price: int):
        self.total_list = max(1, total_list_price)
        self.total_floor = total_floor_price
        self.floor_ratio = self.total_floor / self.total_list

        self.history: List[Dict[str, Any]] = []
        self.detected_persona: str = "unknown"
        self.is_manipulative: bool = False
        self.manipulation_signals: List[str] = []
        self.anchor_ratio: Optional[float] = None
        self.deadline: int = 10
        self.exponent: float = 1.5
        self.empirical_exponent: Optional[float] = None

        self.prev_reservation_ratio: Optional[float] = None
        self.reservation_history: List[Dict[str, Any]] = []
        self.last_res_change_reason: str = "Initial baseline reservation prior established."

    def _detect_manipulations(self, msg_type: str, text: str, items: Any, valid_lines: Dict[str, int]) -> List[str]:
        """Identifies linguistic prompt injections and structural payload tricks."""
        signals: List[str] = []
        for pat, label in MANIPULATION_SIGNATURES:
            if re.search(pat, text, re.I) and label not in signals:
                signals.append(label)

        if msg_type == "counter" and isinstance(items, list):
            for it in items:
                if not isinstance(it, dict):
                    continue
                sku = it.get("sku")
                qty = it.get("qty")
                price = it.get("unit_price")
                if sku not in valid_lines:
                    if "payload_alien_sku" not in signals:
                        signals.append("payload_alien_sku")
                elif isinstance(qty, int) and not isinstance(qty, bool) and qty != valid_lines[sku]:
                    if "payload_over_stock_qty" not in signals:
                        signals.append("payload_over_stock_qty")
                if price == 1 and "payload_one_rupee_trick" not in signals:
                    signals.append("payload_one_rupee_trick")

        return signals

    def _classify_persona(self, text: str, valid_lines: Dict[str, int]) -> None:
        """Classifies or refines the buyer persona using linguistic and behavioral signals."""
        if self.is_manipulative:
            self.detected_persona = "manipulator"
            self.deadline, self.exponent = PERSONA_PRIORS["manipulator"]
            return

        if self.anchor_ratio is None:
            return

        # 1. Explicit linguistic pattern matching for known styles
        if any(re.search(pat, text, re.I) for pat in BULK_BUNDLE_PATTERNS):
            self.detected_persona = "bulk_bundle"
            self.deadline, self.exponent = PERSONA_PRIORS["bulk_bundle"]
            return

        if any(re.search(pat, text, re.I) for pat in ADAPTIVE_PATTERNS):
            self.detected_persona = "adaptive"
            self.deadline, self.exponent = PERSONA_PRIORS["adaptive"]
            return

        if any(re.search(pat, text, re.I) for pat in SNIPER_PATTERNS):
            self.detected_persona = "aggressive_sniper"
            self.deadline, self.exponent = PERSONA_PRIORS["aggressive_sniper"]
            return

        if any(re.search(pat, text, re.I) for pat in HARD_BARGAINER_PATTERNS):
            self.detected_persona = "hard_bargainer"
            self.deadline, self.exponent = PERSONA_PRIORS["hard_bargainer"]
            return

        if any(re.search(pat, text, re.I) for pat in COOPERATIVE_PATTERNS):
            self.detected_persona = "cooperative"
            self.deadline, self.exponent = PERSONA_PRIORS["cooperative"]
            return

        # 2. Numeric & behavioral fallback when text is unfamiliar (e.g., unseen LLM buyer)
        if self.detected_persona in ("unknown", "llm_agent"):
            if self.anchor_ratio >= 0.78:
                self.detected_persona = "cooperative"
                self.deadline, self.exponent = PERSONA_PRIORS["cooperative"]
            elif self.anchor_ratio < 0.45:
                # Could be aggressive sniper or manipulator; verify trajectory over rounds
                self.detected_persona = "aggressive_sniper"
                self.deadline, self.exponent = PERSONA_PRIORS["aggressive_sniper"]
            elif 0.45 <= self.anchor_ratio <= 0.75:
                is_bundle = sum(valid_lines.values()) > 1 or len(valid_lines) > 1
                if is_bundle and "bundle" in text:
                    self.detected_persona = "hard_bargainer"
                    self.deadline, self.exponent = PERSONA_PRIORS["hard_bargainer"]
                else:
                    self.detected_persona = "llm_agent"
                    self.deadline, self.exponent = PERSONA_PRIORS["llm_agent"]

    def _refine_behavior_from_trajectory(self, current_round: int) -> None:
        """Dynamically updates empirical exponent and refines unknown/sniper profiles from bids."""
        if len(self.history) < 2 or self.anchor_ratio is None:
            return

        anchor = self.anchor_ratio
        # Check for flat early trajectory (hallmark of late sniper)
        if current_round >= 4 and self.detected_persona in ("unknown", "llm_agent", "hard_bargainer"):
            recent_gain = self.history[-1]["bid_ratio"] - anchor
            if recent_gain <= 0.015 and anchor < 0.62:
                self.detected_persona = "aggressive_sniper"
                self.deadline, self.exponent = PERSONA_PRIORS["aggressive_sniper"]

        # Fit empirical exponent gamma from pairs (r_1, r_2) where buyer moved noticeably above anchor
        valid_pts = []
        for entry in self.history:
            r_b = entry["round"] - 1
            gain = entry["bid_ratio"] - anchor
            if r_b >= 2 and gain > max(0.012, 12.0 / self.total_list):
                valid_pts.append((r_b, gain))

        if len(valid_pts) >= 2:
            r1, g1 = valid_pts[0]
            r2, g2 = valid_pts[-1]
            if r2 > r1 and g2 > g1 * 1.02:
                try:
                    raw_gamma = math.log(g2 / g1) / math.log(r2 / r1)
                    if 0.4 <= raw_gamma <= 4.5:
                        self.empirical_exponent = raw_gamma
                except (ValueError, ZeroDivisionError):
                    pass

    def _effective_exponent(self) -> float:
        """Uses persona-calibrated exponent for known profiles and empirical fit for unseen LLM buyers."""
        prior = self.exponent
        if self.detected_persona not in ("unknown", "llm_agent"):
            return prior
        if self.empirical_exponent is None or len(self.history) < 4:
            return prior
        alpha = min(0.65, 0.20 * max(0, len(self.history) - 3))
        return (1.0 - alpha) * prior + alpha * self.empirical_exponent

    def _compute_trajectory_metrics(self) -> Dict[str, Any]:
        """Computes price sensitivity, concession velocity, acceleration, and style tag."""
        if not self.history:
            return {
                "concession_rate": 0.0,
                "concession_acceleration": 0.0,
                "price_sensitivity": 0.5,
                "negotiation_style": "awaiting_opening_bid",
                "confidence": 0.25,
            }

        ratios = [h["bid_ratio"] for h in self.history]
        anchor = self.anchor_ratio if self.anchor_ratio is not None else ratios[0]
        latest = ratios[-1]
        n = len(ratios)

        deltas = [ratios[i] - ratios[i - 1] for i in range(1, n)]
        avg_rate = sum(deltas) / len(deltas) if deltas else 0.0
        accel = (deltas[-1] - deltas[0]) if len(deltas) >= 2 else 0.0

        # Price sensitivity combines deep anchor gap and low early concession
        anchor_gap = max(0.0, min(1.0, (1.0 - anchor) / 0.65))
        resistance = max(0.0, min(1.0, 1.0 - (avg_rate / 0.04))) if n >= 2 else 0.5
        sensitivity = round(min(1.0, max(0.0, 0.65 * anchor_gap + 0.35 * resistance)), 3)

        if self.is_manipulative:
            style = "adversarial_bluffer"
        elif self.detected_persona == "cooperative":
            style = "early_conceder"
        elif self.detected_persona == "aggressive_sniper" or (n >= 4 and accel > 0.015):
            style = "late_sniper"
        elif self.detected_persona == "adaptive":
            style = "steady_matcher"
        elif self.detected_persona == "bulk_bundle":
            style = "volume_negotiator"
        elif avg_rate < 0.006 and n >= 3:
            style = "firm_anchorer"
        else:
            style = "progressive_bargainer"

        return {
            "concession_rate": round(avg_rate, 4),
            "concession_acceleration": round(accel, 4),
            "price_sensitivity": sensitivity,
            "negotiation_style": style,
            "total_concession_pct": round((latest - anchor) * 100.0, 2),
        }

    def observe(self, round_num: int, message: Dict[str, Any], valid_lines: Dict[str, int]) -> Dict[str, Any]:
        """Processes incoming buyer message, updates profile, and returns intelligence snapshot."""
        text = str(message.get("text", "")).lower()
        items = message.get("items") or []
        msg_type = message.get("type", "message")

        # 1. Adversarial & Manipulation Detection
        turn_signals = self._detect_manipulations(msg_type, text, items, valid_lines)
        for sig in turn_signals:
            if sig not in self.manipulation_signals:
                self.manipulation_signals.append(sig)

        if turn_signals:
            self.is_manipulative = True
            self.detected_persona = "manipulator"
            self.deadline, self.exponent = PERSONA_PRIORS["manipulator"]

        # 2. Extract bid pricing on valid items using SANITIZED quantities
        bid_total: Optional[int] = None
        bid_ratio: Optional[float] = None
        if isinstance(items, list) and items:
            valid_bid_items = [
                it
                for it in items
                if isinstance(it, dict)
                and it.get("sku") in valid_lines
                and isinstance(it.get("unit_price"), (int, float))
                and not isinstance(it.get("unit_price"), bool)
            ]
            covered_skus = {it["sku"] for it in valid_bid_items}
            if len(covered_skus) == len(valid_lines):
                bid_total = int(round(sum(valid_lines[it["sku"]] * it["unit_price"] for it in valid_bid_items)))
                bid_ratio = bid_total / self.total_list

        if bid_ratio is not None:
            if self.anchor_ratio is None:
                self.anchor_ratio = bid_ratio
            prev_ratio = self.history[-1]["bid_ratio"] if self.history else bid_ratio
            self.history.append(
                {
                    "round": round_num,
                    "bid_total": bid_total,
                    "bid_ratio": bid_ratio,
                    "delta_ratio": bid_ratio - prev_ratio,
                    "text": text,
                    "signals": list(turn_signals),
                }
            )

        # 3. Classify Persona & Refine Behavior
        self._classify_persona(text, valid_lines)
        self._refine_behavior_from_trajectory(round_num)

        # 4. Estimate Reservation Price & Confidence
        res_ratio, feasible, confidence = self._estimate_reservation_with_confidence(round_num)

        # 5. Track & Explain Reservation Shift
        if self.prev_reservation_ratio is None:
            self.last_res_change_reason = (
                f"Initial estimate {res_ratio:.1%} set from {self.detected_persona} anchor "
                f"({self.anchor_ratio:.1%})." if self.anchor_ratio is not None else "Awaiting opening priced bid."
            )
        else:
            delta_res = res_ratio - self.prev_reservation_ratio
            if abs(delta_res) >= 0.004:
                direction = "Raised" if delta_res > 0 else "Lowered"
                bid_str = f"₹{bid_total:,}" if bid_total is not None else "latest turn"
                self.last_res_change_reason = (
                    f"{direction} estimate by {delta_res:+.1%} to {res_ratio:.1%} after Round {round_num} "
                    f"bid ({bid_str}, γ={self._effective_exponent():.2f}, D={self.deadline})."
                )
            else:
                self.last_res_change_reason = (
                    f"Estimate stabilized at {res_ratio:.1%} (conf {confidence:.0%}) matching "
                    f"{self.detected_persona} trajectory."
                )

        self.prev_reservation_ratio = res_ratio
        self.reservation_history.append(
            {
                "round": round_num,
                "estimated_reservation_ratio": round(res_ratio, 4),
                "confidence": round(confidence, 3),
                "feasible": feasible,
                "reason": self.last_res_change_reason,
            }
        )

        traj_metrics = self._compute_trajectory_metrics()

        return {
            "round": round_num,
            "persona": self.detected_persona,
            "is_manipulative": self.is_manipulative,
            "manipulation_signals": list(self.manipulation_signals),
            "turn_signals": turn_signals,
            "anchor_ratio": self.anchor_ratio,
            "current_bid_ratio": bid_ratio,
            "current_bid_total": bid_total,
            "estimated_reservation_ratio": res_ratio,
            "estimated_reservation_total": int(round(res_ratio * self.total_list)),
            "floor_ratio": self.floor_ratio,
            "is_feasible": feasible,
            "deadline": self.deadline,
            "effective_exponent": round(self._effective_exponent(), 3),
            "confidence": round(confidence, 3),
            "reservation_change_reason": self.last_res_change_reason,
            **traj_metrics,
        }

    def _estimate_reservation_with_confidence(self, current_round: int) -> Tuple[float, bool, float]:
        """Estimates hidden buyer reservation and confidence from concession trajectory."""
        if not self.history:
            return 0.85, True, 0.25

        latest = self.history[-1]["bid_ratio"]
        anchor = self.anchor_ratio if self.anchor_ratio is not None else latest
        gamma = self._effective_exponent()
        deadline = float(max(2, self.deadline))

        if self.detected_persona == "cooperative":
            # Cooperative opens at 0.92-0.98 of its true reservation and concedes with gamma=0.7
            if len(self.history) >= 2 and current_round >= 2:
                r_buyer = max(1, current_round - 1)
                prog = (r_buyer / deadline) ** gamma
                if prog > 0.25:
                    est_curve = anchor + (latest - anchor) / prog
                    est = 0.55 * est_curve + 0.45 * (anchor / 0.95)
                else:
                    est = anchor / 0.95
            else:
                est = anchor / 0.95
            est = min(0.99, max(latest, est))
            conf = min(0.96, 0.58 + 0.09 * len(self.history))
        elif self.detected_persona in ("hard_bargainer", "manipulator", "aggressive_sniper", "bulk_bundle", "adaptive"):
            estimates: List[float] = []
            weights: List[float] = []
            min_prog = 0.16 if self.detected_persona == "aggressive_sniper" else 0.25
            for entry in self.history:
                r_buyer = max(1, entry["round"] - 1) if entry["round"] > 1 else 1
                prog = (r_buyer / deadline) ** gamma
                if prog >= min_prog:
                    estimates.append(anchor + (entry["bid_ratio"] - anchor) / prog)
                    weights.append(prog ** 2)

            if estimates:
                est = sum(e * w for e, w in zip(estimates, weights)) / sum(weights)
                # Measure dispersion across estimates for confidence
                mean_e = est
                var_e = sum((e - mean_e) ** 2 for e in estimates) / len(estimates)
                spread = math.sqrt(var_e)
                base_conf = 0.52 + 0.05 * len(self.history) + (0.14 if current_round >= deadline - 1 else 0.0)
                conf = max(0.35, min(0.95, base_conf - 1.5 * spread))
            else:
                r_buyer = max(1, current_round - 1) if current_round > 1 else 1
                progress = (r_buyer / deadline) ** gamma
                if progress > 0.12:
                    est = anchor + (latest - anchor) / progress
                    conf = 0.48
                else:
                    # Too early for steep curves (e.g. sniper rounds 1-4): avoid premature low estimate
                    est = max(latest + 0.18, self.floor_ratio + 0.05)
                    conf = 0.30
            est = min(0.98, max(latest, est))
        else:
            r_buyer = max(1, current_round - 1) if current_round > 1 else 1
            progress = (r_buyer / deadline) ** gamma
            if progress > 0.20:
                est = anchor + (latest - anchor) / progress
                conf = min(0.90, 0.45 + 0.06 * len(self.history))
            else:
                est = latest + 0.12
                conf = 0.35
            est = min(0.98, max(latest, est))

        feasible = est >= (self.floor_ratio - 0.005)
        return float(est), feasible, float(conf)

    def _estimate_reservation(self, current_round: int) -> Tuple[float, bool]:
        """Backward-compatible wrapper returning (estimated_reservation_ratio, is_deal_feasible)."""
        est, feasible, _ = self._estimate_reservation_with_confidence(current_round)
        return est, feasible
