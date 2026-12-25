namespace Shop;

/// <summary>One class in two files.</summary>
public partial class Store : Base
{
    public int Save(string name) => Count(name) + Audit();

    private int Count(string name) => name.Length + 1;

    public partial class Row
    {
        public int Size() => Weight();
    }
}
