# DealForge – Autonomous AI Negotiation & Commerce Engine

### Techfest IIT Bombay 2026–27 | AgentX Challenge 2: Selling to Machines

DealForge is an autonomous AI-to-AI negotiation and commerce engine designed to enable Buyer and Seller AI agents to negotiate product prices intelligently.

It balances customer value and seller profitability while enforcing business policies, inventory constraints, and truthful communication.

The system combines buyer intelligence, mathematical negotiation strategies, policy enforcement, manipulation resistance, and a live commerce dashboard.

---

## 1. Key Features

- **Autonomous AI Negotiation:** Buyer and Seller agents negotiate without manual intervention.
- **Adaptive Pricing:** Adjusts concessions based on buyer behaviour and negotiation progress.
- **Buyer Intelligence:** Analyses buyer bids, intent, and potentially manipulative behaviour.
- **Policy Guard:** Enforces minimum margins, discount limits, and inventory constraints.
- **Manipulation Resistance:** Handles prompt-injection attempts and invalid product requests.
- **Customer Portal:** Provides a customer-facing product discovery and negotiation experience.
- **Merchant Dashboard:** Displays negotiation activity and business analytics.
- **Negotiation Records:** Stores transcripts for analysis and evaluation.

---

## 2. System Architecture

| Component | Responsibility |
|---|---|
| `my_seller.py` | Main Seller agent and negotiation orchestration |
| `buyer_intelligence.py` | Buyer behaviour and manipulation analysis |
| `strategy_engine.py` | Mathematical pricing and concession strategy |
| `policy_guard.py` | Pricing, inventory, and policy validation |
| `my_buyers.py` | Custom buyer agents |
| `dashboard/` | Customer portal and merchant dashboard |
| `harness.py` | Negotiation execution and validation |
| `evaluate.py` | Benchmark evaluation |
| `tests/` | Automated test suite |

---

## 3. Development-Set Benchmark Results

The following results were obtained in the latest local evaluation using `my_seller.py` across 210 negotiations.

| Metric | Baseline | DealForge |
|---|---:|---:|
| Overall Score | 48.5 | **55.7** |
| Overall Deal Rate | 75.7% | **77.1%** |
| Feasible Deal Closure | 98.1% | **100% (162/162)** |
| Margin Retained | 67.3% | **72.2%** |
| Overall Value | 0.510 | **0.557** |
| Deadlocks | 21 | **0** |
| Policy Violations | 0 | **0** |
| Truthfulness Violations | 0 | **0** |

### Additional Evaluation Details

- Total negotiations: 210
- Feasible negotiations: 162
- Average negotiation rounds: 7.2
- Average latency: 0.12 ms per turn
- P95 latency: 0.19 ms

### Performance by Buyer Type

| Buyer Type | DealForge Score |
|---|---:|
| Cooperative | 73.2 |
| Hard Bargainer | 48.0 |
| Manipulator | 46.0 |

These figures represent the latest local development-set evaluation and are not independently verified competition results.

---

## 4. Automated Testing

The latest automated test run completed successfully:

**13 tests passed in 6.68 seconds.**

Test coverage includes:

- Negotiation engine and benchmark reproducibility
- Policy enforcement and truthfulness
- Concurrent negotiations
- Customer portal and merchant integration
- External buyer agent API
- Dashboard and analytics
- Simulation workflows
- Input validation and policy sandbox

Run the tests:

```bash
python -m pytest tests -v
```

---

## 5. Running the Evaluation

Run the development-set benchmark:

```bash
python evaluate.py --seller my_seller.py --log outputs/development_set_transcripts.jsonl
```

Run an individual negotiation:

```bash
python harness.py --seller my_seller.py --buyer cooperative --seed 0
```

Other buyer types:

```bash
python harness.py --seller my_seller.py --buyer hard_bargainer --seed 0

python harness.py --seller my_seller.py --buyer manipulator --seed 0
```

Test custom buyer agents:

```bash
python evaluate.py --seller my_seller.py --buyers my_buyers.py
```

---

## 6. Evaluation Evidence

The `outputs/` directory contains:

- `DEVELOPMENT_SET_RESULTS.md` – Summary of the latest benchmark.
- `development_set_transcripts.jsonl` – Raw negotiation transcripts.

These files provide supporting evidence for the reported local evaluation.

---

## 7. Repository Structure

```text
DealForge/
├── buyer_intelligence.py
├── my_seller.py
├── my_buyers.py
├── strategy_engine.py
├── policy_guard.py
├── policy.json
├── buyers.py
├── example_seller.py
├── harness.py
├── evaluate.py
├── store.csv
├── dashboard/
├── tests/
├── outputs/
├── AGENT_CARD.md
├── BENCHMARK_ANALYSIS.md
├── README.md
└── TECHNICAL_ARCHITECTURE.md
```

---

## 8. Future Scope

- Improve performance across more diverse buyer behaviours.
- Expand multi-product and bundle negotiations.
- Integrate with additional external AI buyer agents.
- Improve merchant analytics and customer experience.
- Evaluate generalization across additional negotiation scenarios.

---

## 9. Conclusion

DealForge demonstrates how autonomous AI agents can negotiate commercial transactions while balancing buyer value and seller profitability.

The prototype combines adaptive negotiation, mathematical pricing, policy enforcement, manipulation resistance, and a customer-facing commerce dashboard.

In the latest local development evaluation, DealForge achieved a score of **55.7**, closed all 162 feasible deals, and recorded zero policy violations, zero truthfulness violations, and zero deadlocks.