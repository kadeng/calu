#[pyclass(get_all, rename_all = "camelCase")]
pub struct Point {
    pub foo_bar: i32,
    #[pyo3(name = "kept_name")]
    pub other_field: i32,
}
#[pyo3::pyclass]
#[pyo3(rename_all = "SCREAMING_SNAKE_CASE")]
pub struct Limits {
    #[pyo3(get, set)]
    pub max_size: i32,
    pub hidden: i32,
}
