use super::limit as max_rows;
pub fn count(n:usize) -> usize { n.min(max_rows()) }
pub fn default_count() -> usize { super::limit() }
