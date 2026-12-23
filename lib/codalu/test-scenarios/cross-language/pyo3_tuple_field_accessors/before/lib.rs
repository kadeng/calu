#[pyclass]
pub struct Pair(
    #[pyo3(get, name = "first")] pub i32,
    #[pyo3(get, set, name = "second")] pub i32,
    pub i32,
);
pub fn sum(pair: &Pair) -> i32 { pair.0 + pair.2 }
