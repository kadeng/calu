/** Writes days. */
export class DayStamp {
  /** Returns the day with its number. */
  format(day: number): string {
    return `day ${day}`;
  }
}

/** Returns one entry of the audit log. */
export function entry(days: DayStamp, day: number): string {
  return days.format(day);
}
