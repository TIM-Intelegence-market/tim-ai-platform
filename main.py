from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import logging
import math
import os
import time
import signal
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from time import monotonic
from pathlib import Path

from config.settings import settings
from src.data_ingestion.aggregator import CandleAggregator
from src.data_ingestion.aggregator import bucket_start, startup_replay_start
from src.data_ingestion.binance_ws import BinanceTradeStream
from src.data_ingestion.catchup import CatchUpCoordinator, PublicBinanceAggTradeClient
from src.data_ingestion.durable import (
    TRANSIENT_RECOVERY_COOLDOWN,
    TRANSIENT_RECOVERY_MAX_REPLAYS,
    DurableIngestionStore,
    DurableOutboxWorker,
    OutboxItem,
    is_transient_quarantine,
    recovery_replays,
)
from src.data_ingestion.ingress import DurableIngress
from src.data_ingestion.latency import LatencyLog
from src.data_ingestion.recovery import PersistedTradeReplayService
from src.data_ingestion.rust_receiver import RustReceiver
from src.dashboard.app import DashboardServer, DashboardState
from src.dashboard.constants import CHART_CANDLE_LIMIT
from src.database.connection import Database
from src.database.repository import MarketRepository
from src.llm.ollama_client import OllamaClient
from src.llm.prompts import observation_prompt
from src.memory.market_memory import MarketMemory
from src.models.market_data import Candle, Observation, Trade
from src.observation.engine import ObservationEngine
from src.orderflow.metrics import OrderflowMetricsService
from src.orderflow.observations import OrderflowObservationEngine, OrderflowResearchCaseEngine
from src.orderflow.validation import OrderflowValidationEngine
from src.data_ingestion.derived_candles import DERIVE_INTERVAL_SECONDS, DERIVED_TIMEFRAMES, derive_candles, derive_from, source_timeframe
from src.orderflow.validation_long import CANDLE_TIMEFRAME as LONG_CANDLE_TIMEFRAME, LONG_HORIZONS, OrderflowLongValidationEngine
from src.operational.logging import StructuredLog
from src.operational.stack_sampler import start_from_env as start_stack_sampler
from src.operational.live_evidence import atomic_write_json, check_listener, compute_rolling_liveness
from src.research.case_builder import ACTIVE_STATUSES, is_builder_case, refresh_case
from src.research.case_engine import ResearchCaseEngine
from src.research.trigger import ResearchTrigger

log = logging.getLogger("tim")
# Ingestion telemetry cadence: one metrics query per interval at most. A sample
# older than FRESH (including its own query time) is always labelled stale.
HEALTH_SNAPSHOT_INTERVAL_SECONDS = 5.0
LIVE_EVIDENCE_INTERVAL_SECONDS = 60.0
PLAN_JOURNAL_INTERVAL_SECONDS = 60  # paper journal of the Setup-Pfad plans
FOOTPRINT_INTERVAL_SECONDS = 120  # chart footprint / volume profile from aggregated aggTrades
ORDERFLOW_LIVE_INTERVAL_SECONDS = 10  # live orderflow state (src/orderflow/live_state.py) from new spot aggTrades
MAX_LIVE_BUNDLE = 500
LAST_WRITE_SECONDS = 60.0  # what TIM's own stream still writes after its end, before the Rust receiver may begin


def live_bundle_size(value: str | None) -> int:
    """0 (not set): storage as before bundling. 1: same storage with the latency log. Up to 500: bundles."""
    return min(MAX_LIVE_BUNDLE, max(0, int(value or 0)))


def orderflow_interval(value: str | None) -> float:
    """Seconds between two live orderflow states: 10 as before when not set or not a number, never under 0.5 s."""
    try:
        seconds = float(value or ORDERFLOW_LIVE_INTERVAL_SECONDS)
    except ValueError:
        return float(ORDERFLOW_LIVE_INTERVAL_SECONDS)
    return max(0.5, seconds) if math.isfinite(seconds) else float(ORDERFLOW_LIVE_INTERVAL_SECONDS)

VALIDATION_PROOF_MARGIN = timedelta(minutes=2)  # trades loaded past the 30-min validation target to prove the sequence reached it
HERMES_NOTES_INTERVAL_SECONDS = 60  # plan second opinion and daily report (comment only)
GAMMA_ZONES_CATCHUP_SECONDS = 5  # pause between small reading steps while the archive of the day is read in
GAMMA_ZONES_INTERVAL_SECONDS = 60  # order book walls at gamma levels from our own recording (display and shadow log only)
GAMMA_INTERVAL_SECONDS = 300  # options gamma from Deribit's public book (display and analysis context only)
LIQUIDATION_INTERVAL_SECONDS = 300  # estimated liquidation heatmap from Binance futures open interest (display only)
HEALTH_SNAPSHOT_FRESH_SECONDS = 1.0


class TIMApplication:
    def __init__(self) -> None:
        self.database = Database(settings.database_url)
        self.repository = MarketRepository(self.database, reconcile_parents=settings.reconcile_parents)
        self.durable_store = DurableIngestionStore(self.database)
        self.catchup = CatchUpCoordinator(self.durable_store, PublicBinanceAggTradeClient())
        self.durable_ingress = DurableIngress(
            self.durable_store, catchup=self.catchup,
            defer_incomplete_gaps=settings.gap_background_fill,
            inline_budget_seconds=float(settings.gap_inline_seconds),
        )
        self.gap_filler = None
        if settings.gap_background_fill:
            from src.data_ingestion.gap_filler import GapFiller, deferred_candle_rebuilder

            # Own REST client and bounded pages: behind the live cursor, one transaction per page (issue #82).
            self.gap_filler = GapFiller(
                self.durable_store,
                CatchUpCoordinator(self.durable_store, PublicBinanceAggTradeClient(minimum_interval=0.2),
                                   max_pages=200, batch_below_cursor=True),
                settings.symbol,
                candle_rebuilder=deferred_candle_rebuilder(self.database, settings.symbol.upper(), reconcile_parents=settings.reconcile_parents),
                on_status=self._gap_filler_status,
            )
        self.aggregator = CandleAggregator(settings.timeframes)
        self.observations = ObservationEngine()
        self.memory = MarketMemory()
        self.cases = ResearchCaseEngine()
        self.research_trigger = ResearchTrigger()
        self.orderflow_metrics = OrderflowMetricsService(self.repository)
        self.orderflow_observations = OrderflowObservationEngine()
        self.orderflow_cases = OrderflowResearchCaseEngine()
        self.orderflow_validation = OrderflowValidationEngine()
        self.orderflow_validation_long = OrderflowLongValidationEngine()
        self.ollama = OllamaClient(settings.ollama_url, settings.ollama_model)
        self.dashboard_state = DashboardState()
        self.dashboard_state.system_health.update({
            "queue_depth": 0,
            "queue_model": "POSTGRES_DURABLE_OUTBOX_V1",
            "ollama_enabled": settings.enable_ollama,
            "ollama_availability": "PENDING" if settings.enable_ollama else "DISABLED_BY_POLICY",
        })
        self.dashboard = DashboardServer(self.dashboard_state, settings.dashboard_host, settings.dashboard_port)
        self.public_dashboard = None
        if settings.public_dashboard_enabled:
            from src.dashboard.public_server import PublicDashboardServer

            # Loopback only; a tunnel on this machine publishes it (ops/macos/PUBLIC_DASHBOARD.md).
            self.public_dashboard = PublicDashboardServer(self.dashboard_state, "127.0.0.1", settings.public_dashboard_port)
        self.history: dict[str, list[Candle]] = {timeframe: [] for timeframe in settings.timeframes}
        self.queue_log = StructuredLog(Path("data/operational/queue.jsonl"))
        self.worker_stop = asyncio.Event()
        # Ingestion telemetry is sampled at most once per interval; worker
        # decisions never depend on it (see _refresh_ingestion_health).
        self._ingestion_health_lock = asyncio.Lock()
        self._ingestion_health_snapshot: dict | None = None
        self._ingestion_health_sample_started = 0.0
        self._ingestion_health_observed_at: str | None = None
        self.enrichment_worker = DurableOutboxWorker(
            self.durable_store,
            "CANDLE_V1",
            self.process_persisted_trade,
            # Contiguous strict-order prefix per claim (see claim_strict_prefix);
            # processing, retries and quarantine stay strictly one item at a time.
            batch_size=settings.outbox_batch_size,
            # Hour-boundary enrichment has measured production runtimes up to
            # 169 seconds. Keep the lease above that verified maximum so a
            # healthy in-flight item cannot be reclaimed as an expired lease.
            lease_seconds=300,
            strict_order=True,
        )
        # not set: the stream and the storage run exactly as before. 1: same storage, with the latency log.
        # 2..500: bundles; the cap bounds how long one bundle holds the queue lock.
        self.live_bundle_size = live_bundle_size(os.environ.get("TIM_LIVE_BUNDLE_SIZE"))
        self.ingest_latency = LatencyLog()
        self.stream = BinanceTradeStream(
            settings.binance_ws_url,
            settings.symbol,
            self.ingest_trade,
            # TIM_LIVE_BUNDLE_SIZE > 1: trades waiting in the buffer are stored together. Unset: one by one as before,
            # through the same handler, so the latency log measures both ways alike.
            bundle_handler=self.ingest_trades if self.live_bundle_size else None,
            bundle_size=max(1, self.live_bundle_size),
            stream_event_handler=self.durable_ingress.on_stream_event,
            recovery_handler=self.durable_ingress.recover_before_resume,
            recovery_on_connect=True,
        )
        # TIM_TRADE_RECEIVER: the built tim-receiver file (tools/rust/receiver). Set, that program stores the live trades,
        # started and watched by rust_receiver.py, and self.stream takes over while it has given up. Not set: as before.
        self.rust_receiver = None
        if os.environ.get("TIM_TRADE_RECEIVER"):
            if self.gap_filler is None:
                log.warning("TIM_TRADE_RECEIVER ignored: the program leaves gaps to the background gap filler, which is off")
            else:
                self.rust_receiver = RustReceiver(
                    os.environ["TIM_TRADE_RECEIVER"], settings.symbol, settings.database_name, settings.database_url,
                    self.durable_store, self._publish_cursor, self.ingest_latency.write,
                )

    def _gap_filler_status(self, status: dict) -> None:
        with self.dashboard_state.lock:
            self.dashboard_state.system_health["gap_filler"] = status

    async def ingest_trades(self, trades: list[Trade], received: list[tuple[float, float]], single: bool = False) -> bool:
        """Store one stream read. False: not a plain bundle and nothing stored; the stream then sends trade by trade."""
        single = single or self.live_bundle_size <= 1
        if single:  # one trade, one measurement: the same stamps as a bundle
            for trade, at in zip(trades, received):
                await self._ingest_measured([trade], [at], True)
            return True
        return await self._ingest_measured(trades, received, False)

    async def _ingest_measured(self, trades: list[Trade], received: list[tuple[float, float]], single: bool) -> bool:
        timing = {"start": time.monotonic()}
        result, raised = None, True
        try:
            if single:
                result = await self.durable_ingress(trades[0], timing)
            else:
                result = await self.durable_ingress.ingest_bundle(trades, timing)
            raised = False
        finally:
            if "committed" in timing:  # committed, also when the read after the commit failed
                if timing.get("duplicate"):
                    self.ingest_latency.duplicate(len(trades))  # was stored before: no new latency
                else:
                    self.ingest_latency.add([t.event_time.timestamp() for t in trades], received, timing, single_path=single)
            elif raised:
                self.ingest_latency.failed(len(trades))
        if result is None:
            return False  # not a plain bundle, nothing stored and nothing counted: the stream sends one by one
        self._publish_ingest(result)
        return True

    async def ingest_trade(self, trade: Trade) -> None:
        self._publish_ingest(await self.durable_ingress(trade))

    def _publish_ingest(self, result) -> None:
        with self.dashboard_state.lock:
            self.dashboard_state.system_health["queue_depth"] = result.queue_depth
            self.dashboard_state.system_health["queue_depth_measured_at"] = datetime.now(timezone.utc).isoformat()
            self.dashboard_state.system_health["cursor_trade_id"] = result.cursor.last_aggregate_trade_id
            self.dashboard_state.system_health["recovery_state"] = result.cursor.recovery_state
            # The durable cursor is updated before the asynchronous enrichment
            # worker.  It is therefore the authoritative liveness signal for
            # the market-data stream; completed candles can legitimately lag
            # while the outbox is being processed.
            self.dashboard_state.system_health["last_raw_persisted_at"] = (
                result.cursor.last_persisted_at.isoformat()
                if result.cursor.last_persisted_at else None
            )
            self._publish_trade_time(result.cursor)

    def _publish_trade_time(self, cursor) -> None:
        """When the newest stored trade happened at the exchange: a late trade is stored now and still old."""
        traded = getattr(cursor, "last_trade_time", None)
        self.dashboard_state.system_health["last_trade_at"] = traded.isoformat() if traded else None

    def _publish_cursor(self, cursor) -> None:
        """What _publish_ingest tells about the cursor, read from the database while the Rust receiver stores the trades.
        The queue depth comes from the health sample of the worker loop."""
        with self.dashboard_state.lock:
            self.dashboard_state.system_health["cursor_trade_id"] = cursor.last_aggregate_trade_id
            self.dashboard_state.system_health["recovery_state"] = cursor.recovery_state
            self.dashboard_state.system_health["last_raw_persisted_at"] = (
                cursor.last_persisted_at.isoformat() if cursor.last_persisted_at else None
            )
            self._publish_trade_time(cursor)

    async def _receive_trades(self) -> None:
        """The live trades until TIM stops: through the Rust receiver where it is switched on, through self.stream
        where it is not, and from the moment the Rust receiver has given up until the trades have been calm for a while.
        One writer at a time: each is over before the other begins."""
        while self.rust_receiver is not None:
            with self.dashboard_state.lock:
                self.dashboard_state.system_health["trade_receiver"] = "rust"
            reason = await self.rust_receiver.run()
            if reason is None:
                return  # stop requested
            with self.dashboard_state.lock:
                self.dashboard_state.system_health["trade_receiver"] = f"python ({reason})"
            while not (back := await TIMApplication._receive_until_calm(self)):
                if back is None:
                    return
            log.info("Trades calm again: the Rust trade receiver takes over from TIM's own stream")
        await self.stream.run()

    async def _receive_until_calm(self) -> bool | None:
        """self.stream, until the Rust receiver may have the trades again: True, and the stream is over. False: it is not
        over for certain, so it has to go on. None: TIM stops."""
        stream = asyncio.create_task(self.stream.run(), name="tim-trade-stream")
        calm = asyncio.create_task(self.rust_receiver.wait_until_calm(), name="tim-rust-receiver-return")
        try:
            await asyncio.wait({stream, calm}, return_when=asyncio.FIRST_COMPLETED)
            back = calm.done() and calm.exception() is None and calm.result()
            if calm.done() and calm.exception() is not None:
                log.error("Rust trade receiver: no way back until the next restart", exc_info=calm.exception())
            if back:
                self.stream.stop()
            await stream  # to its end: after stop(), or with its own error as before
            # A last write can outlive its cancellation. Nobody receives meanwhile, so this has a bound.
            until = time.monotonic() + LAST_WRITE_SECONDS
            while back and self.stream.finishing() and time.monotonic() < until and not self.worker_stop.is_set():
                await asyncio.sleep(0.1)
        finally:
            calm.cancel()
            stream.cancel()
            await asyncio.gather(stream, calm, return_exceptions=True)
            self.ingest_latency.flush()  # the minute Python has begun; the program writes its own lines
        if not back or self.worker_stop.is_set():
            return None
        over = not self.stream.finishing()
        if not over:
            log.warning("A last write of TIM's own stream does not end; it goes on instead of the Rust trade receiver")
        self.stream.reopen()
        return over

    async def on_trade(self, trade: Trade) -> None:
        """Compatibility alias: live ingress is persistence-only."""
        await self.ingest_trade(trade)

    async def process_persisted_trade(self, item: OutboxItem, trade: Trade) -> dict:
        """Run enrichment outside the WebSocket reader for one durable raw event."""
        try:
            completed = await self._enrich_trade(trade)
        except asyncio.CancelledError:
            await asyncio.shield(self.restore_persisted_state(reset=True))
            raise
        except ValueError as error:
            if str(error) not in {
                "Out-of-order trade rejected",
                "Trade belongs to an already closed candle",
            }:
                await self.restore_persisted_state(reset=True)
                raise
            completed = await self._replay_persisted_trade(item, trade)
        except Exception:
            await self.restore_persisted_state(reset=True)
            raise
        return {
            "mode": "OBSERVE",
            "idempotency_key": item.idempotency_key,
            "aggregate_trade_id": trade.trade_id,
            "completed_candles": completed,
            "trading_actions": 0,
        }

    async def _replay_persisted_trade(self, item: OutboxItem, trade: Trade) -> list[dict]:
        """Repair candle state from persisted chronological input, isolated from live state."""
        return await PersistedTradeReplayService(self.durable_store, self.repository).replay(item, trade)

    async def _enrich_trade(self, trade: Trade) -> list[dict]:
        candidate_aggregator = copy.deepcopy(self.aggregator)
        completed_summary: list[dict] = []
        close_candle = getattr(self.repository, "close_candle", None) or self.repository.upsert_candle
        for candle in candidate_aggregator.add_trade(trade):
            saved = await close_candle(candle)
            if isinstance(saved, Candle):
                candle = saved
            if candle.timeframe=="1m":
                await self.process_orderflow_window(candle.open_time,candle.close_time)
                await self.validate_pending_orderflow(candle.close_time)
            history = self.history[candle.timeframe]
            if isinstance(saved, Candle) and getattr(self.repository, "reconcile_parents", False) is True:
                fresh = await self.repository.closed_history_through(candle)
                if not fresh or fresh[-1].open_time != candle.open_time:
                    raise RuntimeError("closed candle missing from observation history")
                history[:] = fresh
                candle = fresh[-1]
            history[:] = [
                existing for existing in history
                if not (existing.symbol == candle.symbol and existing.open_time == candle.open_time)
            ]
            history.append(candle)
            history.sort(key=lambda existing: existing.open_time)
            del history[:-500]
            with self.dashboard_state.lock:
                self.dashboard_state.recent_candles[:] = [
                    existing for existing in self.dashboard_state.recent_candles
                    if not (
                        existing.get("symbol") == candle.symbol
                        and existing.get("timeframe") == candle.timeframe
                        and existing.get("open_time") == candle.open_time.isoformat()
                    )
                ]
                self.dashboard_state.recent_candles.append({"symbol":candle.symbol,"timeframe":candle.timeframe,"open_time":candle.open_time.isoformat(),"close_time":candle.close_time.isoformat(),"open":candle.open,"high":candle.high,"low":candle.low,"close":candle.close,"volume":candle.volume,"trade_count":candle.trade_count,"provenance":"PUBLIC_MARKET_DATA"})
                del self.dashboard_state.recent_candles[:-50]
                self.dashboard_state.record_chart_candle(self.dashboard_state.recent_candles[-1])
            observations = self.observations.evaluate(history)
            for observation in observations:
                case = self.cases.ingest(observation)
                await self._save_observation_tolerant(observation,case)
                self.memory.remember(observation)
                triggered = await self.research_trigger.handle(observation)
                if triggered is not None:
                    case.documentation = f"Research container only; trigger={triggered.pattern}; module={triggered.module}; artifact={triggered.artifact_id}; no setup, signal, or prediction."
                    await self.repository.upsert_research_case(case)
                with self.dashboard_state.lock:
                    self.dashboard_state.active_observations.append(observation.to_dict())
                    del self.dashboard_state.active_observations[:-1000]
                    self.dashboard_state.research_cases = [item.to_dict() for item in self.cases.cases.values()]
                    self.dashboard_state.memory_status = {"observations": self.memory.size, "method": "deterministic_jaccard"}
                log.info("%s", observation.to_dict())
                if triggered is not None:log.info("Research trigger: %s", asdict(triggered))
                await self.explain(observation)
            await self._refresh_research_cases(candle)
            completed_summary.append(
                {
                    "symbol": candle.symbol,
                    "timeframe": candle.timeframe,
                    "open_time": candle.open_time.isoformat(),
                    "close_time": candle.close_time.isoformat(),
                }
            )
        self.aggregator = candidate_aggregator
        return completed_summary

    async def _refresh_research_cases(self, candle: Candle) -> None:
        """Re-derive active observation cases of this timeframe at the candle close (data time, never wall clock)."""
        active = [case for case in self.cases.cases.values() if is_builder_case(case) and case.symbol == candle.symbol and case.timeframe == candle.timeframe and case.status in ACTIVE_STATUSES]
        if not active:
            return
        gaps = await self.repository.research_case_gaps(candle.symbol) if hasattr(self.repository, "research_case_gaps") else []
        bars = [{"close_time": item.close_time, "close": item.close} for item in self.history[candle.timeframe]]
        changed = [case for case in active if refresh_case(case, candle.close_time, gaps=gaps, candles=bars)]
        for case in changed:
            await self.repository.upsert_research_case(case)
        if changed:
            with self.dashboard_state.lock:
                self.dashboard_state.research_cases = [item.to_dict() for item in self.cases.cases.values()]

    async def process_orderflow_window(self,start:datetime,end:datetime)->None:
        metrics=await self.orderflow_metrics.calculate_series(settings.symbol,start-(end-start),end,int((end-start).total_seconds()))
        if len(metrics)!=2:return
        for observation in self.orderflow_observations.evaluate(metrics[0],metrics[1]):
            case=self.orderflow_cases.create(observation)
            if await self.repository.save_orderflow_observation_with_case(observation,case):
                self.cases.cases[case.case_id]=case
                with self.dashboard_state.lock:
                    self.dashboard_state.orderflow_observations.append(observation.to_dict())
                    del self.dashboard_state.orderflow_observations[:-500]
                    self.dashboard_state.research_cases=[item.to_dict() for item in self.cases.cases.values()]

    async def _save_observation_tolerant(self, observation: Observation, case) -> None:
        """Save once; on input-hash mismatch rebuild once from refreshed state.

        A concurrent historical write can land between observation build and
        the save-time re-read. Rebuild exactly once from refreshed history and
        save current truth instead. A second mismatch raises through the normal
        fail path (fail-closed preserved; attempts semantics unchanged because
        this all happens inside one claim).
        """
        try:
            await self.repository.save_observation_with_case(observation, case)
            return
        except ValueError as error:
            if "input_hash does not match persisted candle input" not in str(error):
                raise
        await self.restore_persisted_state(reset=False)
        for candidate in self.observations.evaluate(self.history[observation.timeframe]):
            await self.repository.save_observation_with_case(
                candidate, self.cases.ingest(candidate))

    async def validate_pending_orderflow(self,as_of:datetime)->None:
        for observation in await self.repository.pending_orderflow_observations(settings.symbol,as_of):
            observed_at=datetime.fromisoformat(observation["observed_at"]);target=observed_at+timedelta(minutes=30)
            # The validation needs one trade at or after the 30-minute target: it proves that the
            # ID sequence did not break before the target (validation.py cuts the sequence there).
            # At as_of == target no such trade can be stored yet, so the scan waits one candle.
            if as_of<=target:continue
            end=min(as_of,target+VALIDATION_PROOF_MARGIN)
            trades=await self.repository.agg_trades_for_validation(settings.symbol,observed_at,end)
            if as_of>end and not any(item.event_time>=target for item in trades):
                # Nothing stored shortly after the target (outage): fetch the first later trade once,
                # so the engine can prove the gap and close the validation instead of retrying for hours.
                later=await self.repository.agg_trades_for_validation(settings.symbol,end,as_of)
                proof=next((item for item in later if item.event_time>end),None)
                if proof is not None:trades=list(trades)+[proof]
            validation=self.orderflow_validation.validate(observation,trades,as_of)
            if validation is None:continue
            case_id="ofcase_"+hashlib.sha256(str(observation["observation_id"]).encode()).hexdigest()[:20]
            case=self.cases.cases.get(case_id)
            if validation.complete and case:self.orderflow_validation.apply_to_case(validation,case)
            await self.repository.save_orderflow_validation(validation,case if validation.complete else None)
            with self.dashboard_state.lock:
                self.dashboard_state.orderflow_validations=[item for item in self.dashboard_state.orderflow_validations if item.get("observation_id")!=validation.observation_id]+[validation.to_dict()]

        if hasattr(self.repository,"pending_orderflow_observations_long"):
            await self.validate_pending_orderflow_long(as_of)

    async def validate_pending_orderflow_long(self,as_of:datetime)->None:
        """1h / 4h / 24h outcomes from 1-minute candles; research record only, never blocks ingestion."""
        try:
            pending=await self.repository.pending_orderflow_observations_long(settings.symbol,as_of)
            for observation in pending:
                observed_at=datetime.fromisoformat(observation["observed_at"])
                end=min(as_of,observed_at+timedelta(minutes=LONG_HORIZONS[-1]))
                candles=await self.repository.candles_between(settings.symbol,LONG_CANDLE_TIMEFRAME,observed_at-timedelta(minutes=2),end)
                validation=self.orderflow_validation_long.validate(observation,candles,as_of)
                if validation is None:continue
                await self.repository.save_orderflow_validation_long(validation)
                with self.dashboard_state.lock:
                    self.dashboard_state.orderflow_validations_long=([item for item in self.dashboard_state.orderflow_validations_long if item.get("observation_id")!=validation.observation_id]+[validation.to_dict()])[-500:]
        except Exception as error:  # noqa: BLE001 - paper research record; the ingestion path must not fail on it
            log.warning("long-horizon validation skipped: %s",error)

    async def explain(self, observation: Observation) -> None:
        if not settings.enable_ollama:
            return
        try:
            explanation = await self.ollama.generate_json(observation_prompt(observation))
            log.info("Ollama explanation: %s", explanation)
        except Exception as exc:
            log.warning("Optional Ollama explanation unavailable: %s", exc)

    async def restore_persisted_state(self, *, reset: bool = False)->None:
        self._state_restored=False
        if reset:
            self.aggregator = CandleAggregator(settings.timeframes)
            self.observations = ObservationEngine()
            self.memory = MarketMemory()
            self.cases = ResearchCaseEngine()
            self.research_trigger = ResearchTrigger()
            self.history = {timeframe: [] for timeframe in settings.timeframes}
        for timeframe in settings.timeframes:
            self.history[timeframe]=await self.repository.recent_candles(settings.symbol,timeframe,500)
        recent_dashboard_candles=sorted((candle for candles in self.history.values() for candle in candles),key=lambda candle:candle.close_time)[-50:]
        historical=await self.repository.recent_observations(settings.symbol,1000)
        for observation in reversed(historical):self.memory.remember(observation)
        persisted_cases=await self.repository.recent_research_cases(settings.symbol,1000)
        persisted_orderflow=await self.repository.recent_orderflow_observations(settings.symbol,500) if hasattr(self.repository,"recent_orderflow_observations") else []
        persisted_validations=await self.repository.recent_orderflow_validations(settings.symbol,500) if hasattr(self.repository,"recent_orderflow_validations") else []
        persisted_validations_long=await self.repository.recent_orderflow_validations_long(settings.symbol,500) if hasattr(self.repository,"recent_orderflow_validations_long") else []
        # Rebuild from the oldest latest persisted candle, so a raw trade bucket
        # that was active when the prior process stopped is preserved, but never
        # from before the current bucket of the largest timeframe: closed candles
        # are written by the outbox worker, and an unbounded replay scanned tens
        # of millions of trades on every start (tim-core-01, 2026-11-01).
        latest_persisted=[candles[-1].open_time for candles in self.history.values() if candles]
        now=datetime.now(timezone.utc)
        reference=now
        # Not with reconcile_parents: it refuses a candle over minutes that still wait, and the start would fail.
        if hasattr(self,"durable_store") and hasattr(self.durable_store,"resume_time") and not getattr(self.repository,"reconcile_parents",False):
            # The candles that were open at the last finished trade still have to be closed, also when the clock has passed
            # their end (stop just before the hour, waiting work). One day bounds the read.
            resume=await self.durable_store.resume_time(settings.symbol,"CANDLE_V1")
            if resume is not None:
                reference=min(now,max(resume,now-timedelta(days=1)))
        recovery_start=startup_replay_start(latest_persisted,settings.timeframes,reference)
        if hasattr(self, "durable_store") and hasattr(self.durable_store, "processed_trades_since"):
            recovery_trades = await self.durable_store.processed_trades_since(settings.symbol, recovery_start)
        else:
            recovery_trades=await self.repository.agg_trades_since(settings.symbol,recovery_start) if hasattr(self.repository,"agg_trades_since") else []
        close_candle=getattr(self.repository,"close_candle",None) or getattr(self.repository,"upsert_candle",None)
        for trade in recovery_trades:
            for recovered in self.aggregator.add_trade(trade):
                if close_candle is not None:
                    await close_candle(recovered)
        self.cases.cases={case.case_id:case for case in persisted_cases}
        self.observations.restore_seen([str(item.observation_id) for item in historical])
        with self.dashboard_state.lock:
            self.dashboard_state.recent_candles=[{"symbol":candle.symbol,"timeframe":candle.timeframe,"open_time":candle.open_time.isoformat(),"close_time":candle.close_time.isoformat(),"open":candle.open,"high":candle.high,"low":candle.low,"close":candle.close,"volume":candle.volume,"trade_count":candle.trade_count,"provenance":"PUBLIC_MARKET_DATA"} for candle in recent_dashboard_candles]
            self.dashboard_state.chart_candles={timeframe:[{"symbol":candle.symbol,"timeframe":candle.timeframe,"open_time":candle.open_time.isoformat(),"close_time":candle.close_time.isoformat(),"open":candle.open,"high":candle.high,"low":candle.low,"close":candle.close,"volume":candle.volume,"trade_count":candle.trade_count,"provenance":"PUBLIC_MARKET_DATA"} for candle in candles[-CHART_CANDLE_LIMIT:]] for timeframe,candles in self.history.items()}
            self.dashboard_state.active_observations=[item.to_dict() for item in reversed(historical)]
            self.dashboard_state.research_cases=[item.to_dict() for item in persisted_cases]
            self.dashboard_state.orderflow_observations=list(reversed(persisted_orderflow))
            self.dashboard_state.orderflow_validations=list(reversed(persisted_validations))
            self.dashboard_state.orderflow_validations_long=list(reversed(persisted_validations_long))
            self.dashboard_state.memory_status={"observations":self.memory.size,"method":"deterministic_jaccard"}
            self.dashboard_state.market_status={"symbol":settings.symbol,"timeframes":settings.timeframes,"status":"COLLECTING_PUBLIC_DATA"}
            # Only the first restore runs before the stream connects. Later
            # restores (repair/replay after an enrichment error) must not
            # downgrade a running stream back to "starting" for good.
            if self.dashboard_state.system_health.get("stream")!="running":
                self.dashboard_state.system_health["stream"]="starting"
        self._state_restored=True
        if hasattr(self.repository,"save_orderflow_observation_with_case"):
            latest_complete=bucket_start(datetime.now(timezone.utc),"1m")
            await self.process_orderflow_window(latest_complete-timedelta(minutes=1),latest_complete)
            await self.validate_pending_orderflow(latest_complete)

    def _health_labels(self, now: float, *, cached: bool) -> dict:
        age = max(0.0, now - self._ingestion_health_sample_started)
        return {
            "health_snapshot_cached": cached,
            # A sample is current only when it was just taken and the query itself
            # was fast; anything else is labelled stale, never passed off as live.
            "health_snapshot_stale": cached or age > HEALTH_SNAPSHOT_FRESH_SECONDS,
            "health_snapshot_age_seconds": round(age, 3),
            "health_snapshot_observed_at": self._ingestion_health_observed_at,
            "health_snapshot_scope": "telemetry_only",
        }

    def _publish_health(self, snapshot: dict) -> None:
        with self.dashboard_state.lock:
            self.dashboard_state.system_health.update(
                {key: snapshot.get(key) for key in (
                    "queue_depth", "queue_high_water", "queue_oldest_age", "cursor_age", "recovery_state",
                    "duplicate_total", "out_of_order_total", "health_snapshot_cached", "health_snapshot_stale",
                    "health_snapshot_age_seconds", "health_snapshot_observed_at", "health_snapshot_scope",
                    "received_total", "raw_persisted_total", "rejected_total", "late_total",
                    "parse_error_total", "persistence_error_total", "source_to_store_latency",
                    "event_loop_lag", "worker_latency", "restart_total", "reconnect_total",
                    "receive_rate_per_second", "persist_rate_per_second", "rate_window_seconds",
                ) if key in snapshot}
            )
            if snapshot.get("queue_depth") is not None and snapshot.get("health_snapshot_observed_at"):
                self.dashboard_state.system_health["queue_depth_measured_at"] = snapshot["health_snapshot_observed_at"]

    async def _refresh_ingestion_health(self) -> dict:
        """Telemetry only: at most one metrics query per interval, never a worker dependency.

        Concurrent callers share one query (lock). A cached sample is returned as a
        copy labelled cached/stale with its age measured from the sample start, so the
        query duration counts towards the age. A failed refresh keeps the previous
        sample, marks it stale, re-raises, and the next call retries.
        """
        async with self._ingestion_health_lock:
            now = monotonic()
            if (
                self._ingestion_health_snapshot is not None
                and now - self._ingestion_health_sample_started < HEALTH_SNAPSHOT_INTERVAL_SECONDS
            ):
                labels = self._health_labels(now, cached=True)
                # Only the labels: ingest_trade publishes live queue_depth and
                # recovery_state, which an older cached sample must not overwrite.
                self._publish_health(labels)
                return {**self._ingestion_health_snapshot, **labels}
            started = now
            try:
                metrics = await self.durable_store.metrics_snapshot(settings.symbol)
            except Exception:
                with self.dashboard_state.lock:
                    self.dashboard_state.system_health.update(
                        {
                            "health_snapshot_stale": True,
                            "health_snapshot_age_seconds": round(max(0.0, monotonic() - self._ingestion_health_sample_started), 3)
                            if self._ingestion_health_snapshot is not None else None,
                        }
                    )
                raise
            metrics = {**metrics, **self._throughput(metrics, started)}
            self._ingestion_health_sample_started = started
            self._ingestion_health_observed_at = datetime.now(timezone.utc).isoformat()
            self._ingestion_health_snapshot = dict(metrics)
            snapshot = {**metrics, **self._health_labels(monotonic(), cached=False)}
            self._publish_health(snapshot)
            return snapshot

    def _throughput(self, metrics: dict, started: float) -> dict:
        """Receive and persist rates from two consecutive counter samples.

        The counters are lifetime totals in ingestion_metrics; a rate needs the
        previous sample. The first sample after a start, or a counter that went
        backwards, yields no rate instead of a guessed one.
        """
        previous = self._ingestion_health_snapshot
        elapsed = started - self._ingestion_health_sample_started
        if previous is None or elapsed <= 0:
            return {}
        rates: dict = {"rate_window_seconds": round(elapsed, 3)}
        for total, rate in (("received_total", "receive_rate_per_second"), ("raw_persisted_total", "persist_rate_per_second")):
            now_value, before = metrics.get(total), previous.get(total)
            if isinstance(now_value, (int, float)) and isinstance(before, (int, float)) and now_value >= before:
                rates[rate] = round((now_value - before) / elapsed, 3)
        return rates

    def _last_health_for_evidence(self) -> dict:
        """Previous sample (or none) for log evidence without querying the database."""
        if self._ingestion_health_snapshot is None:
            return {
                "queue_depth": None, "queue_oldest_age": None, "recovery_state": None,
                "health_snapshot_cached": True, "health_snapshot_stale": True, "health_snapshot_age_seconds": None,
                "health_snapshot_observed_at": None, "health_snapshot_scope": "telemetry_only",
            }
        return {**self._ingestion_health_snapshot, **self._health_labels(monotonic(), cached=True)}

    async def run_worker_once(self) -> dict:
        if not getattr(self, "_state_restored", True):
            # The last restore failed before the candle state was complete: finish it first, or the open candles are lost.
            # Before any work is claimed, so the failure is not charged to a trade.
            await self.restore_persisted_state(reset=True)
        return await self.enrichment_worker.run_once()

    async def _worker_loop(self) -> None:
        loop = asyncio.get_running_loop()
        next_probe = loop.time()
        while not self.worker_stop.is_set():
            try:
                result = await self.run_worker_once()
                terminal_blocked = result.get("status") == "TERMINAL_BLOCKED"
                if terminal_blocked:
                    with self.dashboard_state.lock:
                        self.dashboard_state.system_health["worker"] = "TERMINAL_BLOCKED"
                        self.dashboard_state.system_health["terminal_blocker"] = result["terminal_blocker"]
                    # The blocker is authoritative evidence on its own; logging it must
                    # not wait for (or fail with) a telemetry query.
                    metrics = self._last_health_for_evidence()
                else:
                    try:
                        metrics = await self._refresh_ingestion_health()
                    except Exception as error:
                        # Telemetry never stops the worker, but a failing sample must stay visible.
                        self.queue_log.write(
                            "INGESTION_HEALTH_UNAVAILABLE",
                            severity="WARNING",
                            mode="OBSERVE",
                            trading_actions=0,
                            error_type=type(error).__name__,
                            rate_limit_seconds=60.0,
                            rate_limit_key=f"INGESTION_HEALTH_UNAVAILABLE:{type(error).__name__}",
                        )
                        metrics = self._last_health_for_evidence()
                self.queue_log.write(
                    "OUTBOX_WORKER_CYCLE",
                    mode="OBSERVE",
                    trading_actions=0,
                    worker="CANDLE_V1",
                    result=result,
                    queue_depth=metrics.get("queue_depth"),
                    queue_oldest_age=metrics.get("queue_oldest_age"),
                    recovery_state=metrics.get("recovery_state"),
                    health_snapshot_cached=metrics.get("health_snapshot_cached"),
                    health_snapshot_stale=metrics.get("health_snapshot_stale"),
                    health_snapshot_age_seconds=metrics.get("health_snapshot_age_seconds"),
                    health_snapshot_observed_at=metrics.get("health_snapshot_observed_at"),
                    health_snapshot_scope=metrics.get("health_snapshot_scope"),
                    severity="ERROR" if terminal_blocked else "INFO",
                    rate_limit_seconds=60.0 if not result["claimed"] else 0.0,
                    rate_limit_key=(
                        f"TERMINAL_BLOCKED:{result['terminal_blocker']['outbox_id']}"
                        if terminal_blocked else "OUTBOX_WORKER_IDLE"
                    ) if not result["claimed"] else None,
                )
                if terminal_blocked:
                    await self._recover_transient_blocker(result["terminal_blocker"])
                if result["claimed"]:
                    continue
            except asyncio.CancelledError:
                raise
            except Exception as error:
                with self.dashboard_state.lock:
                    self.dashboard_state.system_health["worker"] = "DEGRADED"
                    self.dashboard_state.system_health["worker_error_type"] = type(error).__name__
                self.queue_log.write(
                    "OUTBOX_WORKER_UNAVAILABLE",
                    severity="ERROR",
                    mode="OBSERVE",
                    trading_actions=0,
                    error_type=type(error).__name__,
                    rate_limit_seconds=30.0,
                    rate_limit_key=f"OUTBOX_WORKER_UNAVAILABLE:{type(error).__name__}:{error}",
                )
            next_probe += 0.25
            delay = max(0.0, next_probe - loop.time())
            await asyncio.sleep(delay)
            lag = max(0.0, loop.time() - next_probe)
            try:
                await self.durable_store.record_metric("event_loop_lag", lag, kind="GAUGE")
            except Exception as error:
                # Outside the block above: a database that does not answer would end the worker for good, and no candle
                # would be built until the next start.
                log.warning("event_loop_lag not recorded (%s)", type(error).__name__)
            if lag > 1.0:
                next_probe = loop.time()

    def request_stop(self) -> None:
        """SIGTERM/SIGINT: end the stream (even mid-catch-up) and the worker."""
        self.stream.stop()
        if self.rust_receiver is not None:
            self.rust_receiver.stop()
        self.worker_stop.set()

    async def _recover_transient_blocker(self, blocker: dict) -> dict | None:
        """Replay a strict-order head that is quarantined only by a database timeout.

        A head quarantined by a transient error (the database was overloaded)
        blocks every later candle forever. It is replayed exactly once per
        cool-down through the same explicit recovery path; a real data error,
        or a recovery that fails with one, stays quarantined for a human.
        The cool-down is measured from the row's last update, so a failed
        recovery (which rewrites the row) waits again.
        """
        last_error = blocker.get("last_error")
        if not is_transient_quarantine(last_error) or recovery_replays(last_error) >= TRANSIENT_RECOVERY_MAX_REPLAYS:
            return None
        try:
            updated_at = datetime.fromisoformat(str(blocker["updated_at"]))
        except (KeyError, ValueError):
            return None
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        if now - updated_at < TRANSIENT_RECOVERY_COOLDOWN:
            return None
        # A recovery that fails before it rewrites the row (database still down)
        # must not repeat on every 0.25 s worker cycle.
        attempts = self.__dict__.setdefault("_transient_recovery_attempts", {})
        last_attempt = attempts.get(blocker["outbox_id"])
        if last_attempt is not None and now - last_attempt < TRANSIENT_RECOVERY_COOLDOWN:
            return None
        attempts[blocker["outbox_id"]] = now
        restore_error = None
        try:
            result = await self.enrichment_worker.recover_one(blocker["outbox_id"])
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the worker loop must keep running
            result = {"status": "ERROR", "error_type": type(error).__name__}
        recovered = result.get("status") == "COMPLETED"
        if recovered:
            # The row is COMPLETED now; a failing state rebuild is reported on
            # its own and does not turn the replay into a failure.
            try:
                await self.restore_persisted_state(reset=True)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001
                restore_error = type(error).__name__
        if recovered:
            with self.dashboard_state.lock:
                self.dashboard_state.system_health.pop("terminal_blocker", None)
                self.dashboard_state.system_health["worker"] = "RECOVERED"
        self.queue_log.write(
            "OUTBOX_TRANSIENT_RECOVERY",
            severity="WARNING" if recovered else "ERROR",
            mode="OBSERVE",
            trading_actions=0,
            worker="CANDLE_V1",
            outbox_id=blocker["outbox_id"],
            trade_id=blocker.get("trade_id"),
            previous_error=blocker.get("last_error"),
            result_status=result.get("status"),
            error=result.get("error") or result.get("error_type"),
            restore_error=restore_error,
            automatic_replay=recovery_replays(last_error) + 1,
        )
        return result

    async def recover_quarantined(self, outbox_id: str) -> dict:
        """Explicit single-record recovery entrypoint; never scans other quarantines."""
        result = await self.enrichment_worker.recover_one(outbox_id)
        if result["status"] == "COMPLETED":
            await self.restore_persisted_state(reset=True)
        return result

    async def _refresh_live_evidence(self) -> None:
        """Measure what the dashboard would otherwise read from old audit files."""
        async with self.database.acquire() as connection:
            rolling = await compute_rolling_liveness(connection, settings.symbol)
            atomic_write_json(self.dashboard_state.rolling_liveness_path, rolling)
            # Separate from the coverage sample: a role that may not read the
            # listener setting must not stop the coverage room from updating.
            try:
                listener = await check_listener(connection)
            except Exception as error:  # noqa: BLE001 - telemetry only
                log.warning("postgres listener check failed: %s", type(error).__name__)
                return
        with self.dashboard_state.lock:
            self.dashboard_state.system_health["postgres_listener"] = listener

    async def _live_evidence_loop(self) -> None:
        # Telemetry only: a failed sample is logged and retried, never fatal,
        # and the dashboard marks the older file as stale on its own.
        while not self.worker_stop.is_set():
            try:
                await self._refresh_live_evidence()
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - telemetry must not stop the runtime
                log.warning("live evidence refresh failed: %s", type(error).__name__)
            try:
                await asyncio.wait_for(self.worker_stop.wait(), timeout=LIVE_EVIDENCE_INTERVAL_SECONDS)
            except TimeoutError:
                pass

    async def _footprint_loop(self) -> None:
        # Footprint / volume profile store for /chart from aggregated aggTrades; display only, never on the ingestion path.
        from src.dashboard.footprint_data import refresh as refresh_footprint
        from src.dashboard.trade_vwap import DEFAULT_PATH as vwap_path

        while not self.worker_stop.is_set():
            try:
                await refresh_footprint(self.repository, self.dashboard_state, settings.symbol, datetime.now(timezone.utc), vwap_path=vwap_path)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - chart data must not stop the runtime
                log.warning("footprint refresh failed: %s: %s", type(error).__name__, error)
            try:
                await asyncio.wait_for(self.worker_stop.wait(), timeout=FOOTPRINT_INTERVAL_SECONDS)
            except TimeoutError:
                pass

    async def _hermes_notes_loop(self) -> None:
        # DeepSeek über Hermes (Uzi 09.11.2026): Zweitmeinung zu neuen 15m/1h-Plänen und Tagesbericht um 8 und 22 Uhr.
        # Reads journals and the Lage, writes its own two files. Own loop: a slow answer never delays a journal.
        from src.dashboard import daily_critic, daily_report, fault_diagnosis, plan_opinion, waiting_on_uzi

        def attention() -> list:
            from src.dashboard.cockpit.lage import build_lage

            return list(build_lage(self.dashboard_state).get("attention") or [])

        while not self.worker_stop.is_set():
            state = self.dashboard_state
            try:
                with state.lock:
                    lage = dict(state.orderflow_live or {})
                await asyncio.to_thread(plan_opinion.update, state.plan_opinion_path,
                                        (state.plan_journal_short_path, state.plan_journal_mid_path), lage or None,
                                        symbol=settings.symbol)
                await asyncio.to_thread(daily_report.update, state.daily_report_path,
                                        {"15m": state.plan_journal_short_path, "1h": state.plan_journal_mid_path}, lage or None,
                                        attention, waiting=waiting_on_uzi.items)
                # Täglicher Kritiker (Uzi 11.11.2026): 7 Uhr, Projekt und Chart aus Nutzersicht, nur lesend.
                await asyncio.to_thread(daily_critic.update, state.daily_critic_path,
                                        daily_critic.state_sources(state, symbol=settings.symbol),
                                        backlog=state.critic_backlog_path)
                # Störungs-Diagnose (Uzi 17.11.2026): bei neuer Störung erklärt Hermes sie, nur lesend.
                fault_lines = await asyncio.to_thread(fault_diagnosis.state_lines, attention)
                await asyncio.to_thread(fault_diagnosis.update, state.fault_diagnosis_path, fault_lines)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - a comment must not stop the runtime
                log.warning("hermes notes update failed: %s", type(error).__name__)
            try:
                await asyncio.wait_for(self.worker_stop.wait(), timeout=HERMES_NOTES_INTERVAL_SECONDS)
            except TimeoutError:
                pass

    async def _gamma_zones_loop(self) -> None:
        # Gamma levels with a standing order book wall (Uzi 21.11.2026). Reads the recorder's archive and the gamma
        # snapshot, writes only its own shadow log; never on the ingestion path, no order.
        from src.dashboard.gamma_zones import WATCH_STATUSES, refresh as refresh_zones, update as update_zone_watch
        from src.dashboard.paper_pause import paused as paper_paused

        while not self.worker_stop.is_set():
            pause = GAMMA_ZONES_INTERVAL_SECONDS
            try:
                view = await asyncio.to_thread(refresh_zones, self.dashboard_state, settings.symbol)
                if view and view.get("status") == "CATCHING_UP":
                    pause = GAMMA_ZONES_CATCHUP_SECONDS
                if view and view.get("status") in WATCH_STATUSES and not paper_paused():   # fresh book; only OK opens a visit
                    await asyncio.to_thread(update_zone_watch, self.dashboard_state.gamma_zone_watch_path, view, view.get("mid"))
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - a display layer must not stop the runtime
                log.warning("gamma zones refresh failed: %s: %s", type(error).__name__, error)
            try:
                await asyncio.wait_for(self.worker_stop.wait(), timeout=pause)
            except TimeoutError:
                pass

    async def _gamma_loop(self) -> None:
        # Options gamma from Deribit's public options book (no key); display and analysis context, never on the ingestion path.
        from src.dashboard.gamma_data import refresh as refresh_gamma

        while not self.worker_stop.is_set():
            try:
                await asyncio.to_thread(refresh_gamma, self.dashboard_state, settings.symbol)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - options context must not stop the runtime
                log.warning("gamma refresh failed: %s: %s", type(error).__name__, error)
            try:
                await asyncio.wait_for(self.worker_stop.wait(), timeout=GAMMA_INTERVAL_SECONDS)
            except TimeoutError:
                pass

    async def _liquidation_loop(self) -> None:
        # Estimated liquidation heatmap from Binance's public futures open interest (no key), for every chart coin;
        # display and analysis context, never on the ingestion path.
        from src.dashboard.liquidation_data import SYMBOLS as LIQUIDATION_SYMBOLS
        from src.dashboard.liquidation_data import refresh as refresh_liquidation

        while not self.worker_stop.is_set():
            for symbol in LIQUIDATION_SYMBOLS:
                try:
                    await asyncio.to_thread(refresh_liquidation, self.dashboard_state, symbol)
                except asyncio.CancelledError:
                    raise
                except Exception as error:  # noqa: BLE001 - chart context must not stop the runtime
                    log.warning("liquidation heatmap refresh failed for %s: %s: %s", symbol, type(error).__name__, error)
            try:
                await asyncio.wait_for(self.worker_stop.wait(), timeout=LIQUIDATION_INTERVAL_SECONDS)
            except TimeoutError:
                pass

    async def _orderflow_live_loop(self) -> None:
        # Live-Orderflow-Lage: the newest spot aggTrades (read-only from PostgreSQL) feed a rolling tracker that
        # describes wave, levels and perp delta every few seconds; written to data/orderflow/orderflow_lage.json
        # for chart, Control Center and the Hermes reader. Describes only; never plans or trades.
        from src.dashboard.footprint_data import TICK_BY_SYMBOL, volume_profiles
        from src.orderflow import live_state

        tracker = live_state.LiveOrderflowTracker(settings.symbol, TICK_BY_SYMBOL.get(settings.symbol, 5.0))
        since = datetime.now(timezone.utc) - timedelta(seconds=live_state.KEEP_SECONDS)
        interval = orderflow_interval(os.environ.get("TIM_ORDERFLOW_INTERVAL_SECONDS"))
        while not self.worker_stop.is_set():
            try:
                since = await live_state.follow(tracker, self.repository, since)  # visible from the read on (Paket A)
                now = datetime.now(timezone.utc)
                with self.dashboard_state.lock:
                    footprint = self.dashboard_state.footprint
                    perp = self.dashboard_state.perp_flow
                profiles = volume_profiles(footprint, now) if footprint else []
                levels = live_state.levels_from_profiles(profiles)
                running = next((p for p in profiles if p.get("running")), None)
                state = tracker.snapshot(now, levels, perp, running)
                await asyncio.to_thread(live_state.save, state, live_state.DEFAULT_PATH)
                with self.dashboard_state.lock:
                    self.dashboard_state.orderflow_live = state
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - a description must not stop the runtime
                log.warning("orderflow live state failed: %s: %s", type(error).__name__, error)
            try:
                await asyncio.wait_for(self.worker_stop.wait(), timeout=interval)
            except TimeoutError:
                pass

    async def _perp_flow_loop(self) -> None:
        # BTC, XMR, ETH and SOL perp trades (fromId, gapless, resumes after a restart) and open interest from Binance's
        # public futures endpoints for the chart, one shared call budget; display only, never on the ingestion path.
        from src.dashboard.perp_flow import run as run_perp_flow

        await run_perp_flow(self.dashboard_state, self.worker_stop, log=log)

    async def _bybit_flow_loop(self) -> None:
        # Bybit perp trades over the public websocket as the second venue of the chart's bubbles (Issue #162);
        # display only, reconnects on its own, never on the ingestion path.
        from src.dashboard.bybit_flow import run as run_bybit_flow

        await run_bybit_flow(self.dashboard_state, self.worker_stop, log=log)

    async def _monkey_bands_loop(self) -> None:
        # Order book weight of six spot exchanges in four bands around the BTC price, every two minutes (Uzi 28.12.2026);
        # display only, never on the ingestion path.
        from src.dashboard.monkey_bands import run as run_monkey_bands

        await run_monkey_bands(self.dashboard_state, self.worker_stop, log=log)

    async def _derived_candles_loop(self) -> None:
        # 4h and 1d candles from persisted 1h candles; research data only, never on the ingestion path.
        while not self.worker_stop.is_set():
            try:
                await self.derive_higher_timeframe_candles(datetime.now(timezone.utc))
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - derived data must not stop the runtime
                log.warning("derived candles pass failed: %s", error)
            try:
                await asyncio.wait_for(self.worker_stop.wait(), timeout=DERIVE_INTERVAL_SECONDS)
            except TimeoutError:
                pass

    async def derive_higher_timeframe_candles(self, now: datetime) -> dict[str, int]:
        """One pass: write every complete 4h/1d bucket that is not persisted yet. Returns rows written per timeframe."""
        written: dict[str, int] = {}
        if not hasattr(self.repository, "latest_candle_open_time"):
            return written
        for timeframe in DERIVED_TIMEFRAMES:
            latest = await self.repository.latest_candle_open_time(settings.symbol, timeframe)
            start = derive_from(latest, timeframe) or (now - timedelta(days=90))
            source = await self.repository.candles_between(settings.symbol, source_timeframe(timeframe), start, now)
            derived = derive_candles(source, timeframe, now)
            for candle in derived:
                await self.repository.upsert_candle(candle)
            written[timeframe] = len(derived)
            rows = await self.repository.recent_candle_rows(settings.symbol, timeframe, 300)
            with self.dashboard_state.lock:
                self.dashboard_state.derived_candles[timeframe] = rows
        return written

    async def _plan_journal_loop(self) -> None:
        # Paper journal only: a failed step is logged and retried, never fatal.
        from functools import partial

        from src.dashboard.move_context import DEFAULT_PATH as moves_path
        from src.dashboard.paper_pause import keep_analysis, paused as paper_paused
        from src.dashboard.plan_journal import HORIZONS, update as update_plan_journal
        from src.dashboard.trader_journal import update as update_trader_journal
        from src.dashboard.chart_history import JOURNAL_TIMEFRAMES, TIMEFRAMES, fetch_history

        history_refreshed = {}
        while not self.worker_stop.is_set():
            for tf in (*TIMEFRAMES, *JOURNAL_TIMEFRAMES):
                current = datetime.now(timezone.utc)
                if (current - history_refreshed.get(tf, datetime.min.replace(tzinfo=timezone.utc))).total_seconds() < 300:
                    continue
                try:
                    rows = await asyncio.to_thread(fetch_history, settings.symbol, tf)
                    with self.dashboard_state.lock:
                        for candle in rows:
                            self.dashboard_state.record_chart_candle(candle)
                    history_refreshed[tf] = current
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    log.warning("chart history %s refresh failed: %s", tf, type(error).__name__)
            if paper_paused():  # chart history and analysis go on, journals and shadows below rest
                try:
                    await asyncio.to_thread(keep_analysis, self.dashboard_state)
                except asyncio.CancelledError:
                    raise
                except Exception as error:  # noqa: BLE001 - an analysis must not stop the runtime
                    log.warning("analysis during the paper pause failed: %s", type(error).__name__)
                try:
                    await asyncio.wait_for(self.worker_stop.wait(), timeout=PLAN_JOURNAL_INTERVAL_SECONDS)
                except TimeoutError:
                    pass
                continue
            series = self.dashboard_state.chart_series()
            with self.dashboard_state.lock:
                footprint = self.dashboard_state.footprint
                gamma = self.dashboard_state.gamma.get(settings.symbol)
            # Schatten-Score: the journal asks for trades only when a plan candle closes, up to the moment of the plan.
            loop = asyncio.get_running_loop()
            repository = self.repository

            def trades_fn(start, end):
                future = asyncio.run_coroutine_threadsafe(repository.agg_trades_between(settings.symbol, start, end), loop)
                try:
                    return future.result(timeout=90)
                except BaseException:
                    future.cancel()  # a late database answer must not keep a connection busy
                    raise

            from src.dashboard.shadow_positioning import positioning_at

            def positioning_fn(at):
                return positioning_at(settings.symbol, at)

            # Aufgeräumt 08.12.2026 (Uzis Karte "aufräumen ja"): Struktur-, VP-, 1d- und XMR-Journale werden nicht mehr
            # fortgeschrieben (zu wenige oder klar verlierende Papier-Trades, XMR kein BTC). Die Dateien bleiben liegen.
            for name, step, path in (("plan journal", partial(update_plan_journal, moves_path=moves_path, trades_fn=trades_fn, positioning_fn=positioning_fn, gamma=gamma), self.dashboard_state.plan_journal_path),
                                     ("plan journal short", partial(update_plan_journal, moves_path=moves_path, timeframe=HORIZONS["SHORT"], trades_fn=trades_fn, positioning_fn=positioning_fn, gamma=gamma), self.dashboard_state.plan_journal_short_path),
                                     ("plan journal mid", partial(update_plan_journal, moves_path=moves_path, timeframe=HORIZONS["MID"], trades_fn=trades_fn, positioning_fn=positioning_fn, gamma=gamma), self.dashboard_state.plan_journal_mid_path),
                                     ("trader journal", update_trader_journal, self.dashboard_state.trader_journal_path)):
                try:
                    await asyncio.to_thread(step, path, series)
                except asyncio.CancelledError:
                    raise
                except Exception as error:  # noqa: BLE001 - a journal must not stop the runtime
                    log.warning("%s update failed: %s", name, type(error).__name__)
            try:
                # Shadow of the MID journal: last third as a runner (Uzi 04.11.2026), reads the journal only.
                from src.dashboard.exit_shadow import DEFAULT_PATH as exit_shadow_path, update as update_exit_shadow

                await asyncio.to_thread(update_exit_shadow, exit_shadow_path, self.dashboard_state.plan_journal_mid_path,
                                        series, footprint)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - a shadow must not stop the runtime
                log.warning("exit shadow update failed: %s", type(error).__name__)
            try:
                # Shadow of the SHORT (15m) journal: tighter and wider stop (Uzi 07.12.2026, R3), reads the journal only.
                from src.dashboard.stop_shadow import DEFAULT_PATH as stop_shadow_path, update as update_stop_shadow

                # Time budget: the loop never waits longer. A run that is still going finishes in its thread and
                # the next call is skipped meanwhile (stop_shadow.update returns busy), so runs never overlap.
                stop_shadow = await asyncio.wait_for(asyncio.to_thread(update_stop_shadow, stop_shadow_path,
                                                                       self.dashboard_state.plan_journal_short_path, series), timeout=20)
                if stop_shadow.get("busy"):
                    log.warning("stop shadow update skipped: the previous run is still going")
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                log.warning("stop shadow update over its 20 s budget; the loop goes on")
            except Exception as error:  # noqa: BLE001 - a shadow must not stop the runtime
                log.warning("stop shadow update failed: %s", type(error).__name__)
            try:
                # Perp-Schatten (Master-Analyse 09.11.2026, P1c/P5): 15m and 1h rule on perp candles with a trade-based
                # profile, own files; the spot journals and the live trader stay untouched.
                from src.dashboard.chart_live import PERP_CACHE
                from src.dashboard.perp_journal import update as update_perp_journal

                with self.dashboard_state.lock:
                    perp_store = self.dashboard_state.perp_flow
                await asyncio.to_thread(update_perp_journal, PERP_CACHE, perp_store or None, None,
                                        {"15m": self.dashboard_state.plan_journal_perp_short_path,
                                         "1h": self.dashboard_state.plan_journal_perp_mid_path}, settings.symbol)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - a shadow must not stop the runtime
                log.warning("perp journal update failed: %s", type(error).__name__)
            try:
                # Orderflow-Schatten (Paket 2, 08.11.2026): gate and orderflow exit for the 15m/1h plans, reads only.
                from src.dashboard.orderflow_shadow import DEFAULT_PATH as of_shadow_path, update as update_of_shadow

                with self.dashboard_state.lock:
                    lage = dict(self.dashboard_state.orderflow_live or {})
                await asyncio.to_thread(update_of_shadow, of_shadow_path,
                                        (self.dashboard_state.plan_journal_short_path, self.dashboard_state.plan_journal_mid_path),
                                        lage or None, series=series)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - a shadow must not stop the runtime
                log.warning("orderflow shadow update failed: %s", type(error).__name__)
            try:
                # Chart-Urteil (Uzi 11.11.2026): the whole chart weighed for every 15m/1h plan, shadow only, reads only.
                from src.dashboard.chart_verdict import DEFAULT_PATH as verdict_path, update as update_verdict

                with self.dashboard_state.lock:
                    lage = dict(self.dashboard_state.orderflow_live or {})
                    footprint = self.dashboard_state.footprint
                await asyncio.to_thread(update_verdict, verdict_path,
                                        (self.dashboard_state.plan_journal_short_path, self.dashboard_state.plan_journal_mid_path),
                                        series, lage or None, trades=footprint or None)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - a shadow must not stop the runtime
                log.warning("chart verdict update failed: %s", type(error).__name__)
            try:
                # Level-Übersicht (Uzi 12.11.2026): shadow log of visits to the watched zones, reads only.
                from src.dashboard.level_overview import DEFAULT_PATH as watch_path, update as update_watch

                with self.dashboard_state.lock:
                    lage = dict(self.dashboard_state.orderflow_live or {})
                    footprint = self.dashboard_state.footprint
                try:  # Signal-Kontext (08.12.2026): Quellen für den Vermerk an neuen Zonen-Urteilen, nur lesen
                    from src.dashboard.signal_kontext import quellen_aus_state

                    kontext = quellen_aus_state(self.dashboard_state)
                except Exception:  # noqa: BLE001 - only a note
                    kontext = None
                # Fresh candles here (17.12.2026): the snapshot from the top of the loop is minutes old after the
                # journals and shadows above, and the zone shadows skip entries without a 1-minute price <= 3 min old.
                await asyncio.to_thread(update_watch, watch_path, self.dashboard_state.chart_series(), lage or None,
                                        trades=footprint or None, kontext=kontext)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - a shadow must not stop the runtime
                log.warning("level watch update failed: %s", type(error).__name__)
            try:
                # Preisbewegungen erklären (Uzi 16.11.2026, P1+P2): large moves with context, recorded once, reads only.
                from src.dashboard.move_context import DEFAULT_PATH as moves_path, sources_from_state, update as update_moves

                await asyncio.to_thread(update_moves, moves_path, series, sources_from_state(self.dashboard_state))
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - an explanation must not stop the runtime
                log.warning("move context update failed: %s", type(error).__name__)
            try:
                # News-Filter im Schatten (Uzi 06.12.2026): notiert nur, ob der Filter bremsen würde, bremst nichts.
                from src.dashboard.news_filter_shadow import DEFAULT_PATH as news_shadow_path, update as update_news_shadow

                await asyncio.to_thread(update_news_shadow, news_shadow_path, series)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - a shadow must not stop the runtime
                log.warning("news filter shadow update failed: %s", type(error).__name__)
            try:
                # Muster-Schatten (Uzi 14.11.2026): QM, OB and SFP tracked on paper, reads only.
                from src.dashboard.pattern_shadow import DEFAULT_PATH as pattern_path, update as update_patterns

                with self.dashboard_state.lock:
                    footprint = self.dashboard_state.footprint
                await asyncio.to_thread(update_patterns, pattern_path, series, None, trades=footprint or None)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - a shadow must not stop the runtime
                log.warning("pattern shadow update failed: %s", type(error).__name__)
            try:
                # V2.9 Schatten (Uzi 12.11.2026): the 15m/1h plans on the isolated V2.8 paper adapter, no order path.
                from src.tim_v2.shadow import DEFAULT_PATH as v2_shadow_path, update as update_v2_shadow

                await asyncio.to_thread(update_v2_shadow, v2_shadow_path,
                                        (self.dashboard_state.plan_journal_short_path, self.dashboard_state.plan_journal_mid_path),
                                        series)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - a shadow must not stop the runtime
                log.warning("v2 shadow update failed: %s", type(error).__name__)
            try:
                await asyncio.wait_for(self.worker_stop.wait(), timeout=PLAN_JOURNAL_INTERVAL_SECONDS)
            except TimeoutError:
                pass

    async def run(self, initialize_schema: bool = False) -> None:
        await self.database.connect()
        with self.dashboard_state.lock:
            self.dashboard_state.system_health["database"] = "connected"
        if settings.enable_ollama:
            available = await self.ollama.available()
            with self.dashboard_state.lock:
                self.dashboard_state.system_health["ollama_availability"] = "AVAILABLE" if available else "UNAVAILABLE"
        if initialize_schema:
            await self.database.initialize_schema()
        await self.durable_store.bootstrap_cursor(settings.symbol)
        await self.durable_store.record_metric("restart_total")
        await self.restore_persisted_state()
        self.dashboard.start()
        if self.public_dashboard is not None:
            self.public_dashboard.start()
            # Uzi 07.12.2026: TIM's chart reading per closed 30m/1h/4h/1d/1w candle, kept for the page /analyses.
            self.public_dashboard.start_archive()
        # USDT.D recorder (daemon thread, one CoinGecko read every 5 minutes): from process start on, not only after the
        # first call of the USDT.D chart (gap 22:06-22:35 on 18.11.2026 after the Mac restart).
        from src.dashboard.usdt_dominance import RECORDER as usdt_dominance_recorder

        usdt_dominance_recorder.start()
        # Which part of the runtime uses the CPU (Uzi 15.12.2026 "go rust"): a few stack samples per second, a summary
        # every 10 minutes in data/ops/runtime_profile.json; reads only, off with TIM_STACK_SAMPLER=0.
        sampler = start_stack_sampler()
        worker_task = asyncio.create_task(self._worker_loop(), name="tim-durable-enrichment-worker")
        evidence_task = asyncio.create_task(self._live_evidence_loop(), name="tim-live-evidence")
        journal_task = asyncio.create_task(self._plan_journal_loop(), name="tim-plan-journal")
        derived_task = asyncio.create_task(self._derived_candles_loop(), name="tim-derived-candles")
        footprint_task = asyncio.create_task(self._footprint_loop(), name="tim-chart-footprint")
        gamma_task = asyncio.create_task(self._gamma_loop(), name="tim-options-gamma")
        gamma_zones_task = asyncio.create_task(self._gamma_zones_loop(), name="tim-gamma-zones")
        hermes_notes_task = asyncio.create_task(self._hermes_notes_loop(), name="tim-hermes-notes")
        liquidation_task = asyncio.create_task(self._liquidation_loop(), name="tim-liquidation-heatmap")
        perp_task = asyncio.create_task(self._perp_flow_loop(), name="tim-perp-flow")
        bybit_task = asyncio.create_task(self._bybit_flow_loop(), name="tim-bybit-flow")
        monkey_task = asyncio.create_task(self._monkey_bands_loop(), name="tim-monkey-bands")
        orderflow_live_task = asyncio.create_task(self._orderflow_live_loop(), name="tim-orderflow-live")
        gap_task = (asyncio.create_task(self.gap_filler.run(self.worker_stop), name="tim-gap-filler")
                    if self.gap_filler is not None else None)
        try:
            with self.dashboard_state.lock:
                self.dashboard_state.system_health["stream"] = "running"
            await self._receive_trades()
        finally:
            self.ingest_latency.flush()
            if sampler is not None:
                sampler.stop()
            self.worker_stop.set()
            evidence_task.cancel()
            journal_task.cancel()
            derived_task.cancel()
            footprint_task.cancel()
            gamma_task.cancel()
            gamma_zones_task.cancel()
            hermes_notes_task.cancel()
            liquidation_task.cancel()
            perp_task.cancel()
            bybit_task.cancel()
            monkey_task.cancel()
            orderflow_live_task.cancel()
            if gap_task is not None:
                gap_task.cancel()
            try:
                # Stream shutdown takes at most ~15 s (session cleanup + close
                # handshake); 20 s here keeps the total under systemd's
                # TimeoutStopSec=45 so SIGTERM never escalates to SIGKILL.
                await asyncio.wait_for(worker_task, timeout=20)
            except TimeoutError:
                worker_task.cancel()
                try:
                    await worker_task
                except asyncio.CancelledError:
                    pass
            self.dashboard.stop()
            if self.public_dashboard is not None:
                self.public_dashboard.stop()
            await self.database.close()


async def async_main(initialize_schema: bool) -> None:
    app = TIMApplication()
    loop = asyncio.get_running_loop()
    for name in ("SIGINT", "SIGTERM"):
        if hasattr(signal, name):
            loop.add_signal_handler(getattr(signal, name), app.request_stop)
    await app.run(initialize_schema)


def main() -> int:
    parser = argparse.ArgumentParser(description="TIM public market observation service")
    parser.add_argument("--init-schema", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=getattr(logging, settings.log_level, logging.INFO), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(async_main(args.init_schema))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
