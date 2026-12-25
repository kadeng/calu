using Texts;

namespace App;

public class Uses
{
    public string OnMoney(Money money) => money.Show() + money?.Show();

    public string OnNumber(int number) => number.Show() + 5.Show("kg");

    public string AsFunction(Money money) => Formats.Show(money) + Formats.Show(3, "m");

    public string Chained(Money money) => money.Kept().Show();

    public int OwnFirst(Money money) => money.Total() + Formats.Total(money);

    public string Plain(Money money) => Formats.Plain(money);
}
