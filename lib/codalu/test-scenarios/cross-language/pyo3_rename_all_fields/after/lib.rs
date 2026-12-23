#[pyclass(get_all, rename_all = "camelCase")]
pub struct Point {
    pub foo_bar: i64,
    #[pyo3(name = "kept_name")]
    pub other_field: i64,
}
#[pyo3::pyclass]
#[pyo3(rename_all = "SCREAMING_SNAKE_CASE")]
pub struct Limits {
    #[pyo3(get, set)]
    pub max_size: i64,
    pub hidden: i64,
}
