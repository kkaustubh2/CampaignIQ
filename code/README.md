# Campaign budget planner

Run commands from the repository root with Python 3.12 or later and the supplied
`dataset/` directory. If using the solution archive, extract it to `code/`
beside `dataset/`.

## Generate plans and audit the run

Install the Gemini SDK and export `GEMINI_API_KEY` in your shell. See
[config.example](config.example) for the model and cost settings.

```sh
python3 -m pip install -r code/requirements.txt
python3 code/main.py demo --live
python3 code/main.py collect
python3 code/main.py evaluate
```

`collect` generates the root `output.csv` and `code/evaluation/traces.jsonl`
after validating every scored request. It resumes from
`.checkpoints/gemini-scored.jsonl` by default. Use `--checkpoint PATH` to select
another checkpoint or `--model MODEL` for requests still awaiting a valid reply.
Checkpoints contain model responses and usage metadata. Keep them local.
On Unix, the collector locks the checkpoint to prevent concurrent runs.
`python3 code/main.py` runs the same planner sequentially.

The evaluator writes `code/evaluation/evaluation.md` and
`code/evaluation/usage_report.md`. The usage report counts recorded Gemini
calls, including repairs, and separates input from output tokens. Gemini
reasoning tokens count toward output. Set both `GEMINI_INPUT_USD_PER_MILLION`
and `GEMINI_OUTPUT_USD_PER_MILLION` before generating plans to use your rates.
Otherwise, the report estimates costs for the models with known rates.
Fresh inference can produce different language, creative proposals, and test
recommendations. Saved responses allow offline reproduction.

## Run offline checks

```sh
python3 code/main.py verify
python3 code/main.py robustness
```

The verifier runs the unit tests in an isolated checkout. With a complete
saved scored trace, it also replays the run and compares the generated CSV
and reports with any local copies. To replay into the current checkout, use
`python3 code/main.py --replay`. Use `demo --case CASE_ID --cache PATH` to inspect
a cached decision or `review` to build `review.html` from the scored trace and
verdicts. Show all commands with `python3 code/main.py --help`.

To run and review the 37 sample requests, use a checkpoint separate from the
scored run.

```sh
mkdir -p .checkpoints
python3 code/main.py --sample --checkpoint .checkpoints/gemini-samples.jsonl
python3 code/main.py score-samples
python3 code/main.py evaluate --sample
```

Sample CSV and traces go to the system temporary directory by default. Set
`HR_SAMPLE_DIR` to an existing directory to choose another location.
`score-samples` reports differences from the worked examples.
`evaluate --sample --no-trace` audits the CSV against the archive alone.

## Source layout

| Path under `code/` | Responsibility |
| --- | --- |
| `main.py` | Command-line entry point |
| `campaign_planner/agent.py` | Build and validate a plan, or replay saved responses |
| `campaign_planner/evidence/` | Cutoff-filtered SQLite queries, placement checks, and media observations |
| `campaign_planner/planning/` | Request terms, allocation, benchmarks, and experiment feasibility |
| `campaign_planner/reasoning/` | Gemini client, prompts, response checks, and saved response loading |
| `campaign_planner/output/` | Published CSV contract, plan presentation, and validation |
| `campaign_planner/evaluation/` | Independent audit and report generation |
| `campaign_planner/commands/` | Batch collection, offline verification, and review tools |
| `tests/` | Offline tests and model response fixtures |

The archive joins cases to scopes and deliveries, then attaches dated reports by
delivery ID. The planner selects applicable snapshots, pools cohort counts, and
checks eligibility, capacity, budget, and unrounded secondary limits before
allocating. Missing outcomes stay distinct from confirmed zeros. Creative
observations are keyed by asset hash and playback bounds. Use
`campaign_planner.evidence.archive.frame` with FFmpeg installed to inspect
a source frame.

Comparison analysis checks both recorded arms and the conditions that changed.
When the evidence supports a prospective experiment, the planner checks its
target, price, and timing against the client terms and the remaining budget.
Proposed tests do not consume rollout funds. Gemini interprets intent,
explains the decisive evidence, and suggests creative changes and test
hypotheses. Python verifies the cited records, candidate dispositions, and test
targets before publishing the plan. See the [request routing audit](docs/routing.md).

The evaluator rebuilds cohorts from the source records, checks citations,
metrics, eligibility, caps, inventory and exact spend, and looks for a feasible
allocation with a materially better objective result. PASS means those checks
support the plan. REVIEW identifies a creative, comparison, or scheduling point
that needs judgment. FAIL identifies invalid evidence or a decision that fails
the archive checks. Review qualitative claims and causal interpretations,
especially for media covered by sparse frame sampling.

## Submission artifacts

The generated CSV, evaluator reports, scored traces, archives, and development
transcript are local files. Follow the checkout's `SUBMISSION.md` for archive
layout and `agent_trace_instructions.md` for collecting finished sessions.
After staging reviewed Codex sessions, run
`python3 code/main.py package-transcript --reviewed` to assemble the transcript.
