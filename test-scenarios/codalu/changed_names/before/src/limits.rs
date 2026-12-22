//! The limits of the shop. They apply to every order.
use tax::low as rate;

/// How much one order may hold.
const LIMITS: [u32; 2] = [
    10,
    500,
];
static WIDTH: usize = 80;

/// Say whether an order may hold this many items.
pub fn fits(count: u32) -> bool {
    count <= LIMITS[0]
}

/// Return the price with the low tax.
pub fn gross(price: u32) -> u32 {
    price * rate()
}

/// Return a line. The limits of the shop do not matter here.
pub fn line() -> String {
    "-".repeat(WIDTH)
}
