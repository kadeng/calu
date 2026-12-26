//! The audit log.

/// Writes days.
pub struct DayStamp;

impl DayStamp {
    /// Returns the day with its number.
    pub fn format(&self, day: u32) -> String {
        format!("day {day}")
    }
}

/// Returns one entry of the log.
pub fn entry(days: &DayStamp, day: u32) -> String {
    days.format(day)
}
