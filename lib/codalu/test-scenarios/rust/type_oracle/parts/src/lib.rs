//! Parts, a package of the same project.

/// Something with a weight.
pub trait Part {
    /// Its weight.
    fn weigh(&self, note: &str) -> usize;
}
