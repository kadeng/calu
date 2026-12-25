namespace Shop;

public partial class Store : ILoads
{
    public int Load() => Count("all") + Save("all") + Audit() + new Row().Size();

    public partial class Row
    {
        private int Weight() => 3;
    }
}

/// <summary>Another class with one of the names.</summary>
public class Other
{
    public int Count(string name) => 0;

    public int Run() => Count("mine");
}
