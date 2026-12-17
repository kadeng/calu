struct Countdown(u32);
impl Iterator for Countdown {
    type Item = u32;
    fn next(&mut self) -> Option<u32> {
        self.0 = self.0.checked_sub(2)?;
        Some(self.0)
    }
}
fn consume(counter: Countdown) -> u32 {
    let mut sum = 0;
    for n in counter { sum += n; }
    sum
}
