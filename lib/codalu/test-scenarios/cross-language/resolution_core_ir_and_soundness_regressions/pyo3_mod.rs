use pyo3::prelude::*;
#[pyclass]
pub struct Id;
#[pymethods]
impl Id {
    #[new]
    pub fn new() -> Self { Id }
}
#[pymodule]
fn native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Id>()?;
    Ok(())
}
