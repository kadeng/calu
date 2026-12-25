namespace Shapes;

/// <summary>Something that can be drawn.</summary>
public interface IShape
{
    /// <summary>Draws at a scale.</summary>
    int Draw(int scale);

    /// <summary>Draws two times.</summary>
    int Twice() => Draw(1) + Draw(2);
}

/// <summary>Takes messages of one kind.</summary>
public interface IHandler<T>
{
    /// <summary>Takes a message.</summary>
    int Handle(T message);
}
