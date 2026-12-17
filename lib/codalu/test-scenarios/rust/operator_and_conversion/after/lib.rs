use core::ops::Add;
struct Key(u32);
impl Add for Key {
    type Output = Self;
    fn add(self, rhs: Self) -> Self { Self(self.0 + rhs.0) }
}
impl TryFrom<i32> for Key {
    type Error = ();
    fn try_from(value: i32) -> Result<Self, ()> { Ok(Key(value as u32)) }
}
fn make(a: Key, b: i32) -> Result<Key, ()> { Ok(a + b.try_into()?) }

