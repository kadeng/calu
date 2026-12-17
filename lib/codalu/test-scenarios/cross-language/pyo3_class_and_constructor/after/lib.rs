#[pyo3::pymethods]
impl PyModel {
    #[new]
    fn create() -> Self { PyModel }
    #[getter]
    fn get_cost(&self) -> u32 { 1 }
    #[setter(cost)]
    fn update_cost(&mut self, value: u32) {}
    #[classmethod]
    #[pyo3(name = "load")]
    fn from_bytes() -> Self { PyModel }
}
#[pyclass(unsendable, name = "Network", module = "native")]
struct PyModel;
