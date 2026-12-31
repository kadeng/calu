using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading;
using Bus;

namespace Shop;

/// <summary>Fails while it reads.</summary>
public class ReadFailure : IOException
{
    public override string Message => "read";
}

/// <summary>Fails while it counts.</summary>
public class CountFailure : OverflowException
{
    public override string Message => "count";
}

/// <summary>Uses types of .NET and of a library that is not there.</summary>
public class Library
{
    public string OnSystem(SystemException error) => error.Message;

    public string OnArithmetic(ArithmeticException error) => error.Message;

    public string OnArgument(ArgumentException error) => error.Message;

    public void OnOverloads(IOException read, TimeoutException late, AggregateException many)
    {
        Tell(read);
        Tell(late);
        Tell(many);
    }

    public void OnText(ArgumentException error) => Tell(error.Message);

    public void Taken(BlockingCollection<Store> queue, CancellationToken token)
    {
        queue.Take().Save(1);
        queue.Take(token).Save(2);
    }

    public void TakenCrate(BlockingCollection<Crate> queue) => queue.Take().Save(1);

    public void TakenUnclear()
    {
        var queue = Missing.Queue();
        queue.Take().Save(1);
    }

    public void FirstOnes(List<Store> stores)
    {
        foreach (var store in stores.Take(2))
        {
            store.Save(1);
        }
    }

    public void Consumed(ConsumeContext<Store> context) => context.Message.Save(1);

    public static void Tell(SystemException error)
    {
    }

    public static void Tell(object thing)
    {
    }

    public static void Tell(string text)
    {
    }
}
