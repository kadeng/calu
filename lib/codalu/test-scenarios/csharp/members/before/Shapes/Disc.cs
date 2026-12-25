namespace Shapes;

public class Disc : Circle
{
    public new int Fill() => 2;

    public int Both() => Draw(3) + base.Fill() + Fill() + Reset();

    private int Reset() => 9;
}

/// <summary>Replaces the method, unlike the disc.</summary>
public class Ring : Circle
{
    public override int Draw(int scale) => scale + base.Draw(scale);
}
