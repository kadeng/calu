namespace Shop;

public static class Same
{
    public static bool Equals(this Store store) => true;

    public static bool Differs(Store store) => store.Equals();
}
