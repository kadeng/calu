import sinks
from sinks import Child, Target


def receivers() -> None:
    target = Target()
    Target.put(target, sinks.ByClass(), sinks.ToOther())
    child = Child()
    Child.put(child, sinks.ByChild(), sinks.ToOther())
    target.put(sinks.ByInstance(), sinks.ToOther())
    Target.build(sinks.ToBuild(), sinks.ToOther())
    Child.build(sinks.ToBuild(), sinks.ToOther())
    Target.send(sinks.ToSend(), sinks.ToOther())


def spreads(numbers: list[int]) -> None:
    sinks.two(*numbers, sinks.AfterSpread())
    sinks.early(sinks.BeforeSpread(), *numbers, sinks.TooLate())
    sinks.named(*numbers, sinks.NotNamed())
