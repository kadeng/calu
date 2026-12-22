use crate::receipt::Receipt;

/// A basket of item prices in cents.
pub struct Basket {
    items: Vec<u32>,
}

impl Basket {
    /// Returns the sum of the item prices in cents.
    pub fn total(&self) -> u32 {
        self.items.iter().sum()
    }

    /// Returns true if the basket holds no item.
    pub fn is_empty(&self) -> bool {
        self.items.is_empty()
    }
}

/// Something that has a price.
pub trait Priced {
    /// Returns the price in cents.
    fn price(&self) -> u32;
}

impl Priced for Basket {
    /// Returns the basket's total as its price.
    fn price(&self) -> u32 {
        self.total()
    }
}

impl Receipt {
    /// Returns the receipt's heading.
    pub fn heading(&self) -> String {
        String::from("Receipt")
    }
}

/// Returns how many items a basket holds.
pub fn count(basket: &Basket) -> usize {
    basket.items.len()
}
