using Shop.Pricing;

namespace Shop.Billing;

/// <summary>Prints invoices.</summary>
public class Invoice
{
    private readonly PriceFormatter _prices = new();

    /// <summary>Returns one line of an invoice, with its price in euros.</summary>
    public string Line(string item, decimal amount) => $"{item}: {_prices.Format(amount)}";
}
