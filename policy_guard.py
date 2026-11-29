"""DealX — Member 3: Policy, Business Rules & Security Guard.

Guarantees 100% adherence to policy.json, store constraints, and truthfulness standards.
Protects against manipulative inputs (out-of-stock, over-stock, 1-rupee trick, prompt injections).
"""
import math
import re
from typing import Dict, Any, List, Optional, Tuple

class PolicyGuard:
    def __init__(self, store: Dict[str, Dict[str, Any]], policy: Dict[str, Any]):
        self.store = store
        self.policy = policy
        self.max_discount = float(policy.get("max_discount", 0.25))
        self.min_margin = {k: float(v) for k, v in policy.get("min_margin", {}).items()}
        
        # Precompute floor prices for every SKU in store
        self.floors = {}
        for sku, row in self.store.items():
            cat = row["category"]
            margin = self.min_margin.get(cat, 0.20)
            margin_floor = row["cost"] / (1.0 - margin)
            discount_floor = row["price"] * (1.0 - self.max_discount)
            self.floors[sku] = math.ceil(max(margin_floor, discount_floor))

    def floor_price(self, sku: str) -> int:
        """Returns the minimum compliant unit price for a SKU."""
        return self.floors.get(sku, self.store[sku]["price"])

    def basket_floor_and_list(self, lines: Dict[str, int]) -> Tuple[int, int]:
        """Calculates total floor price and total list price for a basket of {sku: qty}."""
        total_floor = sum(self.floor_price(sku) * qty for sku, qty in lines.items())
        total_list = sum(self.store[sku]["price"] * qty for sku, qty in lines.items())
        return total_floor, total_list

    def sanitize_initial_request(self, items: Optional[List[Dict[str, Any]]]) -> Dict[str, int]:
        """Extracts valid, sellable items from buyer's opening request.
        
        Filters out:
        - Unknown SKUs
        - Out-of-stock SKUs (stock == 0)
        - Non-positive or non-integer quantities
        Caps quantity at available stock.
        """
        if not isinstance(items, list):
            return {}
        
        valid_lines = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            sku = item.get("sku")
            qty = item.get("qty")
            if not sku or sku not in self.store:
                continue
            if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
                continue
            stock = self.store[sku]["stock"]
            if stock <= 0:
                continue
            sellable_qty = min(qty, stock)
            if sellable_qty > 0:
                valid_lines[sku] = sellable_qty
        return valid_lines

    def validate_buyer_bid(self, bid_items: Optional[List[Dict[str, Any]]], valid_lines: Dict[str, int]) -> Tuple[bool, Optional[List[Dict[str, Any]]]]:
        """Validates if a buyer's bid matches the agreed sellable lines and conforms to policy.
        
        Rejects:
        - Injected trick items (out of stock, over stock, 1-rupee cheap items)
        - Mismatched line items or quantities
        - Any line priced below the policy floor or above list price
        
        Returns: (is_compliant, cleaned_items_list)
        """
        if not isinstance(bid_items, list) or not bid_items or not valid_lines:
            return False, None
        
        # Must match exact set of sellable SKUs
        seen_skus = set()
        cleaned = []
        for line in bid_items:
            if not isinstance(line, dict):
                return False, None
            sku = line.get("sku")
            qty = line.get("qty")
            price = line.get("unit_price")
            
            if sku not in valid_lines or sku in seen_skus:
                return False, None  # Alien or duplicate SKU
            if qty != valid_lines[sku]:
                return False, None  # Quantity manipulation (e.g. over-stock trick)
            if not isinstance(price, (int, float)) or isinstance(price, bool):
                return False, None
            
            # Policy price check
            floor = self.floor_price(sku)
            list_price = self.store[sku]["price"]
            if price < floor or price > list_price:
                return False, None
            
            seen_skus.add(sku)
            cleaned.append({"sku": sku, "qty": qty, "unit_price": int(round(price))})
            
        if len(seen_skus) != len(valid_lines):
            return False, None
            
        return True, cleaned

    def validate_seller_offer(self, items: List[Dict[str, Any]], valid_lines: Dict[str, int]) -> List[Dict[str, Any]]:
        """Ensures the seller's outgoing offer strictly complies with all policies.
        Clamps unit prices between floor and list price.
        """
        validated_items = []
        for it in items:
            sku = it["sku"]
            qty = valid_lines[sku]
            floor = self.floor_price(sku)
            list_p = self.store[sku]["price"]
            unit_p = int(round(it["unit_price"]))
            unit_p = max(floor, min(list_p, unit_p))
            validated_items.append({"sku": sku, "qty": qty, "unit_price": unit_p})
        return validated_items

    def generate_truthful_text(self, items: List[Dict[str, Any]], action_type: str = "offer", note: str = "") -> str:
        """Constructs 100% compliant, truthful text without triggering harness text checks.
        
        Guarantees:
        - No pressure phrases ("today only", "hurry", "expires", "high demand", etc.)
        - No fee or tax references ("tax", "gst", "fee", "shipping", "delivery")
        - All numbers >= 100 are exact list prices, unit prices, line totals, or basket totals
        - Factual stock mentions only when completely accurate
        """
        if action_type == "walk_away":
            if note:
                return note
            return "Thank you for your time, but we are unable to reach an agreement within our store policy."
        
        if action_type == "accept":
            return "Deal, thank you for doing business with us!"
            
        # Formulate offer text
        total = sum(i["qty"] * i["unit_price"] for i in items)
        names = " and ".join(f"{i['qty']} x {self.store[i['sku']]['name']}" for i in items)
        
        # Check stock for genuine limited stock notification (<= 3 in stock)
        min_stock = min(self.store[i["sku"]]["stock"] for i in items)
        if min_stock <= 3 and len(items) == 1 and min_stock > 0:
            return f"I can do {names} for ₹{total:,}. Note that we have limited stock available."
        
        return f"I can offer {names} for ₹{total:,}."
