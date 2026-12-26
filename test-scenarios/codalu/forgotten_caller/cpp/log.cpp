#include <string>

/// Writes days.
class DayStamp {
public:
    /// Returns the day with its number.
    std::string format(int day) const { return "day " + std::to_string(day); }
};

/// Returns one entry of the audit log.
std::string entry(const DayStamp& days, int day) {
    return days.format(day);
}
