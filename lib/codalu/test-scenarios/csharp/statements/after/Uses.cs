using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;

namespace Shop;

public class Uses
{
    private readonly List<Store> stores = new();

    public int Read(Store store, Other other) => store.Size + other.Size;

    public void Write(Store store, Other other)
    {
        store.Size = 1;
        other.Size = 2;
        store.Size += 3;
    }

    public int Index(Store store) => store[1];

    public Store Added(Store a, Store b) => (a + b).Save(1);

    public async Task<int> Waited()
    {
        var store = await Store.Open();
        using var second = await Store.Open();
        return store.Save(2).Size + second.Size;
    }

    public void Used()
    {
        using (var store = new Store())
        {
            store.Save(3);
        }
    }

    public int Looped(Shelf shelf)
    {
        foreach (var store in shelf)
        {
            store.Save(4);
        }
        return 0;
    }

    public object Lambdas() => stores.Where(s => s.IsFull(s)).Select(s => s.Save(5)).First().Save(6);

    public object Query() => from store in stores where store.Size > 1 select store.Save(7);

    /// <summary>The names of methods are values here.</summary>
    public void Named(Store store)
    {
        Func<int, Store> save = store.Save;
        store.Changed += Later;
        save(8);
    }

    private void Later(Store store) => store.Save(9);

    public int Matched(object thing) => thing switch
    {
        Store { Size: > 1 } store => store.Save(10).Size,
        Other other => other.Save(11),
        _ => 0,
    };

    public int Inside(Store store)
    {
        return Local(store) + Local(store);

        int Local(Store given) => given.Save(12).Size;
    }

    public int Branches(Store store)
    {
#if DEBUG
        store.Save(13);
#else
        store.Dispose();
#endif
        return 0;
    }

    public void Compiled(Store store,
#if DEBUG
        int more,
#else
        string more,
#endif
        int last)
    {
        store.Save(last);
    }

    public string Text(Store store) => $"{store.Save(14)} of {nameof(store.Size)}";
}
