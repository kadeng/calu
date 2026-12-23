/// The store.

/// Write `text` to the file at `path`.
pub fn save(text: &str, path: &str) { std::fs::write(path, text).unwrap() }
pub fn close() {}
