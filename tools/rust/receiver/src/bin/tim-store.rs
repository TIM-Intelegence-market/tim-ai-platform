//! Drives the PostgreSQL store alone, for the comparison with Python (tests/test_store_rust.py).
//!
//!   TIM_ENGINE_TEST_DATABASE_URL=... tim-store <symbol> <queue capacity> <historical capacity>
//!
//! Lines on stdin: `T <available_ms> <aggTrade json>` collects, `C` commits what was collected, `P` progress, `L <since_ms>` loads.
use std::io::BufRead;
use tim_engine::pipeline::Store;
use tim_engine::wire::agg_trade;
use tim_receiver::db::Postgres;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<String> = std::env::args().collect();
    let [_, symbol, queue, historical] = args.as_slice() else { return Err("tim-store <symbol> <queue capacity> <historical capacity>".into()) };
    let url = std::env::var("TIM_ENGINE_TEST_DATABASE_URL")?;
    let mut store = Postgres::open(&url, symbol, queue.parse()?, historical.parse()?)?;
    let mut batch = vec![];
    for line in std::io::stdin().lock().lines() {
        let line = line?;
        match line.split_once(' ').unwrap_or((&line, "")) {
            ("T", rest) => {
                let (available, json) = rest.split_once(' ').ok_or("T <available_ms> <json>")?;
                batch.push(agg_trade(available.parse()?, json)?);
            }
            ("C", _) => println!("{:?}", store.commit(&std::mem::take(&mut batch))),
            ("P", _) => println!("{}", serde_json::to_string(&store.progress().map_err(|e| format!("{e:?}"))?)?),
            ("L", since) => {
                let rows = store.load(since.parse()?).map_err(|e| format!("{e:?}"))?;
                println!("{}", serde_json::to_string(&rows.iter().map(|t| (t.id, t.time_ms, t.available_ms, t.price, t.qty)).collect::<Vec<_>>())?);
            }
            _ => return Err(format!("unknown line {line:?}").into()),
        }
    }
    Ok(())
}
