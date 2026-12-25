using System;

namespace App;

public class Point
{
    public readonly int X;

    public Point() : this(0)
    {
    }

    public Point(int x)
    {
        X = x + 1;
    }

    public Point(string text) => X = text.Length;
}

public class Near : Point
{
    public Near() : base(1)
    {
    }

    /// <summary>Calls the constructor without parameters.</summary>
    public Near(long far)
    {
    }
}

/// <summary>Has no constructor of its own.</summary>
public class Plain : Point
{
}

public class Named(string name) : Point(name)
{
    public string Name => name;
}

public record Pair(int Left, Point Right);

public struct Box
{
    public Box(Point point)
    {
    }
}

[AttributeUsage(AttributeTargets.All)]
public class MarkAttribute : Attribute
{
    public MarkAttribute(string why)
    {
    }
}
