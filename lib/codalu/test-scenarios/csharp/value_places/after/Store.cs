using System;

namespace Shop;

public class Store
{
    public const int Most = 9;

    public Store()
    {
    }

    public Store(int size)
    {
    }

    public int Save(int times) => times + 1;
}

/// <summary>Has members of the same names.</summary>
public class Crate
{
    public const int Most = 7;

    public Crate()
    {
    }

    public Crate(int size)
    {
    }

    public int Save(int times) => times;
}
