"""Code that reads, writes and calls something named `line`."""

from app import places as p
from app.rows import Row


def the_method(row: Row) -> str:
    return row.line()


def the_method_as_a_value(row: Row):
    return row.line


# None of these can run `Row.line`.


def a_number(place: p.Place) -> int:
    return place.line


def a_number_under_another_name(renamed: p.Renamed) -> int:
    return renamed.line


def an_optional_text(maybe: p.Maybe):
    return maybe.line


def an_object(holder: p.Holder) -> int:
    return holder.line.line


def an_assigned_number(counter: p.Counter) -> int:
    counter.line = 3
    return counter.line


def an_inherited_number(child: p.Child) -> int:
    return child.line


def places_of_a_tuple(found: p.Found):
    return [place.line for place in found.sure]


def places_of_a_list(found: p.Found):
    return [place.line for place in found.unclear]


def places_of_both(found: p.Found):
    return {place.line for place in [*found.sure, *found.unclear]}


def places_of_a_parameter(places: tuple[p.Place, ...]):
    for place in places:
        print(place.line)


def the_first_place(places: tuple[p.Place, ...]) -> int:
    first, second = places
    return places[0].line + first.line + second.line


# These can, as far as anybody can tell.


def a_function(hook: p.Hook) -> str:
    return hook.line()


def a_function_under_another_name(aliased: p.Aliased) -> str:
    return aliased.line()


def a_number_under_an_assigned_name(counted: p.Counted) -> int:
    return counted.line


def a_number_or_a_function(either: p.Either):
    return either.line


def a_protocol(shaped: p.Shaped) -> str:
    return shaped.line()


def anything(loose: p.Loose):
    return loose.line


def a_type_variable(generic: p.Generic_):
    return generic.line


def a_library_type(dated: p.Dated):
    return dated.line


def a_class_with_an_unknown_base(unknown: p.Unknown):
    return unknown.line


def an_empty_field(empty: p.Empty):
    return empty.line


def a_replaced_number(replaced: p.Replaced):
    return replaced.line


def a_replaced_number_in_the_other_order(replaced: p.ReplacedAbove):
    return replaced.line


def a_dynamic_class(dynamic: p.Dynamic):
    return dynamic.line


def an_untyped_object(something):
    return something.line


# This one changes with the edit of `places`, which doesn't touch this file.


def a_switched_field(switch: p.Switch):
    return switch.line
