using System;

namespace App;

public class Thing
{
}

public class Printer
{
    public int Print(string text) => 1;

    public int Print(int number) => 22;

    public int Print(int? number) => 3;

    public int Print(long number) => 4;

    public int Print(Thing thing) => 5;

    public int Print(object any) => 6;

    public int Print(string text, params object[] rest) => 7;

    public int Print<T>(string text, T value) => 8;

    public int Print(DateTime time, bool brief = false) => 9;

    private int Print(char sign) => 10;

    public int Own(char sign) => Print(sign);

    public int Find<T>(string name) => 11;

    public int Find(string name) => 12;

    public int Find<TKey, T>(string name) => 13;
}

public class Loud : Printer
{
    public int Print(double number) => 14;
}
