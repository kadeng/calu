package kiosk.billing

import kiosk.pricing.PriceFormatter

/** Prints invoices. */
class Invoice(private val prices: PriceFormatter) {
    /** Returns one line of an invoice, with its price in euros. */
    fun line(item: String, amount: Double): String = "$item: ${prices.format(amount)}"
}
