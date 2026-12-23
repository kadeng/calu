#[pyclass]
struct Job;
#[pymethods]
impl Job {
    fn start(&self) -> u32 {
        trait Step {
            fn advance(&self) -> u32;
            fn rewind(&self) -> u32 { 2 }
        }
        struct Only;
        impl Step for Only {
            fn advance(&self) -> u32 { 1 }
        }
        Only.advance()
    }
    fn stop(&self) -> u32 { 2 }
}
