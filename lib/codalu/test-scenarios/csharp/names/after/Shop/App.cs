using R = Shop.Rules.Rule;

namespace Shop
{
    using Shop.Rules;

    public class App
    {
        private Color Color { get; } = Color.Mix();

        /// <summary>The clock of the global using.</summary>
        public int Shared() => Clock.Now();

        /// <summary>A namespace below the own one.</summary>
        public int Relative() => Tools.Clock.Now();

        public int Full() => global::Shop.Tools.Clock.Now() + Shop.Tools.Clock.Now();

        public int Plain(Rule rule) => rule.Check() + R.Limit() + Rule.Limit();

        public int One(Rule<int> rule) => rule.Check();

        public int Two(Rule<int, string> rule) => rule.Check() + rule.Test();

        /// <summary>The property has the name of its type.</summary>
        public int SameName() => Color.Red();

        public int Hidden(int Clock) => Clock;
    }
}

namespace Shop.Tools.Inner
{
    public class Deep
    {
        /// <summary>A namespace around the own one comes before the global using.</summary>
        public int Outer() => Clock.Now();
    }
}
