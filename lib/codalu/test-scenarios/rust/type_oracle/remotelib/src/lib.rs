//! A library.

/// A client of a remote service.
pub struct Client;

impl Client {
    /// Fetch a value over the network.
    pub fn get(&self, key: &str) -> usize {
        key.len()
    }
}

/// Connect to the service.
pub fn connect() -> Client {
    Client
}

/// Something that can be drawn.
pub trait Draw {
    /// Draw it.
    fn draw(&self, note: &str);
}
