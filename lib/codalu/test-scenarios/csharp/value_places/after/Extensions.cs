namespace Shop;

public static class Extensions
{
    extension(Store store)
    {
        public int Level
        {
            set
            {
                int Twice(int size) => size * 2;
                store.Save(Twice(value));
            }
            get => store.Save(1);
        }
    }

    extension(Crate crate)
    {
        public int Level
        {
            get => crate.Save(1);
            set { crate.Save(value); }
        }
    }
}

public class Levels
{
    public int Write(Store store) => store.Level = 1;

    public int Read(Store store) => store.Level;

    public int WriteCrate(Crate crate) => crate.Level = 1;
}
