namespace Shop.Rules
{
    /// <summary>Three types with one name.</summary>
    public class Rule
    {
        public int Check() => 0;

        public static int Limit() => 5;
    }

    public class Rule<T>
    {
        public int Check() => 1;
    }

    public class Rule<T, TValue> : Rule<T>
    {
        public int Test() => Check();
    }
}

namespace Shop.Tools
{
    public class Clock
    {
        public static int Now() => 3;
    }
}
