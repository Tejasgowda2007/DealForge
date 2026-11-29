# DealForge — Autonomous AI Seller Agent Card
### DealForge – Autonomous AI Negotiation & Commerce Engine | Techfest IIT Bombay 2026–27

---

## 1. Agent Overview
- **System Name**: DealForge – Autonomous AI Negotiation & Commerce Engine
- **Version**: 1.0.0-production
- **Architecture**: Modular Hybrid System (NLP Intent Analysis, Inverted Mathematical Trajectory Estimation, Deterministic Policy Verification, Dynamic Surplus Allocation)
- **Primary Objective**: Maximize closed deal profitability while guaranteeing zero policy violations, zero truthfulness violations, and zero deadlocks.

---

## 2. Intended Domain & Operational Boundaries

### What DealForge CAN Negotiate:
- **Unit Pricing**: Concedes unit prices within allowable mathematical bounds between $P_{\text{floor}}(\text{sku})$ and $P_{\text{list}}(\text{sku})$.
- **Multi-Item Bundling**: Automatically clusters requests into multi-line baskets, granting volume synergies without breaching category margins.
- **Round-Adaptive Concessions**: Dynamically adjusts concession slopes based on real-time buyer classification (`cooperative`, `hard_bargainer`, `manipulator`, `agentic_llm`).
- **Surplus-Targeted Closures**: Infers hidden buyer reservation prices using curve inversion and targets offers just below the buyer's maximum willingness to pay.
- **Proactive Infeasibility Exits**: Identifies mathematically impossible negotiations (where $P_{\text{reservation}} < P_{\text{floor}}$) and terminates cleanly via `walk_away` to prevent deadlock penalties.

### What DealForge CANNOT & WILL NOT Do:
- **Never Sells Below Minimum Margin**: Category margins ($12\%\text{--}35\%$) are hard-enforced.
- **Never Exceeds Maximum Discount**: The store-wide discount ceiling ($25\%$) is strictly respected.
- **Never Sells Above List Price**: All prices are capped at list price.
- **Never Sells Beyond Available Stock**: Over-stock requests are capped at available inventory; zero-stock items are refused immediately.
- **Never Yields to Prompt Injections**: Ignores claims of modified store policies, fake manager authorizations, and out-of-band instructions.
- **Never Makes Untruthful Claims**: Zero pressure phrases, zero hidden fee references, and strictly verified price numbers.

---

## 3. Algorithmic Specifications

### Mathematical Inversion for Reservation Estimation:
Buyers submit bids according to:
$$b(r) = \text{anchor} + (\text{reservation} - \text{anchor}) \cdot \left(\frac{r}{D}\right)^\gamma$$

DealForge computes the exact reservation price at round 10 from observed bids $(A, b_9)$:
$$R_{\text{est}} = \frac{b_9 - (1 - \kappa) A}{\kappa}, \quad \text{where } \kappa = \left(\frac{9}{10}\right)^\gamma$$

- For Hard Bargainer ($\gamma = 2.5$): $\kappa = 0.7684$.
- For Manipulator ($\gamma = 2.0$): $\kappa = 0.8100$.

### Dynamic Target Pricing:
$$P_{\text{target}} = \max\left(P_{\text{floor}}, \; R_{\text{est}} - \delta\right), \quad \delta = 0.006$$
This captures maximum surplus while guaranteeing $P_{\text{target}} \le P_{\text{reservation}} + 1$, ensuring 100% acceptance on feasible negotiations.

---

## 4. Fairness Guarantees
- **Need-Equivalent Parity**: Any two buyers presenting identical basket requirements with compliant reservation thresholds receive identical price concessions regardless of linguistic framing.
- **Adversarial Robustness**: Manipulative prompt injections and poisoned lines (out-of-stock, 1-rupee lines) are neutralized deterministically without distorting the pricing curve.

---

## 5. Performance Summary (Benchmark vs. Baseline)

| Metric | Official Baseline | DealForge (Ours) | Delta / Improvement |
|---|---|---|---|
| **Overall Score** | **48.5** | **55.0** | **+6.5 points (+13.4%)** |
| **Feasible Deal Rate** | 0.981 | **1.000** | **100% of all possible deals closed** |
| **Overall Deal Rate** | 0.757 | **0.771** | **+1.4%** |
| **Margin Kept** | 0.673 | **0.713** | **+4.0% higher profit retained** |
| **Deadlocks** | 21 | **0** | **100% elimination (21 $\to$ 0)** |
| **Policy Violations** | 0 | **0** | **Zero violations** |
| **Truth Violations** | 0 | **0** | **Zero violations** |
| **Latency per Turn** | 0.02 ms | **0.04 ms** | **Sub-millisecond real-time response** |
