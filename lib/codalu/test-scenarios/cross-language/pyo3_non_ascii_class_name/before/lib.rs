#[pyclass]
pub struct Öl;
#[pymethods]
impl Öl {
    #[new]
    pub fn new(n: u32) -> Self { Öl }
}
