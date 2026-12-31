//! What Codalu knows about Java's standard library.
//!
//! Its sources are not indexed. The tables say what a lambda passed to one of its methods works
//! with, and what the most used methods return. They hold types with the words of
//! [`LibraryCall`]: `map` returns `library.List[$result]`, items of the type that the lambda
//! returns. That is no class of Java. It stands for any container, because the table does not
//! know whether it is a list, a stream or an `Optional`.
//!
//! A name is only looked up here if it leads to nothing in the indexed files, and for a call
//! with a receiver only if the receiver has a library type. A name should be listed only if every
//! method of that name in the common packages agrees, as far as the table can say it. Not every
//! entry keeps to that: `max` and `min` are listed as the methods of a stream, although
//! `Math.max` returns a number. The type that a method is called on tells the `peek` of a
//! stream from that of a queue.
//!
//! The operators `&`, `|`, `^`, `~` and the signs are listed like methods of their left or only
//! operand, because their result depends on its type.

use codalu_core::LibraryCall;

/// Type that is not known.
const OPEN: &str = "?";

/// Look up a method or operator.
///
/// Args:
/// - `on`: Resolved type it is called on, or `?`.
/// - `name`: Bare method name, or the operator.
///
/// Returns:
/// Its [`LibraryCall`], or `None` for a method that is not listed.
pub fn call(on: &str, name: &str) -> Option<LibraryCall> {
    let item = Some("$item");
    let open = Some(OPEN);
    let (parameter, returns) = match name {
        // Streams, collections and `Optional`.
        "forEach" | "forEachOrdered" | "removeIf" | "anyMatch" | "allMatch" | "noneMatch"
        | "ifPresent" | "ifPresentOrElse" => (item, OPEN),
        "map" => (item, "library.List[$result]"),
        "flatMap" => (item, "$result"),
        "mapToObj" => (open, "library.List[$result]"),
        "mapToInt" => (item, "library.List[int]"),
        "mapToLong" => (item, "library.List[long]"),
        "mapToDouble" => (item, "library.List[double]"),
        "peek" if !is_stream(on) => (item, "$item"),
        "filter" | "peek" | "takeWhile" | "dropWhile" | "sorted" => (item, "$subject"),
        "max" | "min" => (item, "library.List[$item]"),
        "stream" | "parallelStream" | "iterator" | "listIterator" | "distinct" | "limit"
        | "skip" | "toList" | "findFirst" | "findAny" | "subList" | "boxed" | "parallel"
        | "sequential" | "descendingIterator" => (None, "library.List[$item]"),
        "orElse" | "orElseThrow" | "next" | "previous" | "getFirst" | "getLast" | "removeFirst"
        | "removeLast" | "pollFirst" | "pollLast" | "peekFirst" | "peekLast" | "poll" | "pop"
        | "element" | "take" => (None, "$item"),
        "orElseGet" => (None, "$item|$result"),
        "get" | "getOrDefault" => (None, "$at"),
        "computeIfAbsent" | "putIfAbsent" => (open, "$at"),
        "keySet" => (None, "library.List[$key]"),
        "values" => (None, "library.List[$value]"),
        "entrySet" => (None, "$subject"),
        "getKey" => (None, "$first"),
        "getValue" => (None, "$second"),
        "asList" | "singletonList" | "singleton" => (None, "library.List[$elements]"),
        "requireNonNull" => (None, "$argument"),
        "requireNonNullElse" => (None, "$elements"),
        "&" | "|" | "^" => (None, promoted(on, true)),
        "+" | "-" | "~" => (None, promoted(on, false)),
        // Text and numbers.
        "trim" | "strip" | "substring" | "toLowerCase" | "toUpperCase" | "toString"
        | "getSimpleName" | "repeat" | "getMessage" => (None, "String"),
        "toCharArray" => (None, "Array[char]"),
        "charAt" => (None, "char"),
        "append" | "insert" => (None, "$subject"),
        // The length of a string is an `int`, that of a file a `long`.
        "length" | "size" => (None, "int|long"),
        "hashCode" | "indexOf" | "lastIndexOf" | "compareTo" | "intValue" | "parseInt" => {
            (None, "int")
        }
        "equals" | "equalsIgnoreCase" | "isEmpty" | "isBlank" | "isPresent" | "hasNext"
        | "contains" | "containsKey" | "containsValue" | "startsWith" | "endsWith" | "matches" => {
            (None, "boolean")
        }
        _ => return None,
    };
    Some(LibraryCall {
        this: None,
        parameter,
        returns,
    })
}

/// Check whether a type can be a stream.
///
/// Args:
/// - `on`: Resolved type, or `?`.
///
/// Returns:
/// True for `Stream`, `IntStream` and the like, and for the container of unknown class that the
/// table's own methods return, such as `stream`.
fn is_stream(on: &str) -> bool {
    let name = on.split('[').next().unwrap_or(on);
    name == "library.List" || name.ends_with("Stream")
}

/// Find the type of an operator's result by Java's numeric promotion.
///
/// Args:
/// - `on`: Resolved type of the left or only operand, or `?`.
/// - `has_right`: True for an operator with a right operand.
///
/// Returns:
/// The type with the words of [`LibraryCall`]. Types shorter than `int` become `int`. With a
/// right operand its type is a second possibility then. `?` for a type that is not listed.
fn promoted(on: &str, has_right: bool) -> &'static str {
    match on.strip_prefix("java.lang.").unwrap_or(on) {
        "byte" | "short" | "char" | "int" | "Byte" | "Short" | "Character" | "Integer" => {
            if has_right {
                "int|$argument"
            } else {
                "int"
            }
        }
        "long" | "Long" => "long",
        "float" | "Float" => "float",
        "double" | "Double" => "double",
        "boolean" | "Boolean" => "boolean",
        _ => OPEN,
    }
}

/// Look up a field.
///
/// Args:
/// - `name`: Bare field name.
///
/// Returns:
/// `int` for the length of an array, else `None`.
pub fn property(name: &str) -> Option<&'static str> {
    (name == "length").then_some("int")
}

/// Look up the only method of an interface that a lambda can be the body of.
///
/// Args:
/// - `name`: Bare name of the interface.
///
/// Returns:
/// `fun[Result,Parameter]`, in which `$0` is the interface's first type argument, or `None` for
/// an interface that is not listed.
pub fn function_type(name: &str) -> Option<&'static str> {
    Some(match name {
        "Runnable" => "fun[void]",
        "Supplier" | "Callable" => "fun[$0]",
        "Consumer" => "fun[void,$0]",
        "BiConsumer" => "fun[void,$0,$1]",
        "Predicate" => "fun[boolean,$0]",
        "BiPredicate" => "fun[boolean,$0,$1]",
        "Function" => "fun[$1,$0]",
        "BiFunction" => "fun[$2,$0,$1]",
        "UnaryOperator" => "fun[$0,$0]",
        "BinaryOperator" => "fun[$0,$0,$0]",
        "Comparator" => "fun[int,$0,$0]",
        "ToIntFunction" => "fun[int,$0]",
        "ToLongFunction" => "fun[long,$0]",
        "ToDoubleFunction" => "fun[double,$0]",
        "ToIntBiFunction" => "fun[int,$0,$1]",
        "IntFunction" => "fun[$0,int]",
        "IntPredicate" => "fun[boolean,int]",
        "IntConsumer" => "fun[void,int]",
        "IntSupplier" => "fun[int]",
        "LongSupplier" => "fun[long]",
        "BooleanSupplier" => "fun[boolean]",
        _ => return None,
    })
}

/// Look up the package of a type that every file sees without an import.
///
/// Args:
/// - `name`: Bare type name.
///
/// Returns:
/// `java.lang` for those of its classes, interfaces, exceptions and annotations that code uses
/// often. `None` for every other name, and for those that [`is_final`] knows without a package.
pub fn implicit_package(name: &str) -> Option<&'static str> {
    let known = matches!(
        name,
        "Appendable"
            | "AutoCloseable"
            | "CharSequence"
            | "ClassLoader"
            | "Cloneable"
            | "Comparable"
            | "Deprecated"
            | "Enum"
            | "FunctionalInterface"
            | "Iterable"
            | "Module"
            | "Number"
            | "Override"
            | "Process"
            | "ProcessBuilder"
            | "Readable"
            | "Record"
            | "Runnable"
            | "Runtime"
            | "SafeVarargs"
            | "StackTraceElement"
            | "SuppressWarnings"
            | "Thread"
            | "ThreadGroup"
            | "ThreadLocal"
            | "Throwable"
    ) || name.ends_with("Exception") && java_lang_exception(name)
        || name.ends_with("Error") && java_lang_error(name);
    known.then_some("java.lang")
}

/// Check whether a name is an exception of `java.lang`.
///
/// Args:
/// - `name`: Bare name.
///
/// Returns:
/// True for those that code uses often.
fn java_lang_exception(name: &str) -> bool {
    matches!(
        name,
        "ArithmeticException"
            | "ArrayIndexOutOfBoundsException"
            | "ArrayStoreException"
            | "ClassCastException"
            | "ClassNotFoundException"
            | "CloneNotSupportedException"
            | "Exception"
            | "IllegalAccessException"
            | "IllegalArgumentException"
            | "IllegalMonitorStateException"
            | "IllegalStateException"
            | "IllegalThreadStateException"
            | "IndexOutOfBoundsException"
            | "InstantiationException"
            | "InterruptedException"
            | "NegativeArraySizeException"
            | "NoSuchFieldException"
            | "NoSuchMethodException"
            | "NullPointerException"
            | "NumberFormatException"
            | "ReflectiveOperationException"
            | "RuntimeException"
            | "SecurityException"
            | "StringIndexOutOfBoundsException"
            | "UnsupportedOperationException"
    )
}

/// Check whether a name is an error of `java.lang`.
///
/// Args:
/// - `name`: Bare name.
///
/// Returns:
/// True for those that code uses often.
fn java_lang_error(name: &str) -> bool {
    matches!(
        name,
        "AbstractMethodError"
            | "AssertionError"
            | "Error"
            | "ExceptionInInitializerError"
            | "IncompatibleClassChangeError"
            | "InternalError"
            | "LinkageError"
            | "NoClassDefFoundError"
            | "NoSuchFieldError"
            | "NoSuchMethodError"
            | "OutOfMemoryError"
            | "StackOverflowError"
            | "UnsatisfiedLinkError"
            | "VerifyError"
            | "VirtualMachineError"
    )
}

/// List what a library type derives from.
///
/// Project classes often implement `Comparable` or extend `RuntimeException`. With this list a
/// call on a `List` is no use of such a class.
///
/// Args:
/// - `name`: Bare name of the type.
///
/// Returns:
/// The bare names of all its base classes and interfaces without `Object`, or `None` for a type
/// that is not listed.
pub fn supertypes(name: &str) -> Option<&'static [&'static str]> {
    Some(match name {
        "Comparable" | "Serializable" | "Cloneable" | "Runnable" | "Callable" | "AutoCloseable"
        | "Iterable" | "Iterator" | "Comparator" | "Appendable" | "Readable" | "CharSequence"
        | "Supplier" | "Consumer" | "BiConsumer" | "Predicate" | "BiPredicate" | "Function"
        | "BiFunction" | "Annotation" | "InvocationHandler" | "Type" | "EventListener"
        | "Record" => &[],
        "Enum" => &["Comparable", "Serializable", "Constable"],
        "Closeable" => &["AutoCloseable"],
        "String" => &["CharSequence", "Comparable", "Serializable", "Constable"],
        "StringBuilder" | "StringBuffer" => {
            &["CharSequence", "Appendable", "Comparable", "Serializable"]
        }
        "Class" => &[
            "Type",
            "GenericDeclaration",
            "AnnotatedElement",
            "Serializable",
            "Constable",
        ],
        "UnaryOperator" => &["Function"],
        "BinaryOperator" => &["BiFunction"],
        "ParameterizedType" | "GenericArrayType" | "WildcardType" => &["Type"],
        "Thread" => &["Runnable"],
        "Number" | "Throwable" => &["Serializable"],
        "Exception" | "Error" => &["Throwable", "Serializable"],
        "RuntimeException" | "IOException" | "ReflectiveOperationException" => {
            &["Exception", "Throwable", "Serializable"]
        }
        "IllegalArgumentException"
        | "IllegalStateException"
        | "UnsupportedOperationException"
        | "NullPointerException"
        | "IndexOutOfBoundsException"
        | "UncheckedIOException" => &["RuntimeException", "Exception", "Throwable", "Serializable"],
        "AssertionError" => &["Error", "Throwable", "Serializable"],
        _ => return None,
    })
}

/// Check whether no class can derive from a library type.
///
/// Args:
/// - `ty`: Type name, with or without its package and type arguments.
///
/// Returns:
/// True for the primitive types, their boxes, strings and their builders, `void`, `Class`, `Math`,
/// `System` and an array written `Array[Item]`. An array written `Item[]` is judged by its item.
pub fn is_final(ty: &str) -> bool {
    let name = ty.split('[').next().unwrap_or(ty);
    let name = name.strip_prefix("java.lang.").unwrap_or(name);
    matches!(
        name,
        "boolean"
            | "byte"
            | "short"
            | "int"
            | "long"
            | "char"
            | "float"
            | "double"
            | "void"
            | "Boolean"
            | "Byte"
            | "Short"
            | "Integer"
            | "Long"
            | "Character"
            | "Float"
            | "Double"
            | "Void"
            | "String"
            | "StringBuilder"
            | "StringBuffer"
            | "Math"
            | "System"
            | "Class"
            | "Array"
            | "Nothing"
    )
}
