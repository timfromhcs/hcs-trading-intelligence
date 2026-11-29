"""Expose the capabilities of the repository foundation."""

import argparse
import asyncio
import json
import logging
import os
import sqlite3
import sys
import warnings
import webbrowser
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import partial
from getpass import GetPassWarning, getpass
from importlib.metadata import version
from pathlib import Path
from time import monotonic_ns
from typing import Any
from uuid import uuid4

import httpx2
import uvicorn
from platformdirs import user_data_path
from pydantic import TypeAdapter

from hcs_trader.api import LOCAL_PORT, LOOPBACK_HOST, Status, create_app
from hcs_trader.binance_rehearsal import run_rehearsal
from hcs_trader.binance_testnet import BinanceSpotTestnetAdapter, HmacSha256Signer
from hcs_trader.data.ecb import MacroUnavailable, fetch_ecb_rates
from hcs_trader.data.fed_news import NewsUnavailable, fetch_fed_news
from hcs_trader.data.fred import fetch_fred_cpi
from hcs_trader.data.kraken import (
    CANDLE_INTERVALS,
    SOURCE,
    KrakenQuoteProvider,
)
from hcs_trader.data.provider import QuoteUnavailable
from hcs_trader.data.quotes import QuoteService
from hcs_trader.data.runtime import IngestionService
from hcs_trader.data.source_registry import load_source_registry
from hcs_trader.domain.execution import SpotOrder, SpotOrderType, SpotSide
from hcs_trader.domain.lifecycle import OrderState
from hcs_trader.domain.market_data import DataQuality
from hcs_trader.domain.markets import DEFAULT_MARKET_ID, MARKET_REGISTRY
from hcs_trader.domain.paper import PaperRejected
from hcs_trader.domain.wallet import (
    SolanaBalance,
    TransactionObservation,
    WalletBalance,
    WalletSnapshot,
)
from hcs_trader.holdout import (
    CANDIDATE_JSON,
    MAX_HOLDOUT_BYTES,
    RESULT_JSON,
    freeze_candidate,
    score_holdout,
)
from hcs_trader.indicators import Indicators, calculate_indicators
from hcs_trader.kraken_spot import (
    KrakenExecutionError,
    KrakenOrderValidation,
    KrakenSpotAdapter,
    KrakenSpotBalances,
    kraken_key_fingerprint,
    kraken_validate_probe,
)
from hcs_trader.live_readiness import (
    HardLimits,
    LiveEnableRefused,
    active_live_policy,
    blocking_limitations,
    enable_confirmation_phrase,
    enable_live,
    evaluate_checklist,
    limits_from_mapping,
    limits_history,
    live_state,
    load_context,
    revoke_live,
)
from hcs_trader.local_research import (
    LlamaCppProvider,
    NoneModelProvider,
    ResearchHistory,
    ResearchReport,
    ResearchRun,
    research_report,
)
from hcs_trader.mcp_server import create_mcp_server
from hcs_trader.model_manifest import verify_model_manifest
from hcs_trader.network_policy import NetworkPolicy, SystemMode, build_http_client
from hcs_trader.promotion import (
    CandidateNotFound,
    PromotionRejected,
    PromotionStage,
    execute_shadow_run,
    list_shadow_runs_for_candidate,
    promote_strategy_candidate,
    watch_shadow,
)
from hcs_trader.risk import RiskEngine, RiskPolicy, RiskRejected
from hcs_trader.spot_execution import KrakenSpotExecution
from hcs_trader.storage import WALLET_SNAPSHOT, AuditStore
from hcs_trader.walk_forward import WalkForwardConfig
from hcs_trader.wallets import (
    ETHEREUM_NETWORKS,
    SOLANA_NETWORKS,
    UTXO_NETWORK_PROFILES,
    UTXO_NETWORKS,
    LocalWalletRpc,
    UtxoNetwork,
    WalletUnavailable,
)
from hcs_trader.webfetch import SafeFetcher, SafeFetchError


def local_store() -> AuditStore:
    return AuditStore(
        user_data_path("HCS Trading Intelligence", "HCS.media") / "audit.sqlite"
    )


def _require_env(*names: str) -> list[str]:
    values = [os.environ.get(name, "") for name in names]
    missing = [n for n, v in zip(names, values, strict=True) if not v]
    if missing:
        raise ValueError(f"Missing environment variable(s): {', '.join(missing)}")
    return values


async def rehearse_binance(market: str, output: Path | None) -> Path:
    """Run the testnet rehearsal and write a redacted evidence JSON file."""
    key, secret = _require_env("HCS_BINANCE_TESTNET_KEY", "HCS_BINANCE_TESTNET_SECRET")
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpcore2").setLevel(logging.WARNING)
    async with httpx2.AsyncClient(trust_env=False, follow_redirects=False) as client:
        adapter = BinanceSpotTestnetAdapter(key, HmacSha256Signer(secret), client)
        evidence = await run_rehearsal(
            adapter, market=market, secrets_to_hide=[key, secret]
        )
    target = output or (
        user_data_path("HCS Trading Intelligence", "HCS.media")
        / "evidence"
        / f"binance-testnet-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(evidence, indent=2, sort_keys=True), encoding="utf-8")
    if not evidence["passed"]:
        raise ValueError(f"Rehearsal did not pass; evidence written to {target}")
    return target


async def probe_kraken_validate() -> dict[str, object]:
    """One validate=true AddOrder request. Kraken never places the order."""
    key, secret = _require_env("HCS_KRAKEN_KEY", "HCS_KRAKEN_SECRET")
    async with httpx2.AsyncClient(trust_env=False, follow_redirects=False) as client:
        return await kraken_validate_probe(key, secret, client)


async def import_candles(interval: int, market: str | None = None) -> int:
    market_id = MARKET_REGISTRY.resolve(market).market_id
    async with httpx2.AsyncClient(trust_env=False) as client:
        candles = await KrakenQuoteProvider(client).get_candles(market_id, interval)
    store = local_store()
    store.initialize()
    return store.record_candles(candles)


async def import_news() -> int:
    async with httpx2.AsyncClient(trust_env=False) as client:
        items = await fetch_fed_news(client)
    store = local_store()
    store.initialize()
    return store.record_news(items)


async def import_macro() -> int:
    async with httpx2.AsyncClient(trust_env=False) as client:
        observations = await fetch_ecb_rates(client)
    store = local_store()
    store.initialize()
    return store.record_macro(observations)


async def import_fred(api_key: str, as_of: date | None) -> int:
    async with httpx2.AsyncClient(trust_env=False) as client:
        observations = await fetch_fred_cpi(client, api_key, as_of=as_of)
    store = local_store()
    store.initialize()
    return store.record_macro(observations)


def _read_fred_key() -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        try:
            return getpass("FRED API key: ")
        except (GetPassWarning, EOFError, KeyboardInterrupt):
            raise MacroUnavailable(
                "FRED import requires a private terminal prompt"
            ) from None


def freeze_research(
    commitment: str, interval: int, config_path: Path | None, limit: int = 1000
) -> None:
    if not 1 <= limit <= 1000:
        raise ValueError("Development candle limit must be between 1 and 1000")
    config = WalkForwardConfig()
    if config_path is not None:
        with config_path.open("rb") as handle:
            model = handle.read(16_385)
        if len(model) > 16_384:
            raise ValueError("Research configuration exceeds the supported size")
        config = TypeAdapter(WalkForwardConfig).validate_json(model)
    store = local_store()
    store.initialize()
    development = store.candle_history(DEFAULT_MARKET_ID, SOURCE, interval, limit=limit)
    candidate = freeze_candidate(development, config, commitment)
    payload = CANDIDATE_JSON.dump_json(candidate).decode("utf-8")
    store.freeze_holdout(commitment, payload)
    print(f"Frozen candidate for {commitment}")


def score_research(commitment: str, path: Path) -> None:
    store = local_store()
    store.initialize()
    payload = store.frozen_candidate(commitment)
    if payload is None:
        raise ValueError("No candidate is frozen for this holdout")
    candidate = CANDIDATE_JSON.validate_json(payload)
    if candidate.holdout_sha256 != commitment:
        raise ValueError("Stored candidate commitment is inconsistent")
    with path.open("rb") as handle:
        content = handle.read(MAX_HOLDOUT_BYTES + 1)
    outcome = score_holdout(candidate, content)
    result = RESULT_JSON.dump_json(outcome).decode("utf-8")
    print(store.finalize_holdout(commitment, result))


async def market_research(
    interval: int,
    port: int,
    alias: str | None,
    token_file: Path | None,
    manifest_path: Path | None,
    *,
    use_tools: bool = False,
    schedule: tuple[int, int] | None = None,
) -> ResearchReport:
    if use_tools and (manifest_path is None or token_file is None):
        raise ValueError("Research tools require a local model manifest and token file")
    started_at = datetime.now(UTC)
    started = monotonic_ns()
    store = local_store()
    store.initialize()
    evidence = calculate_indicators(
        store.candle_history(DEFAULT_MARKET_ID, SOURCE, interval, limit=720)
    )
    if alias is None and token_file is None and manifest_path is None:
        report = await research_report(evidence, NoneModelProvider())
    else:
        if token_file is None or manifest_path is None:
            raise ValueError(
                "A local model manifest and token file are required together"
            )
        report = await _configured_research(
            evidence, port, alias, token_file, manifest_path, use_tools=use_tools
        )
    next_schedule = None
    if schedule is not None:
        every_seconds, failures = schedule
        failures = min(failures + 1, 5) if report.status == "unavailable" else 0
        delay = min(every_seconds * 2**failures, 86400)
        next_schedule = (datetime.now(UTC) + timedelta(seconds=delay), failures)
    store.record_research_run(
        ResearchRun(
            run_id=uuid4().hex,
            started_at=started_at,
            duration_ms=(monotonic_ns() - started) // 1_000_000,
            interval_minutes=interval,
            status=report.status,
            model=report.model,
            model_sha256=report.verified_artifact.sha256
            if report.verified_artifact
            else None,
            prompt_version=report.prompt_version,
            evidence=report.evidence,
        ),
        schedule=next_schedule,
    )
    return report


async def watch_research(
    store: AuditStore, run: Callable[[int], Awaitable[ResearchReport]]
) -> None:
    store.initialize()
    with store.research_worker_lock():
        while True:
            next_run_at, failures = store.research_schedule()
            if next_run_at is not None:
                remaining = (next_run_at - datetime.now(UTC)).total_seconds()
                if remaining > 0:
                    await asyncio.sleep(min(remaining, 60))
                    continue
            report = await run(failures)
            print(
                TypeAdapter(ResearchReport).dump_json(report).decode("utf-8"),
                flush=True,
            )


async def _configured_research(
    evidence: Indicators,
    port: int,
    alias: str | None,
    token_file: Path,
    manifest_path: Path,
    *,
    use_tools: bool,
) -> ResearchReport:
    metadata = verify_model_manifest(manifest_path)
    if alias is not None and alias != metadata.alias:
        raise ValueError("Requested model alias does not match the manifest")
    with token_file.open(encoding="utf-8") as handle:
        token = handle.read(1025).strip()
    if not token or len(token) > 1024 or any(char.isspace() for char in token):
        raise ValueError("Local model token file must contain one token")
    async with httpx2.AsyncClient(trust_env=False) as client:
        report = await research_report(
            evidence,
            LlamaCppProvider(client, port, metadata.alias, token, use_tools=use_tools),
        )
    return replace(
        report,
        verified_artifact=metadata,
        prompt_version="market-research-tools-1"
        if use_tools
        else report.prompt_version,
    )


def read_kraken_credentials(credentials_file: Path) -> tuple[str, str]:
    with credentials_file.open("rb") as handle:
        content = handle.read(4097)
    if len(content) > 4096:
        raise ValueError("Credential file exceeds the supported size")
    try:
        credentials = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("Expected a JSON credential object") from None
    if not isinstance(credentials, dict):
        raise ValueError("Expected a JSON credential object")
    key, secret = credentials.get("api_key"), credentials.get("api_secret")
    if (
        not isinstance(key, str)
        or not isinstance(secret, str)
        or not key
        or not secret
        or any(char.isspace() for char in key + secret)
    ):
        raise ValueError("Expected api_key and api_secret strings in credential file")
    return key, secret


async def validate_kraken_order(
    credentials_file: Path, side: SpotSide, quantity: Decimal, price: Decimal
) -> KrakenOrderValidation:
    if (
        not quantity.is_finite()
        or not price.is_finite()
        or not Decimal("0.00000001") <= quantity <= 100
        or not Decimal("0.01") <= price <= 10_000_000
        or quantity != round(quantity, 8)
        or price != round(price, 2)
        or not 10 <= quantity * price <= 1000
    ):
        raise ValueError(
            "Use a BTC/USD limit order of 10–1000 USD with exact precision"
        )
    key, secret = read_kraken_credentials(credentials_file)
    at = datetime.now(UTC)
    order = SpotOrder(
        client_order_id=uuid4().hex,
        order_id=uuid4().hex,
        venue="kraken",
        market="BTC/USD",
        side=side,
        order_type=SpotOrderType.LIMIT,
        quantity=quantity,
        limit_price=price,
        state=OrderState.PREVIEWED,
        risk_decision_id="validation-only",
        created_at=at,
        updated_at=at,
    )
    async with httpx2.AsyncClient(trust_env=False) as client:
        adapter = KrakenSpotAdapter(key, secret, client, validate_only=True)
        return await adapter.validate_spot_order(order, at)


async def read_kraken_balances(
    credentials_file: Path,
    *,
    verify_venue_ledger: bool = False,
    fill_store: AuditStore | None = None,
) -> KrakenSpotBalances:
    key, secret = read_kraken_credentials(credentials_file)
    expected = fill_store.spot_cash_trades("kraken") if fill_store is not None else None
    async with httpx2.AsyncClient(trust_env=False) as client:
        adapter = KrakenSpotAdapter(key, secret, client, validate_only=True)
        if not verify_venue_ledger and fill_store is None:
            return await adapter.read_spot_balances()
        snapshot = await adapter.verify_cash_ledger(expected)
    if fill_store is not None and fill_store.spot_cash_trades("kraken") != expected:
        raise KrakenExecutionError("Local fill ledger changed during verification")
    return snapshot


async def check_kraken_orders(credentials_file: Path, store: AuditStore) -> int:
    key, secret = read_kraken_credentials(credentials_file)
    expected = store.list_open_spot_orders("kraken")
    async with httpx2.AsyncClient(trust_env=False) as client:
        adapter = KrakenSpotAdapter(key, secret, client, validate_only=True)
        await adapter.verify_open_orders(expected)
    if store.list_open_spot_orders("kraken") != expected:
        raise KrakenExecutionError(
            "Local Kraken order ledger changed during verification"
        )
    return len(expected)


async def sync_kraken_fills(
    credentials_file: Path, store: AuditStore, client_order_id: str
) -> int:
    order = store.get_spot_order(client_order_id)
    if order is None:
        raise KrakenExecutionError("Local Kraken order was not found")
    key, secret = read_kraken_credentials(credentials_file)
    async with httpx2.AsyncClient(trust_env=False) as client:
        adapter = KrakenSpotAdapter(key, secret, client, validate_only=True)
        fills = await adapter.read_reconciled_fills(order)
    return store.import_spot_fills(order, fills)


async def submit_canary_order(
    store: AuditStore,
    credentials_file: Path,
    candidate_id: str,
    side: SpotSide,
    quantity: Decimal,
    limit_price: Decimal,
) -> SpotOrder:
    policy = require_runtime_live_policy(store)
    key, secret = read_kraken_credentials(credentials_file)
    cand = store.get_strategy_candidate(candidate_id)
    if cand is None:
        raise CandidateNotFound(f"Candidate '{candidate_id}' does not exist")
    if cand.stage != PromotionStage.LIVE_CANARY:
        raise RiskRejected(
            f"Candidate '{candidate_id}' is in stage "
            f"'{cand.stage.value}', not 'LIVE_CANARY'"
        )
    async with httpx2.AsyncClient(trust_env=False) as client:
        adapter = KrakenSpotAdapter(key, secret, client, validate_only=False)
        execution = KrakenSpotExecution(
            store,
            adapter,
            RiskEngine(policy),
            live_policy=lambda: require_runtime_live_policy(store),
        )
        quotes = QuoteService(
            KrakenQuoteProvider(client),
            DEFAULT_MARKET_ID,
            record_quote=store.record_quote,
        )
        snap = await quotes.snapshot()
        if snap.quality is not DataQuality.FRESH or snap.quote is None:
            raise RiskRejected("Spot execution requires a fresh market quote")

        now = datetime.now(UTC)
        order = SpotOrder(
            client_order_id=uuid4().hex,
            order_id=uuid4().hex,
            venue="kraken",
            market="BTC/USD",
            side=side,
            order_type=SpotOrderType.LIMIT,
            quantity=quantity,
            limit_price=limit_price,
            state=OrderState.PREVIEWED,
            risk_decision_id="none",
            created_at=now,
            updated_at=now,
        )
        return await execution.submit(
            order,
            snap.quote,
            candidate_id=candidate_id,
            strategy_version=cand.version,
        )


async def ethereum_balance(
    address: str, port: int, network: str = "mainnet"
) -> WalletBalance:
    async with httpx2.AsyncClient(trust_env=False) as client:
        return await LocalWalletRpc(client, port).ethereum_balance(
            address, network=network
        )


async def solana_balance(
    address: str, port: int, network: str = "mainnet-beta"
) -> SolanaBalance:
    async with httpx2.AsyncClient(trust_env=False) as client:
        return await LocalWalletRpc(client, port).solana_balance(
            address, network=network
        )


async def transaction_status(
    chain: str, identifier: str, port: int | None
) -> TransactionObservation:
    async with httpx2.AsyncClient(trust_env=False) as client:
        if chain in {"eth", "eth-sepolia"}:
            network = "sepolia" if chain == "eth-sepolia" else "mainnet"
            return await LocalWalletRpc(
                client, 8545 if port is None else port
            ).ethereum_transaction(identifier, network=network)
        network = "devnet" if chain == "sol-devnet" else "mainnet-beta"
        return await LocalWalletRpc(
            client, 8899 if port is None else port
        ).solana_transaction(identifier, network=network)


async def utxo_balance(
    address: str, port: int, cookie_file: Path, network: UtxoNetwork
) -> WalletBalance:
    with cookie_file.open(encoding="utf-8") as handle:
        cookie = handle.read(1025).strip()
    username, separator, credential = cookie.partition(":")
    if (
        len(cookie) > 1024
        or username != "__cookie__"
        or not separator
        or not credential
        or any(char.isspace() for char in credential)
    ):
        raise ValueError(f"Expected a {network.name} Core authentication cookie")
    async with httpx2.AsyncClient(
        auth=httpx2.BasicAuth(username, credential), trust_env=False
    ) as client:
        return await LocalWalletRpc(client, port).utxo_balance(address, network)


def ingestion_network_policy(
    *, paper_mode: bool, live: bool = False, offline: bool = False
) -> NetworkPolicy:
    """The one policy shared by background ingestion and /system/status."""
    if offline:
        return NetworkPolicy(SystemMode.OFFLINE)
    if live:
        return NetworkPolicy(SystemMode.LIVE)
    return NetworkPolicy(SystemMode.PAPER if paper_mode else SystemMode.DATA_ONLY)


def _build_app(
    store: AuditStore,
    ingestion: IngestionService | None,
    network_policy: NetworkPolicy | None,
    quotes: QuoteService | None,
    paper_mode: bool,
    recovery: Any,
    spot_exec: Any,
) -> Any:
    fetcher = None
    if network_policy is not None and network_policy.mode is not SystemMode.OFFLINE:
        fetcher = SafeFetcher(
            build_http_client(network_policy, follow_redirects=False),
            load_source_registry(),
            contact_url="https://hcs.media/contact",
            pin_dns=True,
        )
    return create_app(
        store,
        Path(__file__).with_name("ui_assets"),
        webfetch=fetcher,
        ingestion=ingestion,
        network_policy=network_policy,
        quote_service=quotes,
        paper_mode=paper_mode,
        kraken_reconciliation=recovery,
        spot_execution=spot_exec,
        bound_port=LOCAL_PORT,
    )


async def serve(
    market_data: bool,
    paper_mode: bool = False,
    *,
    data_dir: Path | None = None,
    open_browser: bool = False,
    kraken_reconcile_credentials: Path | None = None,
    kraken_live_credentials: Path | None = None,
    ingest_feeds: bool = False,
    ingest_offline: bool = False,
) -> None:
    store = local_store() if data_dir is None else AuditStore(data_dir / "audit.sqlite")
    async with httpx2.AsyncClient(trust_env=False) as client:
        quotes = (
            QuoteService(
                KrakenQuoteProvider(client),
                DEFAULT_MARKET_ID,
                record_quote=store.record_quote,
                record_state=store.save_ingest_state,
            )
            if market_data or paper_mode or kraken_live_credentials is not None
            else None
        )
        recovery = None
        spot_exec = None
        if kraken_live_credentials is not None:
            store.initialize()
            policy = require_runtime_live_policy(store)
            key, secret = read_kraken_credentials(kraken_live_credentials)
            live_adapter = KrakenSpotAdapter(key, secret, client, validate_only=False)
            spot_exec = KrakenSpotExecution(
                store,
                live_adapter,
                RiskEngine(policy),
                live_policy=lambda: require_runtime_live_policy(store),
            )
            recovery = spot_exec.reconcile_startup
        elif kraken_reconcile_credentials is not None:
            key, secret = read_kraken_credentials(kraken_reconcile_credentials)
            execution = KrakenSpotExecution(
                store,
                KrakenSpotAdapter(key, secret, client, validate_only=True),
                RiskEngine(RiskPolicy()),
            )
            recovery = execution.reconcile_startup
        ingestion = None
        feed_policy: NetworkPolicy | None = None
        feed_client: httpx2.AsyncClient | None = None
        if ingest_feeds:
            feed_policy = ingestion_network_policy(
                paper_mode=paper_mode,
                live=kraken_live_credentials is not None,
                offline=ingest_offline,
            )
            feed_client = build_http_client(feed_policy, follow_redirects=False)
            ingestion = IngestionService(
                store, feed_client, feed_policy, own_client=True
            )
        try:
            app = _build_app(
                store,
                ingestion,
                feed_policy,
                quotes,
                paper_mode,
                recovery,
                spot_exec,
            )
        except BaseException:
            if ingestion is not None:
                await ingestion.stop()  # closes the owned client; never started
            raise
        config = uvicorn.Config(
            app,
            host=LOOPBACK_HOST,
            port=LOCAL_PORT,
            proxy_headers=False,
            access_log=False,
        )
        server = uvicorn.Server(config)
        if open_browser:
            async with asyncio.TaskGroup() as group:
                run = group.create_task(server.serve())
                while not server.started and not run.done():
                    await asyncio.sleep(0.05)
                if server.started:
                    await asyncio.to_thread(
                        webbrowser.open, f"http://{LOOPBACK_HOST}:{LOCAL_PORT}/"
                    )
        else:
            await server.serve()


_REPO_ROOT = Path(__file__).resolve().parents[2]
KNOWN_LIMITATIONS = _REPO_ROOT / "docs" / "KNOWN_LIMITATIONS.md"


def require_runtime_live_policy(store: AuditStore) -> RiskPolicy:
    if blockers := blocking_limitations(KNOWN_LIMITATIONS):
        raise RiskRejected("LIVE blocked by known limitations: " + "; ".join(blockers))
    policy = active_live_policy(store)
    if policy is None:
        raise RiskRejected("LIVE requires an active operator enablement")
    return policy


_LIVE_LIMIT_ARGUMENTS = (
    "max_hot_wallet_usd",
    "hot_fraction_of_portfolio",
    "min_notional_usd",
    "max_notional_usd",
    "risk_fraction",
    "max_daily_loss_fraction",
    "max_drawdown_fraction",
    "max_positions",
    "max_spread_bps",
    "max_slippage_bps",
)


def live_command(arguments: argparse.Namespace) -> int:
    """Operator LIVE ceremony and readiness commands; returns the exit code."""
    store = local_store()
    store.initialize()
    if arguments.command == "live-status":
        state = live_state(store)
        print(
            json.dumps(
                {
                    "mode": state.mode,
                    "reason": state.reason,
                    "policy_version": state.policy_version,
                    "limits": state.limits.to_payload() if state.limits else None,
                    "blockers": blocking_limitations(KNOWN_LIMITATIONS),
                    "history": limits_history(store)[:20],
                },
                indent=2,
            )
        )
        return 0
    if arguments.command == "live-revoke":
        print(f"Mode is now {revoke_live(store, operator=arguments.operator).mode}.")
        return 0
    raw: dict[str, object] = {
        "venue": arguments.venue,
        "market": arguments.market,
        "cold_reserve_separate_custody": arguments.cold_reserve_separate_custody,
    }
    for name in _LIVE_LIMIT_ARGUMENTS:
        raw[name] = getattr(arguments, name)
    try:
        if any(value is None for value in raw.values()):
            raise ValueError("every hard limit must be set explicitly")
        if not sys.stdin.isatty():
            raise ValueError("The LIVE ceremony requires a local interactive terminal")
        limits: HardLimits = limits_from_mapping(
            {k: v if isinstance(v, bool | int) else str(v) for k, v in raw.items()}
        )
        print(json.dumps(limits.to_payload(), indent=2), file=sys.stderr)
        print(
            "Real money can be lost. These limits become the enforced LIVE policy "
            "and can be revoked with live-revoke.",
            file=sys.stderr,
        )
        phrase = enable_confirmation_phrase(limits)
        state = enable_live(
            store,
            limits,
            operator=arguments.operator,
            confirmation=input(f"Type '{phrase}' to enable LIVE: "),
            limitations_path=KNOWN_LIMITATIONS,
        )
    except (LiveEnableRefused, ValueError) as error:
        print(f"Remaining in PAPER: {error}", file=sys.stderr)
        return 1
    print(f"Mode is now {state.mode} (policy {state.policy_version}).")
    return 0


def mcp_http_command(arguments: argparse.Namespace) -> None:
    """Serve MCP over loopback HTTP; the bearer token is printed once."""
    from hcs_trader import mcp_server  # noqa: PLC0415

    if not 1 <= arguments.port <= 65535:
        raise SystemExit("--port must be between 1 and 65535")
    store = (
        local_store()
        if arguments.data_dir is None
        else AuditStore(arguments.data_dir / "audit.sqlite")
    )
    if not store.path.exists():
        store.initialize()
    tiers = frozenset(
        mcp_server.CapabilityTier(t) for t in (arguments.tier or ["READ"])
    )
    registry = mcp_server.ClientRegistry()
    token = registry.register(arguments.client_id, tiers)
    print(f"MCP endpoint: http://127.0.0.1:{arguments.port}/mcp")
    granted = ", ".join(sorted(t.value for t in tiers))
    print(f"Client {arguments.client_id} tiers: {granted}")
    print(f"Bearer token (shown once, not stored): {token}", flush=True)
    server = create_mcp_server(store.path, granted_tiers=frozenset())
    mcp_server.run_http(server, registry, port=arguments.port)


def release_check_command(arguments: argparse.Namespace) -> int:
    report = evaluate_checklist(
        load_context(arguments.root, arguments.gates_report, arguments.dist)
    )
    print(json.dumps(report.to_json(), indent=2))
    return 0 if report.v1_allowed else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="HCS Trading Intelligence")
    parser.add_argument("--version", action="version", version=version("hcs-trader"))
    commands = parser.add_subparsers(dest="command")
    serve_parser = commands.add_parser(
        "serve", help="Run the read-only local status service"
    )
    network_mode = serve_parser.add_mutually_exclusive_group()
    network_mode.add_argument(
        "--public-market-data",
        action="store_true",
        help="Enable public Kraken quote requests",
    )
    serve_parser.add_argument(
        "--data-dir", type=Path, help="Use a separate local data directory"
    )
    serve_parser.add_argument(
        "--open-browser", action="store_true", help="Open the dashboard"
    )
    serve_parser.add_argument(
        "--ingest-feeds",
        action="store_true",
        help="Opt in to background Federal Reserve and ECB feed polling",
    )
    serve_parser.add_argument(
        "--ingest-offline",
        action="store_true",
        help="With --ingest-feeds, run the scheduler in OFFLINE mode (never polls)",
    )
    serve_parser.add_argument(
        "--kraken-reconcile-credentials",
        type=Path,
        help="Opt in to read-only Kraken order recovery on startup",
    )
    serve_parser.add_argument(
        "--kraken-live-credentials",
        type=Path,
        help="Opt in to live bounded canary spot execution using Kraken credentials",
    )
    network_mode.add_argument(
        "--paper-market-data",
        action="store_true",
        help="Enable paper BTC/USD orders using public Kraken quotes",
    )
    import_parser = commands.add_parser(
        "import-candles", help="Import closed Kraken candles into local history"
    )
    import_parser.add_argument(
        "--market",
        choices=[m.symbol for m in MARKET_REGISTRY.markets()],
        default=MARKET_REGISTRY.default.symbol,
    )
    import_parser.add_argument(
        "--interval", type=int, choices=sorted(CANDLE_INTERVALS), default=60
    )
    commands.add_parser("import-news", help="Import official Federal Reserve releases")
    commands.add_parser(
        "import-macro", help="Import daily ECB USD-per-EUR reference rates"
    )
    fred_parser = commands.add_parser("import-fred", help="Import a FRED CPI snapshot")
    fred_parser.add_argument("--as-of", type=date.fromisoformat)
    freeze_parser = commands.add_parser(
        "freeze-research", help="Freeze a research candidate against a holdout hash"
    )
    freeze_parser.add_argument("commitment")
    freeze_parser.add_argument(
        "--interval", type=int, choices=sorted(CANDLE_INTERVALS), default=60
    )
    freeze_parser.add_argument("--config", type=Path)
    freeze_parser.add_argument("--limit", type=int, default=1000)
    score_parser = commands.add_parser(
        "score-holdout", help="Score a frozen candidate using the committed dataset"
    )
    score_parser.add_argument("commitment")
    score_parser.add_argument("file", type=Path)
    commands.add_parser("pause-execution", help="Persist the local execution pause")
    commands.add_parser("resume-execution", help="Clear the local execution pause")
    for mcp_name in ("mcp", "mcp-stdio"):
        mcp_parser = commands.add_parser(
            mcp_name, help="Run the read-only local MCP server on stdio"
        )
        mcp_parser.add_argument(
            "--data-dir", type=Path, help="Use a separate local data directory"
        )
    http_parser = commands.add_parser(
        "mcp-http",
        help="Run the local MCP server over Streamable HTTP on 127.0.0.1 only",
    )
    http_parser.add_argument("--data-dir", type=Path)
    http_parser.add_argument("--port", type=int, default=8766)
    http_parser.add_argument("--client-id", default="local-client")
    http_parser.add_argument(
        "--tier",
        action="append",
        choices=["READ", "RESEARCH", "PAPER_TRADE"],
        help="Capability tier granted to the client (repeatable; default READ)",
    )
    selftest_parser = commands.add_parser(
        "selftest", help="Run the offline installation self-test"
    )
    selftest_parser.add_argument("--trip-and-die", type=Path, help=argparse.SUPPRESS)
    eval_parser = commands.add_parser(
        "eval-model",
        help="Run offline model-boundary gates (schema, citation, trust, pass^k)",
    )
    eval_parser.add_argument("--runs", type=int, default=1)
    webfetch_parser = commands.add_parser(
        "webfetch",
        help="Fetch one registered source by id (DATA_ONLY, untrusted output)",
    )
    webfetch_parser.add_argument("source_id")
    commands.add_parser(
        "sources",
        help="List registered external sources and verification state (offline)",
    )
    size_parser = commands.add_parser(
        "size", help="Side-effect-free bounded long-spot sizing preview"
    )
    for argument in (
        "hot-equity",
        "entry-price",
        "invalidation-price",
        "risk-fraction",
        "max-position-notional",
        "available-quote",
    ):
        size_parser.add_argument(f"--{argument}", required=True)
    size_parser.add_argument("--cost-per-unit", default="0")
    size_parser.add_argument("--min-quantity", default="0")
    costs_parser = commands.add_parser(
        "costs", help="Side-effect-free shared cost-model preview"
    )
    costs_parser.add_argument("--reference-price", required=True)
    costs_parser.add_argument("--side", choices=["buy", "sell"], required=True)
    costs_parser.add_argument("--fee-bps", default="25")
    costs_parser.add_argument("--spread-bps", default="10")
    costs_parser.add_argument("--slippage-bps", default="5")
    commands.add_parser("live-status", help="Show the persisted LIVE state and limits")
    revoke_parser = commands.add_parser(
        "live-revoke", help="Return to PAPER and record the revocation"
    )
    revoke_parser.add_argument("--operator", required=True)
    enable_parser = commands.add_parser(
        "live-enable", help="Interactive ceremony: set hard limits, enable LIVE"
    )
    enable_parser.add_argument("--operator", required=True)
    enable_parser.add_argument("--venue", default="kraken")
    enable_parser.add_argument("--market", default="BTC/USD")
    enable_parser.add_argument("--cold-reserve-separate-custody", action="store_true")
    for name in _LIVE_LIMIT_ARGUMENTS:
        enable_parser.add_argument(
            f"--{name.replace('_', '-')}",
            dest=name,
            type=int if name == "max_positions" else str,
        )
    check_parser = commands.add_parser(
        "release-check", help="Evaluate the V1 section 18 checklist from evidence"
    )
    check_parser.add_argument("--root", type=Path, default=_REPO_ROOT)
    check_parser.add_argument("--gates-report", type=Path)
    check_parser.add_argument("--dist", type=Path)
    kraken_parser = commands.add_parser(
        "kraken-validate", help="Validate a BTC/USD limit order without submitting it"
    )
    kraken_parser.add_argument("--credentials-file", type=Path, required=True)
    kraken_parser.add_argument("--side", choices=list(SpotSide), required=True)
    kraken_parser.add_argument("--quantity", required=True)
    kraken_parser.add_argument("--limit-price", required=True)
    balances_parser = commands.add_parser(
        "kraken-balances", help="Read BTC/USD cash balances and spot order holds"
    )
    balances_parser.add_argument("--credentials-file", type=Path, required=True)
    balances_parser.add_argument(
        "--verify-local-fills",
        action="store_true",
        help="Match Kraken ledger trade entries with recorded local BTC/USD fills",
    )
    balances_parser.add_argument("--data-dir", type=Path)
    balances_parser.add_argument(
        "--verify-venue-ledger",
        action="store_true",
        help="Replay Kraken ledger entries and compare them to current cash balances",
    )
    orders_parser = commands.add_parser(
        "kraken-check-orders",
        help="Compare Kraken open orders with the local order ledger",
    )
    orders_parser.add_argument("--credentials-file", type=Path, required=True)
    orders_parser.add_argument("--data-dir", type=Path)
    fills_parser = commands.add_parser(
        "kraken-sync-fills",
        help="Fetch and record executions for a reconciled spot order",
    )
    fills_parser.add_argument("client_order_id")
    fills_parser.add_argument("--credentials-file", type=Path, required=True)
    fills_parser.add_argument("--data-dir", type=Path)
    allow_canary = commands.add_parser(
        "spot-canary-allow",
        help="Locally authorize one Kraken BTC/USD canary candidate",
    )
    allow_canary.add_argument("candidate_id")
    allow_canary.add_argument("--credentials-file", type=Path, required=True)
    allow_canary.add_argument("--max-notional", required=True)
    commands.add_parser(
        "spot-canary-revoke", help="Revoke the local spot canary approval"
    )
    canary_submit = commands.add_parser(
        "spot-canary-submit",
        help="Submit an authorized spot canary order to Kraken",
    )
    canary_submit.add_argument("candidate_id", help="Candidate identifier")
    canary_submit.add_argument(
        "--credentials-file", type=Path, required=True, help="Kraken credentials JSON"
    )
    canary_submit.add_argument(
        "--side", choices=list(SpotSide), required=True, help="Order side"
    )
    canary_submit.add_argument("--quantity", required=True, help="BTC quantity")
    canary_submit.add_argument("--limit-price", required=True, help="USD limit price")
    canary_submit.add_argument(
        "--data-dir", type=Path, help="Use a separate local data directory"
    )
    strategy_list = commands.add_parser(
        "strategy-list", help="List registered strategy candidates"
    )
    strategy_list.add_argument(
        "--stage",
        choices=[s.value for s in PromotionStage],
        help="Filter candidates by promotion stage",
    )
    strategy_list.add_argument(
        "--data-dir", type=Path, help="Use a separate local data directory"
    )
    strategy_show = commands.add_parser(
        "strategy-show", help="Show details of a registered strategy candidate"
    )
    strategy_show.add_argument("candidate_id", help="Candidate identifier")
    strategy_show.add_argument(
        "--data-dir", type=Path, help="Use a separate local data directory"
    )
    strategy_promote = commands.add_parser(
        "strategy-promote", help="Promote a strategy candidate to the next stage"
    )
    strategy_promote.add_argument("candidate_id", help="Candidate identifier")
    strategy_promote.add_argument(
        "--stage",
        choices=[s.value for s in PromotionStage],
        help="Target promotion stage (defaults to next stage in ladder)",
    )
    strategy_promote.add_argument(
        "--data-dir", type=Path, help="Use a separate local data directory"
    )
    strategy_shadow = commands.add_parser(
        "strategy-shadow-run",
        help="Execute and persist a paper shadow replay for a candidate",
    )
    strategy_shadow.add_argument("candidate_id", help="Candidate identifier")
    strategy_shadow.add_argument(
        "--data-dir", type=Path, help="Use a separate local data directory"
    )
    strategy_shadow_history = commands.add_parser(
        "strategy-shadow-history",
        help="Read shadow replay history and metrics for a candidate",
    )
    strategy_shadow_history.add_argument("candidate_id", help="Candidate identifier")
    strategy_shadow_history.add_argument(
        "--limit", type=int, default=25, help="Max runs to return"
    )
    strategy_shadow_history.add_argument(
        "--data-dir", type=Path, help="Use a separate local data directory"
    )
    strategy_shadow_watch = commands.add_parser(
        "strategy-shadow-watch",
        help="Foreground scheduled observer for forward shadow execution",
    )
    strategy_shadow_watch.add_argument(
        "--candidate-id", help="Optional candidate identifier filter"
    )
    strategy_shadow_watch.add_argument(
        "--every-seconds",
        type=int,
        default=3600,
        help="Observation interval in seconds",
    )
    strategy_shadow_watch.add_argument(
        "--data-dir", type=Path, help="Use a separate local data directory"
    )
    research_parser = argparse.ArgumentParser(add_help=False)
    research_parser.add_argument(
        "--interval", type=int, choices=sorted(CANDLE_INTERVALS), default=60
    )
    research_parser.add_argument("--llama-port", type=int, default=9931)
    research_parser.add_argument("--model-alias")
    research_parser.add_argument("--model-manifest", type=Path)
    research_parser.add_argument("--token-file", type=Path)
    research_parser.add_argument(
        "--research-tools",
        action="store_true",
        help="Enable one archived indicator tool call",
    )
    commands.add_parser(
        "research-brief", parents=[research_parser], help="Run one local research brief"
    )
    watch_parser = commands.add_parser(
        "research-watch",
        parents=[research_parser],
        help="Run local research on a schedule",
    )
    watch_parser.add_argument("--every-seconds", type=int, default=3600)
    history_parser = commands.add_parser(
        "research-history", help="Read local research run history and statistics"
    )
    history_parser.add_argument("--limit", type=int, default=25)
    wallet_parser = commands.add_parser(
        "eth-balance", help="Read ETH balance from a local node"
    )
    wallet_parser.add_argument("address")
    wallet_parser.add_argument("--port", type=int, default=8545)
    wallet_parser.add_argument(
        "--network", choices=ETHEREUM_NETWORKS, default="mainnet"
    )
    wallet_parser.add_argument(
        "--save", action="store_true", help="Save the observed balance locally"
    )
    sol_parser = commands.add_parser(
        "sol-balance", help="Read SOL balance from a local node"
    )
    sol_parser.add_argument("address")
    sol_parser.add_argument("--port", type=int, default=8899)
    sol_parser.add_argument(
        "--network", choices=SOLANA_NETWORKS, default="mainnet-beta"
    )
    sol_parser.add_argument(
        "--save", action="store_true", help="Save the observed balance locally"
    )
    for command, network in UTXO_NETWORKS.items():
        node_parser = commands.add_parser(
            command, help=f"Scan {network.name} UTXOs at a local node"
        )
        node_parser.add_argument("address")
        node_parser.add_argument("--port", type=int)
        node_parser.add_argument(
            "--network", choices=UTXO_NETWORK_PROFILES[command], default="mainnet"
        )
        node_parser.add_argument("--cookie-file", type=Path, required=True)
        node_parser.add_argument(
            "--save", action="store_true", help="Save the observed balance locally"
        )
    rehearsal_parser = commands.add_parser(
        "rehearsal-binance",
        help="Run the Binance Spot TESTNET rehearsal (needs testnet API keys in env)",
    )
    rehearsal_parser.add_argument("--market", default="BTC/USDT")
    rehearsal_parser.add_argument("--output", type=Path)
    probe_parser = commands.add_parser(
        "kraken-validate-probe",
        help="Opt-in Kraken AddOrder validate=true probe (places no order)",
    )
    probe_parser.add_argument(
        "--confirm-validate-only",
        action="store_true",
        help="Required: acknowledge this sends one authenticated validate-only call",
    )
    tx_parser = commands.add_parser(
        "tx-status", help="Read a transaction status from a local node"
    )
    tx_parser.add_argument("chain", choices=["eth", "eth-sepolia", "sol", "sol-devnet"])
    tx_parser.add_argument("identifier")
    tx_parser.add_argument("--port", type=int)
    arguments = parser.parse_args()
    if arguments.command == "serve":
        try:
            asyncio.run(
                serve(
                    arguments.public_market_data,
                    arguments.paper_market_data,
                    data_dir=arguments.data_dir,
                    open_browser=arguments.open_browser,
                    kraken_reconcile_credentials=arguments.kraken_reconcile_credentials,
                    kraken_live_credentials=arguments.kraken_live_credentials,
                    ingest_feeds=arguments.ingest_feeds,
                    ingest_offline=arguments.ingest_offline,
                )
            )
        except (OSError, ValueError, RiskRejected) as error:
            parser.exit(1, f"{error}\n")
    elif arguments.command == "import-candles":
        try:
            count = asyncio.run(import_candles(arguments.interval, arguments.market))
        except QuoteUnavailable as error:
            parser.exit(1, f"{error}\n")
        print(f"Imported {count} new {arguments.market} candles.")
    elif arguments.command == "import-news":
        try:
            count = asyncio.run(import_news())
        except NewsUnavailable as error:
            parser.exit(1, f"{error}\n")
        print(f"Imported {count} new Federal Reserve releases.")
    elif arguments.command == "import-macro":
        try:
            count = asyncio.run(import_macro())
        except MacroUnavailable as error:
            parser.exit(1, f"{error}\n")
        print(f"Imported {count} new or revised ECB observations.")
    elif arguments.command == "import-fred":
        # This CLI process makes one credential-bearing request. Suppress URL traces.
        logging.getLogger("httpx2").setLevel(logging.WARNING)
        logging.getLogger("httpcore2").setLevel(logging.WARNING)
        try:
            count = asyncio.run(import_fred(_read_fred_key(), arguments.as_of))
        except MacroUnavailable as error:
            parser.exit(1, f"{error}\n")
        print(f"Imported {count} new or revised FRED observations.")
    elif arguments.command in {"freeze-research", "score-holdout"}:
        try:
            if arguments.command == "freeze-research":
                freeze_research(
                    arguments.commitment,
                    arguments.interval,
                    arguments.config,
                    arguments.limit,
                )
            else:
                score_research(arguments.commitment, arguments.file)
        except (OSError, ValueError) as error:
            parser.exit(1, f"{error}\n")
    elif arguments.command in {"pause-execution", "resume-execution"}:
        paused = arguments.command == "pause-execution"
        store = local_store()
        store.initialize()
        store.set_execution_pause(paused)
        print("Execution paused." if paused else "Execution pause cleared.")
    elif arguments.command in {"live-status", "live-enable", "live-revoke"}:
        try:
            code = live_command(arguments)
        except (OSError, sqlite3.Error) as error:
            parser.exit(1, f"{error}\n")
        if code:
            parser.exit(code)
    elif arguments.command == "release-check":
        try:
            code = release_check_command(arguments)
        except (OSError, ValueError) as error:
            parser.exit(1, f"{error}\n")
        if code:
            parser.exit(code)
    elif arguments.command in {"mcp", "mcp-stdio"}:
        mcp_store = (
            local_store()
            if arguments.data_dir is None
            else AuditStore(arguments.data_dir / "audit.sqlite")
        )
        if arguments.command == "mcp-stdio" and not mcp_store.path.exists():
            # A fresh install (for example a bundle) needs a migrated database.
            mcp_store.initialize()
        create_mcp_server(mcp_store.path).run(transport="stdio")
    elif arguments.command == "mcp-http":
        mcp_http_command(arguments)
    elif arguments.command == "costs":
        from hcs_trader.cost_model import CostModel

        try:
            model = CostModel(
                fee_bps=Decimal(arguments.fee_bps),
                spread_bps=Decimal(arguments.spread_bps),
                slippage_bps=Decimal(arguments.slippage_bps),
            )
            price = model.execution_price(
                Decimal(arguments.reference_price), arguments.side
            )
        except (ValueError, ArithmeticError) as error:
            print(str(error), file=sys.stderr)
            sys.exit(2)
        print(
            json.dumps(
                {
                    "fee_rate": str(model.fee_rate),
                    "impact_rate": str(model.impact_rate),
                    "execution_price": str(price),
                    "authorization": "NONE",
                },
                indent=2,
            )
        )
    elif arguments.command == "size":
        from hcs_trader.sizing import SizingInput, SizingRejected, size_long_position

        try:
            result = size_long_position(
                SizingInput(
                    hot_equity=Decimal(arguments.hot_equity),
                    entry_price=Decimal(arguments.entry_price),
                    invalidation_price=Decimal(arguments.invalidation_price),
                    risk_fraction=Decimal(arguments.risk_fraction),
                    max_position_notional=Decimal(arguments.max_position_notional),
                    available_quote=Decimal(arguments.available_quote),
                    estimated_cost_per_unit=Decimal(arguments.cost_per_unit),
                    min_quantity=Decimal(arguments.min_quantity),
                )
            )
        except (SizingRejected, ArithmeticError, ValueError) as error:
            print(str(error), file=sys.stderr)
            sys.exit(2)
        print(
            json.dumps(
                {
                    "quantity": str(result.quantity),
                    "notional": str(result.notional),
                    "risk_amount": str(result.risk_amount),
                    "risk_per_unit": str(result.risk_per_unit),
                    "authorization": "NONE",
                },
                indent=2,
            )
        )
    elif arguments.command == "sources":
        registry = load_source_registry()
        print(
            json.dumps(
                [
                    {
                        "id": spec.id,
                        "format": spec.format,
                        "language": spec.language,
                        "api_key_required": spec.api_key_required,
                        "enabled": spec.usable,
                        "attribution": spec.attribution,
                        "verification_result": spec.verification.result,
                    }
                    for spec in registry.all()
                ],
                indent=2,
            )
        )
    elif arguments.command == "webfetch":

        async def _fetch_registered() -> None:
            policy = NetworkPolicy(SystemMode.DATA_ONLY)
            async with SafeFetcher(
                build_http_client(policy, follow_redirects=False),
                load_source_registry(),
                contact_url="https://hcs.media/contact",
                pin_dns=True,
            ) as fetcher:
                document = await fetcher.fetch(arguments.source_id)
                print(
                    json.dumps(
                        {
                            **fetcher.document_envelope(document),
                            "url": document.url,
                            "fetched_at": document.fetched_at.isoformat(),
                            "from_cache": document.from_cache,
                        },
                        indent=2,
                    )
                )

        try:
            asyncio.run(_fetch_registered())
        except SafeFetchError as error:
            print(str(error), file=sys.stderr)
            sys.exit(2)
    elif arguments.command == "eval-model":
        from hcs_trader.agents.eval import (
            EvalNotReady,
            assert_release_ready,
            assert_reliability_ready,
            run_eval,
            run_eval_reliability,
        )

        if arguments.runs < 1 or arguments.runs > 20:
            print("--runs must be between 1 and 20", file=sys.stderr)
            sys.exit(2)
        if arguments.runs == 1:
            eval_report = run_eval()
            payload: dict[str, object] = {
                "passed": eval_report.passed,
                "ratio": eval_report.ratio,
                "threshold": eval_report.threshold,
                "results": [
                    {
                        "name": result.name,
                        "category": result.category.value,
                        "passed": result.passed,
                    }
                    for result in eval_report.results
                ],
            }
        else:
            reliability = run_eval_reliability(runs=arguments.runs)
            payload = {
                "passed": reliability.passed,
                "ratios": list(reliability.ratios),
                "runs": arguments.runs,
                "threshold": reliability.threshold,
                "results": [
                    {
                        "name": result.name,
                        "category": result.category.value,
                        "passed": result.passed,
                    }
                    for result in reliability.runs[0].results
                ],
            }
        print(json.dumps(payload, indent=2))
        try:
            if arguments.runs == 1:
                assert_release_ready(eval_report)
            else:
                assert_reliability_ready(reliability)
        except EvalNotReady as error:
            print(str(error), file=sys.stderr)
            sys.exit(1)
    elif arguments.command == "selftest":
        from hcs_trader import selftest

        if arguments.trip_and_die is not None:
            selftest.trip_and_die(arguments.trip_and_die)
        sys.exit(selftest.main())
    elif arguments.command in {"spot-canary-allow", "spot-canary-revoke"}:
        store = local_store()
        try:
            store.initialize()
            if arguments.command == "spot-canary-revoke":
                store.revoke_spot_canary()
                print("Spot canary authorization cleared.")
                return
            if not sys.stdin.isatty():
                raise ValueError(
                    "Canary authorization requires a local interactive terminal"
                )
            cap = Decimal(arguments.max_notional)
            if not cap.is_finite() or not 10 <= cap <= 1000 or cap != round(cap, 2):
                raise ValueError(
                    "Use a USD cap of 10–1000 with at most two decimal places"
                )
            candidate = store.get_strategy_candidate(arguments.candidate_id)
            if candidate is None or candidate.stage not in {
                PromotionStage.PAPER_APPROVED,
                PromotionStage.LIVE_CANARY,
            }:
                raise ValueError("A paper-approved strategy candidate is required")
            key, _ = read_kraken_credentials(arguments.credentials_file)
            identity = kraken_key_fingerprint(key)
            print(
                "Kraken BTC/USD spot limit orders · "
                f"candidate {candidate.candidate_id} "
                f"({candidate.version}) · API key fingerprint {identity[:12]} · "
                f"USD {cap:.2f} per order · 24 hours. Orders can lose money.",
                file=sys.stderr,
            )
            if (
                input("Type AUTHORIZE to replace the active canary authorization: ")
                != "AUTHORIZE"
            ):
                raise ValueError("Canary authorization was not confirmed")
            at = datetime.now(UTC)
            store.authorize_spot_canary(
                candidate, identity, cap, at, at + timedelta(hours=24)
            )
            print("Spot canary authorization saved. Server execution is unchanged.")
        except InvalidOperation:
            parser.exit(1, "Notional cap must be a decimal\n")
        except (EOFError, KeyboardInterrupt):
            parser.exit(1, "Canary authorization was not confirmed\n")
        except (OSError, sqlite3.Error, RiskRejected, ValueError) as error:
            parser.exit(1, f"{error}\n")
    elif arguments.command == "spot-canary-submit":
        store = (
            local_store()
            if arguments.data_dir is None
            else AuditStore(arguments.data_dir / "audit.sqlite")
        )
        try:
            store.initialize()
            quantity = Decimal(arguments.quantity)
            limit_price = Decimal(arguments.limit_price)
            submitted = asyncio.run(
                submit_canary_order(
                    store,
                    arguments.credentials_file,
                    arguments.candidate_id,
                    SpotSide(arguments.side),
                    quantity,
                    limit_price,
                )
            )
        except (CandidateNotFound, RiskRejected, KrakenExecutionError) as error:
            parser.exit(1, f"{error}\n")
        except (ValueError, InvalidOperation) as error:
            parser.exit(1, f"Invalid order parameter: {error}\n")
        except sqlite3.Error as error:
            parser.exit(1, f"{error}\n")
        print(
            json.dumps(
                {
                    "client_order_id": submitted.client_order_id,
                    "order_id": submitted.order_id,
                    "venue": submitted.venue,
                    "market": submitted.market,
                    "side": submitted.side.value,
                    "order_type": submitted.order_type.value,
                    "quantity": str(submitted.quantity),
                    "limit_price": (
                        str(submitted.limit_price)
                        if submitted.limit_price is not None
                        else None
                    ),
                    "state": submitted.state.value,
                    "venue_order_id": submitted.venue_order_id,
                    "risk_decision_id": submitted.risk_decision_id,
                },
                indent=2,
            )
        )
    elif arguments.command == "strategy-list":
        store = (
            local_store()
            if arguments.data_dir is None
            else AuditStore(arguments.data_dir / "audit.sqlite")
        )
        try:
            store.initialize()
            stage = PromotionStage(arguments.stage) if arguments.stage else None
            candidates = store.list_strategy_candidates(stage=stage)
        except (sqlite3.Error, ValueError) as error:
            parser.exit(1, f"{error}\n")
        print(json.dumps([c.model_dump(mode="json") for c in candidates], indent=2))
    elif arguments.command == "strategy-show":
        store = (
            local_store()
            if arguments.data_dir is None
            else AuditStore(arguments.data_dir / "audit.sqlite")
        )
        try:
            store.initialize()
            candidate = store.get_strategy_candidate(arguments.candidate_id)
        except (sqlite3.Error, ValueError) as error:
            parser.exit(1, f"{error}\n")
        if candidate is None:
            parser.exit(1, f"Strategy candidate '{arguments.candidate_id}' not found\n")
        data = candidate.model_dump(mode="json")
        shadow = store.latest_shadow_run(candidate.candidate_id)
        if shadow is not None:
            data["latest_shadow_run_id"] = shadow[0]
        data["has_canary_approval"] = store.has_spot_canary_approval(
            candidate.candidate_id, datetime.now(UTC)
        )
        print(json.dumps(data, indent=2))
    elif arguments.command == "strategy-promote":
        store = (
            local_store()
            if arguments.data_dir is None
            else AuditStore(arguments.data_dir / "audit.sqlite")
        )
        try:
            store.initialize()
            stage = PromotionStage(arguments.stage) if arguments.stage else None
            updated, verdict = promote_strategy_candidate(
                store, arguments.candidate_id, stage
            )
        except CandidateNotFound as error:
            parser.exit(1, f"{error}\n")
        except PromotionRejected as error:
            parser.exit(1, f"{error}\n")
        except (sqlite3.Error, ValueError) as error:
            parser.exit(1, f"{error}\n")
        print(
            f"Successfully promoted candidate '{updated.candidate_id}' "
            f"to {updated.stage.value}."
        )
        print(
            json.dumps(
                {
                    "candidate": updated.model_dump(mode="json"),
                    "gate_result": {
                        "from_stage": verdict.from_stage.value,
                        "to_stage": verdict.to_stage.value,
                        "passed": verdict.passed,
                        "reasons": verdict.reasons,
                        "evaluated_at": verdict.evaluated_at.isoformat(),
                    },
                },
                indent=2,
            )
        )
    elif arguments.command == "strategy-shadow-run":
        store = (
            local_store()
            if arguments.data_dir is None
            else AuditStore(arguments.data_dir / "audit.sqlite")
        )
        try:
            store.initialize()
            run_id, shadow_result = execute_shadow_run(store, arguments.candidate_id)
        except CandidateNotFound as error:
            parser.exit(1, f"{error}\n")
        except (PaperRejected, PromotionRejected) as error:
            parser.exit(1, f"{error}\n")
        except (sqlite3.Error, ValueError) as error:
            parser.exit(1, f"{error}\n")
        print(
            json.dumps(
                {
                    "candidate_id": arguments.candidate_id,
                    "run_id": run_id,
                    "dataset_closed_at": shadow_result.dataset_closed_at.isoformat(),
                    "net_return": str(shadow_result.net_return),
                    "max_drawdown": str(shadow_result.max_drawdown),
                    "fills_count": len(shadow_result.fills),
                },
                indent=2,
            )
        )
    elif arguments.command == "strategy-shadow-history":
        store = (
            local_store()
            if arguments.data_dir is None
            else AuditStore(arguments.data_dir / "audit.sqlite")
        )
        try:
            store.initialize()
            runs = list_shadow_runs_for_candidate(
                store, arguments.candidate_id, limit=arguments.limit
            )
        except (sqlite3.Error, ValueError) as error:
            parser.exit(1, f"{error}\n")
        print(
            json.dumps(
                [
                    {
                        "run_id": run_id,
                        "evaluated_until": evaluated_until.isoformat(),
                        "net_return": str(report.net_return),
                        "max_drawdown": str(report.max_drawdown),
                        "fills_count": len(report.fills),
                        "dataset_closed_at": report.dataset_closed_at.isoformat(),
                    }
                    for run_id, evaluated_until, report in runs
                ],
                indent=2,
            )
        )
    elif arguments.command == "strategy-shadow-watch":
        store = (
            local_store()
            if arguments.data_dir is None
            else AuditStore(arguments.data_dir / "audit.sqlite")
        )
        if not 60 <= arguments.every_seconds <= 86400:
            parser.exit(
                1, "Observation interval must be between 60 and 86400 seconds\n"
            )
        try:
            asyncio.run(
                watch_shadow(
                    store,
                    arguments.candidate_id,
                    every_seconds=arguments.every_seconds,
                )
            )
        except KeyboardInterrupt:
            return
        except (sqlite3.Error, ValueError) as error:
            parser.exit(1, f"{error}\n")
    elif arguments.command == "kraken-sync-fills":
        path = (
            local_store().path
            if arguments.data_dir is None
            else arguments.data_dir / "audit.sqlite"
        )
        if not path.is_file():
            parser.exit(1, "Local Kraken order ledger was not found\n")
        try:
            count = asyncio.run(
                sync_kraken_fills(
                    arguments.credentials_file,
                    AuditStore(path),
                    arguments.client_order_id,
                )
            )
        except (KrakenExecutionError, sqlite3.Error, OSError, ValueError):
            parser.exit(1, "Kraken executions could not be verified and recorded\n")
        print(json.dumps({"recorded_fills": count}))
    elif arguments.command == "kraken-check-orders":
        path = (
            local_store().path
            if arguments.data_dir is None
            else arguments.data_dir / "audit.sqlite"
        )
        try:
            count = asyncio.run(
                check_kraken_orders(
                    arguments.credentials_file, AuditStore(path, read_only=True)
                )
            )
        except (KrakenExecutionError, sqlite3.Error, OSError, ValueError):
            parser.exit(
                1, "Kraken open orders could not be verified against the local ledger\n"
            )
        print(json.dumps({"matched_open_orders": count}))
    elif arguments.command == "kraken-balances":
        fill_store = None
        if arguments.verify_local_fills:
            path = (
                local_store().path
                if arguments.data_dir is None
                else arguments.data_dir / "audit.sqlite"
            )
            fill_store = AuditStore(path, read_only=True)
        try:
            cash_snapshot = asyncio.run(
                read_kraken_balances(
                    arguments.credentials_file,
                    verify_venue_ledger=arguments.verify_venue_ledger,
                    fill_store=fill_store,
                )
            )
        except (KrakenExecutionError, sqlite3.Error):
            parser.exit(1, "Kraken BTC/USD cash balances could not be verified\n")
        except (OSError, ValueError) as error:
            parser.exit(1, f"{error}\n")
        balances = {
            asset: {
                "total": str(balance.total),
                "held": str(balance.held),
                "available": str(balance.available),
            }
            for asset, balance in (
                ("BTC", cash_snapshot.btc),
                ("USD", cash_snapshot.usd),
            )
        }
        print(
            json.dumps(
                {
                    "observed_at": cash_snapshot.observed_at.isoformat(),
                    "balances": balances,
                }
            )
        )
    elif arguments.command == "kraken-validate":
        try:
            validation = asyncio.run(
                validate_kraken_order(
                    arguments.credentials_file,
                    SpotSide(arguments.side),
                    Decimal(arguments.quantity),
                    Decimal(arguments.limit_price),
                )
            )
        except InvalidOperation:
            parser.exit(1, "Quantity and limit price must be decimals\n")
        except KrakenExecutionError:
            parser.exit(1, "Kraken did not confirm validation-only\n")
        except (OSError, ValueError) as error:
            parser.exit(1, f"{error}\n")
        print(TypeAdapter(KrakenOrderValidation).dump_json(validation).decode("utf-8"))
    elif arguments.command in {"research-brief", "research-watch"}:
        run = partial(
            market_research,
            arguments.interval,
            arguments.llama_port,
            arguments.model_alias,
            arguments.token_file,
            arguments.model_manifest,
            use_tools=arguments.research_tools,
        )
        try:
            if arguments.command == "research-watch":
                if not 60 <= arguments.every_seconds <= 86400:
                    raise ValueError(
                        "Research period must be between 60 and 86400 seconds"
                    )
                asyncio.run(
                    watch_research(
                        local_store(),
                        lambda failures: run(
                            schedule=(arguments.every_seconds, failures)
                        ),
                    )
                )
            else:
                store = local_store()
                store.initialize()
                with store.research_worker_lock():
                    report = asyncio.run(run())
                print(TypeAdapter(ResearchReport).dump_json(report).decode("utf-8"))
        except KeyboardInterrupt:
            return
        except (OSError, sqlite3.Error, ValueError) as error:
            parser.exit(1, f"{error}\n")
    elif arguments.command == "research-history":
        store = local_store()
        try:
            store.initialize()
            history = store.research_history(arguments.limit)
        except (sqlite3.Error, ValueError) as error:
            parser.exit(1, f"{error}\n")
        print(TypeAdapter(ResearchHistory).dump_json(history).decode("utf-8"))
    elif arguments.command in {"eth-balance", "sol-balance", *UTXO_NETWORKS}:
        try:
            snapshot: WalletSnapshot
            if arguments.command == "eth-balance":
                snapshot = asyncio.run(
                    ethereum_balance(
                        arguments.address, arguments.port, arguments.network
                    )
                )
            elif arguments.command == "sol-balance":
                snapshot = asyncio.run(
                    solana_balance(arguments.address, arguments.port, arguments.network)
                )
            else:
                network = UTXO_NETWORK_PROFILES[arguments.command][arguments.network]
                snapshot = asyncio.run(
                    utxo_balance(
                        arguments.address,
                        network.port if arguments.port is None else arguments.port,
                        arguments.cookie_file,
                        network,
                    )
                )
            if arguments.save:
                store = local_store()
                if arguments.network in {"sepolia", "devnet", "regtest", "signet"}:
                    profile = arguments.network
                    if arguments.command in {"ltc-balance", "dgb-balance"}:
                        profile = f"{network.name.lower()}-{profile}"
                    store = AuditStore(store.path.with_name(f"wallet-{profile}.sqlite"))
                store.initialize()
                store.save_wallet_snapshot(snapshot)
        except sqlite3.Error:
            parser.exit(1, "Wallet snapshot storage unavailable\n")
        except (OSError, WalletUnavailable, ValueError) as error:
            parser.exit(1, f"{error}\n")
        print(WALLET_SNAPSHOT.dump_json(snapshot).decode("utf-8"))
    elif arguments.command == "rehearsal-binance":
        try:
            written = asyncio.run(rehearse_binance(arguments.market, arguments.output))
        except (OSError, ValueError) as error:
            parser.exit(1, f"{error}\n")
        print(f"Rehearsal passed; evidence written to {written}")
    elif arguments.command == "kraken-validate-probe":
        if not arguments.confirm_validate_only:
            parser.exit(2, "Pass --confirm-validate-only to run the probe\n")
        try:
            probe = asyncio.run(probe_kraken_validate())
        except (OSError, ValueError) as error:
            parser.exit(1, f"{error}\n")
        print(json.dumps(probe, sort_keys=True))
    elif arguments.command == "tx-status":
        try:
            observation = asyncio.run(
                transaction_status(
                    arguments.chain, arguments.identifier, arguments.port
                )
            )
        except (WalletUnavailable, ValueError) as error:
            parser.exit(1, f"{error}\n")
        print(
            TypeAdapter(TransactionObservation).dump_json(observation).decode("utf-8")
        )
    else:
        print(Status().model_dump_json())


if __name__ == "__main__":
    main()
