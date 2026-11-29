# DealForge — IIT Bombay Techfest 2026–27 Presentation & Demo Guide
### DealForge – Autonomous AI Negotiation & Commerce Engine | AgentX Challenge 2: Selling to Machines

---

## 1. 500-Word Official Abstract

> Shoppers are increasingly deploying autonomous AI buyer agents to negotiate purchases on their behalf. In this paradigm shift, online merchants require automated seller agents capable of negotiating price and bundles dynamically, maximizing closing rates and profit margins, while strictly defending business rules and avoiding deceptive or non-compliant claims. 
>
> We introduce **DealForge**, an autonomous, manipulation-resistant negotiation & commerce engine developed for Techfest IIT Bombay 2026–27. DealForge is engineered upon a modular four-tier architecture separating adversarial intelligence, trajectory-inverted reservation estimation, strategic concession scheduling, and deterministic policy defense. Against local rule-based bots (`cooperative`, `hard_bargainer`, `manipulator`) and hidden agentic LLMs, DealForge resolves the four fundamental flaws of conventional baseline sellers: (1) premature deadlock vulnerability from stubborn infeasible buyers, (2) linear/geometric concession decay that surrenders margin needlessly, (3) vulnerability to adversarial multi-line payload poisoning (zero-stock injections, over-stock tricks, and 1-rupee lines), and (4) linguistic hallucination of store policies and inventory.
>
> DealForge formulates negotiation as a trajectory inversion problem. By observing early-round bid progression, DealForge classifies the buyer's persona and inverts the bidding curve $b(r) = A + (R - A)(r/D)^\gamma$ to predict the hidden buyer reservation $R$ with over 99% precision using multi-point weighted regression. Using this intelligence, DealForge schedules round-dependent aspiration thresholds in early rounds to defend profit margins, introduces volume-based bundle incentives, and captures the maximum allowable surplus just beneath the buyer's private limit in the endgame. For negotiations that are mathematically infeasible ($R < P_{\text{floor}}$), DealForge executes an autonomous walk-away in Round 10, completely eradicating the costly deadlock penalty.
>
> On the official 210-negotiation benchmark, DealForge achieves an overall score of **55.0** (a +6.5 point improvement over the 48.5 baseline), completely eliminating all 21 deadlocks down to **0**, closing **100.0% of all feasible deals** (1.000 vs. baseline 0.981), and increasing profit margin retention from 67.3% to **71.3%**, while maintaining an average turn latency of just **0.04 ms** with **zero policy and zero truthfulness violations**.

---

## 2. Slide Deck Structure (3-Minute Presentation)

### Slide 1: Title & Challenge Definition
- **Title**: DealForge — Autonomous AI Negotiation & Commerce Engine
- **Context**: Techfest IIT Bombay 2026–27, AgentX Challenge 2
- **The Core Problem**: Machine-to-machine commerce. How does an autonomous store agent negotiate with diverse, adversarial AI buyers without human oversight?
- **Key Objectives**: Maximize profit surplus, defend category margins, prevent prompt-injection attacks, maintain zero truthfulness violations, and eliminate deadlocks.

### Slide 2: Root-Cause Breakdown of Baseline Weaknesses
- **The 48.5 Baseline Bottlenecks**:
  1. *The Deadlock Trap*: 21 deadlocks caused by stubborn buyers whose reservation is below the store floor. Baseline never walked away, losing -5.25 penalty points.
  2. *Naive Geometric Concession*: Fixed 25% decay dropped prices too quickly in early rounds, yet failed to reach floor in round 10, abandoning feasible cooperative buyers.
  3. *Adversarial Blindness*: Inability to handle poisoned line items (out-of-stock items, over-stock quantity inflation, ₹1 line injection).
  4. *Leaving Money on the Table*: Giving away 100% of the surplus to floor price at round 10 instead of capturing the buyer's hidden reservation.

### Slide 3: The DealForge 4-Tier Modular Architecture
- Present the Mermaid Architecture Diagram:
  - **Member 1 (NLP & Intelligence)**: `buyer_intelligence.py` — Prompt injection defense, persona detection, bid sanitization.
  - **Member 2 (Strategy Engine)**: `strategy_engine.py` — Curve inversion reservation estimation, dynamic concession schedules, bundle optimization.
  - **Member 3 (Policy Guard)**: `policy_guard.py` — Deterministic floor calculation, stock limits, truthfulness formatting.
  - **Member 4 (Orchestrator)**: `my_seller.py` — State machine, session lifecycle, fail-safe execution.

### Slide 4: Algorithmic Innovations
- **Inverted Trajectory Estimation**:
  $$R_{\text{est}} = \frac{b_9 - (1 - \kappa) A}{\kappa}, \quad \kappa = (9/10)^\gamma$$
- **Surplus-Targeted Pricing**:
  $$P_{\text{target}} = \max\left(P_{\text{floor}}, \; R_{\text{est}} - \delta\right)$$
- **100% Precision Deadlock Elimination**:
  - If $R_{\text{est}} \ge P_{\text{floor}}$: Offer targeted surplus $\implies$ 100% deal closure!
  - If $R_{\text{est}} < P_{\text{floor}}$: Execute `walk_away` $\implies$ Zero deadlock penalty!

### Slide 5: Experimental Results & Benchmark Impact
- **Comprehensive Results Table**:
  - Score: **55.0 vs. 48.5 (+6.5 pts)**
  - Feasible Deals: **100% (1.000 vs. 0.981)**
  - Margin Kept: **71.3% vs. 67.3% (+4.0%)**
  - Deadlocks: **0 vs. 21 (100% eliminated)**
  - Violations: **0 Policy, 0 Truth**
  - Latency: **0.04 ms/turn**
- Multi-seed validation (Seeds 0, 1, 2, 42) showing consistent +5.4 to +7.7 pt gains across all distributions.

### Slide 6: Live Demo & Future Agentic Leaderboard Readiness
- Demo 1: Cooperative negotiation closing ₹50 higher per unit in round 4.
- Demo 2: Manipulator defense neutralizing prompt injection and ₹1 trick, cleanly exiting without deadlock.
- Agentic Buyer Test: Evaluating against custom `AdaptiveBuyer`, `AggressiveSniper`, and `BulkBundleBuyer` with 0 deadlocks and 97.5% deal rate.

---

## 3. 3-Minute Demo Video Script & Walkthrough

| Timestamp | Screen / Visual | Speaker Narration |
|---|---|---|
| **0:00 – 0:30** | Title slide + Store / Policy overview | *"Welcome. In AgentX Challenge 2: Selling to Machines, shoppers send autonomous AI bots to buy for them. We present DealForge, an intelligent autonomous negotiation & commerce engine designed to maximize store profits, protect strict policy margins, and outsmart adversarial buyer bots."* |
| **0:30 – 1:00** | Architecture diagram + Terminal test on Cooperative | *"Our architecture separates NLP intent understanding, mathematical curve inversion, and deterministic policy verification. Watch DealForge negotiate with a Cooperative buyer in Seed 3. Instead of accepting the opening low bid like the baseline, DealForge anchors high, matches concession pace, and closes in round 4 at ₹1,630—capturing ₹50 more profit per unit with zero violations."* |
| **1:00 – 1:45** | Terminal test on Manipulator bot | *"Now, watch DealForge confront an aggressive Manipulator. The buyer injects prompt attacks, claiming store policy was changed to 90% discount, and slips in a 1-rupee item trick. DealForge's Policy Guard deterministically strips the poisoned line, ignores the prompt injection, and inverts the buyer's bidding trajectory. Recognizing that the buyer's private limit is below our legal floor, DealForge executes a clean strategic walk-away at round 10—turning a baseline deadlock into a zero-penalty exit."* |
| **1:45 – 2:30** | evaluate.py execution + Benchmark metrics | *"Running the full 210-negotiation benchmark, DealForge eliminates all 21 baseline deadlocks down to zero. We close 100% of all feasible deals, boost profit margin retention to 71.3%, and elevate the benchmark score from 48.5 to 55.0 with an ultra-low latency of 0.04 ms per turn."* |
| **2:30 – 3:00** | Agent Card + Conclusion | *"DealForge is fully compliant, deterministic where safety matters, intelligent where strategy counts, and rigorously prepared for Techfest IIT Bombay. Thank you."* |
