pub fn totals(rows: &[i32]) -> Vec<i32> {
    rows.iter()
        .map(|row| {
            fn twice(n: i32) -> i32 {
                n * 2
            }
            twice(*row)
        })
        .collect()
}

pub fn first(rows: &[i32]) -> i32 {
    match rows.first() {
        Some(row) => {
            fn checked(n: i32) -> i32 {
                n.max(0)
            }
            checked(*row)
        }
        None => 0,
    }
}
