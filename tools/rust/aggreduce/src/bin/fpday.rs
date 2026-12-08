//! fpday: one Binance USD-M aggTrades day (zip bytes on stdin) -> the raw numbers of
//! `footprint_day(iter_aggtrades(archive), d)` in src/research_lab/studies/s42_daten.py.
//!
//! Usage: fpday <day_start_ms> <holdout_start_ms> <min_plausible_ms> <max_plausible_ms> < archive.zip
//! Same float operations in the same order as the Python code, so every sum is the identical double;
//! Python does the rounding and the JSON. Output lines (floats in shortest round-trip form):
//!   `N,<trades>,<outside>,<w>`
//!   `M,<k>,<open>,<high>,<low>,<close>,<buy>,<sell>`    per minute, ascending
//!   `B,<k>,<open>,<high>,<low>,<close>,<buy>,<sell>`    per 30 minutes, ascending
//!   `C,<k30>,<bin>,<buy>,<sell>`                         per 30-minute bin, ascending
//! Anything the Python code would reject, or this port does not reproduce exactly, exits with
//! code 2; the caller then runs the Python code, which returns or raises as before.

use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Read, Write};

const M1_MS: i64 = 60_000;
const B30_MS: i64 = 30 * 60_000;
const DAY_MS: i64 = 86_400_000;
const BIN_FRACTION: f64 = 0.0002;

fn fail(msg: &str) -> ! {
    eprintln!("fpday: {msg}");
    std::process::exit(2);
}

fn arg(v: &[String], i: usize) -> i64 {
    v.get(i).and_then(|s| s.parse().ok()).unwrap_or_else(|| fail("usage: fpday <day_start_ms> <holdout_ms> <min_ms> <max_ms>"))
}

fn strip(s: &str) -> &str {
    s.trim_matches(|c: char| c.is_whitespace())
}

/// float(text) for plain decimal numbers only (digits, one dot, optional sign, optional exponent).
fn parse_float(s: &str) -> f64 {
    let t = strip(s);
    if t.is_empty() || !t.bytes().all(|b| b.is_ascii_digit() || matches!(b, b'.' | b'-' | b'+' | b'e' | b'E')) {
        fail("number not understood");
    }
    let v: f64 = t.parse().unwrap_or_else(|_| fail("number not understood"));
    if !v.is_finite() {
        fail("non-finite number");
    }
    v
}

/// int(text) followed by historisch.to_ms.
fn to_ms(s: &str, min_ms: i64, max_ms: i64) -> i64 {
    let t = strip(s);
    if t.is_empty() || !t.bytes().all(|b| b.is_ascii_digit()) {
        fail("timestamp not understood");
    }
    let mut ts: i64 = t.parse().unwrap_or_else(|_| fail("timestamp too large"));
    if ts > 100_000_000_000_000_000 {
        ts /= 1_000_000;
    } else if ts > 100_000_000_000_000 {
        ts /= 1_000;
    }
    if !(min_ms <= ts && ts < max_ms) {
        fail("implausible timestamp");
    }
    ts
}

struct Bar {
    o: f64,
    h: f64,
    l: f64,
    c: f64,
    buy: f64,
    sell: f64,
}

impl Bar {
    fn new(p: f64) -> Self {
        Bar { o: p, h: p, l: p, c: p, buy: 0.0, sell: 0.0 }
    }
    fn update(&mut self, p: f64) {
        // Python max(b, p) / min(b, p) keep b on ties; values are finite here
        if p > self.h {
            self.h = p;
        }
        if p < self.l {
            self.l = p;
        }
        self.c = p;
    }
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    let (start, holdout, min_ms, max_ms) = (arg(&a, 1), arg(&a, 2), arg(&a, 3), arg(&a, 4));
    let end = start + DAY_MS;
    let mut buf = Vec::new();
    std::io::stdin().read_to_end(&mut buf).unwrap_or_else(|_| fail("cannot read stdin"));
    let mut archive = zip::ZipArchive::new(std::io::Cursor::new(buf)).unwrap_or_else(|_| fail("not a zip archive"));
    let names: Vec<String> = archive.file_names().filter(|n| n.ends_with(".csv")).map(|n| n.to_string()).collect();
    if names.len() != 1 {
        fail("archive must contain exactly one CSV file");
    }
    let file = archive.by_name(&names[0]).unwrap_or_else(|_| fail("cannot open CSV"));
    let mut reader = BufReader::with_capacity(1 << 20, file);
    let mut line_buf = String::new();

    let mut w = 0.0f64;
    let mut m1: BTreeMap<i64, Bar> = BTreeMap::new();
    let mut b30: BTreeMap<i64, (Bar, BTreeMap<i64, (f64, f64)>)> = BTreeMap::new();
    let (mut n, mut outside) = (0i64, 0i64);

    loop {
        line_buf.clear();
        if reader.read_line(&mut line_buf).unwrap_or_else(|_| fail("CSV is not UTF-8")) == 0 {
            break;
        }
        let raw = line_buf.strip_suffix('\n').unwrap_or(&line_buf);
        let line = raw.strip_suffix('\r').unwrap_or(raw);
        if line.is_empty() {
            continue;
        }
        if !line.is_ascii() {
            fail("non-ASCII line; Python's str.isdigit/strip rules differ, use the reference");
        }
        if line.contains('"') || line.contains('\r') {
            fail("quoted or unusual CSV");
        }
        let f: Vec<&str> = line.split(',').collect();
        let head = strip(f[0]);
        if head.is_empty() || !head.bytes().all(|b| b.is_ascii_digit()) {
            continue; // header or blank
        }
        if f.len() < 7 {
            fail("row has fewer than seven fields");
        }
        // iter_aggtrades converts the whole row before footprint_day looks at it
        let ts = to_ms(f[5], min_ms, max_ms);
        let p = parse_float(f[1]);
        let q = parse_float(f[2]);
        let buy_side = !matches!(strip(f[6]).to_lowercase().as_str(), "true" | "1");
        if ts >= holdout {
            fail("holdout trade inside a pre-2025 archive");
        }
        if !(start <= ts && ts < end) {
            outside += 1;
            continue;
        }
        n += 1;
        if w == 0.0 {
            w = p * BIN_FRACTION;
        }
        let k1 = ts - ts.rem_euclid(M1_MS);
        let k30 = ts - ts.rem_euclid(B30_MS);
        apply(m1.entry(k1).or_insert_with(|| Bar::new(p)), p, q, buy_side);
        let slot = b30.entry(k30).or_insert_with(|| (Bar::new(p), BTreeMap::new()));
        apply(&mut slot.0, p, q, buy_side);
        if w == 0.0 {
            fail("bin width zero");
        }
        let bin_f = (p / w).floor();
        if !bin_f.is_finite() || bin_f.abs() > 9.0e15 {
            fail("bin out of range");
        }
        let cell = slot.1.entry(bin_f as i64).or_insert((0.0, 0.0));
        if buy_side {
            cell.0 += q;
        } else {
            cell.1 += q;
        }
    }

    let out = std::io::stdout();
    let mut o = std::io::BufWriter::new(out.lock());
    writeln!(o, "N,{},{},{:?}", n, outside, w).unwrap();
    for (k, b) in &m1 {
        writeln!(o, "M,{},{:?},{:?},{:?},{:?},{:?},{:?}", k, b.o, b.h, b.l, b.c, b.buy, b.sell).unwrap();
    }
    for (k, (b, _)) in &b30 {
        writeln!(o, "B,{},{:?},{:?},{:?},{:?},{:?},{:?}", k, b.o, b.h, b.l, b.c, b.buy, b.sell).unwrap();
    }
    for (k, (_, cells)) in &b30 {
        for (bin, (bu, se)) in cells {
            writeln!(o, "C,{},{},{:?},{:?}", k, bin, bu, se).unwrap();
        }
    }
    o.flush().unwrap();
}

/// A new bar starts with o=h=l=c=p, so applying the creating trade changes only the volume.
fn apply(b: &mut Bar, p: f64, q: f64, buy_side: bool) {
    b.update(p); // harmless on the creating trade: h=l=c=p already
    if buy_side {
        b.buy += q;
    } else {
        b.sell += q;
    }
}
