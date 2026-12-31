using System;

namespace Shop;

public class Base
{
    public Base()
    {
    }

    public void Put(object thing)
    {
    }

    protected internal void Put(string text)
    {
    }

    protected void Put(int number)
    {
    }
}

public class WithStatic : Base
{
    static WithStatic()
    {
    }
}

public class WithBoth : Base
{
    static WithBoth()
    {
    }

    public WithBoth(int size)
    {
    }
}

public class Without : Base
{
}

public class Neighbour
{
    public void Text(Base target) => target.Put("a");

    public void Number(Base target) => target.Put(1);
}

public class Lambdas
{
    public void Defaults()
    {
        var most = (int size = Store.Most) => size;
        var other = (int first, int size = Crate.Most) => size;
    }
}

public class Mentions
{
    public Type Array() => typeof(Store[]);

    public bool Checked(object thing) => thing is Store[] stores;

    public void Arguments()
    {
        Missing.Load<Store[]>();
        Missing.Load<Store?>();
        Missing.Load<(int, Store)>();
        Missing.Load<Crate[]>();
    }
}
