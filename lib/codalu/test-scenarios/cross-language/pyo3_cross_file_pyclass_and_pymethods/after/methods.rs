use crate::model::PyModel as LocalModel;
#[pyo3::pymethods]
impl LocalModel {
    #[new]
    fn create() -> Self { LocalModel }
}
