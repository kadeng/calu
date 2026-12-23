pub trait Label {
    fn label(&self);
    fn note(&self) { println!(); }
}
pub trait Stamp {
    fn stamp(&self);
}
pub trait Twin {
    fn twin(&self) { println!(); }
}
