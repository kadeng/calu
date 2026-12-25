using Shop;

namespace App;

public class App
{
    public int Run(Store store, ILoads loads) => store.Load() + loads.Load() + store.Save("a");

    public int Nested(Store.Row row) => row.Size();
}
