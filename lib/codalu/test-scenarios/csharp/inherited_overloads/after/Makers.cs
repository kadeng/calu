namespace Shop;

class First { public int Run() => 1; }

class Second { public int Run() => 2; }

class Third { public int Run() => 3; }

class Maker { public First Make(string name) => new First(); }

class Counting : Maker { public Second Make(int count) => new Second(); public new Third Make(string name) => new Third(); }

class Uses
{
    int Inherited(Counting maker) => maker.Make("x").Run();
    int Own(Counting maker) => maker.Make(1).Run();
}
