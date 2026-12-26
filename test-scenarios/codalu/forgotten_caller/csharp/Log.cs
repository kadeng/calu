namespace Shop.Audit;

/// <summary>Writes days.</summary>
public class DayStamp
{
    /// <summary>Returns the day with its number.</summary>
    public string Format(int day) => $"day {day}";
}

/// <summary>Writes the audit log.</summary>
public class Log
{
    private readonly DayStamp _days = new();

    /// <summary>Returns one entry of the log.</summary>
    public string Entry(int day) => _days.Format(day);
}
