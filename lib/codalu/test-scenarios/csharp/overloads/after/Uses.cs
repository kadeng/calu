using System;

namespace App;

public class Uses
{
    private readonly Printer printer = new();

    public int Text() => printer.Print("a") + printer.Print($"b{1}") + printer.Print("c" + 1);

    public int Number(short few) => printer.Print(1) + printer.Print(few);

    /// <summary>The method for a character is private, so this is a number.</summary>
    public int Sign() => printer.Print('a');

    public int Maybe(int? number) => printer.Print(number) + printer.Print(number ?? 0) + printer.Print(number.Value);

    public int Big(long number) => printer.Print(number) + printer.Print(1L);

    public int OfThing(Thing thing) => printer.Print(thing) + printer.Print(new Thing());

    public int Any(object any, double number) => printer.Print(any) + printer.Print(number);

    public int Row(Thing thing) => printer.Print("a", thing) + printer.Print("a", 1, 2);

    public int Time(DateTime time) => printer.Print(time) + printer.Print(time, brief: true);

    public int Named(DateTime when) => printer.Print(brief: true, time: when);

    public int Unknown(Missing missing) => printer.Print(missing.Value);

    public int Subclass(Loud loud) => loud.Print(1.5) + loud.Print("a");

    public int Types() => printer.Find("a") + printer.Find<int>("b") + printer.Find<int, Thing>("c");
}
