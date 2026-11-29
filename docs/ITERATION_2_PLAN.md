# Iteration 2 plan (2026-11-29)

Baseline: `main` at `fbae1b4`, published `v1.1.0-rc.5`, Vercel static preview live.
This plan is the next autonomous work order. It extends
[the stable-release plan](V1_STABLE_PLAN.md); it does not weaken any gate.

## Loop protocol

For each item: acceptance test first → smallest coherent change → frontend/py
gates → PR → wait for all CI checks (including Vercel) → merge → update README
and evidence → next item. A red gate is fixed before any further change; after
three failed attempts on one failure class, stop and report.

## I2.1 Generated TypeScript API client — DONE

`frontend/src/api-types.ts` is generated from the committed OpenAPI snapshot,
`api.ts` uses generated `Status`/`SystemCapabilities` shapes, and a vitest
drift test regenerates into a temp file and compares byte-for-byte. `.npmrc`
documents the explicit `legacy-peer-deps` override for the type-only generator.


- Add `openapi-typescript` as a frontend dev dependency.
- Generate `frontend/src/api-types.ts` from `tests/fixtures/openapi-snapshot.json`
  via a script; keep the generated file committed.
- Replace the hand-written `SystemStatus`, `Capabilities`, `RiskStatus` and
  related request/response shapes in `frontend/src/api.ts` with generated
  types where they are structurally identical; keep compatibility aliases so
  components still compile.
- Add a drift check: regenerate into a temp file and compare byte-for-byte.
- Acceptance: frontend lint, typecheck, all unit tests, build, full Python
  gates and Vercel deployment green.

## I2.2 German coverage for remaining screens — DONE

A locale context supplies translations to header, overview navigation and
Settings/Downloads labels; safety-critical strings are translated explicitly
and reports remain English. A jsdom test switches to `de` and verifies the
rendered labels.


- Extend `frontend/src/i18n.ts` with keys for status labels, panels and safety
  notices used by the Overview, Risk and Settings screens.
- Keep reports, audit text and machine-generated content in English; mark
  untranslated strings explicitly instead of inventing translations.
- Acceptance: locale tests cover all new keys; switching to `de` changes the
  rendered labels in a jsdom test; build green.

## I2.3 Release and distribution

- After I2.1 and I2.2 are merged: bump to `1.1.0-rc.5`, regenerate the OpenAPI
  snapshot, run all gates, PR and merge.
- Tag `v1.1.0-rc.5`; verify the release workflow builds signed/attested
  single-file executables for Windows/macOS/Linux, MCPB bundles, wheel, sdist,
  SBOM and checksums; publish the release.
- Verify the Vercel production URL reflects the merged commit.
- Update README with the final version, PR list, release link and honest
  feature statuses.

## Still blocked (not in this iteration)

- Operator evidence: testnet rehearsals, real venue credentials, independent
  security review, signing identities, seven-day PAPER soak.
- Source verification records and fixtures for disabled data sources.

