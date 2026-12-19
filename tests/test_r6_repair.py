from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import pytest

from src.data_ingestion.parent_repair import persist, repair_existing, from_minutes, STEP, PARENTS
from src.data_ingestion.deferred_candles import MinutePlan, _rebuild_minute
from src.data_ingestion.aggregator import timeframe_seconds
from src.database.repository import MarketRepository
from src.models.market_data import Candle

T = datetime(2026,1,1,tzinfo=timezone.utc)
NOW = T+1440*STEP
SYM = "BTCUSDT"


def bar(i=0,tf="1m"):
    n = timeframe_seconds(tf)//60
    return Candle(SYM,tf,T+i*STEP,T+(i+n)*STEP,100.,102.,99.,101.,float(n),n)


class Store:
    def __init__(self):
        self.data = {(b.timeframe,b.open_time):b for b in
                     [bar(i) for i in range(1440)]+[bar(0,tf) for tf in PARENTS]}
        self.done = False
        self.fail = None
        self.writes = []

    @asynccontextmanager
    async def acquire(self):
        yield self

    @asynccontextmanager
    async def transaction(self):
        before = self.data.copy(),self.done
        try:
            yield
        except BaseException:
            self.data,self.done = before
            raise

    async def fetch(self,sql,*args):
        if "outbox_id" in sql:
            return [{"outbox_id":str(i)} for i in range(582)]
        if "ANY" in sql:
            return [asdict(c) for (tf,t),c in self.data.items()
                    if tf in args[1] and t in args[2] and c.closed and c.close_time<=args[3]]
        if "ORDER BY open_time DESC" in sql:
            return [asdict(c) for c in sorted(self.data.values(),key=lambda x:x.open_time,reverse=True)
                    if c.timeframe==args[1] and c.close_time<=args[2]][:500]
        assert "timeframe='1m'" in sql
        return [asdict(self.data["1m",t]) for t in
                (args[1]+i*STEP for i in range((args[2]-args[1])//STEP)) if ("1m",t) in self.data]

    async def fetchrow(self,sql,*args):
        if "array_agg" in sql:
            return asdict(corrected())
        key = ("1m",args[1]) if len(args)==2 else tuple(args[1:])
        if key in self.data:
            return asdict(self.data[key])

    async def fetchval(self,*args):
        return 0

    async def execute(self,sql,*args):
        if "INSERT INTO candles" in sql:
            c = Candle(*args) if len(args)==11 else Candle(args[0],"1m",*args[1:])
            if c.timeframe==self.fail:
                raise RuntimeError("interrupted")
            self.data[c.timeframe,c.open_time]=c
            self.writes.append(c.timeframe)
        elif "UPDATE ingestion_outbox" in sql:
            self.done=True
            return "UPDATE 582"
        else:
            assert "pg_advisory_xact_lock" in sql or "ingestion_metrics" in sql


def corrected():
    return replace(bar(1),trade_count=583,volume=9.31039,high=110.,low=95.)


async def fill(db):
    plan = MinutePlan(SYM,T+STEP,582,0,0,583,1,583,0,None)
    return await _rebuild_minute(db,plan,reconcile_parents=True)


@pytest.mark.asyncio
async def test_atomic_gap_filler_and_restart():
    db=Store()
    db.fail="1h"
    old=db.data.copy()
    with pytest.raises(RuntimeError,match="interrupted"):
        await fill(db)
    assert db.data==old and not db.done
    db.fail=None
    await fill(db)
    assert db.done
    db.writes.clear()
    fresh=MarketRepository(db,reconcile_parents=True)
    for tf in PARENTS:
        stale=bar(0,tf)
        actual=await fresh.upsert_candle(stale)
        assert actual==db.data[tf,T]
        assert actual.trade_count==stale.trade_count+582
        assert actual.volume==pytest.approx(stale.volume+8.31039)
        assert (actual.open,actual.high,actual.low,actual.close)==(100.,110.,95.,101.)
    assert await fresh.upsert_candle(bar(1))==corrected()
    assert not db.writes


@pytest.mark.asyncio
async def test_before_close_and_no_lookahead():
    db=Store()
    for tf in PARENTS:
        del db.data[tf,T]
    await persist(db,corrected(),T+3*STEP)
    assert db.writes==["1m"]
    for tf in PARENTS:
        p=bar(0,tf)
        assert (await persist(db,p,p.close_time)).trade_count==p.trade_count+582
    history=await MarketRepository(db,reconcile_parents=True).closed_history_through(bar(1))
    assert history==[bar(),corrected()]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind",["hole","open","wrong_symbol","duplicate","nan","wrong_end","future"])
async def test_refuse_bad_sources(kind):
    db=Store()
    c=bar(2)
    if kind=="hole":
        del db.data["1m",c.open_time]
    elif kind=="future":
        with pytest.raises(ValueError):
            await persist(db,bar(0,"5m"),T+4*STEP)
        return
    else:
        db.data["1m",c.open_time]={"open":replace(c,closed=False),"wrong_symbol":replace(c,symbol="ETHUSDT"),
            "duplicate":bar(1),"nan":replace(c,volume=float("nan")),"wrong_end":replace(c,close_time=T+4*STEP)}[kind]
    if kind in {"nan","wrong_end"}:
        with pytest.raises(ValueError):
            await from_minutes(db,bar(0,"5m"))
    else:
        assert await from_minutes(db,bar(0,"5m")) is None
        assert await repair_existing(db,bar(1),NOW)==()
    assert not db.writes


@pytest.mark.asyncio
async def test_utc_boundary():
    db=Store()
    db.data["5m",T+5*STEP]=bar(5,"5m")
    await persist(db,replace(bar(5),trade_count=2,volume=2.),NOW)
    assert db.data["5m",T]==bar(0,"5m")
    assert db.data["5m",T+5*STEP].trade_count==6


@pytest.mark.asyncio
async def test_cannot_publish_new_parent_on_incomplete_coverage():
    db=Store()
    del db.data["5m",T]
    del db.data["1m",T+2*STEP]
    with pytest.raises(ValueError,match="incomplete"):
        await persist(db,bar(0,"5m"),NOW)
    assert not db.writes


@pytest.mark.asyncio
async def test_equal_count_conflicting_minute_not_overwritten():
    db=Store()
    assert await persist(db,replace(bar(1),volume=50.),NOW)==bar(1)
    assert not db.writes


@pytest.mark.asyncio
async def test_unrelated_bucket_not_repaired():
    db=Store()
    db.data["5m",T+5*STEP]=replace(bar(5,"5m"),volume=91.)
    await persist(db,corrected(),NOW)
    assert db.data["5m",T+5*STEP].volume==91.
