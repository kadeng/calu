package kiosk.audit

/** Writes days. */
class DayStamp {
    /** Returns the day with its number. */
    fun format(day: Int): String = "day $day"
}

/** Writes the audit log. */
class Log(private val days: DayStamp) {
    /** Returns one entry of the log. */
    fun entry(day: Int): String = days.format(day)
}
