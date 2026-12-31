//! What Codalu knows about Kotlin's standard library.
//!
//! Its sources are not indexed. The tables say what a function literal passed to one of its
//! functions works with, and what the most used functions and properties return. They hold
//! types with the words of [`LibraryCall`]: `map` returns `List[$result]`, a list of what the
//! literal returns.
//!
//! A name is only looked up here if it leads to nothing in the indexed files, and for a call
//! with a receiver only if the receiver has a library type. A name is listed if the common uses
//! of that name in the standard library and in kotlinx.coroutines agree. The entry does not fit
//! every other use: `find` is described for collections, not for `Regex`.

use codalu_core::LibraryCall;

/// Type that is not known.
const OPEN: &str = "?";

/// Look up a function.
///
/// Args:
/// - `on`: Resolved type it is called on, or `?`.
/// - `name`: Bare function name.
///
/// Returns:
/// Its [`LibraryCall`], or `None` for a function that is not listed.
pub fn call(on: &str, name: &str) -> Option<LibraryCall> {
    let item = Some("$item");
    let subject = Some("$subject");
    let open = Some(OPEN);
    let coroutine = Some("CoroutineScope");
    let (this, parameter, returns) = match name {
        // Scope functions.
        "apply" => (subject, None, "$subject"),
        "with" | "run" => (subject, None, "$result"),
        "also" | "takeIf" | "takeUnless" => (None, subject, "$subject"),
        "let" | "use" => (None, subject, "$result"),
        "requireNotNull" | "checkNotNull" => (None, None, "$subject"),
        "to" => (None, None, "tuple[$subject,$argument]"),
        // Functions that run a literal once and return its result.
        "synchronized" | "withLock" => (None, None, "$result"),
        "ifEmpty" | "ifBlank" => (None, None, "$subject|$result"),
        "error" | "TODO" => (None, None, "Nothing"),
        "runCatching" => (subject, None, "Result[$result]"),
        "launch" | "async" => (coroutine, None, OPEN),
        "runBlocking" | "coroutineScope" | "supervisorScope" | "withContext" | "withTimeout"
        | "withTimeoutOrNull" => (coroutine, None, "$result"),
        "runTest" => (Some("TestScope"), None, OPEN),
        "buildString" => (Some("StringBuilder"), None, "String"),
        "buildList" => (Some("MutableList[?]"), None, "List[$types]"),
        "flow" => (Some("FlowCollector"), None, "Flow[$types]"),
        "sequence" => (Some("SequenceScope"), None, "List[$types]"),
        "lazy" | "repeat" | "thread" | "check" | "require" | "measureTimeMillis"
        | "assertFails" | "assertFailsWith" | "getOrDefault" | "fold" | "foldIndexed"
        | "reduce" | "invokeOnCompletion" | "computeIfAbsent" => (None, open, OPEN),
        // Collections, sequences and flows.
        "forEach" | "any" | "all" | "none" | "count" | "sumOf" | "maxOf" | "minOf"
        | "maxOfOrNull" | "minOfOrNull" | "associate" | "removeIf" | "removeAll" | "retainAll"
        | "indexOfFirst" | "indexOfLast" | "collect" | "collectLatest" => (None, item, OPEN),
        "joinToString" => (None, item, "String"),
        "mapTo" | "filterTo" | "mapNotNullTo" | "flatMapTo" => (None, item, "$argument"),
        "map" | "mapNotNull" => (None, item, "List[$result]"),
        "firstNotNullOf" | "firstNotNullOfOrNull" | "flatMap" => (None, item, "$result"),
        "mapIndexed" | "mapIndexedNotNull" => (None, open, "List[$result]"),
        "associateWith" => (None, item, "Map[$item,$result]"),
        "associateBy" => (None, item, "Map[$result,$item]"),
        "groupBy" => (None, item, "Map[$result,List[$item]]"),
        "mapValues" => (None, item, "Map[$key,$result]"),
        "partition" => (None, item, "tuple[$subject,$subject]"),
        "filter" | "filterNot" | "onEach" | "takeWhile" | "dropWhile" => (None, item, "$subject"),
        "sortedBy" | "sortedByDescending" | "distinctBy" => (None, item, "List[$item]"),
        "first" | "last" | "single" | "firstOrNull" | "lastOrNull" | "singleOrNull" | "find"
        | "findLast" | "maxByOrNull" | "minByOrNull" | "maxBy" | "minBy" | "random"
        | "randomOrNull" => (None, item, "$item"),
        "forEachIndexed" | "filterIndexed" | "windowed" | "zip" | "onFailure" | "onSuccess" => {
            (None, open, OPEN)
        }
        "get" | "getValue" | "getOrNull" | "getOrThrow" | "elementAt" | "elementAtOrNull"
        | "removeFirst" | "removeLast" | "removeFirstOrNull" | "removeLastOrNull" => {
            (None, None, "$at")
        }
        "getOrPut" | "getOrElse" => (None, open, "$at|$result"),
        "toList" | "toSet" | "toMutableList" | "toMutableSet" | "sorted" | "sortedWith"
        | "sortedDescending" | "asSequence" | "asIterable" | "filterNotNull" | "shuffled"
        | "asReversed" | "distinct" => (None, None, "List[$item]"),
        "plus" | "minus" | "times" | "div" | "rem" => (None, None, arithmetic(on, name)),
        "take" | "drop" | "takeLast" | "dropLast" | "reversed" | "orEmpty" | "toMutableMap"
        | "subList" => (None, None, "$subject"),
        "chunked" => (None, None, "List[$subject]"),
        "flatten" => (None, None, "$item"),
        "withIndex" => (None, None, "List[tuple[Int,$item]]"),
        "rangeTo" | "rangeUntil" | "until" | "downTo" => (None, None, "List[$subject]"),
        "listOf" | "mutableListOf" | "arrayListOf" | "setOf" | "mutableSetOf" | "hashSetOf"
        | "linkedSetOf" | "sequenceOf" | "arrayOf" | "listOfNotNull" | "setOfNotNull"
        | "flowOf" => (None, None, "List[$elements]"),
        "emptyList" | "emptySet" | "emptySequence" | "filterIsInstance" => {
            (None, None, "List[$types]")
        }
        "mapOf" | "mutableMapOf" | "hashMapOf" | "linkedMapOf" | "emptyMap" => {
            (None, None, "Map[$types]")
        }
        "MutableStateFlow" | "mutableStateOf" => (None, None, "StateFlow[$elements]"),
        // Text.
        "trim"
        | "trimEnd"
        | "trimStart"
        | "trimIndent"
        | "trimMargin"
        | "lowercase"
        | "uppercase"
        | "substring"
        | "substringBefore"
        | "substringAfter"
        | "substringBeforeLast"
        | "substringAfterLast"
        | "removePrefix"
        | "removeSuffix"
        | "removeSurrounding"
        | "padStart"
        | "padEnd"
        | "toString" => (None, None, "String"),
        "matchEntire" => (None, None, "MatchResult"),
        "split" | "lines" => (None, None, "List[String]"),
        _ => return None,
    };
    Some(LibraryCall {
        this,
        parameter,
        returns,
    })
}

/// Look up what an arithmetic operator returns.
///
/// Args:
/// - `on`: Resolved type of the left operand, or `?`.
/// - `name`: `plus`, `minus`, `times`, `div` or `rem`.
///
/// Returns:
/// The type with the words of [`LibraryCall`]. The larger type of two numbers wins, so for most
/// numbers both the left type and that of the right operand are given. `Char - Char` is an
/// `Int` and `Char - Int` a `Char`. `Char + Int` is a `Char` and `Char + String` a `String`, so
/// the right type is given there too. Everything else, such as a list or a string, keeps its type.
fn arithmetic(on: &str, name: &str) -> &'static str {
    match on.strip_prefix("kotlin.").unwrap_or(on) {
        "Byte" | "Short" | "Int" => "Int|$argument",
        "Long" => "Long|$argument",
        "Float" => "Float|$argument",
        "UByte" | "UShort" | "UInt" => "UInt|$argument",
        "Char" if name == "minus" => "Char|Int",
        "Char" => "Char|$argument",
        _ => "$subject",
    }
}

/// Look up a property.
///
/// Args:
/// - `name`: Bare property name.
///
/// Returns:
/// Its type, or `None` for one that is not listed.
pub fn property(name: &str) -> Option<&'static str> {
    Some(match name {
        "first" | "key" => "$first",
        "second" | "value" => "$second",
        "keys" => "List[$key]",
        "values" => "List[$value]",
        "entries" => "$subject",
        "size" | "length" | "lastIndex" => "Int",
        "indices" => "List[Int]",
        "groupValues" => "List[String]",
        _ => return None,
    })
}

/// Check whether no class can derive from a library type.
///
/// Args:
/// - `ty`: Type name, with or without its package and type arguments.
///
/// Returns:
/// True for numbers, characters, strings, booleans, `Unit`, the arrays and pairs.
pub fn is_final(ty: &str) -> bool {
    let name = ty.split('[').next().unwrap_or(ty);
    let name = name.strip_prefix("kotlin.").unwrap_or(name);
    matches!(
        name,
        "Boolean"
            | "Byte"
            | "Short"
            | "Int"
            | "Long"
            | "UByte"
            | "UShort"
            | "UInt"
            | "ULong"
            | "Float"
            | "Double"
            | "Char"
            | "String"
            | "Unit"
            | "Nothing"
            | "Array"
            | "BooleanArray"
            | "ByteArray"
            | "ShortArray"
            | "IntArray"
            | "LongArray"
            | "FloatArray"
            | "DoubleArray"
            | "CharArray"
            | "Pair"
            | "Triple"
            | "tuple"
    )
}
