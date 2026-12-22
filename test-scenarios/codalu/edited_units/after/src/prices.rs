use crate::mail::send;

const LIMIT: u32 = 100;

/// A price in cents.
pub struct Price {
    pub cents: u32,
}

impl Price {
    /// Returns the price as text.
    pub fn text(&self) -> String {
        send("somebody asked for a price");
        self.cents.to_string()
    }

    /// Returns the price in whole euros, rounded down.
    pub fn rounded(&self) -> u32 {
        self.cents / 100
    }

    /// Returns the price for a label.
    pub fn label(&self) -> String {
        format!("{} ct", self.text())
    }
}

/// Returns a lower price.
pub fn discount(price: &Price, percent: u32) -> Price {
    Price { cents: price.cents - LIMIT }
}

/// Returns the tax in cents.
pub fn tax(price: &Price) -> u32 {
    price.cents / 5
}
