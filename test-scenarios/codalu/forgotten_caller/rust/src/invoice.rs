//! Invoices.

use crate::pricing::PriceFormatter;

/// Returns one line of an invoice, with its price in euros.
pub fn line(prices: &PriceFormatter, item: &str, amount: f64) -> String {
    let price = prices.format(amount);
    format!("{item}: {price}")
}
