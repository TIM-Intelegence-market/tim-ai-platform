//! aggreduce: reads one Binance aggTrades day archive (zip bytes) from stdin and prints
//! the per-minute aggregates and prices that `reduce_day` in
//! src/research_lab/data/aggtrades.py computes, so Python can rebuild the same objects.
//!
//! Usage: aggreduce <day_start_ms> < archive.zip
//! Output lines: `R,<rows>`, then 1440 `A,<7 ints>`, then one `P,<minute>,<first>,<last>,<high>,<low>,<first_id>,<last_id>`
//! per minute with trades. Any input the reference would reject, or that this port does not
//! understand exactly, exits with code 2 and a message; the caller then runs the Python reference.

use std::io::{BufRead, BufReader, Read, Write};

const MINUTE_MS: i64 = 60_000;
const MINUTES: usize = 1440;

fn fail(msg: &str) -> ! {
    eprintln!("aggreduce: {msg}");
    std::process::exit(2);
}

/// Python str.strip() for the ASCII whitespace that occurs in CSV fields.
fn strip(s: &str) -> &str {
    s.trim_matches(|c: char| c.is_whitespace())
}

/// Strict integer like Python int() for plain digit strings (optional sign).
fn parse_int(s: &str) -> Option<i64> {
    let t = strip(s);
    let (neg, digits) = match t.as_bytes().first()? {
        b'-' => (true, &t[1..]),
        b'+' => (false, &t[1..]),
        _ => (false, t),
    };
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let v: i64 = digits.parse().ok()?;
    Some(if neg { -v } else { v })
}

/// Exact decimal "123.4500" -> (int digits, frac digits without trailing zeros). Plain notation only.
fn decimal_parts(s: &str) -> Option<(bool, String, String)> {
    let t = strip(s);
    let (neg, body) = match t.as_bytes().first()? {
        b'-' => (true, &t[1..]),
        b'+' => (false, &t[1..]),
        _ => (false, t),
    };
    let (ip, fp) = match body.find('.') {
        Some(i) => (&body[..i], &body[i + 1..]),
        None => (body, ""),
    };
    if ip.is_empty() && fp.is_empty() {
        return None;
    }
    if !ip.bytes().all(|b| b.is_ascii_digit()) || !fp.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let ip = ip.trim_start_matches('0').to_string();
    let fp = fp.trim_end_matches('0').to_string();
    Some((neg, ip, fp))
}

/// quantity_to_sats: exact 1e-8 integer, error on more than eight decimals or negative.
fn quantity_to_sats(s: &str) -> Option<Result<i64, &'static str>> {
    let (neg, ip, fp) = decimal_parts(s)?;
    if fp.len() > 8 {
        return Some(Err("quantity has more than eight decimals"));
    }
    if ip.len() > 10 {
        return None; // beyond what this port handles exactly; let the reference decide
    }
    let ipv: i64 = if ip.is_empty() { 0 } else { ip.parse().ok()? };
    let mut frac = fp.clone();
    while frac.len() < 8 {
        frac.push('0');
    }
    let fv: i64 = frac.parse().ok()?;
    let sats = ipv.checked_mul(100_000_000)?.checked_add(fv)?;
    if neg && sats != 0 {
        return Some(Err("negative quantity"));
    }
    Some(Ok(sats))
}

/// Exact price value scaled by 1e12 (plain notation, at most 12 decimals and 20 integer digits),
/// so comparisons match Decimal comparisons; anything else goes to the reference.
fn price_value(s: &str) -> Option<i128> {
    let (neg, ip, fp) = decimal_parts(s)?;
    if fp.len() > 12 || ip.len() > 20 {
        return None;
    }
    let ipv: i128 = if ip.is_empty() { 0 } else { ip.parse().ok()? };
    let mut frac = fp;
    while frac.len() < 12 {
        frac.push('0');
    }
    let v = ipv * 1_000_000_000_000 + frac.parse::<i128>().ok()?;
    Some(if neg { -v } else { v })
}

struct Px {
    first: String,
    last: String,
    high: String,
    high_v: i128,
    low: String,
    low_v: i128,
    first_id: i64,
    last_id: i64,
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.len() != 2 {
        fail("usage: aggreduce <day_start_ms> < archive.zip");
    }
    let start: i64 = parse_int(&args[1]).unwrap_or_else(|| fail("bad day_start_ms"));
    if start % 86_400_000 != 0 {
        fail("day_start_ms must be a UTC midnight");
    }
    let mut buf = Vec::new();
    std::io::stdin().read_to_end(&mut buf).unwrap_or_else(|_| fail("cannot read stdin"));
    let mut archive = zip::ZipArchive::new(std::io::Cursor::new(buf)).unwrap_or_else(|_| fail("not a zip archive"));
    let csv_names: Vec<String> = archive.file_names().filter(|n| n.ends_with(".csv")).map(|n| n.to_string()).collect();
    if csv_names.len() != 1 {
        fail("archive must contain exactly one CSV file");
    }
    let file = archive.by_name(&csv_names[0]).unwrap_or_else(|_| fail("cannot open CSV"));
    let mut reader = BufReader::with_capacity(1 << 20, file);
    let mut buf_line = String::new();

    let mut trade_count = [0i64; MINUTES];
    let mut buy_count = [0i64; MINUTES];
    let mut buy_sats = [0i64; MINUTES];
    let mut sell_sats = [0i64; MINUTES];
    let mut largest = [0i64; MINUTES];
    let mut px: Vec<Option<Px>> = (0..MINUTES).map(|_| None).collect();
    let mut rows: i64 = 0;

    // csv.reader with newline="": records end at \n or \r\n; this port refuses quoted fields.
    loop {
        buf_line.clear();
        let n = reader.read_line(&mut buf_line).unwrap_or_else(|_| fail("CSV is not UTF-8"));
        if n == 0 {
            break;
        }
        let raw = buf_line.strip_suffix('\n').unwrap_or(&buf_line);
        let line = raw.strip_suffix('\r').unwrap_or(raw);
        if line.is_empty() {
            continue; // csv yields [] for a blank line
        }
        if !line.is_ascii() {
            fail("non-ASCII line; Python's str.isdigit/strip rules differ, use the reference");
        }
        if line.contains('"') || line.contains('\r') {
            fail("quoted or unusual CSV; use the reference");
        }
        let f: Vec<&str> = line.split(',').collect();
        let head = strip(f[0]);
        let head = head.trim_start_matches('-');
        if head.is_empty() || !head.chars().all(|c| c.is_ascii_digit()) {
            continue; // header row
        }
        if f.len() < 7 {
            fail("row has fewer than seven fields");
        }
        rows += 1;
        let mut stamp = parse_int(f[5]).unwrap_or_else(|| fail("bad transact_time"));
        if stamp >= 100_000_000_000_000 {
            stamp = stamp.div_euclid(1000);
        }
        let minute = (stamp - start).div_euclid(MINUTE_MS);
        if !(0..MINUTES as i64).contains(&minute) {
            fail("trade lies outside the archive day");
        }
        let m = minute as usize;
        let sats = match quantity_to_sats(f[2]) {
            Some(Ok(v)) => v,
            Some(Err(e)) => fail(e),
            None => fail("quantity not understood"),
        };
        if sats <= 0 {
            fail("zero quantity trade");
        }
        let maker = match strip(f[6]).to_ascii_lowercase().as_str() {
            "true" | "1" => true,
            "false" | "0" => false,
            _ => fail("unknown is_buyer_maker flag"),
        };
        trade_count[m] += 1;
        // Python ints never overflow: on i64 overflow hand the day to the reference (exit 2)
        if maker {
            sell_sats[m] = sell_sats[m].checked_add(sats).unwrap_or_else(|| fail("sum beyond i64; use the reference"));
        } else {
            buy_count[m] += 1;
            buy_sats[m] = buy_sats[m].checked_add(sats).unwrap_or_else(|| fail("sum beyond i64; use the reference"));
        }
        if sats > largest[m] {
            largest[m] = sats;
        }
        // prices (reduce_prices)
        let price = strip(f[1]);
        let pv = price_value(price).unwrap_or_else(|| fail("price not understood"));
        let id = parse_int(f[0]).unwrap_or_else(|| fail("bad agg_trade_id"));
        match &mut px[m] {
            None => {
                px[m] = Some(Px { first: price.to_string(), last: price.to_string(), high: price.to_string(), high_v: pv, low: price.to_string(), low_v: pv, first_id: id, last_id: id });
            }
            Some(cur) => {
                if id <= cur.last_id {
                    fail("aggTrades must be in ascending id order");
                }
                // max()/min() keep the first argument (current) on ties
                if pv > cur.high_v {
                    cur.high.clear();
                    cur.high.push_str(price);
                    cur.high_v = pv;
                }
                if pv < cur.low_v {
                    cur.low.clear();
                    cur.low.push_str(price);
                    cur.low_v = pv;
                }
                cur.last.clear();
                cur.last.push_str(price);
                cur.last_id = id;
            }
        }
    }

    let out = std::io::stdout();
    let mut w = std::io::BufWriter::new(out.lock());
    writeln!(w, "R,{rows}").unwrap();
    for i in 0..MINUTES {
        writeln!(w, "A,{},{},{},{},{},{},{}", start + i as i64 * MINUTE_MS, trade_count[i], buy_count[i], trade_count[i] - buy_count[i], buy_sats[i], sell_sats[i], largest[i]).unwrap();
    }
    for (i, p) in px.iter().enumerate() {
        if let Some(p) = p {
            writeln!(w, "P,{},{},{},{},{},{},{}", i, p.first, p.last, p.high, p.low, p.first_id, p.last_id).unwrap();
        }
    }
    w.flush().unwrap();
}
