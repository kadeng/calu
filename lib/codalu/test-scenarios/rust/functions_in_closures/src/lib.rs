mod user;

pub fn doubled(rows: &[i32]) -> Vec<i32> {
    rows.iter()
        .map(|row| {
            if *row > 0 {
                fn double(n: i32) -> i32 {
                    n * 2
                }
                return double(*row);
            }
            0
        })
        .collect()
}

pub fn handlers() -> Vec<fn(i32) -> i32> {
    (0..2)
        .map(|_| {
            fn handle(n: i32) -> i32 {
                n + 1
            }
            handle as fn(i32) -> i32
        })
        .collect()
}
