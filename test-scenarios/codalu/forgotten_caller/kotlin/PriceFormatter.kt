package kiosk.pricing

/** Writes prices. */
class PriceFormatter {
    /** Returns the price in euros with two decimals. */
    fun format(amount: Double): String = "%.2f EUR".format(amount)
}
