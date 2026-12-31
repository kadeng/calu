using Bin = Shop.Store;

namespace Shop;

/// <summary>Builds what the place of a switch expression wants.</summary>
public class Switches
{
    public void Local(int k)
    {
        Store store = k switch { 1 => new(1), _ => new(2) };
    }

    public Crate Other(int k)
    {
        Bin bin = (k switch { 1 => new(1), _ => k switch { 2 => new(2), _ => null } });
        return null;
    }

    public Store Returned(int k) => k switch { 1 => new(1), _ => null };

    public Crate Crates(int k)
    {
        return k switch { 1 => new(1), _ => null };
    }

    public Crate Unclear(int k)
    {
        Missing.Take(k switch { _ => new(1) });
        return null;
    }
}
