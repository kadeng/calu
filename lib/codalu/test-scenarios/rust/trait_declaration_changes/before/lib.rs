pub trait Flush {
    /// Empty buffered entries.
    fn flush(&mut self);
}
pub struct Memory;
pub struct Disk;
impl Flush for Memory { fn flush(&mut self) {} }
impl Flush for Disk { fn flush(&mut self) {} }
pub struct View;
impl View { pub fn flush(&mut self) {} }
