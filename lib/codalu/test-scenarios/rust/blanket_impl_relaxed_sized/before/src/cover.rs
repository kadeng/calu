use crate::traits::{Label as Named, Stamp, Twin};
impl<T: ?Sized> Named for T {
    fn label(&self) {}
}
impl<T> Stamp for T {
    fn stamp(&self) {}
}
impl<T: Clone> Twin for T {}
