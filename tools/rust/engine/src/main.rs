//! Replays a recorded stream from stdin and prints closed candles, holes and requested snapshots as JSON lines.
//!
//!   T <available_ms> {"a":1,"p":"100.10","q":"0.5","T":1700000000000,"m":true}   one trade (extra keys are ignored)
//!   S <now_ms>                                                                  one snapshot
//!
//! `tim-engine book` replays depth messages instead: `E <event json>`, `N <snapshot json>`, `X` for a lost connection.
//!
//! `m` missing or null is an unknown aggressor side. Anything the engine cannot represent exactly ends with exit code 2,
//! then the Python reference decides (same rule as tools/rust/aggreduce).

use std::io::{BufRead, BufWriter, Write};
use tim_engine::book::Book;
use tim_engine::core::{units, Engine};
use tim_engine::wire::agg_trade;

fn number(text: &str) -> Result<i64, String> {
    text.parse().map_err(|_| format!("not a time in ms: {text:?}"))
}

/// Every line of stdin through `step`; an error names its line.
fn each_line(mut step: impl FnMut(&str, &mut dyn Write) -> Result<(), String>) -> Result<(), String> {
    let mut out = BufWriter::new(std::io::stdout().lock());
    let mut input = std::io::stdin().lock();
    let mut line = String::new();
    let mut number_of_line = 0u64;
    while { line.clear(); input.read_line(&mut line).map_err(|e| e.to_string())? > 0 } {
        number_of_line += 1;
        step(line.trim_end(), &mut out).map_err(|e| format!("line {number_of_line}: {e}"))?;
    }
    out.flush().map_err(|e| e.to_string())
}

fn print(out: &mut dyn Write, row: &impl serde::Serialize) -> Result<(), String> {
    serde_json::to_writer(&mut *out, row).map_err(|e| e.to_string())?;
    out.write_all(b"\n").map_err(|e| e.to_string())
}

fn run(level: &str) -> Result<(), String> {
    let mut engine = Engine::new(units(level)?)?;
    each_line(|line, out| {
        let (kind, rest) = line.split_once(' ').ok_or("expected 'T' or 'S'")?;
        match kind {
            "T" => {
                let (available, json) = rest.split_once(' ').ok_or("expected 'T <available_ms> <json>'")?;
                engine.trade(&agg_trade(number(available)?, json)?)?.iter().try_for_each(|row| print(out, row))
            }
            "S" => print(out, &engine.snapshot(number(rest)?)?),
            _ => Err("expected 'T' or 'S'".into()),
        }
    })
}

fn run_book() -> Result<(), String> {
    let mut book = Book::default();
    each_line(|line, out| {
        let (kind, json) = line.split_once(' ').unwrap_or((line, ""));
        let read = |e: serde_json::Error| e.to_string();
        let result = match kind {
            "E" => book.event(serde_json::from_str(json).map_err(read)?)?,
            "N" => book.snapshot(&serde_json::from_str(json).map_err(read)?).map(|()| "snapshot")?,
            "X" => {
                book.invalidate();
                "lost"
            }
            _ => return Err("expected 'E', 'N' or 'X'".into()),
        };
        print(out, &(result, book.needs_snapshot(), book.levels()))
    })
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let result = match args.as_slice() {
        [mode] if mode == "book" => run_book(),
        [level] => run(level),
        _ => Err("usage: tim-engine <price level, e.g. 5> < stream".into()),
    };
    if let Err(message) = result {
        eprintln!("tim-engine: {message}");
        std::process::exit(2);
    }
}
