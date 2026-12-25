namespace Shared;

public static class Clock
{
    public static int Now() => 11;

    public static Color Color => new Color();
}

public class Color
{
    public int Red() => 2;

    public static Color Mix() => new Color();
}
