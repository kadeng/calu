using static Hidden.Others;
using Texts;

namespace App.Inner;

public class Shown
{
    public string OnMoney(Texts.Money money) => Hidden.Others.Show(money);
}
