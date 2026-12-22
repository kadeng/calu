use std::fs;

pub struct Order {
    pub items: Vec<String>,
    pub age: u64,
}

/// Returns a greeting for a customer.
pub fn greeting(name: &str) -> String {
    format!("Hello, {name}!")
}

/// Returns the sum of the prices in cents.
pub fn total(prices: &[u64]) -> u64 {
    let mut result = 0;
    for price in prices {
        result += price;
    }
    result
}

/// Reads the text of an order. A missing file gives an empty text.
pub fn read_order(path: &str) -> String {
    fs::read_to_string(path).unwrap_or_default()
}

/// Returns an age in words, for example "12 min".
pub fn age_text(seconds: u64) -> String {
    format!("{} min", seconds / 60)
}

/// Returns a line about an order, for example "3 items, 12 min ago".
pub fn status(order: &Order) -> String {
    format!("{} items, {} ago", order.items.len(), age_text(order.age))
}
