use std::cmp::Ordering;
trait Comparator {
    /// Compare two strings.
    fn compare(&self, a: &str, b: &str) -> Ordering;
}
struct ByLength { descending: bool }
impl Comparator for ByLength {
    fn compare(&self, a: &str, b: &str) -> Ordering {
        let order = a.chars().count().cmp(&b.chars().count());
        if self.descending { order.reverse() } else { order }
    }
}
fn sort(rows: &mut [&str], strategy: &dyn Comparator) {
    rows.sort_by(|a, b| strategy.compare(a, b))
}
fn report(rows: &mut [&str]) { sort(rows, &ByLength { descending: false }); }
