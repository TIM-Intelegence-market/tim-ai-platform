//! Replays a recorded stream from stdin and prints closed candles and requested snapshots as JSON lines.
//!
//!   T <available_ms> {"a":1,"p":"100.10","q":"0.5","T":1700000000000,"m":true}   one trade (extra keys are ignored)
//!   S <now_ms>                                                                  one snapshot
//!
//! `m` missing or null is an unknown aggressor side. Anything the engine cannot represent exactly ends with exit code 2,
//! then the Python reference decides (same rule as tools/rust/aggreduce).
mod core;

use crate::core::{units, Engine, Side, Trade};
use serde::Deserialize;
use std::io::{BufRead, BufWriter, Write};

#[derive(Deserialize)]
struct Raw<'a> {
    a: i64,
    #[serde(borrow)]
    p: &'a str,
    #[serde(borrow)]
    q: &'a str,
    #[serde(rename = "T")]
    time_ms: i64,
    m: Option<bool>,
}

fn number(text: &str) -> Result<i64, String> {
    text.parse().map_err(|_| format!("not a time in ms: {text:?}"))
}

fn trade(available: &str, json: &str) -> Result<Trade, String> {
    let raw: Raw = serde_json::from_str(json).map_err(|e| e.to_string())?;
    let float = |s: &str| s.parse::<f64>().map_err(|e| e.to_string());
    Ok(Trade {
        id: raw.a,
        time_ms: raw.time_ms,
        available_ms: number(available)?,
        price: units(raw.p)?,
        qty: units(raw.q)?,
        price_f: float(raw.p)?,
        qty_f: float(raw.q)?,
        side: match raw.m {
            Some(true) => Side::Sell,
            Some(false) => Side::Buy,
            None => Side::Unknown,
        },
    })
}

fn run(level: &str) -> Result<(), String> {
    let mut engine = Engine::new(units(level)?)?;
    let mut out = BufWriter::new(std::io::stdout().lock());
    let mut input = std::io::stdin().lock();
    let mut line = String::new();
    let mut number_of_line = 0u64;
    while { line.clear(); input.read_line(&mut line).map_err(|e| e.to_string())? > 0 } {
        number_of_line += 1;
        let mut step = || -> Result<(), String> {
            let (kind, rest) = line.trim_end().split_once(' ').ok_or("expected 'T' or 'S'")?;
            match kind {
                "T" => {
                    let (available, json) = rest.split_once(' ').ok_or("expected 'T <available_ms> <json>'")?;
                    for candle in engine.trade(&trade(available, json)?)? {
                        serde_json::to_writer(&mut out, &candle).map_err(|e| e.to_string())?;
                        out.write_all(b"\n").map_err(|e| e.to_string())?;
                    }
                }
                "S" => {
                    serde_json::to_writer(&mut out, &engine.snapshot(number(rest)?)?).map_err(|e| e.to_string())?;
                    out.write_all(b"\n").map_err(|e| e.to_string())?;
                }
                _ => return Err("expected 'T' or 'S'".into()),
            }
            Ok(())
        };
        step().map_err(|e| format!("line {number_of_line}: {e}"))?;
    }
    out.flush().map_err(|e| e.to_string())
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let result = match args.as_slice() {
        [level] => run(level),
        _ => Err("usage: tim-engine <price level, e.g. 5> < stream".into()),
    };
    if let Err(message) = result {
        eprintln!("tim-engine: {message}");
        std::process::exit(2);
    }
}
