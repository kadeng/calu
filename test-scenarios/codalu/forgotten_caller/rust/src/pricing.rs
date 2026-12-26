//! Prices.

/// Writes prices.
pub struct PriceFormatter;

impl PriceFormatter {
    /// Returns the price in euros with two decimals.
    pub fn format(&self, amount: f64) -> String {
        format!("{amount:.2} EUR")
    }
}
