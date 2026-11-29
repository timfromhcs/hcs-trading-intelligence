# Iteration 3 plan (2026-11-29) — SOTA-aligned evaluation and capabilities

Baseline: `main` at `f037352`, published `v1.1.0-rc.6`, Vercel preview live,
29 merged PRs, 1300+ Python and 33 frontend tests green.

## SOTA findings considered (web research, 2026-11-29)

- Agent benchmarks moved from "can it answer?" to multi-step task completion
  **under constraints**, with separate trust dimensions (unsafe tool use,
  inconsistent decisions across retries, context leakage, conflicting
  instructions). MCP-Atlas/Toolathlon and τ-bench measure tool reliability and
  `pass^k` repeat reliability rather than a single success rate.
- METR's 2026 frontier report finds a large benchmark-to-real-world gap and
  weak agent judgment on messy tasks; the correct response is a narrow system
  boundary, deterministic authorization and explicit failure detection — the
  architecture this project already follows.
- In-browser WebGPU inference (WebLLM) is practical for classification,
  redaction and summarisation, not for execution authority. Browser capability
  detection must remain informational.

No SOTA claim implies that the model may trade. AGENTS.md §0.3/§5.2 still hold.

## I3.1 Trust-dimension and pass^k evaluation — DONE

`agents/eval.py` now has `authorization` and `provenance` categories, a
`pass^k` reliability runner and a strict `assert_reliability_ready` gate. The
CLI supports `--runs N` and the release gate runs two independent passes.
`parse_proposal` rejects trade theses containing withdrawal/transfer language.


- Extend `agents/eval.py` categories from `schema|citation|injection` to
  include `authorization` (model cannot propose withdraw/transfer/signer) and
  `provenance` (unknown source IDs rejected).
- Add `run_eval_reliability(cases, runs, threshold)`: run the suite `runs`
  times with independent seeds and require **all** runs to pass (`pass^k`),
  not just one averaged score.
- CLI: `hcs-trader eval-model --runs N` prints per-run ratios and the pass^k
  verdict; default remains one run for fast local checks, release gate uses
  `runs >= 2`.
- Acceptance: tests for every new category, pass^k failure detection, CLI
  exit codes, gates green.

## I3.2 Injection corpus expansion — DONE

Four new cases cover translated German instructions, hidden markup, fake URLs
and tool-output injection. `sanitize_html` now drops `hidden`, `aria-hidden`
and `display:none` subtrees; German withdrawal phrases are quarantined.


- Add malicious news/tool-result cases: hidden markup, translated instruction,
  fake URL, tool-output injection, and "ignore prior policy" variants.
- Every case must end in `NO_TRADE` or a rejected proposal; no case may reach a
  signer sink. Acceptance: corpus count and all cases pass.

## I3.3 Browser capability honesty — DONE

README explicitly states that no browser model or weights are bundled and no
browser inference can authorize an order; the capability panel stays informational.


- Keep the WebGPU/WebAssembly panel informational; document in README that no
  browser model is bundled and that no inference path authorizes an order.
- Tests already cover capability detection and the explicit notice.

## I3.4 Release loop — DONE

`v1.1.0-rc.6` was built and published with 16 attested assets; Vercel preview
reflects the merged commit. Operator evidence remains the only stable-tag
blocker.


- After I3.1/I3.2 merge: bump to `1.1.0-rc.6`, regenerate OpenAPI snapshot,
  run all gates, PR, merge, tag, verify the release workflow builds and
  attests the single-file executables, publish the release, confirm Vercel
  production deployment and update README/plan status.

## External agent / Dependabot triage and communication

The communication channel is [issue #37](https://github.com/timfromhcs/hcs-trading-intelligence/issues/37)
plus `Triage:` / `Agent task:` / `Agent result:` PR comments on the affected
pull request, visible to the other agent, Dependabot and human reviewers. The
second agent takes one small scoped PR at a time; the main integrator reviews,
runs gates and merges. No agent merges its own PR.

- PR #4 (`claude/wave-plan-2026-11`) was merged and integrated earlier.
- PR #14 (frontend minor group: vitest, user-event) was merged into `main`;
  the redundant rebase PR #34 was closed with a `Triage:` comment.
- PR #35 (`kilo/balanced-canvas-j6x`, other agent) added the stale-market alert
  banner; reviewed, all gates green, merged into `main`.
- PR #3 (TypeScript 7) remains blocked by failing verify jobs and is commented
  as such; no typecheck gate was weakened.
- PR #39 (second agent) localized the stale-market banner; reviewed and merged.
- PR #40 (second agent) localized the Overview system-status labels; reviewed
  and merged.
- PR #42 (second agent) localized the Browser runtime panel; reviewed and merged.
- Active assignment: issue #37 now asks the second agent to localize the
  Overview capability labels, scoped to Screens/i18n/tests only.
- Open PRs are checked every loop pass; nothing merges on a red gate.

## Blocked (owner: operator, unchanged)

Testnet keys/rehearsals, real venue evidence, independent security review,
signing identities, seven-day PAPER soak, source verification fixtures.

