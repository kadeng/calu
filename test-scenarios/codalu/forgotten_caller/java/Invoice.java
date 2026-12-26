package shop.billing;

import shop.pricing.PriceFormatter;

/** Prints invoices. */
public class Invoice {
    private final PriceFormatter prices = new PriceFormatter();

    /** Returns one line of an invoice, with its price in euros. */
    public String line(String item, double amount) {
        return item + ": " + prices.format(amount);
    }
}
