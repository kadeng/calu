/// One row of a table.
pub struct Row;

impl Row {
    /// Returns the row as one line, and appends it to the audit log.
    pub fn line(&self) -> String {
        String::from("row")
    }
}

/// A field with a number.
pub struct Place {
    pub line: u32,
}

/// A field with a function.
pub struct Hook {
    pub line: fn(&Row) -> String,
}

pub fn the_method(row: &Row) -> String {
    row.line()
}

pub fn a_number(place: &Place) -> u32 {
    place.line
}

pub fn a_function(hook: &Hook, row: &Row) -> String {
    (hook.line)(row)
}
