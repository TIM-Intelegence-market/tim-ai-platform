//! The trades in PostgreSQL, in TIM's own tables and by the rules of `DurableIngestionStore` (src/data_ingestion/durable.py).
//!
//! A batch is one transaction and leaves what `ingest_trade` leaves when it gets the same trades one after another: raw rows,
//! outbox, cursor, gap incidents and counters. Two things are added: a filled gap is resolved in the same transaction, and
//! the time a trade became available is kept in a table of its own, because TIM's tables have no place for it.
//!
//! Only for a local test database: `Postgres::open` refuses any other.
use postgres::{Client, Config, GenericClient, IsolationLevel, NoTls, Transaction};
use sha2::{Digest, Sha256};
use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tim_engine::core::{units, Side, Trade};
use tim_engine::pipeline::{Progress, Store, StoreError};

/// TIM's advisory lock: whoever writes trades or outbox rows holds it.
const QUEUE_LOCK: i64 = 0x5449_4D4F_5554_4258;
const WORKER: &str = "CANDLE_V1";
const RAW_SOURCE: &str = "BINANCE_SPOT_AGGTRADE";
const RETRY_AFTER: Duration = Duration::from_secs(1);
/// How long an answer may take: every statement ends after 5 s, reading a day of trades or a large table after 60 s.
const ANSWER: Duration = Duration::from_secs(10);
const LONG_ANSWER: Duration = Duration::from_secs(90);
/// Threads that may still wait for a database that says nothing. With more, no new one is started until one has ended.
const MAX_WAITING: usize = 4;
const REACH_MS: i64 = 2 * 86_400_000;
const DATABASE_PREFIX: &str = "tim_engine_test";
const LOCAL: [&str; 3] = ["127.0.0.1", "localhost", "::1"];
/// Exact, unlike `to_timestamp`, which goes through a float.
const FROM_MS: &str = "'epoch'::timestamptz + $1 * interval '1 millisecond'";

/// Without a foreign key: checking it made bundles of 200 trades a third slower, and both rows are written together anyway.
const AVAILABILITY: &str = "CREATE TABLE IF NOT EXISTS engine_trade_availability (
    symbol TEXT NOT NULL, aggregate_trade_id BIGINT NOT NULL, available_ms BIGINT NOT NULL,
    PRIMARY KEY (symbol, aggregate_trade_id))";

fn sha(text: &str) -> String {
    Sha256::digest(text.as_bytes()).iter().map(|b| format!("{b:02x}")).collect()
}

/// A float as Python's `repr` writes it.
fn python_float(value: f64) -> String {
    let scientific = format!("{value:e}");
    let (digits, exponent) = scientific.split_once('e').unwrap_or((&scientific, "0"));
    let exponent: i32 = exponent.parse().unwrap_or(0);
    if (-4..16).contains(&exponent) {
        let plain = value.to_string();
        return if plain.contains('.') { plain } else { plain + ".0" };
    }
    format!("{digits}e{}{:02}", if exponent < 0 { '-' } else { '+' }, exponent.abs())
}

/// Microseconds since 1970 as Python's `isoformat` writes them in UTC.
fn iso(us: i64) -> String {
    let (seconds, micros) = (us.div_euclid(1_000_000), us.rem_euclid(1_000_000));
    let (days, rest) = (seconds.div_euclid(86_400), seconds.rem_euclid(86_400));
    // Days to a date in years that begin in March, so that the leap day comes last.
    let z = days + 719_468;
    let (era, doe) = (z.div_euclid(146_097), z.rem_euclid(146_097));
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let (day, month) = (doy - (153 * mp + 2) / 5 + 1, if mp < 10 { mp + 3 } else { mp - 9 });
    let year = yoe + era * 400 + i64::from(month <= 2);
    let fraction = if micros == 0 { String::new() } else { format!(".{micros:06}") };
    format!("{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}{fraction}+00:00", rest / 3600, rest / 60 % 60, rest % 60)
}

#[derive(Clone)]
struct Cursor {
    id: i64,
    /// Both times in microseconds: rows of an older collector are finer than Binance's milliseconds.
    event_us: i64,
    persisted_us: i64,
    recovery: String,
}

struct Connection {
    client: Client,
    progress: Progress,
    /// The progress does not begin with the first stored trade.
    older: bool,
    /// Where the cursor stood when we last saw it. Trades may reach further: somebody may store them without moving it.
    cursor: Option<i64>,
}

enum Failure {
    Database(postgres::Error),
    Conflict(i64),
    /// Somebody else moved the cursor; what we know about gaps is out of date.
    Moved,
}

impl From<postgres::Error> for Failure {
    fn from(error: postgres::Error) -> Self {
        Self::Database(error)
    }
}

struct Direct {
    config: Config,
    symbol: String,
    queue_capacity: i64,
    historical_capacity: i64,
    connection: RefCell<Option<Connection>>,
    not_before: RefCell<Option<Instant>>,
    /// Nobody waits for the answer any more: nothing further is committed.
    left: Arc<AtomicBool>,
}

impl Direct {
    fn open(url: &str, symbol: &str, queue_capacity: i64, historical_capacity: i64, left: Arc<AtomicBool>) -> Result<Self, String> {
        let mut config: Config = url.parse().map_err(|_| "not a PostgreSQL address")?;
        let local = config.get_hosts().iter().all(|h| match h {
            postgres::config::Host::Tcp(name) => LOCAL.contains(&name.as_str()),
            postgres::config::Host::Unix(_) => true,
        });
        if !local || !config.get_hostaddrs().iter().all(|a| a.is_loopback()) {
            return Err("only a database on this computer is allowed".into());
        }
        if !config.get_dbname().is_some_and(|name| name.starts_with(DATABASE_PREFIX)) {
            return Err(format!("only a database whose name begins with {DATABASE_PREFIX} is allowed"));
        }
        config.connect_timeout(Duration::from_secs(3)).tcp_user_timeout(Duration::from_secs(5));
        // Whoever stops in the middle of a transaction holds TIM's lock; the server ends that after 10 s.
        config.options("-c statement_timeout=5000 -c idle_in_transaction_session_timeout=10000 -c timezone=UTC").application_name("tim-receiver");
        let store = Self {
            config, symbol: symbol.into(), queue_capacity, historical_capacity, connection: RefCell::new(None), not_before: RefCell::new(None), left,
        };
        store.connect().map_err(|e| format!("database: {}", explain(&e)))?;
        Ok(store)
    }

    fn connect(&self) -> Result<(), postgres::Error> {
        let mut client = self.config.connect(NoTls)?;
        client.batch_execute(AVAILABILITY)?;
        let (progress, older, cursor) = progress(&mut client, &self.symbol)?;
        *self.connection.borrow_mut() = Some(Connection { client, progress, older, cursor });
        Ok(())
    }

    /// Runs with a connection. After any failure the connection is dropped, and with it what was believed to be stored.
    fn with<T>(&self, work: impl FnOnce(&mut Connection) -> Result<T, Failure>) -> Result<T, StoreError> {
        if self.not_before.borrow().is_some_and(|t| Instant::now() < t) {
            return Err(StoreError::Unavailable);
        }
        let mut result = Ok(());
        if self.connection.borrow().is_none() {
            result = self.connect().map_err(Failure::from);
        }
        let result = result.and_then(|()| match self.connection.borrow_mut().as_mut() {
            Some(connection) => work(connection),
            None => Err(Failure::Moved),
        });
        result.map_err(|failure| {
            *self.connection.borrow_mut() = None;
            match failure {
                Failure::Conflict(id) => StoreError::Conflict(id),
                Failure::Moved => StoreError::Unavailable, // the next try reads everything again
                Failure::Database(error) => {
                    eprintln!("tim-receiver: database: {}", explain(&error));
                    *self.not_before.borrow_mut() = Some(Instant::now() + RETRY_AFTER);
                    StoreError::Unavailable
                }
            }
        })
    }
}

/// What the server said, never the address.
fn explain(error: &postgres::Error) -> String {
    error.as_db_error().map_or_else(|| error.to_string(), |e| format!("{} ({})", e.message(), e.code().code()))
}

/// The first id among the trades from `since_ms` on. Asked in the obvious way PostgreSQL walks through all older trades, so: the
/// earliest of these trades by time, then the smallest id within ten minutes of it. Ids and times never run apart that far.
fn first_since(client: &mut impl GenericClient, symbol: &str, since_ms: i64) -> Result<Option<i64>, postgres::Error> {
    Ok(client.query_one(&format!(
        "WITH near AS MATERIALIZED (
             SELECT aggregate_trade_id AS id FROM agg_trades WHERE symbol=$2 AND trade_time>={FROM_MS} AND trade_time<interval '10 minutes'+(
                 SELECT trade_time FROM agg_trades WHERE symbol=$2 AND trade_time>={FROM_MS} ORDER BY symbol DESC,trade_time LIMIT 1))
         SELECT min(id) FROM near"), &[&(since_ms as f64), &symbol])?.get(0))
}

/// The progress over the last two days before the newest trade, and whether there are older ones. With the gap right before these
/// two days, because nobody knows when its trades were. A state never needs more, and
/// reading the ids of years would take minutes at every start. All from one moment, whatever others write meanwhile.
fn progress(client: &mut Client, symbol: &str) -> Result<(Progress, bool, Option<i64>), postgres::Error> {
    let mut tx = client.build_transaction().isolation_level(IsolationLevel::RepeatableRead).read_only(true).start()?;
    let newest = tx.query_opt(
        "SELECT floor(extract(epoch FROM trade_time)*1000)::bigint FROM agg_trades WHERE symbol=$1 ORDER BY aggregate_trade_id DESC LIMIT 1", &[&symbol])?;
    let first = match newest {
        Some(row) => first_since(&mut tx, symbol, row.get::<_, i64>(0) - REACH_MS)?,
        None => None,
    };
    tx.batch_execute("SET LOCAL statement_timeout=60000")?;
    let ends = tx.query_one(
        "SELECT max(aggregate_trade_id),coalesce(min(aggregate_trade_id)<$2,false) FROM agg_trades WHERE symbol=$1", &[&symbol, &first])?;
    let gaps = tx.query(
        "SELECT before+1,id-1 FROM (SELECT aggregate_trade_id AS id,lag(aggregate_trade_id) OVER (ORDER BY aggregate_trade_id) AS before
         FROM agg_trades WHERE symbol=$1 AND aggregate_trade_id>=coalesce((SELECT max(aggregate_trade_id) FROM agg_trades
             WHERE symbol=$1 AND aggregate_trade_id<$2),$2)) AS t WHERE before<id-1 ORDER BY id", &[&symbol, &first])?;
    let cursor = tx.query_one(
        "SELECT coalesce((SELECT last_aggregate_trade_id FROM ingestion_cursors WHERE source='BINANCE' AND market='SPOT' AND symbol=$1
             AND data_type='AGG_TRADE'),(SELECT max(aggregate_trade_id) FROM agg_trades WHERE symbol=$1))", &[&symbol])?.get(0);
    tx.commit()?;
    Ok((Progress { first_id: first, last_id: ends.get(0), gaps: gaps.iter().map(|r| (r.get(0), r.get(1))).collect() }, ends.get(1), cursor))
}

const US: &str = "(extract(epoch FROM last_event_time)*1000000)::bigint,(extract(epoch FROM last_persisted_at)*1000000)::bigint";

fn read_cursor(tx: &mut Transaction, symbol: &str) -> Result<Option<Cursor>, postgres::Error> {
    let row = tx.query_opt(&format!(
        "SELECT last_aggregate_trade_id,{US},recovery_state FROM ingestion_cursors
         WHERE source='BINANCE' AND market='SPOT' AND symbol=$1 AND data_type='AGG_TRADE' FOR UPDATE"), &[&symbol])?;
    if let Some(cursor) = row.filter(|r| r.get::<_, Option<i64>>(0).is_some()) {
        return Ok(Some(Cursor { id: cursor.get(0), event_us: cursor.get(1), persisted_us: cursor.get(2), recovery: cursor.get(3) }));
    }
    // Trades from before there was a cursor.
    let newest = tx.query_opt(
        "SELECT aggregate_trade_id,(extract(epoch FROM trade_time)*1000000)::bigint,(extract(epoch FROM ingest_timestamp)*1000000)::bigint
         FROM agg_trades WHERE symbol=$1 ORDER BY aggregate_trade_id DESC LIMIT 1", &[&symbol])?;
    Ok(newest.map(|r| Cursor { id: r.get(0), event_us: r.get(1), persisted_us: r.get(2), recovery: "NORMAL".into() }))
}

fn write_cursor(tx: &mut Transaction, symbol: &str, c: &Cursor) -> Result<(), postgres::Error> {
    let (event, persisted) = (iso(c.event_us), iso(c.persisted_us));
    let hash = sha(&format!(
        r#"{{"cursor_version":1,"data_type":"AGG_TRADE","last_aggregate_trade_id":{},"last_event_time":"{event}","last_persisted_at":"{persisted}","last_trade_time":"{event}","market":"SPOT","recovery_state":"{}","source":"BINANCE","symbol":"{symbol}"}}"#,
        c.id, c.recovery));
    tx.execute(
        "INSERT INTO ingestion_cursors(source,market,symbol,data_type,last_aggregate_trade_id,last_event_time,last_trade_time,
             last_persisted_at,cursor_version,cursor_hash,recovery_state)
         VALUES('BINANCE','SPOT',$1,'AGG_TRADE',$2,$3::text::timestamptz,$3::text::timestamptz,$4::text::timestamptz,1,$5,$6)
         ON CONFLICT(source,market,symbol,data_type) DO UPDATE SET last_aggregate_trade_id=EXCLUDED.last_aggregate_trade_id,
             last_event_time=EXCLUDED.last_event_time,last_trade_time=EXCLUDED.last_trade_time,last_persisted_at=EXCLUDED.last_persisted_at,
             cursor_version=EXCLUDED.cursor_version,cursor_hash=EXCLUDED.cursor_hash,recovery_state=EXCLUDED.recovery_state,
             updated_at=clock_timestamp()",
        &[&symbol, &c.id, &event, &persisted, &hash, &c.recovery])?;
    Ok(())
}

struct Row {
    trade_us: i64,
    price: f64,
    qty: f64,
    maker: bool,
    source: String,
    persisted_us: i64,
}

fn stored(tx: &mut Transaction, symbol: &str, ids: &[i64]) -> Result<HashMap<i64, Row>, postgres::Error> {
    let rows = tx.query(
        "SELECT aggregate_trade_id,(extract(epoch FROM trade_time)*1000000)::bigint,price,quantity,buyer_is_maker,source,
             (extract(epoch FROM ingest_timestamp)*1000000)::bigint FROM agg_trades WHERE symbol=$1 AND aggregate_trade_id=ANY($2)", &[&symbol, &ids])?;
    Ok(rows.iter().map(|r| (r.get(0), Row {
        trade_us: r.get(1), price: r.get(2), qty: r.get(3), maker: r.get(4), source: r.get(5), persisted_us: r.get(6),
    })).collect())
}

fn gap_incident(tx: &mut Transaction, symbol: &str, (first, last): (i64, i64), from_us: i64, to_us: i64) -> Result<(), postgres::Error> {
    let id = sha(&format!(
        r#"{{"data_type":"AGG_TRADE","market":"SPOT","missing_from_id":{first},"missing_to_id":{last},"reason":"TRADE_ID_GAP","source":"BINANCE","symbol":"{symbol}"}}"#));
    tx.execute(
        "INSERT INTO ingestion_gap_incidents(gap_id,source,market,symbol,data_type,missing_from_id,missing_to_id,gap_started_at,gap_ended_at,reason)
         VALUES($1,'BINANCE','SPOT',$2,'AGG_TRADE',$3,$4,$5::text::timestamptz,$6::text::timestamptz,'TRADE_ID_GAP')
         ON CONFLICT(gap_id) DO UPDATE SET details=EXCLUDED.details,updated_at=clock_timestamp()",
        &[&id, &symbol, &first, &last, &iso(from_us), &iso(to_us)])?;
    Ok(())
}

/// Close the incidents that the `late` trades have filled, by what is known the last ones missing. True when none is open any more.
fn resolve(tx: &mut Transaction, symbol: &str, gaps: &[(i64, i64)], late: &[i64]) -> Result<bool, Failure> {
    let open = tx.query(
        "SELECT gap_id,missing_from_id,missing_to_id FROM ingestion_gap_incidents WHERE symbol=$1 AND status IN ('OPEN','CATCHING_UP')", &[&symbol])?;
    let touched: Vec<(String, i64, i64)> = open.iter().filter_map(|r| Some((r.get(0), r.get::<_, Option<i64>>(1)?, r.get::<_, Option<i64>>(2)?)))
        .filter(|t| late.iter().any(|id| t.1 <= *id && *id <= t.2)).collect();
    let overlap = |t: &(String, i64, i64), g: &(i64, i64)| g.0 <= t.2 && t.1 <= g.1;
    let (from, to): (Vec<i64>, Vec<i64>) = gaps.iter().filter(|g| touched.iter().any(|t| overlap(t, g))).copied().unzip();
    if tx.query_one(
        "SELECT EXISTS(SELECT 1 FROM unnest($2::bigint[],$3::bigint[]) AS g(a,b) WHERE EXISTS(
             SELECT 1 FROM agg_trades WHERE symbol=$1 AND aggregate_trade_id BETWEEN g.a AND g.b))", &[&symbol, &from, &to])?.get(0) {
        return Err(Failure::Moved); // another writer fills the same gap
    }
    let filled: Vec<String> = touched.iter().filter(|t| !gaps.iter().any(|g| overlap(t, g))).map(|t| t.0.clone()).collect();
    // The count is TIM's own condition and keeps an incident before the first stored trade open.
    let closed = if filled.is_empty() { 0 } else {
        tx.execute(
            "UPDATE ingestion_gap_incidents g SET status='RESOLVED',resolved_at=clock_timestamp(),updated_at=clock_timestamp(),last_error=NULL
             WHERE gap_id=ANY($1) AND (SELECT count(*) FROM agg_trades r WHERE r.symbol=g.symbol
                 AND r.aggregate_trade_id BETWEEN g.missing_from_id AND g.missing_to_id)=missing_to_id-missing_from_id+1", &[&filled])?
    };
    Ok(closed > 0 && closed as usize == open.len())
}

impl Direct {
    fn write(&self, connection: &mut Connection, batch: &[Trade]) -> Result<(), Failure> {
        let symbol = self.symbol.as_str();
        if let Some(unknown) = batch.iter().find(|t| t.side == Side::Unknown) {
            return Err(Failure::Conflict(unknown.id)); // TIM's table has no place for it, and Binance always names the side
        }
        let mut known = connection.progress.clone();
        let mut tx = connection.client.transaction()?;
        tx.execute("SELECT pg_advisory_xact_lock($1)", &[&QUEUE_LOCK])?;
        let mut cursor = read_cursor(&mut tx, symbol)?;
        if cursor.as_ref().map(|c| c.id) != connection.cursor {
            return Err(Failure::Moved);
        }

        let ids: Vec<i64> = batch.iter().map(|t| t.id).collect();
        let times: Vec<i64> = batch.iter().map(|t| t.time_ms).collect();
        let makers: Vec<bool> = batch.iter().map(|t| t.side == Side::Sell).collect();
        let (prices, quantities): (Vec<f64>, Vec<f64>) = batch.iter().map(|t| (t.price_f, t.qty_f)).unzip();
        let inserted = tx.query(&format!(
            "INSERT INTO agg_trades(symbol,aggregate_trade_id,trade_time,price,quantity,buyer_is_maker,source)
             SELECT $2,t.id,{},t.price,t.quantity,t.maker,'{RAW_SOURCE}'
             FROM unnest($3::bigint[],$1::bigint[],$4::float8[],$5::float8[],$6::bool[]) AS t(id,ms,price,quantity,maker)
             ON CONFLICT(symbol,aggregate_trade_id) DO NOTHING RETURNING aggregate_trade_id,(extract(epoch FROM ingest_timestamp)*1000000)::bigint",
            FROM_MS.replace("$1", "t.ms")), &[&times, &symbol, &ids, &prices, &quantities, &makers])?;
        let mut new: HashMap<i64, i64> = inserted.iter().map(|r| (r.get(0), r.get(1))).collect();
        let (mut old, mut worked) = (HashMap::new(), HashSet::new());
        if new.len() < batch.len() {
            old = stored(&mut tx, symbol, &ids)?;
            for t in batch {
                let same = old.get(&t.id).is_some_and(|r| {
                    (r.trade_us.div_euclid(1000), r.price, r.qty, r.maker, r.source.as_str())
                        == (t.time_ms, t.price_f, t.qty_f, t.side == Side::Sell, RAW_SOURCE)
                });
                if !same {
                    return Err(Failure::Conflict(t.id));
                }
            }
            let rows = tx.query("SELECT aggregate_trade_id FROM ingestion_outbox WHERE worker_name=$1 AND symbol=$2 AND aggregate_trade_id=ANY($3)", &[&WORKER, &symbol, &ids])?;
            worked = rows.iter().map(|r| r.get::<_, i64>(0)).collect();
        }
        // Only for new rows: one that Python stored was available then, not now.
        let (arrived, available): (Vec<i64>, Vec<i64>) = batch.iter().filter(|t| new.contains_key(&t.id)).map(|t| (t.id, t.available_ms)).unzip();
        tx.execute(
            "INSERT INTO engine_trade_availability(symbol,aggregate_trade_id,available_ms)
             SELECT $1,t.id,t.ms FROM unnest($2::bigint[],$3::bigint[]) AS t(id,ms) ON CONFLICT DO NOTHING",
            &[&symbol, &arrived, &available])?;

        // From here on trade by trade what `ingest_trade` decides, written at the end.
        // Counted anew each time, as in Python: a worker and the writers of other symbols change it, too.
        let mut depth: i64 = tx.query_one("SELECT count(*) FROM ingestion_outbox WHERE status IN ('PENDING','RETRY','PROCESSING','QUARANTINED')", &[])?.get(0);
        let mut counts: Vec<(&str, f64)> = ["received_total", "raw_persisted_total", "duplicate_total", "out_of_order_total", "late_total",
            "gap_total", "outbox_deferred_total", "outbox_historical_deferred_total"].map(|n| (n, 0.0)).to_vec();
        let mut count = |name: &str| counts.iter_mut().filter(|c| c.0 == name).for_each(|c| c.1 += 1.0);
        let (mut work, mut gap_found, mut late) = (vec![], false, vec![]);
        for t in batch {
            count("received_total");
            let raw = new.remove(&t.id);
            count(if raw.is_some() { "raw_persisted_total" } else { "duplicate_total" });
            let persisted_us = raw.or_else(|| old.get(&t.id).map(|r| r.persisted_us)).unwrap_or(0);
            let event_us = t.time_ms * 1000;
            let behind = cursor.as_ref().is_some_and(|c| t.id <= c.id);
            if behind && raw.is_some() {
                late.push(t.id);
                count("out_of_order_total");
                if cursor.as_ref().is_some_and(|c| event_us < c.event_us) {
                    count("late_total");
                }
            }
            if let Some(c) = cursor.as_ref().filter(|c| t.id > c.id + 1) {
                gap_incident(&mut tx, symbol, (c.id + 1, t.id - 1), c.event_us, event_us)?;
                count("gap_total");
                gap_found = true;
            }
            if worked.insert(t.id) {
                let full = depth >= self.queue_capacity;
                let historical = !full && behind && depth >= self.historical_capacity;
                if full {
                    count("outbox_deferred_total");
                } else if historical {
                    count("outbox_historical_deferred_total");
                }
                depth += i64::from(!full && !historical);
                work.push((t, if full || historical { "DEFERRED" } else { "PENDING" }));
            }
            if !behind {
                let recovery = if gap_found { "GAP_DETECTED".into() } else { cursor.map_or_else(|| "NORMAL".into(), |c| c.recovery) };
                cursor = Some(Cursor { id: t.id, event_us, persisted_us, recovery });
            }
            if !connection.older || known.first_id.is_none_or(|first| t.id > first) || known.gaps.iter().any(|g| g.0 <= t.id && t.id <= g.1) {
                known.add(t.id);
            }
        }
        self.outbox(&mut tx, &work)?;
        if !late.is_empty() && resolve(&mut tx, symbol, &known.gaps, &late)? {
            if let Some(c) = &mut cursor {
                c.recovery = "NORMAL".into();
            }
        }
        if let Some(c) = &cursor {
            write_cursor(&mut tx, symbol, c)?;
        }
        counts.retain(|c| c.1 > 0.0);
        let details: Vec<String> = counts.iter().map(|c| match c.0 {
            "outbox_deferred_total" => format!(r#"{{"worker":"{WORKER}","capacity":{}}}"#, self.queue_capacity),
            "outbox_historical_deferred_total" => format!(r#"{{"worker":"{WORKER}","capacity":{}}}"#, self.historical_capacity),
            _ => "{}".into(),
        }).collect();
        let last_ms = times.last().copied().unwrap_or(0);
        tx.execute(&format!(
            "INSERT INTO ingestion_metrics(metric_name,metric_kind,numeric_value,metadata)
             SELECT t.name,'COUNTER',t.value,t.details::jsonb FROM unnest($2::text[],$3::float8[],$5::text[]) AS t(name,value,details)
             UNION ALL VALUES('queue_depth','GAUGE',$4::float8,'{{}}'::jsonb),('queue_high_water','MAX',$4::float8,'{{}}'::jsonb),
                 ('source_to_store_latency','GAUGE',greatest(0,extract(epoch FROM clock_timestamp()-({FROM_MS}))::float8),'{{}}'::jsonb)
             ON CONFLICT(metric_name) DO UPDATE SET updated_at=clock_timestamp(),metadata=EXCLUDED.metadata,numeric_value=CASE EXCLUDED.metric_kind
                 WHEN 'COUNTER' THEN ingestion_metrics.numeric_value+EXCLUDED.numeric_value
                 WHEN 'MAX' THEN greatest(ingestion_metrics.numeric_value,EXCLUDED.numeric_value) ELSE EXCLUDED.numeric_value END"),
            &[&(last_ms as f64), &counts.iter().map(|c| c.0).collect::<Vec<_>>(), &counts.iter().map(|c| c.1).collect::<Vec<_>>(), &(depth as f64), &details])?;
        if self.left.load(Ordering::Relaxed) {
            return Err(Failure::Moved); // given up meanwhile: the same trades are on their way through a new connection
        }
        tx.commit()?;
        (connection.progress, connection.cursor) = (known, cursor.map(|c| c.id));
        Ok(())
    }

    fn outbox(&self, tx: &mut Transaction, work: &[(&Trade, &str)]) -> Result<(), postgres::Error> {
        let symbol = &self.symbol;
        let (mut boxes, mut keys, mut inputs) = (vec![], vec![], vec![]);
        for (t, _) in work {
            let key = sha(&format!(r#"{{"aggregate_trade_id":{},"data_type":"AGG_TRADE","market":"SPOT","source":"BINANCE","symbol":"{symbol}"}}"#, t.id));
            boxes.push(sha(&format!(r#"{{"idempotency_key":"{key}","worker_name":"{WORKER}"}}"#)));
            keys.push(key);
            inputs.push(sha(&format!(
                r#"{{"aggregate_trade_id":{},"buyer_is_maker":{},"price":{},"quantity":{},"source":"{RAW_SOURCE}","symbol":"{symbol}","trade_time":"{}"}}"#,
                t.id, t.side == Side::Sell, python_float(t.price_f), python_float(t.qty_f), iso(t.time_ms * 1000))));
        }
        tx.execute(
            "INSERT INTO ingestion_outbox(outbox_id,worker_name,idempotency_key,source,market,symbol,data_type,aggregate_trade_id,input_hash,
                 worker_version,max_attempts,status)
             SELECT t.box,$1,t.key,'BINANCE','SPOT',$2,'AGG_TRADE',t.id,t.input,'1.0.0',5,t.status
             FROM unnest($3::text[],$4::text[],$5::bigint[],$6::text[],$7::text[]) AS t(box,key,id,input,status)",
            &[&WORKER, &symbol, &boxes, &keys, &work.iter().map(|w| w.0.id).collect::<Vec<_>>(), &inputs, &work.iter().map(|w| w.1).collect::<Vec<_>>()])?;
        Ok(())
    }
}

impl Store for Direct {
    fn commit(&mut self, batch: &[Trade]) -> Result<(), StoreError> {
        self.with(|c| self.write(c, batch))
    }
    fn progress(&self) -> Result<Progress, StoreError> {
        self.with(|c| Ok(c.progress.clone()))
    }
    fn load(&self, since_ms: i64) -> Result<Vec<Trade>, StoreError> {
        self.with(|c| {
            // The time index is not in id order, so: the first id of that time, then everything from the id before it on.
            let first = first_since(&mut c.client, &self.symbol, since_ms)?;
            c.client.batch_execute("SET statement_timeout=60000")?; // up to a day of trades
            let rows = c.client.query(
                "SELECT r.aggregate_trade_id,floor(extract(epoch FROM trade_time)*1000)::bigint,price,quantity,buyer_is_maker,
                     coalesce(a.available_ms,ceil(extract(epoch FROM ingest_timestamp)*1000)::bigint)
                 FROM agg_trades r LEFT JOIN engine_trade_availability a USING(symbol,aggregate_trade_id)
                 WHERE symbol=$1 AND aggregate_trade_id>=coalesce((SELECT max(aggregate_trade_id) FROM agg_trades WHERE symbol=$1
                     AND aggregate_trade_id<coalesce($2,9223372036854775807)),0) ORDER BY 1", &[&self.symbol, &first])?;
            c.client.batch_execute("SET statement_timeout=5000")?;
            rows.iter().map(|r| {
                let (id, price_f, qty_f) = (r.get(0), r.get::<_, f64>(2), r.get::<_, f64>(3));
                let (Ok(price), Ok(qty)) = (units(&price_f.to_string()), units(&qty_f.to_string())) else { return Err(Failure::Conflict(id)) };
                let side = if r.get(4) { Side::Sell } else { Side::Buy };
                Ok(Trade { id, time_ms: r.get(1), available_ms: r.get(5), price, qty, price_f, qty_f, side })
            }).collect()
        })
    }
}

enum Job {
    Commit(Vec<Trade>),
    Progress,
    Load(i64),
}

enum Answer {
    Done(Result<(), StoreError>),
    Progress(Result<Progress, StoreError>),
    Trades(Result<Vec<Trade>, StoreError>),
}

struct Worker {
    jobs: Sender<Job>,
    answers: Receiver<Answer>,
    left: Arc<AtomicBool>,
}

/// Counts a thread for as long as it lives.
struct Alive(Arc<AtomicUsize>);

impl Drop for Alive {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Relaxed);
    }
}

/// The store, asked through a thread of its own: a database that keeps the connection open and says nothing would hold the
/// caller for ever, and the library knows no time limit for an answer. After the limit the thread is left alone and a new one
/// connects anew. The old one commits nothing once it is left; a commit already on its way is one of the same trades, which
/// changes nothing. Left threads end with their connection, and only a few may wait at a time.
pub struct Postgres {
    url: String,
    symbol: String,
    capacities: (i64, i64),
    worker: RefCell<Option<Worker>>,
    not_before: RefCell<Option<Instant>>,
    threads: Arc<AtomicUsize>,
}

impl Postgres {
    /// The capacities decide, as in Python, which outbox rows wait as DEFERRED (there 50,000 and 1,000).
    pub fn open(url: &str, symbol: &str, queue_capacity: i64, historical_capacity: i64) -> Result<Self, String> {
        let store = Self {
            url: url.into(), symbol: symbol.into(), capacities: (queue_capacity, historical_capacity), worker: RefCell::new(None),
            not_before: RefCell::new(None), threads: Arc::default(),
        };
        *store.worker.borrow_mut() = Some(store.start()?);
        Ok(store)
    }

    fn start(&self) -> Result<Worker, String> {
        let ((jobs, todo), (done, answers), (tell, opened)) = (channel(), channel(), channel());
        let (url, symbol, (queue, historical)) = (self.url.clone(), self.symbol.clone(), self.capacities);
        let waiting = self.threads.load(Ordering::Relaxed);
        if waiting >= MAX_WAITING {
            return Err(format!("database: {waiting} connections still without an answer"));
        }
        let (left, alive) = (Arc::new(AtomicBool::new(false)), Alive(self.threads.clone()));
        self.threads.fetch_add(1, Ordering::Relaxed);
        let gone = left.clone();
        std::thread::spawn(move || {
            let _alive = alive;
            let mut store = match Direct::open(&url, &symbol, queue, historical, gone) {
                Ok(store) => store,
                Err(why) => return drop(tell.send(Err(why))),
            };
            drop(tell.send(Ok(())));
            for job in todo {
                let answer = match job {
                    Job::Commit(batch) => Answer::Done(store.commit(&batch)),
                    Job::Progress => Answer::Progress(store.progress()),
                    Job::Load(since_ms) => Answer::Trades(store.load(since_ms)),
                };
                if done.send(answer).is_err() {
                    return;
                }
            }
        });
        // Connecting reads no trades, so it gets the short limit: meanwhile nothing is computed.
        opened.recv_timeout(ANSWER).unwrap_or_else(|_| Err("database: no answer".into())).map(|()| Worker { jobs, answers, left })
    }

    fn ask(&self, job: Job, wait: Duration) -> Result<Answer, StoreError> {
        if self.not_before.borrow().is_some_and(|t| Instant::now() < t) {
            return Err(StoreError::Unavailable);
        }
        let mut worker = self.worker.borrow_mut();
        if worker.is_none() {
            *worker = self.start().inspect_err(|why| eprintln!("tim-receiver: {why}")).ok();
        }
        let answer = worker.as_ref().and_then(|w| w.jobs.send(job).ok().and_then(|()| w.answers.recv_timeout(wait).ok()));
        if answer.is_none() {
            if let Some(old) = worker.take() {
                old.left.store(true, Ordering::Relaxed);
                eprintln!("tim-receiver: database: no answer within {} s", wait.as_secs());
            }
            *self.not_before.borrow_mut() = Some(Instant::now() + RETRY_AFTER);
        }
        answer.ok_or(StoreError::Unavailable)
    }
}

impl Store for Postgres {
    fn commit(&mut self, batch: &[Trade]) -> Result<(), StoreError> {
        match self.ask(Job::Commit(batch.to_vec()), ANSWER)? {
            Answer::Done(result) => result,
            _ => Err(StoreError::Unavailable),
        }
    }
    fn progress(&self) -> Result<Progress, StoreError> {
        match self.ask(Job::Progress, ANSWER)? {
            Answer::Progress(result) => result,
            _ => Err(StoreError::Unavailable),
        }
    }
    fn load(&self, since_ms: i64) -> Result<Vec<Trade>, StoreError> {
        match self.ask(Job::Load(since_ms), LONG_ANSWER)? {
            Answer::Trades(result) => result,
            _ => Err(StoreError::Unavailable),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn text_like_python() {
        for (value, text) in [(100.0, "100.0"), (0.00001, "1e-05"), (0.0001, "0.0001"), (1.5e-7, "1.5e-07"), (60123.45, "60123.45"),
            (1e16, "1e+16"), (1234567890123456.0, "1234567890123456.0")] {
            assert_eq!(python_float(value), text);
        }
        for (us, text) in [(0, "1970-01-01T00:00:00+00:00"), (1_709_164_799_123_000, "2024-02-28T23:59:59.123000+00:00"),
            (1_709_164_800_000_001, "2024-02-29T00:00:00.000001+00:00"), (1_735_689_599_000_000, "2024-12-31T23:59:59+00:00")] {
            assert_eq!(iso(us), text);
        }
    }

    #[test]
    fn only_a_local_test_database() {
        for url in ["postgresql://127.0.0.1/tim", "postgresql://example.com/tim_engine_test", "postgresql://127.0.0.1", "host=127.0.0.1 hostaddr=10.0.0.1 dbname=tim_engine_test"] {
            assert!(Postgres::open(url, "BTCUSDT", 1, 1).is_err_and(|e| e.starts_with("only a database")), "{url}");
        }
    }
}
