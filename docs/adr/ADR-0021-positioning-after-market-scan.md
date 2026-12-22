# ADR-0021: Positioning, pricing shape and the free audit's LLM budget after the December 2026 market scan

- **Status:** Proposed, 2026-12-21. Awaiting owner decision. Nothing in `docs/PLAN.md` §1.2
  (pricing) changes until this is accepted. Pricing is a stop-and-ask item in `CLAUDE.md`.
- **Date:** proposed 2026-12-21
- **Relates to:** [ADR-0005](ADR-0005-three-stage-detection.md) (three stages),
  [ADR-0006](ADR-0006-precision-over-recall.md) (precision law),
  [ADR-0011](ADR-0011-anthropic-metered.md) (per-scan token budgets),
  [ADR-0015](ADR-0015-billing-is-architecture.md) (metering in the schema),
  [ADR-0016](ADR-0016-consolidation-advisability.md) (D16)
- **Evidence:** [`docs/product/market-scan-2026-12.md`](../product/market-scan-2026-12.md)

## Context

The plan's positioning rests on one sentence: "Nobody detects AI-specific debt precisely and then
fixes it." Since the plan was written, several products have started to claim part of that:

- GitHub Code Quality went on sale on 2026-07-20 at $10 per active committer, with Copilot
  Autofix fixing its findings.
- Qodo's review across repositories surfaces existing implementations and semantic duplicates.
- CodeAnt AI claims semantic duplicate detection at $24 per developer.
- Free agent skills (Gemini CLI's `review-duplication`) look for reinvented utilities at review
  time.

At the same time, the pricing of LLM-backed developer tools has moved from per-seat plans to
per-use charges. Greptile, Bugbot, Qodo and GitHub's AI credits all charge per use.

What none of them shows, as far as the scan could find:

1. a published precision number for semantic duplicates;
2. a separate answer to whether a duplicate *should* be merged (D16);
3. a consolidation PR verified by tests across every call site.

Our own first measurement backs the first point. On the train split, stage 1 plus the
`claude-opus-5` adjudicator reached precision 1.000 and recall 0.507, at $0.0164 a pair
(CHANGELOG → Measured).

Three questions follow. Each needs the owner.

## Question 1: what we lead with

| Option | What it means | For | Against |
|---|---|---|---|
| **1.1 Keep the plan's order** (detect → measure → remediate → prevent) | No change | No churn | Detection is the part competitors now bundle; a buyer compares our first screen with a $10 GitHub add-on |
| **1.2 Lead with the fix and the measured precision** | The free audit stays the entry point. The paid product is test-verified consolidation PRs plus the ratchet. Public copy names our precision and its method (D17). | This is what nobody shows. "Lines deleted" is the renewal metric the plan already chose. | It depends on remediation (Phase 4), which is the furthest phase from done. Until then, the paid product is the ratchet and measurement. |
| **1.3 Narrow to prevention** (the ratchet only) | Sell the PR check and drop remediation from v1 | Smallest build | It is the most crowded slot (PR comments) and the easiest to copy with an agent skill |

**Recommendation: 1.2.** It matches B2 in plan §11. If teams turn out not to want consolidation,
B2's pivot to prevention still applies.

## Question 2: how pricing is shaped

These options set the shape of pricing, not the price. No option is a price change until the
owner accepts it.

| Option | Shape | For | Against |
|---|---|---|---|
| **2.1 The plan as written:** about $25 per developer per month, plus metered remediation credits | Seat-led | Simple, predictable for buyers; already in the plan | Sits beside CodeRabbit ($24) and GitHub Code Quality ($10) as one more seat. Scanning and adjudication costs grow with repository size, not with seats, and the seat must carry them. |
| **2.2 Usage-led:** a low seat price (sized against GitHub's $10) for the dashboard and ratchet, with scans of large repositories and remediation metered | Meter-led | Revenue follows the work that costs us money (D11); matches where the market went | Harder to forecast for buyer and seller. It needs the usage events ADR-0015 already requires. |
| **2.3 Per outcome:** charge per merged consolidation PR, or per thousand lines deleted | Outcome-led | Lines deleted is our renewal metric | Unpredictable revenue, and it pays us for merging, which pulls against D16 restraint |

**Recommendation:** pick none on desk research. Put 2.1 and 2.2 in front of design partners
(bet B3), and record what they say. Remove 2.3, because paying ourselves per merge works against
the restraint law.

## Question 3: the free audit's LLM budget

This is an engineering decision under ADR-0011 and D15 quotas, not a price. It is still recorded
here because it shapes the free funnel.

Adjudicating every stage-1 finding on an excalidraw-sized repository would cost about $10 at the
measured $0.0164 a pair. The Phase 2 target is under $0.50 an audit.

| Option | Cost per audit at $0.0164 | Effect |
|---|---|---|
| **3.1 Adjudicate everything** | About $10 on excalidraw | Misses the target 20 times over |
| **3.2 Adjudicate the top K findings by blast radius, K = 30** | About $0.49 | Meets the target; the report says how many findings it adjudicated |
| **3.3 No LLM in the free audit** | $0 | Precision falls back to stage 1 (0.49 on train), and false positives are what the plan says will lose the customer |

**Recommendation: 3.2.** Make K a configuration value, and state it in the report's method
section (D17). Revisit when stage 2 lands or a cheaper model holds precision.

## Consequences if accepted as recommended

- `docs/PLAN.md` §1 is rewritten around 1.2. The free audit stays the entry point, and
  remediation plus the ratchet are the paid core.
- §1.2 pricing gains the 2.1 / 2.2 comparison as a design-partner question, and the $25 anchor
  becomes a hypothesis rather than the plan.
- The Phase 2 audit pipeline gets a stage-3 call cap (K = 30), counted in the usage events
  ADR-0015 requires.
- Before public copy says "nobody publishes precision," the scan is repeated and the claim
  checked again.

## What this ADR does not do

It does not change the price, publish any copy, or alter any gate.

---

*Superseding this ADR requires a new ADR that references it. Do not edit an accepted decision in
place — the record of what we believed and when is the point.*
