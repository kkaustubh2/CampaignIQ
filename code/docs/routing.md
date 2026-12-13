# Request routing audit

Live planning uses CSV fields, dated source records, and a structured Gemini
response. Gemini supplies `intent.summary`, three explanation flags, an optional
benchmark delivery ID, and grounded assessments, comparisons, creative
recommendations, and tests. Python calculates the bookable plan before the call.
It independently checks evidence IDs, the candidate disposition, the test
target, segment membership, and all spend constraints.

## Live phrase branches replaced

| Previous signal in the question | Current input |
|---|---|
| Peer brand name and `benchmark` | Campaign and compatible scope joins retrieve peer evidence. Gemini chooses its relevance. |
| `reference extract` and wording about benchmark results | Literal delivery references or matched peer deliveries, selected by Gemini's benchmark ID. Python checks comparability and computes rates. |
| `stress-test`, or `a second` and `sample` | Gemini's `stress_secondary` flag requests the deterministic extra-event calculation. |
| `breakdown matters` | Gemini's `explain_scope` flag and actual scope dimensions. |
| `final result disagree` | Gemini's `compare_funnel` flag and the current dated event records. |
| `seven-day reconciliation` | The requested success event, applicable snapshots, and Gemini's evidence interpretation. |
| `shared cap` as a reporting trigger | A dated, parsed budget ceiling controls both arithmetic and reporting. |
| `full-budget alternatives` | Indivisibility or a full booking in the signed limit record. |
| `fixed booking options` | Parsed standalone and bundled offer records. The existing enumeration still evaluates the legal options. |
| `live-mode` and `first-attempt` | The structured first-attempt secondary metric activates the separate zero-misroute check against the routing audit. |
| `storefront` and `production is locked` | Served-media evidence plus the literal address restriction and full-artwork requirement. |
| `translation` and `language` | Recorded copy and audience language differences. Gemini explains relevance and confounding. |
| `follow-up`, `test`, `testable`, `propose`, `experiment`, `revise`, `comparison if`, `creative comparison`, `designer`, `next creative`, `translation`, `if needed`, `controlled`, `what would you change` | The presence and contents of Gemini's test output. A priced booking or a recorded refill can independently require a test design. |
| `single creative edit`, `proposed creative edit`, `one follow-up`, `opening`, `test slot in <region>` used for choosing a target or an edit | Gemini chooses an evidence-backed target and treatment. Python checks scope, placement, clearance and timestamp source. |
| `new still-image`, quoted `draft creative question`, `audience-message`, `wording change`, `larger product crop`, `compatibility`, `model-check`, `eligible` in the first sentence, `poster`, `verification`, `text-only`, `framing` and `single-`, `testable sentence`, peer `delivery`, `translation`, and opening plus `selector` | Gemini writes the brief, creative recommendation or single test change. Python keeps the approved presentation and exact quantities from the evidence. |
| Broad `only if` and the settled-zero rationale template | A decoded ad-specific gate controls test availability. Gemini explains its implication. |
| Evaluation's `one follow-up`, `worst-case`, `full-budget alternatives`, `fixed booking options`, outcome floor, market-rate cap, and shared-cap wording | Live replay evaluates the structured proposal and independently recomputes the applicable checks. |

## Retained source syntax

Some input contracts carry facts only in the question. The release has no CSV
fields or equivalent database records for these values. [The request term parser](../campaign_planner/planning/request_terms.py)
decodes their source syntax before allocation. Python only funds inventory
that clears the other deterministic checks.

- Explicit `delivery_<number>` references identify archive rows. They do not
  grant eligibility.
- Shared-cap date and amount, minimum confirmed outcomes, signed audit
  misroutes and adjudicated counts, and per-variant contribution are direct
  literals used in arithmetic.
- Explicit creative clearance, a prohibition on conflicting addresses with
  full artwork, and a settled-zero requirement tied to an ad are binding
  constraints. Python retains their source grammar because removing them
  could authorize prohibited funding or testing.
- Fixed offer line items, bundle counts, and the per-market projected rate cap
  supply the inputs to the unchanged standalone-versus-bundle enumeration.
- Experiment price per arm, setup fee, and explicit test-result date still
  use literal parsers. Signed limit notes supply the delivery schedule and
  capacity. Python calculates total cost and feasibility.

These parsers have a limited source grammar. A paraphrase of a contract term
outside that grammar may need a new parser or a structured field in the input.
The paraphrase test covers semantic routing with the case facts held fixed.
