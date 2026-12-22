# Market scan, December 2026

**Question:** is what we are building still a product a stranger will pay for?

**Method:** web research on 2026-12-20, using search results and the pages they led to. Most
sources are vendor blogs, review aggregators and vendor-run surveys. Where sources disagreed, both
readings are given. Nothing here was checked against a paid analyst report or a customer
conversation. Treat it as a map of the market, not as evidence of demand.

**Status:** internal. Nothing in this file is public copy (`docs/product/README.md`). The
decisions it raises are proposed in [ADR-0021](../adr/ADR-0021-positioning-after-market-scan.md).

**Refresh:** at every phase gate, and before any pricing or positioning decision.

## Verdict

The problem is real, getting worse, and the one engineering leaders worry about most. Detecting
duplicates is becoming a feature of tools teams already pay for. As a separate $25-a-developer
subscription, detection alone would be hard to sell. What stays defensible:

- a **published, measured precision** for semantic duplicates;
- a **test-verified consolidation PR** that updates every call site;
- the separate answer to "*should* these be merged?" (D16).

`docs/PLAN.md` §1 said "nobody detects AI-specific debt precisely and then fixes it." That is no
longer safe to claim.

## Demand

| Finding | Source | Caveat |
|---|---|---|
| Duplicated blocks per million changed lines rose 81% from 2023 to 2026 (40.3 → 73.0) | GitClear 2026, 623M changes | GitClear sells analytics; the data is correlational |
| Refactoring fell from 21% of changed lines (2022) to 3.8% (2026 to date) | GitClear 2026 | Same |
| Calls from one file into another, a proxy for reuse, fell 35% since 2023 | GitClear 2026, via secondary coverage | Not read in the primary report |
| Maintainability is the top AI concern of engineering leaders (73%) | LeadDev Engineering Leadership Report 2026 | Survey |
| 40% of developers say AI added unnecessary or duplicated code | Sonar State of Code 2026, 1,100+ developers | Vendor survey |
| 41% of leaders say at least half of their AI code needs significant rework | New Relic 2026, 200 leaders | Vendor survey |
| AI-agent PRs contain more redundant code than human PRs, mostly *not* textual clones, and existing tools miss it | arXiv 2601.21276, "More Code, Less Reuse" | Academic |
| AI code shows *less* textual duplication across files than human code | arXiv 2603.27130 v3 | Academic; cuts against "duplication is up" marketing |

Read together, the evidence says AI code *reinvents* logic rather than copying it. That supports
semantic detection (D5) over token-based detection. It also means headline claims about textual
duplication rising are contested, and we should not lead with them.

## Competitors

| Product | What it does that overlaps with us | Price (2026) | Confidence |
|---|---|---|---|
| **GitHub Code Quality** | Paid since 2026-07-20 on Team and Enterprise Cloud. Maintainability and reliability findings from CodeQL and AI; Copilot Autofix fixes them. Semantic duplicates are not advertised. | $10 per active committer per month, plus metered AI credits and Actions minutes | High: GitHub changelog |
| **Qodo** | Review across repositories that "surfaces existing implementations" and semantic duplicates. Beta, announced 2026-06. | Moved to pooled usage credits in mid-2026 | Medium: vendor blog and docs |
| **CodeAnt AI** | Claims to catch duplicates "even when the code looks different but acts the same," across PRs and services | $24 per developer per month, annual | Low: vendor claim |
| **SonarQube** | "Sonar way for AI Code" gate (textual duplication ≤ 3% on new code). Its Remediation Agent opens fix PRs. | Free tier to enterprise | High for the gate; medium for the agent |
| **CodeScene** | CodeHealth MCP server (2026-04) and ACE auto-refactoring. Targets complexity smells, not duplicates. | About €18–27 per author; ACE is a separate add-on | Medium |
| **CodeRabbit** | Diff review | $24 / $48 / $72 per developer per month | High |
| **Greptile** | Diff review with codebase context | $1 per credit since 2026-03, no seat fee | Medium |
| **Cursor Bugbot / Graphite** | Diff review; Graphite was acquired by Cursor in 2025-12 | Bugbot about $1–1.50 a run; Graphite $20 / $40 per seat | Medium |
| **Claude Code Review** | Review with several agents per PR | About $15–25 a PR, on usage credits; not available to organisations on zero data retention | Medium |
| **Free do-it-yourself** | Gemini CLI's open-source `review-duplication` skill, and community agent skills, look for reinvented utilities at review time | Free | High that it exists; unknown quality |

Pricing is moving away from per-seat plans. Greptile, Bugbot, Qodo and the AI part of GitHub Code
Quality all now charge per use.

**What we did not find:** anyone publishing a precision number for semantic duplicate detection,
anyone answering "should these be merged?" separately from "are these the same?", or anyone
shipping a consolidation PR verified across call sites. Absence from search results is weak
evidence. Check again before any public claim.

## What independent research says about the fix

CodeTaste (arXiv 2603.04177) found that coding agents produce good refactorings when told exactly
what to change. Asked to find undesired patterns themselves, they matched human refactorings under
8% of the time. A detector that specifies the consolidation precisely, paired with an agent and a
test gate that carry it out, is therefore still a real gap. It is also the arrangement Moderne
sells for large-scale changes.

## Our own numbers, for context

Measured on the corpus v1.4 **train** split, with the holdout untouched. See `CHANGELOG.md` →
Measured.

- Stage 1 plus the `claude-opus-5` adjudicator: precision **1.000** in every segment, recall
  **0.507** overall. Stage 1 alone was 0.494 / 0.606. The `mined` and `tsx` labels are
  Claude-drafted and unconfirmed, so agreement there is partly self-agreement.
- Adjudication costs **$0.0164 a pair**. Adjudicating every finding in an excalidraw-sized
  repository would cost about $10. The top 30 findings would cost about $0.49, against the
  Phase 2 target of under $0.50 an audit.
- For comparison, buyers already pay $1–25 a PR for LLM review, so our cost per call is not the
  constraint. The constraint is the free audit, which earns nothing.

## The biggest risk

Demand is not the biggest risk. The biggest risk is that GitHub, Qodo or CodeAnt make
"good-enough" duplicate detection free or bundled before we can show a precision number they
cannot match.

## Sources

- [GitClear: The Maintainability Gap, 2026 AI code quality research](https://www.gitclear.com/the_ai_code_quality_maintainability_gap)
- [LeadDev Engineering Leadership Report 2026](https://leaddev.com/wp-content/uploads/2026/06/ENGINEERING_LEADERSHIP_REPORT_2026_FINAL.pdf)
- [Sonar State of Code developer survey 2026](https://www.sonarsource.com/state-of-code-developer-survey-report.pdf)
- [New Relic 2026 State of AI Coding report](https://newrelic.com/sites/default/files/2026-06/New-Relic-2026-AI-Code-Report-06-09-2026.pdf)
- [More Code, Less Reuse (arXiv 2601.21276)](https://arxiv.org/html/2601.21276)
- [A Large-Scale Comprehensive Measurement of AI-Generated Code (arXiv 2603.27130 v3)](https://arxiv.org/html/2603.27130v3)
- [CodeTaste: Can LLMs Generate Human-Level Code Refactorings? (arXiv 2603.04177)](https://arxiv.org/pdf/2603.04177)
- [GitHub changelog: Code Quality generally available July 20, 2026](https://blog.github.com/changelog/2026-06-16-github-code-quality-generally-available-july-20-2026/)
- [GitHub Code Quality GA billing (DEV Community)](https://dev.to/leobaniak/github-code-quality-goes-ga-and-the-billing-meter-turns-on-with-it-2jm7)
- [Qodo: How to catch code duplication across 100 repositories](https://www.qodo.ai/blog/code-duplication/)
- [The New Stack: Qodo cross-repo code review](https://thenewstack.io/qodo-cross-repo-code-review/)
- [Qodo pricing tracker (usagepricing.com)](https://usagepricing.com/blueprint/qodo)
- [CodeAnt AI: best duplicate code checker tools](https://codeant.ai/blogs/best-duplicate-code-checker-tools)
- [CodeAnt AI pricing](https://www.codeant.ai/pricing)
- [SonarQube Server 2026.1 AI capabilities](https://docs.sonarsource.com/sonarqube-server/2026.1/ai-capabilities/overview)
- [SonarQube AI Code Assurance gate](https://www.anchorsprint.com/blog/sonarqube-ai-code-assurance/)
- [CodeScene CodeHealth MCP server docs](https://codescene.io/docs/developer-tools/mcp/codescene-mcp-server.html)
- [AI code review pricing 2026 (pyor.review)](https://pyor.review/blog/ai-code-review-pricing)
- [CodeRabbit pricing vs rivals (shattered.io)](https://shattered.io/coderabbit-pricing-vs-greptile-qodo-bugbot-copilot-2026/)
- [Claude Code Review pricing (repowise.dev)](https://repowise.dev/blog/comparisons/claude-code-review-pricing)
- [Gemini CLI review-duplication skill](https://mcpservers.org/agent-skills/google-gemini/review-duplication)
- [Moderne: technical debt management with automated refactoring](https://moderne.ai/blog/improve-developer-productivity-by-eliminating-technical-debt-at-scale)
