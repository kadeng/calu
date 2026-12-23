pub trait Tool {
    fn tool(&self) {}
}
impl<T> Tool for T
where
    T: ?Sized,
{
}
pub struct Item;
pub fn run(item: &Item) {
    item.tool();
}
