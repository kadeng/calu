import { Either, Foreign, Loose, Named, Place, Row, Spot } from "./shapes";

export function theMethod(row: Row) {
  return row.line();
}

export function aNumber(place: Place) {
  return place.line;
}

export function aText(named: Named) {
  return named.line;
}

export function aParameterProperty(spot: Spot) {
  return spot.line;
}

export function aNumberOrAFunction(either: Either) {
  return either.line;
}

export function anything(loose: Loose) {
  return loose.line;
}

export function aLibraryType(foreign: Foreign) {
  return foreign.line;
}
