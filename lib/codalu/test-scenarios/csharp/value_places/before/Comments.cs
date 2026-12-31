namespace Shop;

/// <summary>Has comments where a value is looked for by its position.</summary>
public class Comments
{
    public static int Count(int size) => size;

    public int Returned()
    {
        return /* why */ Count(1);
    }

    public int Arrow() => /* why */ Count(2);

    public int Line() =>
        // why
        Count(3);

    public void Parts((Crate, Store) pair)
    {
        var (/* first */ crate, /* second */ store) = pair;
        crate.Save(1);
        store.Save(1);
    }

    public void Labeled()
    {
        goto done;
        done: Count(4); // why
    }

    public void Generic(Box<int> box, Box<int, int> pair)
    {
        box.Open();
        pair.Open();
    }
}

public class Box</* what */ T>
{
    public void Open()
    {
    }
}

public class Box<T, TMore>
{
    public void Open()
    {
    }
}
