pub trait Helper {
    fn help(&self) {}
}
impl<T: ?Sized> Helper for T {}
pub struct Item;
pub fn run(item: &Item) {
    item.help();
}
