using System.Collections.Generic;
using System.IO;
using Shapes;

namespace Uses;

public class Uses
{
    private readonly Circle circle = new Circle();

    public IShape Contract { get; set; }

    public int OnField() => circle.Draw(1) + this.circle.Draw(2);

    public int OnContract() => Contract.Draw(3);

    public int OnSubclass(Disc disc) => disc.Draw(4) + disc.Fill();

    public int OnRing(Ring ring) => ring.Draw(4) + ring.Fill();

    public int OnOther(Label label) => label.Draw(5) + label.Fill();

    public int OnBounded<T>(T shape) where T : IShape => shape.Draw(6);

    public int OnItems(List<Circle> circles, Dictionary<string, Label> labels)
    {
        var sum = 0;
        foreach (var each in circles)
        {
            sum += each.Draw(7);
        }
        foreach (var (name, label) in labels)
        {
            sum += label.Draw(8);
        }
        return sum + circles[0].Draw(9) + labels["a"].Draw(10);
    }

    public int OnChecked(object thing)
    {
        if (thing is Circle found && found.Draw(11) > 0)
        {
            return 1;
        }
        if (thing is not Label label)
        {
            return (thing as Circle)?.Draw(12) ?? 0;
        }
        return label.Draw(13) + ((Circle)thing).Draw(14);
    }

    public int OnUnknown(Missing missing) => missing.Shape.Draw(15);

    public void OnLibrary(StringWriter writer) => writer.Flush();

    public int Handled(IHandler<string> handler) => handler.Handle("a") + circle.Handle("b");

    public int Walked()
    {
        var sum = 0;
        foreach (var number in circle)
        {
            sum += number;
        }
        return sum;
    }
}
