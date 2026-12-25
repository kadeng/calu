namespace Shop;

public interface ILoads
{
    int Load();
}

public class Base
{
    protected int Audit() => 7;
}

public class Special : Store
{
    public int Checked() => Audit() + Load();
}
