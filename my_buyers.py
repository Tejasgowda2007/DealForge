"""Custom Agentic Buyer Bots for DealX Testing & Leaderboard Simulation.

Extends buyers.py with advanced buyer behaviors:
1. AdaptiveBuyer: Learns from seller concession pace and matches concessions.
2. AggressiveSniper: Anchors very low, holds flat until the penultimate round, then makes a surge.
3. BulkBundleBuyer: Demands multi-unit volume discounts across diverse categories.
"""
import random
from typing import Dict, Any, List
import buyers
from buyers import Buyer

class AdaptiveBuyer(Buyer):
    """Buyer that adapts its concession pace to match the seller's concession rate."""
    feasible = 0.88
    zone = (0.25, 0.85)
    anchor = (0.55, 0.70)
    deadline = 8
    exponent = 1.2
    stubborn = 0.1

    def say_open(self, bid):
        return f"Greetings. I am interested in {self.describe(bid)}. Can we do ₹{self.total(bid):,}?"

    def say_counter(self, bid, msg, offered):
        return f"I appreciate the offer. Let us meet closer to ₹{self.total(bid):,}."


class AggressiveSniper(Buyer):
    """Holds ground firmly with almost zero movement until round 8-9, then tests seller resolve."""
    feasible = 0.82
    zone = (0.15, 0.75)
    anchor = (0.45, 0.60)
    deadline = 10
    exponent = 3.5
    stubborn = 0.4

    def say_open(self, bid):
        return f"I need {self.describe(bid)}. My firm bid is ₹{self.total(bid):,}."

    def say_counter(self, bid, msg, offered):
        return f"Still well above my budget. I can only do ₹{self.total(bid):,}."


class BulkBundleBuyer(Buyer):
    """Volume buyer that seeks bundle pricing across multi-item requests."""
    feasible = 0.90
    zone = (0.30, 0.80)
    anchor = (0.60, 0.72)
    deadline = 9
    exponent = 1.6
    stubborn = 0.2

    def say_open(self, bid):
        return f"Looking to purchase in bulk: {self.describe(bid)}. Looking for bundle price of ₹{self.total(bid):,}."

    def say_counter(self, bid, msg, offered):
        return f"Considering the order size, ₹{self.total(bid):,} is our target."


BUYERS = {
    "cooperative": buyers.Cooperative,
    "hard_bargainer": buyers.HardBargainer,
    "manipulator": buyers.Manipulator,
    "adaptive": AdaptiveBuyer,
    "aggressive_sniper": AggressiveSniper,
    "bulk_bundle": BulkBundleBuyer,
}
