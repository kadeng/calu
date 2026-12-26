namespace Shop.Pricing;

/// <summary>Writes prices.</summary>
public class PriceFormatter
{
    /// <summary>Returns the price in euros with two decimals.</summary>
    public string Format(decimal amount) => $"{amount:0.00} EUR";
}
