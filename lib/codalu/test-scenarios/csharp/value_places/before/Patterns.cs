using System.Collections.Generic;

namespace Shop;

/// <summary>Takes lists apart by patterns.</summary>
public class Patterns
{
    public void OnList(List<Store> stores, List<Crate> crates)
    {
        if (stores is [var first, ..])
        {
            first.Save(1);
        }
        if (crates is [var crate, ..])
        {
            crate.Save(1);
        }
    }

    public void OnArray(Store[] stores)
    {
        switch (stores)
        {
            case [{ } only]:
                only.Save(1);
                break;
            case [_, .. var rest] all:
                rest[0].Save(2);
                all[0].Save(3);
                break;
        }
    }

    public void OnNested(List<Store[]> rows)
    {
        if (rows is [[.., var last], ..])
        {
            last.Save(1);
        }
    }

    public void OnShelf(Shelf shelf)
    {
        if (shelf is [var crate, var other])
        {
            crate.Save(1);
        }
    }
}

public class Shelf
{
    public int Count => 2;

    public Crate this[int index] => null;
}
