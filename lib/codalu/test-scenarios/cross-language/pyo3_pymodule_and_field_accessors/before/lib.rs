#[pyclass(get_all, set_all, name = "Config")]
struct PyConfig {
    timeout: u32,
    #[pyo3(name = "max_retries")]
    retries: u32,
}
#[pyclass(name = "Opts")]
struct PyOpts {
    #[pyo3(get, set)]
    val: u32,
    #[pyo3(get)]
    ro: u32,
    internal: u32,
}
#[pymodule]
mod native {
    #[pyfunction]
    fn compute() -> u32 { 1 }
}
#[pymodule]
fn legacy_ext() {}
