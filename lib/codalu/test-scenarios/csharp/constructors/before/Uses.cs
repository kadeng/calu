using System.Collections.Generic;

namespace App;

[Mark("a use")]
public class Uses
{
    private readonly Point field = new(1);

    private Point assigned;

    [Mark("a property")]
    public Point Property { get; } = new("a");

    public Point Made() => new Point(2);

    public Point Returned() => new(3);

    public void Assigned()
    {
        assigned = new();
        Point local = new("b");
        Take(new(4));
    }

    public List<Point> Listed() => new() { new(5), new Point() };

    public Pair Pairs() => new(1, new(6));

    public Pair Changed(Pair pair) => pair with { Right = new(7) };

    public Named Names() => new("c");

    public Box Boxed() => new(new Point(8));

    public Near Nears() => new Near(9L);

    public Plain Plains() => new Plain();

    public object Unknown() => Missing.Take(new(10));

    private static void Take(Point point)
    {
    }
}
