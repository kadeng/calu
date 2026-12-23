#[pyclass]
struct Point;
#[pymethods]
impl Point {
    #[getter]
    #[pyo3(name = "get_total")]
    fn sum(&self) -> i32 { 2 }
    #[setter]
    #[pyo3(name = "set_total")]
    fn put_sum(&mut self, value: i64) {}
    #[getter]
    fn get_total(&self) -> i32 { 2 }
    #[setter]
    fn set_total(&mut self, value: i64) {}
}
