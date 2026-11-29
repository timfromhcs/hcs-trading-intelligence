# Operator blocker research (2026-11-29)

Research notes for the items an agent cannot close. Sources were checked on
2026-11-29; re-check current terms before acting. Nothing here grants the
application new permissions or enables LIVE.

## Binance Spot Testnet rehearsal

- Access: sign in at `https://testnet.binance.vision/` with GitHub, then
  generate an HMAC-SHA256 (or, preferably, Ed25519) key. The secret is shown
  once; never place it in the repository, CI, chat or prompt context.
- Endpoints: only `/api` exists on the Spot Test Network (`https://testnet.binance.vision/api`);
  `/sapi` is unavailable. Balances are virtual, auto-funded and cannot be
  transferred in or out. The network resets periodically (typically monthly).
- Permissions: API keys cannot `TRADE` by default; enable `TRADE` only for the
  dedicated testnet key. Use `POST /api/v3/order/test` for validation-only
  checks where supported.
- Local workflow: `hcs-trader rehearsal-binance --market BTC/USDT --output <path>`
  writes a **redacted** evidence file. The agent-run remains fixture-only until
  an operator supplies keys via the local environment and reviews the evidence.
- Sources: [Spot Test Network FAQ](https://testnet.binance.vision/),
  [Testnet REST docs](https://github.com/binance/binance-spot-api-docs/blob/master/testnet/rest-api.md).

## Kraken read/validate evidence

- Minimum spot permissions: `Query Funds`, `Query Open Orders & Trades`,
  `Query Closed Orders & Trades` (read-only monitoring) plus, only if the
  operator intends bounded trading, `Create & Modify Orders` and
  `Cancel/Close Orders`.
- Never enable `Deposit Funds`, `Withdraw Funds`, `Add Withdrawal Address`,
  `Earn`, or `Export Data` on a key used by this application. Use IP
  whitelisting, a key expiry and a dedicated key per purpose.
- Local workflow: `hcs-trader kraken-validate-probe` (authenticated validate
  probe) and `kraken-validate` (validation-only order shape). Store the result
  as evidence; do not paste keys into the evidence file.
- Sources: [Kraken API key permissions](https://docs.kraken.com/exchange/guides/rest/api-keys),
  [Kraken API key creation](https://support.kraken.com/articles/how-to-create-an-api-key-on-kraken-pro),
  [API key security](https://support.kraken.com/articles/api-key-security).

## Signing and security review

- An independent review of signer, wallet derivation, transaction decoders and
  MCP authorization is required before LIVE. This cannot be produced by the
  coding agent; KL-002 remains `untested`.
- Offline vectors and devnet/testnet fixtures exist, but no real broadcast
  acceptance has been recorded. Keep LIVE off until the review and rehearsals
  are evidenced.

## Paper soak and source verification

- Seven consecutive days in PAPER with no unexplained divergence must be
  logged by the operator; no simulated return may be presented as expected live
  return.
- Every entry in `src/hcs_trader/data/sources.json` ships disabled/pending.
  Enabling one requires a recorded fixture, checked endpoint, retrieval date,
  rate limit, robots result and terms URL. This is deliberate: public access
  is not a promise of unlimited or redistributable data.

## Current state

Merged release `v1.1.0-rc.6` is a release candidate, not a stable tag. The only
remaining gates are the operator items above; no agent-side code work blocks
`v1.1.0`.
