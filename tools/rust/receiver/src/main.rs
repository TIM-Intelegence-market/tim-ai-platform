//! Receives the public Binance spot trades of one symbol live and feeds them to the core (docs/RUST_ENGINE.md).
//!
//!   tim-receiver symbol=BTCUSDT seconds=600 out=/some/new/folder
//!
//! Public market data only: no key, no account, no order. Trades are kept in memory, or with `store=postgres` in the local test
//! database named by TIM_ENGINE_TEST_DATABASE_URL, where a later run continues. Written to
//! `out`: `stream.txt` (what the core was given, readable by `tim-engine`), `states.jsonl` (one state per second, or every
//! `keep`-th of them), `trades.jsonl` (the stored trades since the day of the start began) and `summary.json`. The last two come at the end.
//!
//!   tim-receiver symbol=BTCUSDT store=postgres database=tim service=1
//!
//! With `database=<name>` the trades go to TIM's own database instead: the one on this computer with exactly that name, at
//! the address in TIM_ENGINE_DATABASE_URL. There the store does only what Python's does, and gaps of the store are left to
//! TIM's gap filler. With `service=1` the program runs for the process that started it: for good, without files, with one
//! line per minute on stdout that says how long the trades took (as src/data_ingestion/latency.py writes them), and it
//! ends as soon as that process is gone.
use serde::Deserialize;
use serde_json::value::RawValue;
use std::cell::Cell;
use std::collections::{BTreeMap, VecDeque};
use std::fs::File;
use std::io::{BufWriter, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::sync::atomic::{AtomicI64, Ordering};
use std::sync::mpsc::{sync_channel, Receiver, RecvTimeoutError, SyncSender, TrySendError};
use std::sync::Arc;
use std::thread::JoinHandle;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tim_engine::core::{units, Side, Trade};
use tim_engine::pipeline::{Pipeline, Progress, Source, State, Store, StoreError};
use tim_engine::wire::agg_trade;
use tim_receiver::db::Postgres;
use tungstenite::stream::MaybeTlsStream;
use tungstenite::{Message, WebSocket};

const WS: &str = "wss://stream.binance.com:9443";
const HTTP: &str = "https://api.binance.com";
const BUFFER: usize = 100_000; // like the Python stream: messages waiting before the connection is given up
const HEAL_EVERY: Duration = Duration::from_secs(5);
const CLOSING: Duration = Duration::from_secs(30); // how long the end of a run waits for the network thread to stop
const MAX_BODY: u64 = 2_000_000;
const BUNDLE: usize = 200; // waiting trades that are stored before more are read
const CAPACITIES: (i64, i64) = (50_000, 1_000); // of the outbox, as in Python
const SERVICE_SECONDS: u64 = 10 * 365 * 86_400; // a service has no end of its own: ten years

type Failure = Box<dyn std::error::Error>;

fn now_ms() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_millis() as i64)
}

struct Config {
    symbol: String,
    level: i64,
    seconds: u64,
    /// Seconds between two states that are written down.
    keep: u64,
    out: String,
    /// The database instead of the memory.
    postgres: bool,
    /// The exact name of TIM's own database, instead of a test database.
    database: Option<String>,
    /// For the process that started this one: no files, a line per minute, no end of its own.
    service: bool,
    ws: String,
    http: String,
    stale: Duration,
    /// First pause before a new connection; doubles up to 16 times this.
    backoff: Duration,
}

impl Config {
    fn read(args: impl Iterator<Item = String>) -> Result<Self, String> {
        let mut c = Self {
            symbol: "BTCUSDT".into(), level: units("5")?, seconds: 60, keep: 1, out: String::new(), postgres: false, database: None, service: false,
            ws: WS.into(), http: HTTP.into(), stale: Duration::from_secs(60), backoff: Duration::from_secs(2),
        };
        let mut limited = false;
        for arg in args {
            let (key, value) = arg.split_once('=').ok_or_else(|| format!("expected key=value: {arg:?}"))?;
            let number = || value.parse::<u64>().map_err(|_| format!("not a number: {arg:?}"));
            match key {
                "symbol" => c.symbol = value.to_uppercase(),
                "level" => c.level = units(value)?,
                "seconds" => (c.seconds, limited) = (number()?, true),
                "keep" => c.keep = number()?.max(1),
                "out" => c.out = value.into(),
                "store" if value == "postgres" => c.postgres = true,
                "database" if !value.is_empty() => c.database = Some(value.into()),
                "service" if value == "1" => c.service = true,
                "ws" => c.ws = value.into(),
                "http" => c.http = value.into(),
                "stale_ms" => c.stale = Duration::from_millis(number()?),
                "backoff_ms" => c.backoff = Duration::from_millis(number()?),
                _ => return Err(format!("unknown setting {arg:?}")),
            }
        }
        if !(3..=20).contains(&c.symbol.len()) || !c.symbol.bytes().all(|b| b.is_ascii_alphanumeric()) {
            return Err("invalid symbol".into());
        }
        if (c.database.is_some() || c.service) && !c.postgres {
            return Err("database= and service=1 need store=postgres".into());
        }
        if c.service != c.out.is_empty() {
            return Err(if c.service { "service=1 writes no files: no out=" } else { "out=<new folder> is missing" }.into());
        }
        if c.service && !limited {
            c.seconds = SERVICE_SECONDS;
        }
        // Nothing but the public hosts; a local address is for the tests.
        if !(c.ws == WS || c.ws.starts_with("ws://127.0.0.1:")) || !(c.http == HTTP || c.http.starts_with("http://127.0.0.1:")) {
            return Err("only the public Binance hosts are allowed".into());
        }
        // TIM's own database gets the trades of the real exchange and no others.
        if (c.ws != WS || c.http != HTTP) && c.database.as_deref().is_some_and(|name| !name.starts_with("tim_engine_test")) {
            return Err("a local exchange is for a test database only".into());
        }
        Ok(c)
    }
}

/// What the network thread reports, each with the time it was read from the socket.
enum News {
    Connected,
    Text(i64, Instant, String),
    Lost(String),
}

/// The smallest and the largest id of the trades the network thread read and could hand to nobody, because `news` was
/// full. Such a trade is missing until it is stored, and nothing else tells the run that it exists.
struct LeftOut(AtomicI64, AtomicI64);

impl LeftOut {
    fn new() -> Self {
        Self(AtomicI64::new(i64::MAX), AtomicI64::new(i64::MIN))
    }
    fn add(&self, id: i64) {
        self.0.fetch_min(id, Ordering::Relaxed);
        self.1.fetch_max(id, Ordering::Relaxed);
    }
    fn range(&self) -> Option<(i64, i64)> {
        let (first, last) = (self.0.load(Ordering::Relaxed), self.1.load(Ordering::Relaxed));
        (first <= last).then_some((first, last))
    }
}

/// Reads the socket and nothing else, so that slow work behind it never delays an answer to a ping. The run ends at `end`:
/// from then on it begins no read and hands over nothing, and it ends by itself, so that the run can wait for it and then
/// knows of everything that belongs to it. That is what the reader handed over through `news`, and the trades in `left_out`.
/// A message belongs to the run when the moment the reader notes right after reading it lies before `end`. That moment
/// decides and nothing else: the program knows of no earlier one.
fn listen(c: &Config, news: &SyncSender<News>, left_out: &LeftOut, end: Instant) {
    let url = format!("{}/ws/{}@aggTrade", c.ws, c.symbol.to_lowercase());
    let mut failed = 0u32;
    while Instant::now() < end {
        let mut healthy = false;
        let why = match session(c, &url, news, &mut healthy, left_out, end) {
            Ok(()) => return, // the run is over
            Err(e) => e.to_string(),
        };
        if news.send(News::Lost(why)).is_err() {
            return;
        }
        failed = if healthy { 0 } else { failed + 1 };
        std::thread::sleep((c.backoff * (1 << failed.min(4))).min(end.saturating_duration_since(Instant::now())));
    }
}

fn timeout(socket: &WebSocket<MaybeTlsStream<TcpStream>>, wait: Duration) -> std::io::Result<()> {
    match socket.get_ref() {
        MaybeTlsStream::Plain(s) => s.set_read_timeout(Some(wait)),
        MaybeTlsStream::Rustls(s) => s.get_ref().set_read_timeout(Some(wait)),
        _ => Ok(()),
    }
}

/// Connected by hand: `tungstenite::connect` waits without end for a server that takes the connection and then says nothing.
/// No step waits longer than until the run ends at `end`: neither connecting nor any answer while the two sides greet each
/// other. After that every try fails at once. That is no limit for all of it: looking the name up has none, and several
/// answers in a row can each take what was left when the greeting began. How long the run waits for a reader that is
/// held up like that is `CLOSING`.
fn open(c: &Config, url: &str, end: Instant) -> Result<WebSocket<MaybeTlsStream<TcpStream>>, Failure> {
    let host = c.ws.split_once("://").ok_or("no address")?.1;
    let mut failed: Failure = "no address".into();
    let left = || c.stale.min(Duration::from_secs(10)).min(end.saturating_duration_since(Instant::now()));
    for address in host.to_socket_addrs()? {
        match TcpStream::connect_timeout(&address, left()) {
            Ok(stream) => {
                let wait = left(); // what connecting took is gone; with nothing left the next lines fail, as they should
                stream.set_nodelay(true)?;
                stream.set_read_timeout(Some(wait))?;
                stream.set_write_timeout(Some(wait))?;
                return Ok(tungstenite::client_tls(url, stream).map_err(|e| e.to_string())?.0);
            }
            Err(e) => failed = e.into(),
        }
    }
    Err(failed)
}

fn session(c: &Config, url: &str, news: &SyncSender<News>, healthy: &mut bool, left_out: &LeftOut, end: Instant) -> Result<(), Failure> {
    let mut socket = match open(c, url, end) {
        Ok(socket) => socket,
        Err(_) if Instant::now() >= end => return Ok(()), // nothing was lost: the run ended while the connection was set up
        Err(e) => return Err(e),
    };
    let patience = (c.stale / 4).min(Duration::from_secs(5));
    timeout(&socket, patience)?;
    if Instant::now() >= end || news.send(News::Connected).is_err() {
        return Ok(());
    }
    let mut last = Instant::now();
    loop {
        // No read begins once the run has ended, and none waits for a message longer than until then.
        let left = end.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Ok(());
        }
        if left < patience {
            timeout(&socket, left)?;
        }
        match socket.read() {
            Ok(Message::Text(text)) => {
                // When it was read. A message read at the end of the run or after it is not the run's, like one that comes
                // a moment later: also when the read began in time, and when the reader was only held up between the read
                // and this line. Nothing notes it. The question at the end of the run may bring it, the next start does.
                let (at, clock) = (now_ms(), Instant::now());
                if clock >= end {
                    return Ok(());
                }
                last = clock;
                *healthy = true;
                match news.try_send(News::Text(at, clock, text.to_string())) {
                    Ok(()) => {}
                    Err(TrySendError::Full(_)) => {
                        if let Some((_, trade)) = trade_in(&c.symbol, at, serde_json::from_str(&text).ok(), &text) {
                            left_out.add(trade.id);
                        }
                        return Err("too many unprocessed messages".into());
                    }
                    Err(TrySendError::Disconnected(_)) => return Ok(()),
                }
            }
            Ok(Message::Close(_)) => return Err("closed by the server".into()),
            Ok(_) => {} // a ping is answered by the library with the next read
            Err(tungstenite::Error::Io(e)) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut) => {}
            Err(e) => return Err(e.into()),
        }
        if last.elapsed() > c.stale {
            return Err("no market data".into());
        }
    }
}

/// Older trades by id over REST.
struct Rest {
    agent: ureq::Agent,
    base: String,
    symbol: String,
    /// Told by the exchange to wait.
    not_before: Option<Instant>,
    /// Time of the newest state. What is fetched after it was not available for it, even within the same millisecond.
    last_state: i64,
    asked: u32,
    failed: u32,
}

impl Rest {
    fn get(&mut self, path: &str) -> Result<String, String> {
        if self.not_before.is_some_and(|t| Instant::now() < t) {
            return Err("waiting as told by the exchange".into());
        }
        self.asked += 1;
        let mut answer = self.agent.get(format!("{}{path}", self.base)).call().map_err(|e| e.to_string())?;
        let status = answer.status().as_u16();
        if status == 429 || status == 418 {
            let told = answer.headers().get("retry-after").and_then(|v| v.to_str().ok()).and_then(|v| v.parse().ok());
            self.not_before = Some(Instant::now() + Duration::from_secs(told.unwrap_or(60)));
        }
        if status != 200 {
            return Err(format!("HTTP status {status}"));
        }
        answer.body_mut().with_config().limit(MAX_BODY).read_to_string().map_err(|e| e.to_string())
    }

    fn page(&mut self, first: i64, limit: usize) -> Result<Vec<Trade>, String> {
        let body = self.get(&format!("/api/v3/aggTrades?symbol={}&fromId={first}&limit={limit}", self.symbol))?;
        let at = now_ms().max(self.last_state + 1);
        let rows: Vec<&RawValue> = serde_json::from_str(&body).map_err(|e| e.to_string())?;
        let trades = rows.iter().map(|r| agg_trade(at, r.get())).collect::<Result<Vec<_>, _>>()?;
        if trades.iter().any(|t| t.id < first || t.side == Side::Unknown) || trades.windows(2).any(|w| w[1].id <= w[0].id) {
            return Err("ids below the asked one, not increasing, or a trade without a side".into());
        }
        Ok(trades)
    }

    /// Milliseconds the exchange's clock is ahead of ours, and how uncertain that is.
    fn clock(&mut self) -> Option<(i64, i64)> {
        #[derive(Deserialize)]
        struct Time {
            #[serde(rename = "serverTime")]
            server_time: i64,
        }
        let before = now_ms();
        let time: Time = serde_json::from_str(&self.get("/api/v3/time").ok()?).ok()?;
        let after = now_ms();
        Some((time.server_time - (before + after) / 2, (after - before) / 2))
    }
}

impl Source for Rest {
    fn fetch(&mut self, first: i64, limit: usize) -> Result<Vec<Trade>, String> {
        self.page(first, limit).inspect_err(|e| {
            self.failed += 1;
            eprintln!("{} tim-receiver: older trades from {first}: {e}", now_ms());
        })
    }
}

/// Stand-in for the database: same contract, but gone with the process.
#[derive(Default)]
struct Memory {
    trades: BTreeMap<i64, Trade>,
    progress: Progress,
}

impl Store for Memory {
    fn commit(&mut self, batch: &[Trade]) -> Result<(), StoreError> {
        for t in batch {
            if self.trades.get(&t.id).is_some_and(|old| Trade { available_ms: t.available_ms, ..*old } != *t) {
                return Err(StoreError::Conflict(t.id));
            }
        }
        for t in batch {
            self.trades.entry(t.id).or_insert(*t);
            self.progress.add(t.id);
        }
        Ok(())
    }
    fn progress(&self) -> Result<Progress, StoreError> {
        Ok(self.progress.clone())
    }
    fn load(&self, since_ms: i64) -> Result<Vec<Trade>, StoreError> {
        let first = self.trades.values().position(|t| t.time_ms >= since_ms).unwrap_or(self.trades.len());
        Ok(self.trades.values().skip(first.saturating_sub(1)).copied().collect())
    }
}

/// The store, and when it last told how far it reaches. The core asks that right after every bundle and calls the bundle
/// stored once it knows. What it does after that, like fetching more, is not time those trades waited to be stored.
struct Timed {
    store: Box<dyn Store>,
    told: Cell<Option<Instant>>,
}

impl Store for Timed {
    fn commit(&mut self, batch: &[Trade]) -> Result<(), StoreError> {
        self.store.commit(batch)
    }
    fn progress(&self) -> Result<Progress, StoreError> {
        self.store.progress().inspect(|_| self.told.set(Some(Instant::now())))
    }
    fn load(&self, since_ms: i64) -> Result<Vec<Trade>, StoreError> {
        self.store.load(since_ms)
    }
}

/// Measured values for p50, p95, p99 and the maximum. All of them up to `SAMPLE`; from there on every second one is kept,
/// then every fourth and so on, so that a run of months needs no more memory than one of a day.
#[derive(Default)]
struct Series {
    kept: Vec<f64>,
    /// One of so many values is kept: 2^step.
    step: u32,
    n: u64,
    max: Option<f64>,
}

const SAMPLE: usize = 1 << 20;

impl Series {
    fn push(&mut self, value: f64) {
        if self.n.trailing_zeros() >= self.step {
            if self.kept.len() == SAMPLE {
                // Every second one goes, and from now on only half as many come.
                let mut index = 0;
                self.kept.retain(|_| {
                    index += 1;
                    index % 2 == 1
                });
                self.step += 1;
            }
            if self.n.trailing_zeros() >= self.step {
                self.kept.push(value);
            }
        }
        self.n += 1;
        self.max = Some(self.max.map_or(value, |max| max.max(value)));
    }

    fn spread(mut self) -> serde_json::Value {
        self.kept.sort_by(f64::total_cmp);
        let at = |share: f64| self.kept.get(((self.kept.len() as f64 * share) as usize).min(self.kept.len().saturating_sub(1)));
        serde_json::json!({"n": self.n, "p50": at(0.5), "p95": at(0.95), "p99": at(0.99), "max": self.max})
    }
}

#[derive(Default)]
struct Notes {
    connected: u32,
    lost: Vec<String>,
    unreadable: u32,
    announced_shutdowns: u32,
    /// Exchange trade time to arrival, exchange send time to arrival (ms, by our clock), arrival to computed (µs).
    trade_to_arrival: Series,
    sent_to_arrival: Series,
    arrival_to_state: Series,
    /// Arrival to the confirmed commit (ms).
    arrival_to_stored: Series,
    state: Series,
}

#[derive(Deserialize)]
struct Head<'a> {
    e: &'a str,
    s: Option<&'a str>,
    #[serde(rename = "E")]
    sent_ms: Option<i64>,
    m: Option<bool>,
}

/// A trade of the symbol in a message of the stream with this head, and when the exchange sent it. None for anything else.
fn trade_in(symbol: &str, available: i64, head: Option<Head>, text: &str) -> Option<(i64, Trade)> {
    let sent = head.filter(|h| h.e == "aggTrade" && h.s == Some(symbol) && h.m.is_some()).and_then(|h| h.sent_ms)?;
    Some((sent, agg_trade(available, text).ok()?))
}

/// What one minute of stored trades took, for the line a service writes. Counted like Python's `LatencyLog`: every value
/// is one trade of the stream, by the minute its bundle was stored. Trades that were fetched are only counted: they are
/// old when they come. All in seconds.
#[derive(Default)]
struct Minute {
    minute: i64,
    exchange_to_receive: Vec<f64>,
    receive_to_commit: Vec<f64>,
    exchange_to_commit: Vec<f64>,
    bundles: u64,
    fetched: u64,
}

impl Minute {
    /// As `_quantiles` in latency.py picks and rounds them.
    fn spread(values: &mut [f64]) -> serde_json::Value {
        if values.is_empty() {
            return serde_json::Value::Null;
        }
        values.sort_by(f64::total_cmp);
        let round = |v: f64| (v * 1e4).round() / 1e4;
        let at = |share: f64| round(values[((share * values.len() as f64) as usize).min(values.len() - 1)]);
        serde_json::json!({"p50": at(0.5), "p95": at(0.95), "p99": at(0.99), "max": round(values[values.len() - 1])})
    }

    fn line(&mut self) -> String {
        let nothing = serde_json::Value::Null;
        serde_json::json!({
            "minute": self.minute * 60, "writer": "rust", "trades": self.exchange_to_commit.len(), "bundles": self.bundles,
            "single_path_bundles": 0, "over_2s": self.exchange_to_commit.iter().filter(|v| **v > 2.0).count(), "failed_trades": 0,
            "duplicate_trades": 0, "fetched_trades": self.fetched,
            "exchange_to_receive": Self::spread(&mut self.exchange_to_receive), "receive_to_start": nothing, "start_to_connection": nothing,
            "connection_to_lock": nothing, "lock_to_commit": nothing, "receive_to_commit": Self::spread(&mut self.receive_to_commit),
            "exchange_to_commit": Self::spread(&mut self.exchange_to_commit),
        }).to_string()
    }
}

struct Run {
    pipeline: Pipeline<Timed, Rest>,
    /// Arrival of each waiting trade, in the order of the queue, and whether the stream brought it.
    arrived: VecDeque<(Instant, bool)>,
    stream: Box<dyn Write>,
    states: Box<dyn Write>,
    /// The minute being counted, for a service.
    minute: Option<Minute>,
    notes: Notes,
    symbol: String,
    last_state: i64,
    keep: u64,
    states_made: u64,
}

impl Run {
    /// One message of the stream. Only contradictory data ends the run. What cannot be read is counted and left: if it was
    /// a trade, the next one shows a gap in the ids and it is refetched, and after the last one of a run only the question
    /// at the end brings it, as far as the exchange shows it by then.
    fn message(&mut self, at: i64, clock: Instant, text: &str) -> Result<(), Failure> {
        // Whatever is read after a state was not available for it.
        let available = at.max(self.last_state + 1);
        let head = serde_json::from_str::<Head>(text).ok();
        if head.as_ref().is_some_and(|h| h.e == "serverShutdown") {
            self.notes.announced_shutdowns += 1;
            return Ok(());
        }
        let Some((sent, trade)) = trade_in(&self.symbol, available, head, text) else {
            self.notes.unreadable += 1;
            return Ok(());
        };
        let before = self.pipeline.waiting().count();
        let computed = self.pipeline.receive(&trade)?;
        self.write(before)?;
        self.notes.trade_to_arrival.push((at - trade.time_ms) as f64);
        self.notes.sent_to_arrival.push((at - sent) as f64);
        if computed {
            // A trade left out while overloaded was not computed, also when a fetched one before it made the queue longer.
            self.notes.arrival_to_state.push(clock.elapsed().as_secs_f64() * 1e6);
            // It arrived when it was read, wherever it stands among the waiting ones: fetched trades may have gone in before
            // it and kept ones behind it, and those keep their own moment.
            let own = self.pipeline.waiting().skip(before).position(|t| t.id == trade.id);
            if let Some(own) = own.and_then(|place| self.arrived.get_mut(before + place)) {
                *own = (clock, true);
            }
        }
        Ok(())
    }

    /// The trades the core was given since `before` were waiting. They are written down and get their arrival.
    fn write(&mut self, before: usize) -> Result<(), Failure> {
        for t in self.pipeline.waiting().skip(before) {
            let decimal = |v: i64| format!("{}.{:08}", v / 100_000_000, v % 100_000_000);
            let maker = t.side == Side::Sell;
            writeln!(self.stream, r#"T {} {{"a":{},"p":"{}","q":"{}","T":{},"m":{maker}}}"#, t.available_ms, t.id, decimal(t.price), decimal(t.qty), t.time_ms)?;
        }
        self.arrive();
        Ok(())
    }

    /// Every waiting trade that has no arrival yet arrived when it became available here. For a trade the program fetched
    /// that is the moment the answer came, also when more pages were fetched after it before anybody looked; for one it
    /// had left out while overloaded, the moment it went in.
    fn arrive(&mut self) {
        let (now, clock) = (now_ms(), Instant::now());
        for t in self.pipeline.waiting().skip(self.arrived.len()) {
            let ago = Duration::from_millis((now - t.available_ms).max(0) as u64);
            self.arrived.push_back((clock.checked_sub(ago).unwrap_or(clock), false));
        }
    }

    /// Ask the exchange what is newer than the last known trade: at the end the stream may have lost its last ones.
    fn refresh(&mut self) -> Result<(), Failure> {
        let before = self.pipeline.waiting().count();
        self.pipeline.refresh()?;
        self.write(before)
    }

    /// Store what waits: one bundle, or with `all` as much as the store takes. True when a bundle was stored and more wait. A
    /// long backlog is stored bundle by bundle, so that the news and the state of each second in between are not kept waiting.
    fn store(&mut self, all: bool) -> Result<bool, Failure> {
        while let waiting @ 1.. = self.pipeline.waiting().count() {
            self.arrive(); // what `start` fetched before this run existed
            let batch = waiting.min(BUNDLE);
            // The oldest waiting trades are the ones a bundle takes: when the exchange made each and when it came.
            let times: Vec<(i64, i64)> = self.pipeline.waiting().take(if self.minute.is_some() { batch } else { 0 }).map(|t| (t.time_ms, t.available_ms)).collect();
            if !self.pipeline.flush()? {
                break;
            }
            // Stored is stored: what the core fetched after the store had confirmed is not time these trades waited.
            let confirmed = self.pipeline.store.told.get().unwrap_or_else(Instant::now);
            self.minute_passed()?;
            for (place, (arrival, streamed)) in self.arrived.drain(..batch).enumerate() {
                let waited = confirmed.saturating_duration_since(arrival).as_secs_f64();
                self.notes.arrival_to_stored.push(waited * 1e3);
                let (Some(minute), Some((made, came))) = (self.minute.as_mut(), times.get(place)) else { continue };
                if streamed {
                    let on_the_way = (came - made) as f64 / 1e3;
                    minute.exchange_to_receive.push(on_the_way);
                    minute.receive_to_commit.push(waited);
                    minute.exchange_to_commit.push(on_the_way + waited);
                } else {
                    minute.fetched += 1;
                }
            }
            if let Some(minute) = self.minute.as_mut() {
                minute.bundles += 1;
            }
            self.write(waiting - batch)?; // what was fetched after an overload went into the states as well
            if !all {
                return Ok(self.pipeline.waiting().next().is_some());
            }
        }
        Ok(false)
    }

    /// A service writes the line of a minute once that minute is over, and of one in which nothing was stored none.
    fn minute_passed(&mut self) -> Result<(), Failure> {
        let now = now_ms().div_euclid(60_000);
        let Some(minute) = self.minute.as_mut().filter(|m| m.minute != now) else { return Ok(()) };
        if minute.bundles > 0 {
            // Whoever reads the lines is gone when this fails, and with it the reason to run.
            let mut out = std::io::stdout().lock();
            writeln!(out, "{}", minute.line()).and_then(|()| out.flush()).map_err(|e| format!("nobody takes the line of the minute: {e}"))?;
        }
        *minute = Minute { minute: now, ..Minute::default() };
        Ok(())
    }

    /// Take all that waits in `news`.
    fn rest(&mut self, news: &Receiver<News>) -> Result<(), Failure> {
        while let Ok(next) = news.try_recv() {
            self.news(next)?;
            if self.arrived.len() >= BUNDLE {
                self.store(true)?;
            }
        }
        Ok(())
    }

    /// The end of the run. The reader stops by itself at the agreed moment. Until it has, and once more after, everything it
    /// handed over is taken: what it read last, for example during a slow last commit, and the note it may have been
    /// waiting to hand over behind a full row. True when it has ended: then nothing it read is unknown to the run. False
    /// when it has not, for example because it waits for a server that does not answer: what it reads from then on nobody
    /// takes. `patience` is how long the run waits for it at least, not a limit for the reader: storing what it handed over
    /// can take longer, and a reader that has ended by the time the run looks again has ended.
    fn close(&mut self, news: Receiver<News>, reader: JoinHandle<()>, patience: Duration) -> Result<bool, Failure> {
        let until = Instant::now() + patience;
        while !reader.is_finished() && Instant::now() < until {
            self.rest(&news)?;
            std::thread::sleep(Duration::from_millis(1));
        }
        let ended = reader.is_finished();
        self.rest(&news)?;
        Ok(ended && reader.join().is_ok())
    }

    /// The smallest and the largest id of the trades that were read and taken by nobody: `reader` are those the network
    /// thread could not hand over, the others came late and found no room in the core.
    fn left_out(&self, reader: Option<(i64, i64)>) -> Option<(i64, i64)> {
        match (reader, self.pipeline.left_out()) {
            (Some(a), Some(b)) => Some((a.0.min(b.0), a.1.max(b.1))),
            (a, b) => a.or(b),
        }
    }

    /// Nothing is missing at the end of a run: the exchange's newest answer was the end of what it shows, all of that is
    /// stored, and so is every trade that was read and taken by nobody, `reader` being those of the network thread.
    /// Stored, not computed: a trade with an earlier time than the one before it never goes into a state, and the states
    /// end before it.
    fn whole(&self, last: &State, reader: Option<(i64, i64)>) -> bool {
        let stored = self.left_out(reader).is_none_or(|(first, newest)| self.pipeline.stored(first) && self.pipeline.stored(newest));
        self.pipeline.end_known() && stored && !last.repair_pending && !last.overloaded && last.open_gaps.is_empty() && last.queued == 0
    }

    /// Continue where fetching failed before; without this nothing would try again once nothing waits.
    fn catch_up(&mut self) -> Result<(), Failure> {
        if self.pipeline.waiting().next().is_none() {
            self.pipeline.flush()?;
            self.write(0)?;
        }
        Ok(())
    }

    fn news(&mut self, news: News) -> Result<(), Failure> {
        match news {
            News::Text(at, clock, text) => self.message(at, clock, &text)?,
            News::Connected => self.notes.connected += 1,
            News::Lost(why) => {
                eprintln!("{} tim-receiver: connection lost: {why}", now_ms());
                self.notes.lost.push(why);
            }
        }
        Ok(())
    }

    fn state(&mut self) -> Result<State, Failure> {
        self.last_state = now_ms().max(self.last_state);
        self.pipeline.source.last_state = self.last_state;
        let begun = Instant::now();
        let state = self.pipeline.state(self.last_state)?;
        self.notes.state.push(begun.elapsed().as_secs_f64() * 1e6);
        if self.states_made.is_multiple_of(self.keep) {
            writeln!(self.stream, "S {}", self.last_state)?;
            serde_json::to_writer(&mut self.states, &state)?;
            self.states.write_all(b"\n")?;
        }
        self.states_made += 1;
        if self.states_made.is_multiple_of(60) {
            // A long run that ends unexpectedly still leaves what it was given.
            self.stream.flush()?;
            self.states.flush()?;
        }
        Ok(state)
    }

    fn heal(&mut self) -> Result<(), Failure> {
        writeln!(self.stream, "# rebuilt")?; // from here on the stream alone no longer explains the states
        let before = self.pipeline.waiting().count();
        self.pipeline.heal(now_ms())?;
        // Kept trades that follow the last known one go in now, however long the repair took. They were not available for
        // the newest state, even within the same millisecond.
        self.pipeline.join(now_ms().max(self.last_state + 1))?;
        self.write(before)
    }
}

fn run(c: Config) -> Result<(), Failure> {
    // A service ends with the process that started it. Started by nobody who stays, it would never notice.
    let parent = c.service.then(std::os::unix::process::parent_id);
    if parent == Some(1) {
        return Err("service=1 is for the process that starts and watches this one".into());
    }
    let (seconds, out, service) = (c.seconds, c.out.clone(), c.service);
    if !service {
        std::fs::create_dir(&out).map_err(|e| format!("{out}: {e}"))?; // never writes into an existing folder
    }
    let file = |name: &str| File::create(format!("{out}/{name}")).map(BufWriter::new);
    let written = |name: &str| -> Result<Box<dyn Write>, Failure> { Ok(if service { Box::new(std::io::sink()) } else { Box::new(file(name)?) }) };
    let config = ureq::Agent::config_builder().timeout_global(Some(Duration::from_secs(10))).http_status_as_error(false).build();
    let mut rest = Rest { agent: config.into(), base: c.http.clone(), symbol: c.symbol.clone(), not_before: None, last_state: 0, asked: 0, failed: 0 };
    let clock = rest.clock();
    let store: Box<dyn Store> = if c.postgres {
        let address = if c.database.is_some() { "TIM_ENGINE_DATABASE_URL" } else { "TIM_ENGINE_TEST_DATABASE_URL" };
        let url = std::env::var(address).map_err(|_| format!("{address} is missing"))?;
        Box::new(Postgres::open(&url, &c.symbol, CAPACITIES.0, CAPACITIES.1, c.database.as_deref())?)
    } else {
        Box::new(Memory::default())
    };
    let store = Timed { store, told: Cell::new(None) };
    // What a check of the states needs: the day of the first one and the half hour before it.
    let written_since = (now_ms() - now_ms() % 86_400_000).min(now_ms() - 1_860_000);
    let continued = store.progress().is_ok_and(|p| p.last_id.is_some());
    // In TIM's own database the gaps of the store are the gap filler's.
    let pipeline = Pipeline::begin(store, rest, c.level, BUFFER, now_ms(), c.database.is_none())?;
    let minute = c.service.then(|| Minute { minute: now_ms().div_euclid(60_000), ..Minute::default() });
    let mut run = Run {
        pipeline, arrived: VecDeque::new(), stream: written("stream.txt")?, states: written("states.jsonl")?, minute, notes: Notes::default(),
        symbol: c.symbol.clone(), last_state: 0, keep: c.keep, states_made: 0,
    };
    if continued {
        writeln!(run.stream, "# rebuilt")?; // the stream begins in the middle
    }
    let (sender, news): (_, Receiver<News>) = sync_channel(BUFFER);
    let left_out = Arc::new(LeftOut::new());
    let begun = Instant::now();
    let end = begun + Duration::from_secs(seconds);
    let reader = {
        let left_out = left_out.clone();
        std::thread::spawn(move || listen(&c, &sender, &left_out, end))
    };
    let (mut next_state, mut next_heal) = (begun + Duration::from_secs(1), begun + HEAL_EVERY);
    // A backlog waits and the store takes it: then no time is spent waiting for news.
    let mut backlog = false;
    while Instant::now() < end {
        let wait = if backlog { Duration::ZERO } else { next_state.min(end).saturating_duration_since(Instant::now()) };
        match news.recv_timeout(wait) {
            Ok(first) => {
                run.news(first)?;
                // Whatever arrived during the last commit goes into the next one together.
                for _ in 1..BUNDLE {
                    let Ok(next) = news.try_recv() else { break };
                    run.news(next)?;
                }
            }
            Err(RecvTimeoutError::Timeout) => {}
            // The reader ends by itself when the run is over, and the run may notice that before its own clock says so.
            Err(RecvTimeoutError::Disconnected) if Instant::now() >= end => break,
            Err(RecvTimeoutError::Disconnected) => return Err("the network thread ended".into()),
        }
        // One bundle, then the news again: also when no trade comes in while the store is back.
        backlog = run.store(false)?;
        if Instant::now() >= next_state {
            next_state += Duration::from_secs(1);
            if parent.is_some_and(|parent| std::os::unix::process::parent_id() != parent) {
                return Err("the process that started this one is gone".into());
            }
            run.minute_passed()?;
            let state = run.state()?;
            if (state.repair_pending || state.overloaded || !state.open_gaps.is_empty()) && Instant::now() >= next_heal {
                run.heal()?;
                run.catch_up()?;
                next_heal = Instant::now() + HEAL_EVERY;
            }
        }
    }
    // The run is over, and the reader stops. What it read until then still belongs to the run. That includes a trade it
    // could not hand on: the run is not whole before that one is stored. And without knowing that the reader has ended
    // the run is not whole either.
    let reader_stopped = run.close(news, reader, CLOSING)?;
    if !reader_stopped {
        eprintln!("{} tim-receiver: the network thread did not stop in time", now_ms());
    }
    let left_out = left_out.range();
    run.store(true)?;
    if service {
        // Its time is over, which only a test sets. No report: the lines of the minutes were all there is to say.
        if let Some(minute) = run.minute.as_mut().filter(|m| m.bundles > 0) {
            println!("{}", minute.line());
        }
        return Ok(());
    }
    let (mut summary, mut trades) = (file("summary.json")?, file("trades.jsonl")?);
    // Close what is still open, then a last state, which is always written down. No later trade shows any more that the last ones
    // are missing, so the exchange is asked: a connection can be quiet for a while without being called lost. Without an
    // answer that reaches the end of what it shows the run is not called whole, whatever went well before. The newest
    // answer counts, also one the core asked for itself while it stored what the question had brought.
    run.refresh()?;
    run.store(true)?;
    run.keep = 1;
    let mut last = run.state()?;
    for _ in 0..20 {
        if run.whole(&last, left_out) {
            break;
        }
        run.heal()?;
        run.catch_up()?;
        run.store(true)?;
        // Asked anew every time: an earlier answer says nothing about what follows the trades that came in after it.
        run.refresh()?;
        run.store(true)?;
        std::thread::sleep(Duration::from_millis(200));
        last = run.state()?;
    }
    // A store that cannot be read now may only be away for a moment. The report is written all the same; it says so.
    let stored = run.pipeline.store.load(written_since).map_err(|e| format!("store not readable at the end: {e:?}"));
    let complete = reader_stopped && stored.is_ok() && run.whole(&last, left_out);
    let left_out = run.left_out(left_out);
    let rows = stored.as_deref().unwrap_or_default();
    for t in rows {
        writeln!(trades, "[{},{},{},{},{},{}]", t.id, t.time_ms, t.available_ms, t.price, t.qty, t.side == Side::Sell)?;
    }
    trades.flush()?;
    run.stream.flush()?;
    run.states.flush()?;
    let (n, rest) = (run.notes, &run.pipeline.source);
    let report = serde_json::json!({
        "seconds": begun.elapsed().as_secs_f64(), "trades": stored.as_ref().ok().map(Vec::len),
        "first_id": rows.first().map(|t| t.id), "last_id": rows.last().map(|t| t.id), "waiting": last.queued,
        "complete": complete, "error": stored.as_ref().err(), "reader_stopped": reader_stopped, "left_out": left_out,
        "overloaded": last.overloaded, "repair_pending": last.repair_pending,
        "open_gaps": last.open_gaps, "status": last.live.status, "connected": n.connected, "lost": n.lost, "unreadable": n.unreadable,
        "announced_shutdowns": n.announced_shutdowns, "rest_requests": rest.asked, "rest_failed": rest.failed,
        "exchange_clock_ahead_ms": clock.map(|x| x.0), "clock_uncertain_ms": clock.map(|x| x.1),
        "trade_to_arrival_ms": n.trade_to_arrival.spread(), "sent_to_arrival_ms": n.sent_to_arrival.spread(),
        "arrival_to_computed_us": n.arrival_to_state.spread(), "arrival_to_stored_ms": n.arrival_to_stored.spread(), "state_us": n.state.spread(),
    });
    serde_json::to_writer_pretty(&mut summary, &report)?;
    summary.flush()?;
    println!("{out}/summary.json");
    stored?;
    if !complete {
        return Err("incomplete: trades are missing or not stored, see summary.json".into());
    }
    Ok(())
}

fn main() {
    // Deprecated only for its missing post-quantum key exchange, which public prices do not need.
    #[allow(deprecated)]
    let _ = rustls::crypto::ring::default_provider().install_default();
    if let Err(message) = Config::read(std::env::args().skip(1)).map_err(Failure::from).and_then(run) {
        eprintln!("tim-receiver: {message}");
        std::process::exit(2);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Read;
    use std::net::TcpListener;

    /// An exchange that has every trade up to `newest` and takes `delay` for each answer.
    fn exchange(delay: Duration, newest: i64) -> String {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        std::thread::spawn(move || {
            for mut socket in listener.incoming().flatten() {
                let mut asked = [0; 1024];
                let length = socket.read(&mut asked).unwrap_or(0);
                std::thread::sleep(delay);
                let asked = String::from_utf8_lossy(&asked[..length]).into_owned();
                let number = |name: &str| -> i64 { asked.split(name).nth(1).map_or(0, |rest| rest.split(|c: char| !c.is_ascii_digit()).next().unwrap_or("").parse().unwrap_or(0)) };
                let first = number("fromId=");
                let rows: Vec<String> = (first..first.saturating_add(number("limit=")).min(newest.saturating_add(1))).map(trade).collect();
                let body = format!("[{}]", rows.join(","));
                let _ = write!(socket, "HTTP/1.1 200 OK\r\ncontent-length: {}\r\nconnection: close\r\n\r\n{body}", body.len());
            }
        });
        base
    }

    fn trade(id: i64) -> String {
        trade_at(id, now_ms())
    }

    /// A trade with this trade time.
    fn trade_at(id: i64, time: i64) -> String {
        format!(r#"{{"e":"aggTrade","E":{0},"s":"BTCUSDT","a":{id},"p":"100.0","q":"1.0","T":{time},"m":true}}"#, now_ms())
    }

    /// A stream that sends one trade to whoever connects and then stays quiet: the first of `ids` to the first one, the
    /// next to the next, and the last to everyone after that.
    fn stream(ids: &[i64]) -> String {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = format!("ws://{}", listener.local_addr().unwrap());
        let ids = ids.to_vec();
        std::thread::spawn(move || {
            for (number, socket) in listener.incoming().flatten().enumerate() {
                let id = ids[number.min(ids.len() - 1)];
                std::thread::spawn(move || {
                    let Ok(mut socket) = tungstenite::accept(socket) else { return };
                    let _ = socket.send(Message::text(trade(id)));
                    std::thread::sleep(Duration::from_secs(3));
                });
            }
        });
        address
    }

    /// An exchange that takes every connection and hangs up without a word: no question gets an answer there.
    fn hanging_up() -> String {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        std::thread::spawn(move || listener.incoming().flatten().for_each(drop));
        base
    }

    /// A run without a network thread, with room for `capacity` waiting trades, at an exchange that has every trade at once.
    fn run(capacity: usize) -> Run {
        run_at(exchange(Duration::ZERO, i64::MAX), capacity, false)
    }

    /// A store that takes its time before it confirms: half of it for the commit, half for telling how far it reaches.
    struct Slow(Memory, Duration);

    thread_local! {
        /// When the store of this test last had told how far it reaches.
        static ANSWERED: Cell<Option<Instant>> = const { Cell::new(None) };
    }

    impl Store for Slow {
        fn commit(&mut self, batch: &[Trade]) -> Result<(), StoreError> {
            std::thread::sleep(self.1 / 2);
            self.0.commit(batch)
        }
        fn progress(&self) -> Result<Progress, StoreError> {
            std::thread::sleep(self.1 / 2);
            let progress = self.0.progress();
            ANSWERED.set(Some(Instant::now()));
            progress
        }
        fn load(&self, since_ms: i64) -> Result<Vec<Trade>, StoreError> {
            self.0.load(since_ms)
        }
    }

    /// The same at another exchange. `continued`: the store holds trade 1, as after a restart.
    fn run_at(exchange: String, capacity: usize, continued: bool) -> Run {
        run_with(exchange, capacity, continued, Duration::ZERO)
    }

    /// The same with a store that takes `slow` to confirm a commit.
    fn run_with(exchange: String, capacity: usize, continued: bool, slow: Duration) -> Run {
        static RUNS: AtomicI64 = AtomicI64::new(0); // tests run side by side, and each run writes its own files
        let out = std::env::temp_dir().join(format!("tim-receiver-test-{}-{}", std::process::id(), RUNS.fetch_add(1, Ordering::Relaxed)));
        std::fs::create_dir_all(&out).unwrap();
        let file = |name: &str| BufWriter::new(File::create(out.join(name)).unwrap());
        let rest = Rest { agent: ureq::Agent::config_builder().http_status_as_error(false).build().into(), base: exchange, symbol: "BTCUSDT".into(), not_before: None, last_state: 0, asked: 0, failed: 0 };
        let mut store = Timed { store: Box::new(Slow(Memory::default(), slow)), told: Cell::new(None) };
        if continued {
            store.commit(&[agg_trade(now_ms(), &trade(1)).unwrap()]).unwrap();
        }
        let pipeline = Pipeline::start(store, rest, 500_000_000, capacity, now_ms()).unwrap();
        Run {
            pipeline, arrived: VecDeque::new(), stream: Box::new(file("stream.txt")), states: Box::new(file("states.jsonl")), minute: None,
            notes: Notes::default(), symbol: "BTCUSDT".into(), last_state: 0, keep: 1, states_made: 0,
        }
    }

    /// A trade the program fetched itself arrived when it was fetched. It must not take the arrival of whatever message is
    /// read next: that one may have waited to be read for seconds. (Review of the store, round 4, second reading)
    #[test]
    fn every_waiting_trade_has_an_arrival_of_its_own() {
        let long_ago = Instant::now() - Duration::from_secs(5);
        let recent = |arrival: &(Instant, bool)| arrival.0.duration_since(long_ago) > Duration::from_secs(4);
        // Fetched after an overload, while a bundle was stored.
        let mut after_overload = run(2);
        for id in 1..=3 {
            after_overload.message(now_ms(), long_ago, &trade(id)).unwrap(); // the third finds no room
        }
        assert!(after_overload.store(false).unwrap()); // 1 and 2 are stored, 3 and 4 fetched
        after_overload.message(now_ms(), long_ago, &trade(5)).unwrap();
        assert_eq!(after_overload.pipeline.waiting().map(|t| t.id).collect::<Vec<_>>(), [3, 4]);
        assert!(after_overload.arrived.iter().all(recent), "{:?}", after_overload.arrived);
        // Fetched because the stream left a gap: only the trade of the message itself arrived with it.
        let mut after_gap = run(10);
        after_gap.message(now_ms(), long_ago, &trade(1)).unwrap();
        after_gap.message(now_ms(), long_ago, &trade(4)).unwrap();
        assert_eq!(after_gap.pipeline.waiting().map(|t| t.id).collect::<Vec<_>>(), [1, 2, 3, 4]);
        assert_eq!(after_gap.arrived.iter().map(recent).collect::<Vec<_>>(), [false, true, true, false]);
        assert_eq!(after_gap.arrived.iter().map(|a| a.1).collect::<Vec<_>>(), [true, false, false, true]); // which ones the stream brought
        // A trade that comes late, and the kept one behind it goes in with it. The late one arrived when it was read, also
        // when a state was written while it waited to be looked at; the kept one when it went in.
        let mut late = run_at(exchange(Duration::ZERO, 2), 2, false); // the exchange shows nothing after trade 2
        for id in [1, 2, 4] {
            late.message(now_ms(), long_ago, &trade(id)).unwrap(); // 3 is missing, and 4 finds no room
        }
        assert!(!late.store(false).unwrap()); // 1 and 2 are stored, and nothing can be fetched
        late.state().unwrap();
        late.message(now_ms() - 5000, long_ago, &trade(3)).unwrap();
        assert_eq!(late.pipeline.waiting().map(|t| t.id).collect::<Vec<_>>(), [3, 4]);
        assert_eq!(late.arrived.iter().map(recent).collect::<Vec<_>>(), [false, true]);
        assert_eq!(late.arrived.iter().map(|a| a.1).collect::<Vec<_>>(), [true, false]);
    }

    /// What a service says about a minute: every trade the stream brought with its times, picked and rounded by Python's
    /// rules; what was fetched is only counted. A minute is told once it is over, and one without a stored trade never.
    /// (Production use)
    #[test]
    fn the_line_of_a_minute_counts_like_python() {
        let mut minute = Minute { minute: 29_970_000, bundles: 3, fetched: 7, ..Minute::default() };
        minute.exchange_to_receive = vec![0.4, 0.1, 0.3, 0.2];
        minute.receive_to_commit = vec![0.012_34, 0.000_04, 0.5, 0.25];
        minute.exchange_to_commit = vec![2.000_04, 0.3, 2.5, 0.1];
        let line: serde_json::Value = serde_json::from_str(&minute.line()).unwrap();
        assert_eq!(line, serde_json::json!({
            "minute": 1_798_200_000, "writer": "rust", "trades": 4, "bundles": 3, "single_path_bundles": 0, "over_2s": 2, "failed_trades": 0,
            "duplicate_trades": 0, "fetched_trades": 7,
            "exchange_to_receive": {"p50": 0.3, "p95": 0.4, "p99": 0.4, "max": 0.4},
            "receive_to_commit": {"p50": 0.25, "p95": 0.5, "p99": 0.5, "max": 0.5},
            "exchange_to_commit": {"p50": 2.0, "p95": 2.5, "p99": 2.5, "max": 2.5},
            "receive_to_start": null, "start_to_connection": null, "connection_to_lock": null, "lock_to_commit": null,
        }));
        assert_eq!(Minute::spread(&mut []), serde_json::Value::Null);

        // In a run: 1 and 4 come by the stream, 2 and 3 are fetched for the gap between them.
        let mut run = run(10);
        let now = now_ms().div_euclid(60_000);
        run.minute = Some(Minute { minute: now, ..Minute::default() });
        let came = Instant::now() - Duration::from_millis(250);
        run.message(now_ms(), came, &trade(1)).unwrap();
        run.message(now_ms(), came, &trade(4)).unwrap();
        assert!(!run.store(false).unwrap());
        let minute = run.minute.as_ref().unwrap();
        assert_eq!((minute.bundles, minute.fetched, minute.exchange_to_commit.len(), minute.exchange_to_receive.len()), (1, 2, 2, 2));
        assert!(minute.receive_to_commit.iter().all(|waited| (0.25..5.0).contains(waited)), "{:?}", minute.receive_to_commit);
        for (all, (on_the_way, waited)) in minute.exchange_to_commit.iter().zip(minute.exchange_to_receive.iter().zip(&minute.receive_to_commit)) {
            assert_eq!(*all, on_the_way + waited);
        }
        // The minute is not over: nothing is told, and nothing is forgotten.
        run.minute_passed().unwrap();
        assert_eq!(run.minute.as_ref().map(|m| (m.minute, m.bundles)), Some((now, 1)));
        // It is over: told, and the next one begins empty.
        run.minute.as_mut().unwrap().minute = now - 1;
        run.minute_passed().unwrap();
        assert_eq!(run.minute.as_ref().map(|m| (m.minute, m.bundles, m.fetched, m.exchange_to_commit.len())), Some((now, 0, 0, 0)));
    }

    /// What the program fetches in several pages arrived page by page: the first one has waited while the others came.
    /// Also for what a restart fetched before anybody measured. (Review of the store, round 4, third reading)
    #[test]
    fn a_fetched_page_arrived_when_its_answer_came() {
        let mut run = run_at(exchange(Duration::from_millis(60), i64::MAX), 2500, true); // three pages, 60 ms each
        run.arrive();
        assert_eq!(run.arrived.len(), 2500);
        // Within a page all arrived together, and every page later than the one before it: also the one in the middle.
        let arrived = |trade: usize| run.arrived[trade].0;
        assert_eq!((arrived(0), arrived(1000), arrived(2000)), (arrived(999), arrived(1999), arrived(2499)));
        let waited = [arrived(1000).duration_since(arrived(999)), arrived(2000).duration_since(arrived(1999))];
        assert!(waited.iter().all(|step| *step >= Duration::from_millis(50)), "{waited:?}");
    }

    /// Stored is when the store confirmed: not before it has told how far it reaches, which it does after the commit and
    /// takes its time for, and not later either. What the core does afterwards, here a slow question to the exchange, is
    /// not time the trades waited. Each trade counts from its own arrival. (Review of the store, round 4, third reading;
    /// the lower bound since the fourth, the slow progress since the fifth. Round 5: the test measured how long it took
    /// and looked at the larger value only; now it goes by the order of what happened and by both values)
    #[test]
    fn stored_is_when_the_store_confirmed() {
        let asking = Duration::from_millis(600);
        let mut run = run_with(exchange(asking, i64::MAX), 2, false, Duration::from_millis(120));
        let arrived = [Instant::now() - Duration::from_secs(5), Instant::now() - Duration::from_secs(3), Instant::now()];
        for (id, arrival) in (1..).zip(arrived) {
            run.message(now_ms(), arrival, &trade(id)).unwrap(); // the third finds no room
        }
        assert!(run.store(false).unwrap()); // 1 and 2 are stored, then 3 and 4 are fetched, which takes its time
        let (done, told, answered) = (Instant::now(), run.pipeline.store.told.get().unwrap(), ANSWERED.get().unwrap());
        assert!(answered <= told, "called stored {:?} before the store had told how far it reaches", answered.duration_since(told));
        assert!(done.duration_since(told) >= asking, "called stored only {:?} before the exchange had answered", done.duration_since(told));
        let waited = |arrival: Instant| told.duration_since(arrival).as_secs_f64() * 1e3;
        assert_eq!((run.notes.arrival_to_stored.n, &run.notes.arrival_to_stored.kept), (2, &vec![waited(arrived[0]), waited(arrived[1])]));
    }

    /// A kept trade that goes in after a repair was not available before the repair had ended, however long it took: it
    /// asks the exchange. (Review of the store, round 4, third reading)
    #[test]
    fn a_kept_trade_goes_in_as_of_the_end_of_the_repair() {
        let mut run = run_at(exchange(Duration::from_millis(150), 0), 2, false); // shows nothing, and slowly
        for id in [1, 3, 4] {
            run.message(now_ms(), Instant::now(), &trade(id)).unwrap(); // 2 is missing, and 4 finds no room
        }
        assert!(!run.store(false).unwrap()); // 1 and 3 are stored. Nothing can be fetched, so 4 stays out.
        assert_eq!(run.pipeline.waiting().count(), 0);
        let begun = now_ms();
        run.heal().unwrap(); // asks for 2 in vain, then 4 goes in
        let waiting: Vec<_> = run.pipeline.waiting().map(|t| (t.id, t.available_ms >= begun + 100)).collect();
        assert_eq!(waiting, [(4, true)]);
    }

    /// The network thread read a trade and found no room for it: the connection is given up and the trade is not handed
    /// on. But it was read, and the run has to know which one. It is noted once it is clear that nobody took it, so the
    /// test cannot make room in between. The same happens on the next two connections: of several, the smallest and the
    /// largest stay known, in whatever order they came. (Review of the store, round 4, third and fourth reading. Round 5:
    /// the several were only put into the place they are kept in; now the reader reads them)
    #[test]
    fn a_trade_that_found_no_room_is_known() {
        let args = ["out=unused".to_string(), format!("ws={}", stream(&[7, 3, 9])), "stale_ms=2000".into(), "backoff_ms=50".into()];
        let c = Config::read(args.into_iter()).unwrap();
        let (sender, news) = sync_channel(1); // room for the note that the connection stands, and for nothing after it
        let left_out = Arc::new(LeftOut::new());
        assert_eq!(left_out.range(), None);
        let (noted, end) = (left_out.clone(), Instant::now() + Duration::from_secs(60));
        std::thread::spawn(move || listen(&c, &sender, &noted, end));
        for known in [(7, 7), (3, 7), (3, 9)] {
            let begun = Instant::now();
            while left_out.range() != Some(known) && begun.elapsed() < Duration::from_secs(5) {
                std::thread::sleep(Duration::from_millis(10));
            }
            assert_eq!(left_out.range(), Some(known));
            // Only now there is room again: for the note that the connection was given up, and then for the next one.
            assert!(matches!(news.recv_timeout(Duration::from_secs(1)), Ok(News::Connected)));
            assert!(matches!(news.recv_timeout(Duration::from_secs(1)), Ok(News::Lost(why)) if why == "too many unprocessed messages"));
        }
    }

    /// At the end of the run the network thread stops by itself, also on a quiet connection where it would wait five
    /// seconds for the next message. What it read until then it has handed over, and nothing comes after it. (Review of the
    /// store, round 4, fourth reading: before, it read on while the run took its last messages, and the run could end
    /// between a trade it had read and the note of it)
    #[test]
    fn the_reader_stops_by_itself_when_the_run_ends() {
        // When the reader ended is told by the reader itself. Not before the end, and soon after it: without the end it
        // would wait five seconds for the next message, and ten for the server below. (Round 5: the test took the moment
        // it noticed the end, which is later, and for the second server it did not ask whether that was before the end.
        // Round 6: soon was 300 ms, which a busy machine may not keep; two seconds still tell it from the five)
        let ended = |reader: JoinHandle<Instant>, end: Instant| {
            while !reader.is_finished() && Instant::now() < end + Duration::from_secs(4) {
                std::thread::sleep(Duration::from_millis(5));
            }
            assert!(reader.is_finished(), "the reader did not end");
            let ended = reader.join().unwrap();
            assert!(ended >= end, "ended {:?} before the end", end.duration_since(ended));
            assert!(ended.duration_since(end) < Duration::from_secs(2), "ended {:?} after the end", ended.duration_since(end));
        };
        let args = ["out=unused".to_string(), format!("ws={}", stream(&[7])), "stale_ms=20000".into(), "backoff_ms=50".into()];
        let c = Config::read(args.into_iter()).unwrap();
        let (sender, news) = sync_channel(10);
        let end = Instant::now() + Duration::from_millis(700);
        let reader = std::thread::spawn(move || {
            listen(&c, &sender, &LeftOut::new(), end);
            Instant::now()
        });
        assert!(matches!(news.recv_timeout(Duration::from_secs(1)), Ok(News::Connected)));
        assert!(matches!(news.recv_timeout(Duration::from_secs(1)), Ok(News::Text(..))));
        ended(reader, end);
        assert!(matches!(news.try_recv(), Err(std::sync::mpsc::TryRecvError::Disconnected)));

        // The same while it waits for a server that took the connection and says nothing. Nothing was lost there, so it
        // reports nothing.
        let silent = TcpListener::bind("127.0.0.1:0").unwrap();
        let args = ["out=unused".to_string(), format!("ws=ws://{}", silent.local_addr().unwrap()), "stale_ms=20000".into(), "backoff_ms=50".into()];
        let c = Config::read(args.into_iter()).unwrap();
        let (sender, news) = sync_channel(10);
        let end = Instant::now() + Duration::from_millis(500);
        let reader = std::thread::spawn(move || {
            listen(&c, &sender, &LeftOut::new(), end);
            Instant::now()
        });
        ended(reader, end);
        assert!(matches!(news.try_recv(), Err(std::sync::mpsc::TryRecvError::Disconnected)));
        // It had reached that server and greeted it, so the answer is what it waited for. (Round 6: nothing showed that)
        silent.set_nonblocking(true).unwrap();
        let (mut reached, _) = silent.accept().expect("the reader never connected");
        reached.set_nonblocking(false).unwrap();
        reached.set_read_timeout(Some(Duration::from_secs(1))).unwrap();
        let mut greeting = [0; 4];
        assert!(reached.read_exact(&mut greeting).is_ok() && &greeting == b"GET ", "the reader never greeted");
    }

    /// A read that began before the end of the run can come back after it. Here the first half of a message arrives
    /// before the end and the second half after it, so the read that brings it is under way across the end. That message
    /// is not handed over: it was read after the end, and the moment the reader notes right after a read decides what
    /// belongs to the run. (Review of the store, round 4, fifth reading: the end was only asked before a read. Round 5:
    /// the test sent without a pause and hoped that a read would be under way at the end; now it makes that read. Round 6:
    /// nothing showed that the reader was in that read early enough; now it answers a ping first)
    #[test]
    fn nothing_read_after_the_end_is_handed_over() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let args = ["out=unused".to_string(), format!("ws=ws://{}", listener.local_addr().unwrap()), "stale_ms=20000".into(), "backoff_ms=50".into()];
        let c = Config::read(args.into_iter()).unwrap();
        let (sender, news) = sync_channel(10);
        let end = Instant::now() + Duration::from_millis(2000);
        let server = std::thread::spawn(move || {
            let mut socket = tungstenite::accept(listener.accept().unwrap().0).unwrap();
            socket.send(Message::text(trade(1))).unwrap();
            // The reader answers a ping with its next read. Once the answer is here that read is under way, and it waits
            // for each part of a message as long as was left of the run when it began.
            socket.send(Message::Ping(Default::default())).unwrap();
            socket.get_mut().set_read_timeout(Some(Duration::from_secs(5))).unwrap();
            assert!(matches!(socket.read(), Ok(Message::Pong(_))), "no answer to the ping");
            let reading = Instant::now();
            // The second message by hand, as a server frames a short text, in two halves.
            let text = trade(2);
            let frame = [&[0x81, u8::try_from(text.len()).ok().filter(|length| *length < 126).unwrap()], text.as_bytes()].concat();
            std::thread::sleep(end.saturating_duration_since(Instant::now() + Duration::from_millis(300)));
            socket.get_mut().write_all(&frame[..frame.len() / 2]).unwrap();
            let first_half = Instant::now();
            std::thread::sleep(end.saturating_duration_since(Instant::now()) + Duration::from_millis(150));
            socket.get_mut().write_all(&frame[frame.len() / 2..]).unwrap();
            std::thread::sleep(Duration::from_millis(300)); // the connection stays open while the reader ends
            (reading, first_half)
        });
        let reader = std::thread::spawn(move || listen(&c, &sender, &LeftOut::new(), end));
        let mut read = vec![];
        loop {
            match news.recv_timeout(Duration::from_secs(5)) {
                Ok(News::Text(_, clock, text)) => read.push((clock < end, agg_trade(0, &text).unwrap().id)),
                Ok(_) => {}
                Err(RecvTimeoutError::Disconnected) => break, // the reader has ended
                Err(RecvTimeoutError::Timeout) => panic!("the reader did not end"),
            }
        }
        reader.join().unwrap();
        // The read began with at least 700 ms of the run left: it got the first half 300 ms before the end and waited for
        // the second one, which came 150 ms after the end, up to that long again.
        let (reading, first_half) = server.join().unwrap();
        assert!(reading + Duration::from_millis(700) < end && first_half < end, "the reader or the first half was too late for this test");
        assert_eq!(read, [(true, 1)]);
    }

    /// The row of waiting messages was full at the end, and behind it the reader waited to say that it had given the
    /// connection up. That note belongs to the report: before, exactly it was left unread. (Found by DeepSeek, 24.12.)
    #[test]
    fn the_note_behind_a_full_row_of_messages_is_read_at_the_end() {
        let mut run = run(1);
        let (sender, news) = sync_channel(BUFFER + 1);
        for _ in 0..BUFFER {
            sender.send(News::Connected).unwrap();
        }
        sender.send(News::Lost("too many unprocessed messages".into())).unwrap();
        run.rest(&news).unwrap();
        assert_eq!((run.notes.connected as usize, run.notes.lost), (BUFFER, vec!["too many unprocessed messages".to_string()]));
    }

    /// The same with a reader that really waits: the row is full, and it comes with its note only after the run has ended.
    /// The run waits until the reader has ended and takes what it still hands over. A reader that does not end in time is
    /// told, and the run goes on without it. (Review of the store, round 4, fourth reading: the test above fills a row,
    /// nobody waits in it)
    #[test]
    fn the_end_of_a_run_waits_for_the_reader() {
        let mut run = run(1);
        let (sender, news) = sync_channel(1);
        sender.send(News::Connected).unwrap(); // the row is full
        let reader = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(150)); // still busy when the run ends
            for note in [News::Lost("too many unprocessed messages".into()), News::Connected, News::Connected] {
                sender.send(note).unwrap(); // each waits for room
            }
        });
        assert!(run.close(news, reader, Duration::from_secs(5)).unwrap());
        assert_eq!((run.notes.connected, &run.notes.lost), (3, &vec!["too many unprocessed messages".to_string()]));

        let (sender, news) = sync_channel::<News>(1);
        let reader = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(600));
            drop(sender);
        });
        let begun = Instant::now();
        assert!(!run.close(news, reader, Duration::from_millis(50)).unwrap());
        assert!(begun.elapsed() < Duration::from_millis(400), "{:?}", begun.elapsed());
    }

    /// As long as a trade the reader could hand to nobody is not stored the run is not whole, whatever the exchange says.
    /// That holds for one before the first stored trade as well: nothing would ever fetch it. And without an answer of the
    /// exchange about the end no run is whole. (Review of the store, round 4, third and fourth reading)
    #[test]
    fn a_run_is_not_whole_while_a_trade_that_was_read_is_not_stored() {
        let mut run = run_at(exchange(Duration::ZERO, 4), 7, false); // the exchange has the trades up to 4
        for id in 2..=4 {
            run.message(now_ms(), Instant::now(), &trade(id)).unwrap();
        }
        run.store(true).unwrap();
        let last = run.state().unwrap();
        assert_eq!((last.durable_through, last.queued), (Some(4), 0));
        assert!(!run.whole(&last, None)); // nobody has asked the exchange
        run.refresh().unwrap();
        assert!(run.whole(&last, None) && run.whole(&last, Some((2, 4))) && run.whole(&last, Some((3, 3))));
        assert!(!run.whole(&last, Some((5, 5))) && !run.whole(&last, Some((3, 5))) && !run.whole(&last, Some((1, 3))));
    }

    /// A trade that comes after newer ones while the run still catches up, here after a restart at an exchange that does
    /// not answer: it is stored like at any other time. And one the core could not take because its queue was full counts
    /// like one the reader could not hand over: before the first stored trade nothing fetches it, so the run is not whole.
    /// (Review of the store, round 4, fifth reading: while it caught up or was overloaded the core dropped such a trade
    /// without a note, and the run ended as whole although a trade it had read was missing)
    #[test]
    fn a_late_trade_is_stored_or_the_run_is_not_whole() {
        let mut run = run_at(hanging_up(), 7, true); // no answer there; the store holds trade 1
        assert!(run.pipeline.state(now_ms()).unwrap().overloaded);
        run.message(now_ms(), Instant::now(), &trade(0)).unwrap();
        run.pipeline.source.base = exchange(Duration::ZERO, -1); // it answers again, and shows nothing: the one of the tests would give trade 0 another time
        run.store(true).unwrap();
        run.heal().unwrap();
        run.refresh().unwrap();
        let last = run.state().unwrap();
        assert!(run.pipeline.store.load(0).unwrap().iter().map(|t| t.id).eq(0..=1));
        assert_eq!((run.whole(&last, None), run.left_out(None), run.left_out(Some((0, 0)))), (true, None, Some((0, 0))));

        let mut run = run_at(exchange(Duration::ZERO, 4), 2, false);
        for id in [2, 3, 4, 1] {
            run.message(now_ms(), Instant::now(), &trade(id)).unwrap(); // room for 2 and 3; 4 is kept, and 1 comes last
        }
        run.store(true).unwrap();
        run.refresh().unwrap();
        let last = run.state().unwrap();
        assert_eq!((last.queued, last.overloaded, last.repair_pending, last.open_gaps.len()), (0, false, false, 0));
        assert!(run.pipeline.store.load(0).unwrap().iter().map(|t| t.id).eq(2..=4));
        assert_eq!((run.whole(&last, None), run.left_out(None), run.left_out(Some((3, 5)))), (false, Some((1, 1)), Some((1, 5))));
    }

    /// The last trade of a run has an earlier time than the one before it. It is stored, but it never goes into a state:
    /// the states end before it. The run is whole all the same, also when that trade found no room at first. (Review of
    /// the store, round 4, fourth reading: the run compared what was read with how far the states reach, and such a run
    /// ended as incomplete although nothing was missing)
    #[test]
    fn a_run_is_whole_when_its_last_trade_is_stored_but_too_late_for_the_states() {
        let mut run = run_at(exchange(Duration::ZERO, 3), 7, false);
        let now = now_ms();
        for (id, time) in [(1, now), (2, now), (3, now - 60_000)] {
            run.message(now_ms(), Instant::now(), &trade_at(id, time)).unwrap();
        }
        run.store(true).unwrap();
        run.refresh().unwrap();
        let last = run.state().unwrap();
        assert_eq!((last.durable_through, last.queued, run.pipeline.stored(3)), (Some(2), 0, true));
        assert!(run.whole(&last, None) && run.whole(&last, Some((3, 3))));
    }

    /// (Review of the store, round 4)
    #[test]
    fn a_long_series_stays_small_and_keeps_its_shape() {
        let mut series = Series::default();
        let count = 5 * SAMPLE + 12_345;
        for value in 0..count {
            series.push(value as f64);
        }
        assert!(series.kept.len() <= SAMPLE && series.kept.len() > SAMPLE / 2);
        let spread = series.spread();
        assert_eq!((spread["n"].as_u64(), spread["max"].as_f64()), (Some(count as u64), Some((count - 1) as f64)));
        for (name, share) in [("p50", 0.5), ("p95", 0.95), ("p99", 0.99)] {
            let (got, exact) = (spread[name].as_f64().unwrap(), count as f64 * share);
            assert!((got - exact).abs() < count as f64 * 1e-5, "{name}: {got} instead of {exact}");
        }
    }
}
