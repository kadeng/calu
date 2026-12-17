#[pyclass(name = "Ranker", module = "native")]
pub struct PyScorer;
#[pyo3::pymethods]
impl PyScorer {
    #[new]
    fn create() -> Self { PyScorer }
    fn __call__(&self, text: &str) -> u32 { 1 }
}
