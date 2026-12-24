//! Binance JSON to `Trade`.
use crate::core::{decimal, Side, Trade};
use serde::Deserialize;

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

/// One Binance aggTrade, from the stream or from REST: both use the same names.
pub fn agg_trade(available_ms: i64, json: &str) -> Result<Trade, String> {
    let raw: Raw = serde_json::from_str(json).map_err(|e| e.to_string())?;
    let ((price, price_f), (qty, qty_f)) = (decimal(raw.p)?, decimal(raw.q)?);
    Ok(Trade {
        id: raw.a,
        time_ms: raw.time_ms,
        available_ms,
        price,
        qty,
        price_f,
        qty_f,
        side: match raw.m {
            Some(true) => Side::Sell,
            Some(false) => Side::Buy,
            None => Side::Unknown,
        },
    })
}
