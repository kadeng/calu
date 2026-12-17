#[pyclass(name = "Model", module = "native")]
pub struct PyModel;
#[pymethods]
impl PyModel {
    #[new]
    fn create() -> Self { PyModel }
    #[pyo3(name = "__call__")]
    fn invoke(&self, _x: &str) -> u32 { 3 }
}
fn helper() -> u32 { 2 }
#[pymodule]
mod ext {
    #[pymodule_export]
    use crate::helper as exported_helper;
}
