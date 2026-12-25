//! The trades in PostgreSQL, in TIM's own tables and by the rules of `DurableIngestionStore` (src/data_ingestion/durable.py).
//!
//! A batch is one transaction and leaves what `ingest_trade` leaves when it gets the same trades one after another: raw rows,
//! outbox, cursor, gap incidents and counters. Two things are added: a filled gap is resolved in the same transaction, and
//! the time a trade became available is kept in a table of its own, because TIM's tables have no place for it.
//!
//! Only for a database on this computer: a test database, or with its exact name the one TIM writes to. For that one the two
//! additions are off, and so is everything else Python's store does not do: no table is created, no incident is closed and
//! no stored trade is read back. `Postgres::open` refuses any other database.
use postgres::error::SqlState;
use postgres::{Client, Config, GenericClient, IsolationLevel, NoTls, Transaction};
use sha2::{Digest, Sha256};
use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::sync::atomic::{AtomicU8, AtomicUsize, Ordering};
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
/// Who has the last word on a commit: the caller still waits for the answer, the worker has begun the commit, or the caller
/// has given up. Changed in one step, so that no commit begins after the caller has left.
const WAITED_FOR: u8 = 0;
const COMMITTING: u8 = 1;
const LEFT: u8 = 2;
const REACH_MS: i64 = 2 * 86_400_000;
const DATABASE_PREFIX: &str = "tim_engine_test";
const QUARANTINED_FOR: Duration = Duration::from_secs(30); // QUARANTINE_COUNT_TTL_SECONDS in durable.py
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

/// The key of the work on a trade, as Python's `outbox_identity` builds it.
fn work_key(symbol: &str, id: i64) -> String {
    sha(&format!(r#"{{"aggregate_trade_id":{id},"data_type":"AGG_TRADE","market":"SPOT","source":"BINANCE","symbol":"{symbol}"}}"#))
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
    /// The rows in quarantine and when they were counted, for TIM's own database.
    quarantined: Option<(Instant, i64)>,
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
    /// `LEFT` once nobody waits for the answer any more: then no further commit begins.
    left: Arc<AtomicU8>,
    /// TIM's own database: nothing but what Python's store does.
    production: bool,
}

impl Direct {
    /// Checks the address only; the database is reached with the first question or by `reach` and `read`. `production` is
    /// the name of the one database that is not a test database and may be written all the same.
    fn open(url: &str, symbol: &str, queue_capacity: i64, historical_capacity: i64, left: Arc<AtomicU8>, production: Option<&str>) -> Result<Self, String> {
        let mut config: Config = url.parse().map_err(|_| "not a PostgreSQL address")?;
        let local = config.get_hosts().iter().all(|h| match h {
            postgres::config::Host::Tcp(name) => LOCAL.contains(&name.as_str()),
            postgres::config::Host::Unix(_) => true,
        });
        if !local || !config.get_hostaddrs().iter().all(|a| a.is_loopback()) {
            return Err("only a database on this computer is allowed".into());
        }
        match production {
            Some(name) if config.get_dbname() != Some(name) => return Err(format!("only a database with the name {name} is allowed")),
            None if !config.get_dbname().is_some_and(|name| name.starts_with(DATABASE_PREFIX)) => {
                return Err(format!("only a database whose name begins with {DATABASE_PREFIX} is allowed"));
            }
            _ => {}
        }
        config.connect_timeout(Duration::from_secs(3)).tcp_user_timeout(Duration::from_secs(5));
        // Whoever stops in the middle of a transaction holds TIM's lock; the server ends that after 10 s.
        config.options("-c statement_timeout=5000 -c idle_in_transaction_session_timeout=10000 -c timezone=UTC").application_name("tim-receiver");
        Ok(Self {
            config, symbol: symbol.into(), queue_capacity, historical_capacity, connection: RefCell::new(None), not_before: RefCell::new(None), left,
            production: production.is_some(),
        })
    }

    /// Reaches the database. No trade is read for that.
    fn reach(&self) -> Result<Client, postgres::Error> {
        self.config.connect(NoTls)
    }

    /// Reads where the store stands: on a large table the slow part of connecting.
    fn read(&self, mut client: Client) -> Result<(), postgres::Error> {
        if !self.production {
            client.batch_execute(AVAILABILITY)?;
        }
        let (progress, older, cursor) = progress(&mut client, &self.symbol)?;
        *self.connection.borrow_mut() = Some(Connection { client, progress, older, cursor, quarantined: None });
        Ok(())
    }

    /// Runs with a connection. After any failure the connection is dropped, and with it what was believed to be stored.
    fn with<T>(&self, work: impl FnOnce(&mut Connection) -> Result<T, Failure>) -> Result<T, StoreError> {
        if self.not_before.borrow().is_some_and(|t| Instant::now() < t) {
            return Err(StoreError::Unavailable);
        }
        let mut result = Ok(());
        if self.connection.borrow().is_none() {
            result = self.reach().and_then(|client| self.read(client)).map_err(Failure::from);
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
                    if lasting(&error) {
                        return StoreError::Broken(explain(&error));
                    }
                    *self.not_before.borrow_mut() = Some(Instant::now() + RETRY_AFTER);
                    StoreError::Unavailable
                }
            }
        })
    }
}

/// Wrong data, a broken rule of a table, a table that is not there or may not be read, a wrong password, a role, a database
/// or a schema that is not there: the same again whenever it is tried. Anything else may pass: a timeout, a full disk, a
/// server that is starting, a trade from the future on a slow clock.
fn lasting(error: &postgres::Error) -> bool {
    error.code().is_some_and(|c| ["22", "23", "28", "3D", "3F", "42"].iter().any(|class| c.code().starts_with(class)))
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
    tx.batch_execute("SET LOCAL statement_timeout=60000")?; // from the first question on: a busy table makes that one wait as well
    let newest = tx.query_opt(
        "SELECT floor(extract(epoch FROM trade_time)*1000)::bigint FROM agg_trades WHERE symbol=$1 ORDER BY aggregate_trade_id DESC LIMIT 1", &[&symbol])?;
    let first = match newest {
        Some(row) => first_since(&mut tx, symbol, row.get::<_, i64>(0) - REACH_MS)?,
        None => None,
    };
    let ends = tx.query_one(
        "SELECT max(aggregate_trade_id),coalesce(min(aggregate_trade_id)<$2,false) FROM agg_trades WHERE symbol=$1", &[&symbol, &first])?;
    let gaps = tx.query(
        "SELECT before+1,id-1 FROM (SELECT aggregate_trade_id AS id,lag(aggregate_trade_id) OVER (ORDER BY aggregate_trade_id) AS before
         FROM agg_trades WHERE symbol=$1 AND aggregate_trade_id>=coalesce((SELECT max(aggregate_trade_id) FROM agg_trades
             WHERE symbol=$1 AND aggregate_trade_id<$2),$2)) AS t WHERE before<id-1 ORDER BY id", &[&symbol, &first])?;
    // As `read_cursor` sees it: a cursor row counts also without a number.
    let cursor = tx.query_one(
        "WITH c AS (SELECT last_aggregate_trade_id AS id FROM ingestion_cursors WHERE source='BINANCE' AND market='SPOT' AND symbol=$1
             AND data_type='AGG_TRADE')
         SELECT CASE WHEN EXISTS(SELECT 1 FROM c) THEN (SELECT id FROM c) ELSE (SELECT max(aggregate_trade_id) FROM agg_trades WHERE symbol=$1) END",
        &[&symbol])?.get(0);
    tx.commit()?;
    Ok((Progress { first_id: first, last_id: ends.get(0), gaps: gaps.iter().map(|r| (r.get(0), r.get(1))).collect() }, ends.get(1), cursor))
}

const US: &str = "(extract(epoch FROM last_event_time)*1000000)::bigint,(extract(epoch FROM last_persisted_at)*1000000)::bigint";

/// The cursor, and the recovery state to go on with where it names no trade yet.
fn read_cursor(tx: &mut Transaction, symbol: &str) -> Result<(Option<Cursor>, String), postgres::Error> {
    let row = tx.query_opt(&format!(
        "SELECT last_aggregate_trade_id,{US},recovery_state FROM ingestion_cursors
         WHERE source='BINANCE' AND market='SPOT' AND symbol=$1 AND data_type='AGG_TRADE' FOR UPDATE"), &[&symbol])?;
    if let Some(row) = row {
        // TIM writes a cursor without a number for a symbol without trades. As in Python it then counts as it is, whatever
        // came into the table past it: the next trade is the first one for the cursor.
        let recovery: String = row.get(3);
        let id: Option<i64> = row.get(0);
        return Ok((id.map(|id| Cursor { id, event_us: row.get(1), persisted_us: row.get(2), recovery: recovery.clone() }), recovery));
    }
    // Trades from before there was a cursor.
    let newest = tx.query_opt(
        "SELECT aggregate_trade_id,(extract(epoch FROM trade_time)*1000000)::bigint,(extract(epoch FROM ingest_timestamp)*1000000)::bigint
         FROM agg_trades WHERE symbol=$1 ORDER BY aggregate_trade_id DESC LIMIT 1", &[&symbol])?;
    Ok((newest.map(|r| Cursor { id: r.get(0), event_us: r.get(1), persisted_us: r.get(2), recovery: "NORMAL".into() }), "NORMAL".into()))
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
    // The count is TIM's own condition and keeps an incident before the first stored trade open. So is the status: what
    // somebody declared beyond repair meanwhile stays that.
    let closed = if filled.is_empty() { 0 } else {
        tx.execute(
            "UPDATE ingestion_gap_incidents g SET status='RESOLVED',resolved_at=clock_timestamp(),updated_at=clock_timestamp(),last_error=NULL
             WHERE gap_id=ANY($1) AND status IN ('OPEN','CATCHING_UP') AND (SELECT count(*) FROM agg_trades r WHERE r.symbol=g.symbol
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
        let (mut cursor, blank) = read_cursor(&mut tx, symbol)?;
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
            // By the key, as Python asks: TIM's table has an index for that and none for the number of the trade.
            let keys: Vec<String> = ids.iter().map(|id| work_key(symbol, *id)).collect();
            let rows = tx.query("SELECT aggregate_trade_id FROM ingestion_outbox WHERE worker_name=$1 AND idempotency_key=ANY($2)", &[&WORKER, &keys])?;
            worked = rows.iter().map(|r| r.get::<_, i64>(0)).collect();
        }
        if !self.production {
            // Only for new rows: one that Python stored was available then, not now.
            let (arrived, available): (Vec<i64>, Vec<i64>) = batch.iter().filter(|t| new.contains_key(&t.id)).map(|t| (t.id, t.available_ms)).unzip();
            tx.execute(
                "INSERT INTO engine_trade_availability(symbol,aggregate_trade_id,available_ms)
                 SELECT $1,t.id,t.ms FROM unnest($2::bigint[],$3::bigint[]) AS t(id,ms) ON CONFLICT DO NOTHING",
                &[&symbol, &arrived, &available])?;
        }

        // From here on trade by trade what `ingest_trade` decides, written at the end.
        // Counted anew each time, as in Python: a worker and the writers of other symbols change it, too.
        // In two parts, as Python's `_active_depth` counts: the first has a small index of its own. The rows in quarantine
        // are only in an index that also holds every DEFERRED row, millions in TIM's own database, and change rarely:
        // there the number is kept for as long as Python keeps it.
        let claimable: i64 = tx.query_one("SELECT count(*) FROM ingestion_outbox WHERE status IN ('PENDING','RETRY','PROCESSING')", &[])?.get(0);
        let quarantined = match connection.quarantined.filter(|(at, _)| self.production && at.elapsed() < QUARANTINED_FOR) {
            Some((_, rows)) => rows,
            None => {
                let rows: i64 = tx.query_one("SELECT count(*) FROM ingestion_outbox WHERE status='QUARANTINED'", &[])?.get(0);
                connection.quarantined = Some((Instant::now(), rows));
                rows
            }
        };
        let mut depth = claimable + quarantined;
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
                let recovery = if gap_found { "GAP_DETECTED".into() } else { cursor.map_or_else(|| blank.clone(), |c| c.recovery) };
                cursor = Some(Cursor { id: t.id, event_us, persisted_us, recovery });
            }
            if !connection.older || known.first_id.is_none_or(|first| t.id > first) || known.gaps.iter().any(|g| g.0 <= t.id && t.id <= g.1) {
                known.add(t.id);
            }
        }
        self.outbox(&mut tx, &work)?;
        // In TIM's own database an incident is closed by TIM's gap filler alone: it checks the whole range and then has
        // the candles of those minutes built anew, which nobody would do for an incident closed here.
        if !late.is_empty() && !self.production {
            // Closing incidents counts trades, which takes long for an old, wide gap. It gets a short limit of its own and is
            // left undone when that is not enough: the trades of this bundle are stored either way.
            let mut part = tx.savepoint("incidents")?;
            part.batch_execute("SET LOCAL statement_timeout=2000")?;
            match resolve(&mut part, symbol, &known.gaps, &late) {
                Ok(all_closed) => {
                    part.commit()?;
                    if let Some(c) = cursor.as_mut().filter(|_| all_closed) {
                        c.recovery = "NORMAL".into();
                    }
                }
                Err(Failure::Database(slow)) if slow.code() == Some(&SqlState::QUERY_CANCELED) => {
                    eprintln!("tim-receiver: database: incidents stay open: {}", explain(&slow));
                    part.rollback()?;
                }
                Err(other) => return Err(other),
            }
            tx.batch_execute("SET LOCAL statement_timeout TO DEFAULT")?;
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
        if self.left.compare_exchange(WAITED_FOR, COMMITTING, Ordering::SeqCst, Ordering::SeqCst).is_err() {
            return Err(Failure::Moved); // given up meanwhile: the same trades are on their way through a new connection
        }
        let committed = tx.commit();
        let _ = self.left.compare_exchange(COMMITTING, WAITED_FOR, Ordering::SeqCst, Ordering::SeqCst);
        committed?;
        (connection.progress, connection.cursor) = (known, cursor.map(|c| c.id));
        Ok(())
    }

    fn outbox(&self, tx: &mut Transaction, work: &[(&Trade, &str)]) -> Result<(), postgres::Error> {
        let symbol = &self.symbol;
        let (mut boxes, mut keys, mut inputs) = (vec![], vec![], vec![]);
        for (t, _) in work {
            let key = work_key(symbol, t.id);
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
        if self.production {
            // Nothing is read back there: the states begin anew with every start and are shown to nobody, and a day of
            // trades read from TIM's large table at every start and every rebuild would be work for nothing.
            return Ok(vec![]);
        }
        self.with(|c| {
            c.client.batch_execute("SET statement_timeout=60000")?; // up to a day of trades, and a first question that may wait
            // The time index is not in id order, so: the first id of that time, then everything from the id before it on.
            let first = first_since(&mut c.client, &self.symbol, since_ms)?;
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
    left: Arc<AtomicU8>,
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
/// connects anew. In the old one no commit begins once it is left. One that had begun by then may still count: its trades go
/// once more through the new connection, which changes nothing. Left threads end with their connection, and only a few
/// may wait at a time. If those never end, the store gives up for good: nothing but a new start gets rid of them.
pub struct Postgres {
    url: String,
    symbol: String,
    capacities: (i64, i64),
    production: Option<String>,
    worker: RefCell<Option<Worker>>,
    not_before: RefCell<Option<Instant>>,
    threads: Arc<AtomicUsize>,
    /// How long an answer may take, and one that reads many trades.
    wait: Duration,
    long: Duration,
    /// Since when no new thread may start.
    full_since: RefCell<Option<Instant>>,
}

impl Postgres {
    /// The capacities decide, as in Python, which outbox rows wait as DEFERRED (there 50,000 and 1,000). `production` is the
    /// exact name of TIM's own database, for the one use that is not a test; without it only a test database is taken.
    pub fn open(url: &str, symbol: &str, queue_capacity: i64, historical_capacity: i64, production: Option<&str>) -> Result<Self, String> {
        let store = Self {
            url: url.into(), symbol: symbol.into(), capacities: (queue_capacity, historical_capacity), production: production.map(String::from), worker: RefCell::new(None),
            not_before: RefCell::new(None), threads: Arc::default(), wait: ANSWER, long: LONG_ANSWER, full_since: RefCell::new(None),
        };
        *store.worker.borrow_mut() = Some(store.start().map_err(|(why, _)| why)?);
        Ok(store)
    }

    /// A thread with a connection that knows where the store stands. Otherwise why not, and whether that stays so.
    fn start(&self) -> Result<Worker, (String, bool)> {
        let ((jobs, todo), (done, answers), (tell, told)) = (channel(), channel(), channel());
        let (url, symbol, (queue, historical), production) = (self.url.clone(), self.symbol.clone(), self.capacities, self.production.clone());
        let (left, alive) = (Arc::new(AtomicU8::new(WAITED_FOR)), Alive(self.threads.clone()));
        self.threads.fetch_add(1, Ordering::Relaxed);
        let gone = left.clone();
        std::thread::spawn(move || {
            let _alive = alive;
            let said = |e: postgres::Error| (format!("database: {}", explain(&e)), lasting(&e));
            let reached = Direct::open(&url, &symbol, queue, historical, gone, production.as_deref()).map_err(|why| (why, true))
                .and_then(|store| store.reach().map(|client| (store, client)).map_err(said));
            let (mut store, client) = match reached {
                Ok(both) => both,
                Err(why) => return drop(tell.send(Err(why))),
            };
            drop(tell.send(Ok(())));
            let read = store.read(client).map_err(said);
            if read.is_err() | tell.send(read).is_err() {
                return;
            }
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
        // Reaching the database reads no trades, so it gets the short limit: meanwhile nothing is computed. Reading where the
        // store stands goes through two days of trades and gets the long one.
        let answer = |wait: Duration| told.recv_timeout(wait).unwrap_or_else(|_| Err(("database: no answer".into(), false)));
        answer(self.wait).and_then(|()| answer(self.long)).map(|()| Worker { jobs, answers, left })
    }

    /// A new worker, unless too many old ones still wait. Those cannot be ended from here. Every statement and every idle
    /// transaction has its limit on the server, so whoever still waits after the long limit waits for good.
    fn again(&self) -> Result<Option<Worker>, StoreError> {
        let waiting = self.threads.load(Ordering::Relaxed);
        let mut full_since = self.full_since.borrow_mut();
        if waiting < MAX_WAITING {
            *full_since = None;
            return match self.start() {
                Ok(worker) => Ok(Some(worker)),
                Err((why, true)) => Err(StoreError::Broken(why)), // as on a connection that was not given up
                Err((why, false)) => {
                    eprintln!("tim-receiver: {why}");
                    Ok(None)
                }
            };
        }
        if full_since.get_or_insert_with(Instant::now).elapsed() > self.long {
            return Err(StoreError::Broken(format!("{waiting} connections to the database hang without an end, only a new start gets rid of them")));
        }
        eprintln!("tim-receiver: database: {waiting} connections still without an answer");
        Ok(None)
    }

    fn ask(&self, job: Job, wait: Duration) -> Result<Answer, StoreError> {
        if self.not_before.borrow().is_some_and(|t| Instant::now() < t) {
            return Err(StoreError::Unavailable);
        }
        let mut worker = self.worker.borrow_mut();
        if worker.is_none() {
            *worker = self.again()?;
        }
        let answer = worker.as_ref().and_then(|w| w.jobs.send(job).ok().and_then(|()| w.answers.recv_timeout(wait).ok()));
        if answer.is_none() {
            if let Some(old) = worker.take() {
                old.left.store(LEFT, Ordering::SeqCst);
                eprintln!("tim-receiver: database: no answer within {} s", wait.as_secs());
            }
            *self.not_before.borrow_mut() = Some(Instant::now() + RETRY_AFTER);
        }
        answer.ok_or(StoreError::Unavailable)
    }
}

impl Store for Postgres {
    fn commit(&mut self, batch: &[Trade]) -> Result<(), StoreError> {
        match self.ask(Job::Commit(batch.to_vec()), self.wait)? {
            Answer::Done(result) => result,
            _ => Err(StoreError::Unavailable),
        }
    }
    fn progress(&self) -> Result<Progress, StoreError> {
        match self.ask(Job::Progress, self.wait)? {
            Answer::Progress(result) => result,
            _ => Err(StoreError::Unavailable),
        }
    }
    fn load(&self, since_ms: i64) -> Result<Vec<Trade>, StoreError> {
        match self.ask(Job::Load(since_ms), self.long)? {
            Answer::Trades(result) => result,
            _ => Err(StoreError::Unavailable),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::{TcpListener, TcpStream};
    use std::sync::Mutex;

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

    /// A database that takes every connection and never says a word, as behind a broken proxy. They hang until the sockets
    /// that are kept here are dropped.
    fn mute() -> (Postgres, Arc<Mutex<Vec<TcpStream>>>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("postgresql://tim@127.0.0.1:{}/tim_engine_test_mute", listener.local_addr().unwrap().port());
        let kept = Arc::new(Mutex::new(vec![]));
        let keep = kept.clone();
        std::thread::spawn(move || listener.incoming().flatten().for_each(|socket| keep.lock().unwrap().push(socket)));
        let store = Postgres {
            url, symbol: "BTCUSDT".into(), capacities: (1, 1), production: None, worker: RefCell::new(None), not_before: RefCell::new(None), threads: Arc::default(),
            wait: Duration::from_millis(100), long: Duration::from_millis(700), full_since: RefCell::new(None),
        };
        (store, kept)
    }

    /// Asked at once, without the pause between two tries.
    fn ask(store: &Postgres) -> Result<Progress, StoreError> {
        *store.not_before.borrow_mut() = None;
        store.progress()
    }

    /// (Review of the store, round 4)
    #[test]
    fn hanging_connections_stay_few_and_end_the_store_when_they_never_end() {
        let (store, kept) = mute();
        let hanging = || store.threads.load(Ordering::Relaxed);
        for _ in 0..10 {
            assert_eq!(ask(&store), Err(StoreError::Unavailable));
            assert!(hanging() <= MAX_WAITING);
        }
        assert_eq!((hanging(), kept.lock().unwrap().len()), (MAX_WAITING, MAX_WAITING));
        // They end with their connections, and then a new try is made.
        kept.lock().unwrap().clear();
        let until = Instant::now() + Duration::from_secs(5);
        while hanging() > 0 && Instant::now() < until {
            std::thread::sleep(Duration::from_millis(10));
        }
        assert_eq!((hanging(), ask(&store), hanging()), (0, Err(StoreError::Unavailable), 1));
        // These never end: after the long limit nothing but a new start helps, and the store says so.
        for _ in 0..5 {
            assert_eq!(ask(&store), Err(StoreError::Unavailable));
        }
        std::thread::sleep(store.long + Duration::from_millis(50));
        assert!(matches!(ask(&store), Err(StoreError::Broken(why)) if why.starts_with("4 connections to the database hang")));
    }

    /// A database that refuses every connection for this reason, a SQLSTATE.
    fn refusing(state: &'static str) -> Postgres {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("postgresql://tim@127.0.0.1:{}/tim_engine_test_refusing", listener.local_addr().unwrap().port());
        std::thread::spawn(move || {
            for mut socket in listener.incoming().flatten() {
                let _ = socket.read(&mut [0; 1024]); // whoever comes says who it is and what it wants
                let said = format!("SFATAL\0VFATAL\0C{state}\0Mrefused\0\0");
                let _ = socket.write_all(&[b"E".as_slice(), &(said.len() as u32 + 4).to_be_bytes(), said.as_bytes()].concat());
            }
        });
        Postgres {
            url, symbol: "BTCUSDT".into(), capacities: (1, 1), production: None, worker: RefCell::new(None), not_before: RefCell::new(None), threads: Arc::default(),
            wait: Duration::from_secs(5), long: Duration::from_secs(5), full_since: RefCell::new(None),
        }
    }

    /// A wrong password, a role or a database that is gone: no new try brings them back, so the store says so at the first
    /// one. Before, it asked again every second for ever. A server that is starting or full is waited for as before.
    /// (Review of the store, round 4, third reading)
    #[test]
    fn what_refuses_a_connection_for_good_is_told_apart_from_what_passes() {
        for state in ["28P01", "28000", "3D000", "3F000", "42501"] {
            assert!(matches!(ask(&refusing(state)), Err(StoreError::Broken(why)) if why.ends_with(&format!("refused ({state})"))), "{state}");
        }
        for state in ["57P03", "53300", "53100", "08006"] {
            assert_eq!(ask(&refusing(state)), Err(StoreError::Unavailable), "{state}");
        }
    }

    #[test]
    fn only_a_local_test_database() {
        for url in ["postgresql://127.0.0.1/tim", "postgresql://example.com/tim_engine_test", "postgresql://127.0.0.1", "host=127.0.0.1 hostaddr=10.0.0.1 dbname=tim_engine_test"] {
            assert!(Postgres::open(url, "BTCUSDT", 1, 1, None).is_err_and(|e| e.starts_with("only a database")), "{url}");
        }
    }

    /// TIM's own database is taken only by its exact name, and only on this computer. A test database is none of that
    /// name. Port 1: nobody listens there, so the one address that passes is refused by the computer and not by the store.
    #[test]
    fn the_production_database_only_by_its_exact_name() {
        for url in ["postgresql://127.0.0.1:1/tim2", "postgresql://127.0.0.1:1/tim_engine_test", "postgresql://127.0.0.1:1", "postgresql://example.com/tim",
            "host=127.0.0.1 hostaddr=10.0.0.1 dbname=tim"] {
            assert!(Postgres::open(url, "BTCUSDT", 1, 1, Some("tim")).is_err_and(|e| e.starts_with("only a database")), "{url}");
        }
        for url in ["postgresql://127.0.0.1:1/tim", "host=127.0.0.1 port=1 user=tim password='a b\\\'c' dbname=tim"] {
            assert!(Postgres::open(url, "BTCUSDT", 1, 1, Some("tim")).is_err_and(|e| e.starts_with("database: ")), "{url}");
        }
    }
}
