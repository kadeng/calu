use crate::mail::send;

const LIMIT: u32 = 10;

/// A price in cents.
pub struct Price {
    pub cents: u32,
}

impl Price {
    /// Returns the price as text.
    pub fn text(&self) -> String {
        self.cents.to_string()
    }

    /// Returns the price in euros.
    pub fn rounded(&self) -> u32 {
        self.cents / 100
    }

    /// Returns the price for a label.
    pub fn label(&self) -> String {
        format!("{} ct", self.text())
    }
}

/// Returns a lower price.
pub fn discount(price: &Price) -> Price {
    Price { cents: price.cents - LIMIT }
}

/// A price of last year.
pub struct Old;

impl Old {
    /// Returns nothing.
    pub fn text(&self) -> String {
        String::new()
    }
}
