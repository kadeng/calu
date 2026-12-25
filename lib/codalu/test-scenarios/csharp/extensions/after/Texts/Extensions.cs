namespace Texts;

public static class Formats
{
    /// <summary>Extends every shape of number.</summary>
    public static string Show(this int number, string unit = "") => unit + number;

    public static string Show(this Money money) => money.Amount.Show("EUR");

    public static T Kept<T>(this T value) where T : class => value;

    /// <summary>The class has a method of this name, which comes first.</summary>
    public static int Total(this Money money) => 0;

    /// <summary>No extension method.</summary>
    public static string Plain(Money money) => money.Show();
}

public class Money
{
    public int Amount;

    public int Total() => Amount;
}
