using System;
using System.Collections;
using System.Collections.Generic;
using System.Threading.Tasks;

namespace Shop;

public class Store : IDisposable
{
    private int size;

    public event Action<Store> Changed;

    public int Size
    {
        get { return size + 1; }
        set { size = Checked(value); }
    }

    public int this[int index] => index;

    public static Store operator +(Store left, Store right) => left;

    public static implicit operator int(Store store) => store.size;

    public static Task<Store> Open() => Task.FromResult(new Store());

    public Store Save(int times) => this;

    public bool IsFull(Store other) => true;

    public void Dispose()
    {
    }

    public void Raise() => Changed?.Invoke(this);

    private static int Checked(int value) => value;
}

public class Shelf : IEnumerable<Store>
{
    public IEnumerator<Store> GetEnumerator() => null;

    IEnumerator IEnumerable.GetEnumerator() => null;
}

/// <summary>Has members of the same names.</summary>
public class Other
{
    public int Size { get; set; }

    public int Save(int times) => times;
}
