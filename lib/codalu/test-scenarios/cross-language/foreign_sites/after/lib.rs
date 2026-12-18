use pyo3::prelude::*;

/// Say whether no item is left.
pub fn none_left(items: &Vec<u32>) -> bool {
    items.is_empty()
}

#[pyclass(name = "Bin", module = "native")]
pub struct Bin;

#[pymethods]
impl Bin {
    #[new]
    fn create() -> Self {
        Bin
    }

    /// Throw away what the bin holds.
    fn drain(&self) {}
}

pub struct Pipe;

impl Pipe {
    /// Push out what the pipe holds.
    fn flush(&self) {}
}
