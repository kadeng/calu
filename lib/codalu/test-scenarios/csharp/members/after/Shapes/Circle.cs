using System.Collections;
using System.Collections.Generic;

namespace Shapes;

public class Circle : IShape, IHandler<string>, IEnumerable<int>
{
    public virtual int Draw(int scale)
    {
        return scale * 2 + Reset();
    }

    /// <summary>A subclass can only hide it.</summary>
    public int Fill() => 1;

    public int Handle(string message) => message.Length;

    private int Reset() => 0;

    public IEnumerator<int> GetEnumerator()
    {
        yield return Fill();
    }

    IEnumerator IEnumerable.GetEnumerator() => GetEnumerator();
}
