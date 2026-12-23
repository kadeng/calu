import sinks
from sinks import one_sink as send


def literals(others: list[int]) -> None:
    sinks.optional_first((sinks.OptionalFirst(), 1))
    sinks.optional_last((1, sinks.OptionalLast()))
    sinks.nested([(1, sinks.Nested())])
    send((sinks.LiteralSink(), sinks.LiteralObject()))
    sinks.variadic((sinks.VariadicFirst(), sinks.VariadicLast()))
    send((*others, sinks.AfterSpread()))


def declared(pair: tuple[sinks.DeclaredSink, sinks.DeclaredObject]) -> None:
    send(pair)


def compared(a: int, b: int, c: int) -> None:
    sinks.middle((max(a > b, c), sinks.AfterComparison()))
