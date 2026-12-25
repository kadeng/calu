//! What the shop keeps.

/// Keeps values.
pub struct Database {
    /// Where it is.
    pub path: String,
}

impl Database {
    /// Open the database.
    pub fn new(path: &str) -> Self {
        Self { path: path.to_owned() }
    }

    /// Look a value up.
    pub fn get(&self, key: &str) -> usize {
        key.len()
    }

    /// Say where it is.
    pub fn path(&self) -> &str {
        &self.path
    }
}

/// Something with an area.
pub trait Shape {
    /// Its area.
    fn area(&self, note: &str) -> usize;
}

/// A trait with a method of the same name.
pub trait Field {
    /// Its area in acres.
    fn area(&self, note: &str) -> usize;
}

/// A square.
pub struct Square;

impl Shape for Square {
    /// Its area.
    fn area(&self, note: &str) -> usize {
        note.len()
    }
}

/// A meadow.
pub struct Meadow;

impl Field for Meadow {
    /// Its area in acres.
    fn area(&self, note: &str) -> usize {
        note.len()
    }
}

impl remotelib::Draw for Square {
    /// Draw a square.
    fn draw(&self, note: &str) {
        println!("{note}");
    }
}

impl Meadow {
    /// Draw a meadow; no trait asks for it.
    pub fn draw(&self, note: &str) {
        println!("{note}");
    }
}

impl parts::Part for Square {
    /// Its weight.
    fn weigh(&self, note: &str) -> usize {
        note.len()
    }
}

/// Something that is put on a scale.
pub trait Scale {
    /// Its weight in tons.
    fn weigh(&self, note: &str) -> usize;
}

impl Scale for Meadow {
    /// Its weight in tons.
    fn weigh(&self, note: &str) -> usize {
        note.len()
    }
}

/// How far a job is.
pub enum Stage {
    /// Not started.
    Open,
    /// Done, with a note.
    Closed(String),
}

/// Run the job.
pub fn run() {}
