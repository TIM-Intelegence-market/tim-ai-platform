//! Drives the PostgreSQL store alone, for the comparison with Python (tests/test_store_rust.py).
//!
//!   TIM_ENGINE_TEST_DATABASE_URL=... tim-store <symbol> <queue capacity> <historical capacity>
//!   TIM_ENGINE_DATABASE_URL=... tim-store <symbol> <queue capacity> <historical capacity> <database>
//!
//! With the name of the database the store works as on TIM's own one.
//!
//! Lines on stdin: `T <available_ms> <aggTrade json>` collects, `C` commits what was collected, `P` progress, `L <since_ms>` loads.
use std::io::BufRead;
use tim_engine::pipeline::Store;
use tim_engine::wire::agg_trade;
use tim_receiver::db::Postgres;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<String> = std::env::args().collect();
    let (symbol, queue, historical, production) = match args.as_slice() {
        [_, symbol, queue, historical] => (symbol, queue, historical, None),
        [_, symbol, queue, historical, database] => (symbol, queue, historical, Some(database.as_str())),
        _ => return Err("tim-store <symbol> <queue capacity> <historical capacity> [<database>]".into()),
    };
    let url = std::env::var(if production.is_some() { "TIM_ENGINE_DATABASE_URL" } else { "TIM_ENGINE_TEST_DATABASE_URL" })?;
    let mut store = Postgres::open(&url, symbol, queue.parse()?, historical.parse()?, production)?;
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
