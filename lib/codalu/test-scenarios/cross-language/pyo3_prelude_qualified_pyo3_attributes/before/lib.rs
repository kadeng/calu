#[pyo3::prelude::pyclass(name = "Model", module = "native")]
pub struct PyModel;
#[pyo3::prelude::pymethods]
impl PyModel {
    #[pyo3::prelude::new]
    fn create() -> Self { PyModel }
    #[pyo3::prelude::getter]
    fn get_cost(&self) -> u32 { 1 }
}
#[pyo3::prelude::pyfunction(name = "predict")]
fn predict_impl() -> u32 { 2 }
