/// Say whether no item is left.
pub fn none_left(items: &Vec<u32>) -> bool {
    items.is_empty()
}

pub struct Bin;

impl Bin {
    fn create() -> Self {
        Bin
    }

    /// Throw away what the bin holds.
    fn drain(&self) {}
}

pub struct Pipe;

impl Pipe {
    /// Push out what the pipe holds.
    fn flush(&self) {}
}
