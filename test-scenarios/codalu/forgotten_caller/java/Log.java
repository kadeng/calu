package shop.audit;

/** Writes the audit log. */
public class Log {
    /** Writes days. */
    static class DayStamp {
        /** Returns the day with its number. */
        String format(int day) {
            return "day " + day;
        }
    }

    private final DayStamp days = new DayStamp();

    /** Returns one entry of the log. */
    public String entry(int day) {
        return days.format(day);
    }
}
