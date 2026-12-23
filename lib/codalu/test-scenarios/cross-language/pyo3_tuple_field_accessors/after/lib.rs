#[pyclass]
pub struct Pair(
    #[pyo3(get, name = "first")] pub i64,
    #[pyo3(get, set, name = "second")] pub i64,
    pub i64,
);
pub fn sum(pair: &Pair) -> i32 { pair.0 + pair.2 }
