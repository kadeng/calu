pub trait Label {
    fn label(&self);
    fn note(&self) {}
}
pub trait Stamp {
    fn stamp(&self);
}
pub trait Twin {
    fn twin(&self) {}
}
