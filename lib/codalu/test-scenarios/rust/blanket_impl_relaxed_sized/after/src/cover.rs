use crate::traits::{Label as Named, Stamp, Twin};
impl<T: ?Sized> Named for T {
    fn label(&self) { println!(); }
}
impl<T> Stamp for T {
    fn stamp(&self) { println!(); }
}
impl<T: Clone> Twin for T {}
