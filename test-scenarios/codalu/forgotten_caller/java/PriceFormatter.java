package shop.pricing;

/** Writes prices. */
public class PriceFormatter {
    /** Returns the price in euros with two decimals. */
    public String format(double amount) {
        return String.format("%.2f EUR", amount);
    }
}
