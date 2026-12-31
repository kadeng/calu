//! What Codalu knows about .NET's base library.
//!
//! Its sources are not indexed. The tables say what a lambda passed to one of its methods works
//! with, and what the most used methods and properties return, with the words of
//! [`LibraryCall`]. `Select` returns `library.List[$result]`: `library` is no namespace. It
//! stands for a container whose exact type the table does not know.
//!
//! A name is only looked up here if it leads to nothing in the indexed files, and for a call
//! with a receiver only if the receiver has a library type.

use codalu_core::LibraryCall;

/// Type that is not known.
const OPEN: &str = "?";

/// Look up a method.
///
/// Args:
/// - `on`: Resolved type it is called on, or `?`.
/// - `name`: Bare method name.
///
/// Returns:
/// Its [`LibraryCall`], or `None` for a method that is not listed.
pub fn call(on: &str, name: &str) -> Option<LibraryCall> {
    let item = Some("$item");
    let open = Some(OPEN);
    let (parameter, returns) = match name {
        // Sequences and collections.
        "Select" => (item, "library.List[$result]"),
        "SelectMany" => (item, "$result"),
        "Where" | "OrderBy" | "OrderByDescending" | "ThenBy" | "ThenByDescending" | "SkipWhile"
        | "TakeWhile" | "DistinctBy" | "FindAll" => (item, "library.List[$item]"),
        "First" | "FirstOrDefault" | "Last" | "LastOrDefault" | "Single" | "SingleOrDefault"
        | "ElementAt" | "ElementAtOrDefault" | "MaxBy" | "MinBy" | "Find" | "FindLast" => {
            (item, "$item")
        }
        "Any" | "All" | "Exists" | "TrueForAll" => (item, "bool"),
        "Count" | "FindIndex" | "FindLastIndex" | "RemoveAll" => (item, "int"),
        "ForEach" => (item, "void"),
        "Sum" | "Average" | "Max" | "Min" => (item, OPEN),
        "ToDictionary" | "GroupBy" | "ToLookup" => (item, OPEN),
        "Aggregate" | "Join" | "Zip" => (open, OPEN),
        // It waits for one item. `Take` of every other sequence gives the first ones, and that of
        // an unknown type can be either.
        "Take" if bare_name(on) == "BlockingCollection" => (None, "$item"),
        "Take" if on == OPEN => (None, OPEN),
        "ToList" | "ToArray" | "ToHashSet" | "AsEnumerable" | "AsQueryable" | "Skip" | "Take"
        | "Distinct" | "Reverse" | "Append" | "Prepend" | "Concat" | "Union" | "Except"
        | "Intersect" | "AsReadOnly" | "ToImmutableArray" | "ToImmutableList" | "GetRange"
        | "DefaultIfEmpty" => (None, "library.List[$item]"),
        "Dequeue" | "Pop" | "Peek" => (None, "$item"),
        "GetValueOrDefault" | "GetOrAdd" | "AddOrUpdate" => (open, "$at"),
        "GetEnumerator" => (None, "library.List[$item]"),
        "FromResult" => (None, "Task[$argument]"),
        "ConfigureAwait" => (None, "$subject"),
        "Run" | "StartNew" => (None, OPEN),
        // Text.
        "ToString" | "Trim" | "TrimEnd" | "TrimStart" | "Substring" | "ToLower" | "ToUpper"
        | "ToLowerInvariant" | "ToUpperInvariant" | "PadLeft" | "PadRight" => (None, "string"),
        "Equals" | "IsNullOrEmpty" | "IsNullOrWhiteSpace" | "StartsWith" | "EndsWith"
        | "ContainsKey" | "TryGetValue" | "MoveNext" | "ReferenceEquals" => (None, "bool"),
        "GetHashCode" | "IndexOf" | "LastIndexOf" | "CompareTo" => (None, "int"),
        "GetType" => (None, "Type"),
        _ => return None,
    };
    Some(LibraryCall {
        this: None,
        parameter,
        returns,
    })
}

/// Cut the namespace and the type arguments off a type.
///
/// Args:
/// - `ty`: Resolved type, possibly with a `project::` prefix.
///
/// Returns:
/// Its bare name.
fn bare_name(ty: &str) -> &str {
    let name = ty.split('[').next().unwrap_or(ty);
    name.rsplit(['.', ':']).next().unwrap_or(name)
}

/// Look up a property.
///
/// Args:
/// - `on`: Resolved type of the object, or `?`.
/// - `name`: Bare property name.
///
/// Returns:
/// Its type with the words of [`LibraryCall`], or `None` for one that is not listed.
pub fn property(on: &str, name: &str) -> Option<&'static str> {
    Some(match name {
        "Key" | "Item1" => "$first",
        "Value" | "Item2" => "$second",
        "Keys" => "library.List[$key]",
        "Values" => "library.List[$value]",
        "Length" | "Count" => "int",
        "Current" => "$item",
        // In other libraries a message can be an object of the project.
        "Message" if exception_bases(bare_name(on)).is_some() => "string",
        "FullName" => "string",
        _ => return None,
    })
}

/// Look up a delegate that a lambda can be given for.
///
/// Args:
/// - `name`: Bare name.
/// - `count`: Number of its type arguments.
///
/// Returns:
/// `fun[Result,Parameter]`, in which `$0` is the first type argument, or `None` for another type.
pub fn function_type(name: &str, count: usize) -> Option<String> {
    let parameters = |n: usize| (0..n).map(|i| format!(",${i}")).collect::<String>();
    Some(match name {
        "Action" => format!("fun[void{}]", parameters(count)),
        "Func" if count > 0 => format!("fun[${}{}]", count - 1, parameters(count - 1)),
        "Predicate" => "fun[bool,$0]".into(),
        "Comparison" => "fun[int,$0,$0]".into(),
        "Converter" => "fun[$1,$0]".into(),
        "EventHandler" if count == 1 => "fun[void,object,$0]".into(),
        "EventHandler" => "fun[void,object,EventArgs]".into(),
        _ => return None,
    })
}

/// Check whether no class can derive from a library type.
///
/// Args:
/// - `ty`: Type name, bare or with the prefix `System.`, with or without type arguments. A name
///   with a longer namespace (`System.Text.StringBuilder`) is not recognized.
///
/// Returns:
/// True for the types with a keyword of their own except `object`, for the structs, sealed classes
/// and static classes that code uses often (`Guid`, `StringBuilder`, `Math`), for arrays, tuples
/// and `Type`. The .NET names `SByte` and `UInt16` are not listed.
pub fn is_final(ty: &str) -> bool {
    let name = ty.split('[').next().unwrap_or(ty);
    let name = name.strip_prefix("System.").unwrap_or(name);
    matches!(
        name,
        "bool"
            | "byte"
            | "sbyte"
            | "short"
            | "ushort"
            | "int"
            | "uint"
            | "long"
            | "ulong"
            | "nint"
            | "nuint"
            | "float"
            | "double"
            | "decimal"
            | "char"
            | "string"
            | "void"
            | "Boolean"
            | "Byte"
            | "Int16"
            | "Int32"
            | "Int64"
            | "UInt32"
            | "UInt64"
            | "Single"
            | "Double"
            | "Decimal"
            | "Char"
            | "String"
            | "DateTime"
            | "DateTimeOffset"
            | "TimeSpan"
            | "Guid"
            | "CancellationToken"
            | "Type"
            | "StringBuilder"
            | "Array"
            | "tuple"
            | "Nothing"
            | "Math"
            | "Console"
            | "Convert"
            | "Interlocked"
            | "Volatile"
            | "Enumerable"
            | "Nullable"
    )
}

/// Check whether a library type is a value type, so that `T?` is another type than `T`.
///
/// Args:
/// - `ty`: Type name as written.
///
/// Returns:
/// True for the numbers, `bool`, `char` and the structs that [`is_final`] lists, except
/// `Nullable`.
pub fn is_value_type(ty: &str) -> bool {
    let name = ty.strip_prefix("System.").unwrap_or(ty);
    let is_other = matches!(
        name,
        "string"
            | "String"
            | "void"
            | "Type"
            | "StringBuilder"
            | "Array"
            | "tuple"
            | "Nothing"
            | "Math"
            | "Console"
            | "Convert"
            | "Interlocked"
            | "Volatile"
            | "Enumerable"
            | "Nullable"
    );
    // `int[]?` is an array.
    !ty.contains('[') && is_final(ty) && !is_other
}

/// Check whether a type belongs to the platform, which knows nothing of any project.
///
/// Args:
/// - `ty`: Resolved name of a type, possibly with a `project::` prefix.
///
/// Returns:
/// True for the namespaces below `System`, and for `library` ([`call`]). Those below `Microsoft`
/// are also the ones of projects.
pub fn is_platform_type(ty: &str) -> bool {
    let name = ty.rsplit("::").next().unwrap_or(ty);
    name.starts_with("System.") || name.starts_with("library.")
}

/// Look up the namespace of a common library type.
///
/// A file names the namespaces it opens and not the types it takes from them, so without this
/// list nothing would tell `List` from a class that nobody indexed. The exact namespace does not
/// matter to any rule.
///
/// Args:
/// - `name`: Bare type name.
///
/// Returns:
/// `System`, or `None` for a type that is not listed. Of the types that [`is_final`] knows, only
/// `Nullable` is listed.
pub fn implicit_package(name: &str) -> Option<&'static str> {
    let known = matches!(
        name,
        "Action"
            | "Activator"
            | "AppDomain"
            | "ArrayList"
            | "ArraySegment"
            | "Assembly"
            | "Attribute"
            | "AttributeUsage"
            | "AttributeUsageAttribute"
            | "BinaryReader"
            | "BinaryWriter"
            | "BindingFlags"
            | "BitConverter"
            | "BlockingCollection"
            | "Buffer"
            | "CallerMemberName"
            | "CancellationTokenSource"
            | "Collection"
            | "Comparer"
            | "Comparison"
            | "ConcurrentBag"
            | "ConcurrentDictionary"
            | "ConcurrentQueue"
            | "ConcurrentStack"
            | "Conditional"
            | "ConditionalAttribute"
            | "ConditionalWeakTable"
            | "ConfigureAwaitOptions"
            | "ConstructorInfo"
            | "CultureInfo"
            | "DBNull"
            | "DataTable"
            | "DateOnly"
            | "DbCommand"
            | "DbConnection"
            | "DbDataReader"
            | "DbParameter"
            | "DbType"
            | "Debug"
            | "DebuggerDisplay"
            | "DebuggerStepThrough"
            | "Delegate"
            | "Dictionary"
            | "Directory"
            | "EditorBrowsable"
            | "Encoding"
            | "Enum"
            | "Environment"
            | "EqualityComparer"
            | "EventArgs"
            | "EventHandler"
            | "Expression"
            | "File"
            | "FileStream"
            | "Flags"
            | "FlagsAttribute"
            | "FormattableString"
            | "Func"
            | "GC"
            | "GeneratedCode"
            | "HashSet"
            | "Hashtable"
            | "HttpClient"
            | "HttpRequestMessage"
            | "HttpResponseMessage"
            | "IAsyncDisposable"
            | "IAsyncEnumerable"
            | "IAsyncEnumerator"
            | "ICollection"
            | "IComparable"
            | "IComparer"
            | "IConvertible"
            | "IDataReader"
            | "IDataRecord"
            | "IDbCommand"
            | "IDbConnection"
            | "IDbTransaction"
            | "IDictionary"
            | "IDisposable"
            | "IEnumerable"
            | "IEnumerator"
            | "IEqualityComparer"
            | "IEquatable"
            | "IFormatProvider"
            | "IFormattable"
            | "IGrouping"
            | "IList"
            | "IObservable"
            | "IObserver"
            | "IOrderedEnumerable"
            | "IProgress"
            | "IQueryable"
            | "IReadOnlyCollection"
            | "IReadOnlyDictionary"
            | "IReadOnlyList"
            | "IServiceProvider"
            | "ISet"
            | "ITestOutputHelper"
            | "ImmutableArray"
            | "ImmutableDictionary"
            | "ImmutableHashSet"
            | "ImmutableList"
            | "InternalsVisibleTo"
            | "KeyValuePair"
            | "Lazy"
            | "LinkedList"
            | "List"
            | "MemberInfo"
            | "Memory"
            | "MemoryStream"
            | "MethodBase"
            | "MethodImpl"
            | "MethodImplOptions"
            | "MethodInfo"
            | "Monitor"
            | "Nullable"
            | "Object"
            | "ObservableCollection"
            | "Obsolete"
            | "ObsoleteAttribute"
            | "ParameterInfo"
            | "Path"
            | "PropertyInfo"
            | "Queue"
            | "Random"
            | "ReadOnlyCollection"
            | "ReadOnlyMemory"
            | "ReadOnlySpan"
            | "Regex"
            | "SemaphoreSlim"
            | "SortedDictionary"
            | "SortedList"
            | "SortedSet"
            | "Span"
            | "Stack"
            | "Stopwatch"
            | "Stream"
            | "StreamReader"
            | "StreamWriter"
            | "StringComparer"
            | "StringComparison"
            | "StringReader"
            | "StringWriter"
            | "Task"
            | "TaskCompletionSource"
            | "TaskScheduler"
            | "TextReader"
            | "TextWriter"
            | "Thread"
            | "ThreadLocal"
            | "ThreadStatic"
            | "TimeOnly"
            | "Timer"
            | "Tuple"
            | "TypeInfo"
            | "Uri"
            | "ValueTask"
            | "ValueTuple"
            | "ValueType"
            | "Version"
            | "WeakReference"
            | "XmlReader"
            | "XmlWriter"
    ) || exception_bases(name).is_some();
    known.then_some("System")
}

/// Name what an exception of the base library derives from.
///
/// Args:
/// - `name`: Bare type name.
///
/// Returns:
/// Its base classes from the nearest on and then the interface of `Exception`, or `None` for
/// another type.
fn exception_bases(name: &str) -> Option<&'static [&'static str]> {
    Some(match name {
        "Exception" => &["ISerializable"],
        "SystemException"
        | "ApplicationException"
        | "AggregateException"
        | "JsonException"
        | "HttpRequestException" => &["Exception", "ISerializable"],
        "ArgumentException"
        | "ArithmeticException"
        | "IOException"
        | "InvalidOperationException"
        | "NotSupportedException"
        | "NotImplementedException"
        | "FormatException"
        | "InvalidCastException"
        | "NullReferenceException"
        | "IndexOutOfRangeException"
        | "KeyNotFoundException"
        | "OperationCanceledException"
        | "TimeoutException"
        | "UnauthorizedAccessException" => &["SystemException", "Exception", "ISerializable"],
        "ArgumentNullException" | "ArgumentOutOfRangeException" => &[
            "ArgumentException",
            "SystemException",
            "Exception",
            "ISerializable",
        ],
        "ObjectDisposedException" => &[
            "InvalidOperationException",
            "SystemException",
            "Exception",
            "ISerializable",
        ],
        "OverflowException" => &[
            "ArithmeticException",
            "SystemException",
            "Exception",
            "ISerializable",
        ],
        "TaskCanceledException" => &[
            "OperationCanceledException",
            "SystemException",
            "Exception",
            "ISerializable",
        ],
        _ => return None,
    })
}

/// List what a library type derives from.
///
/// Project classes often implement `IDisposable` or extend `Exception`. With this list a call on a
/// `List` is no use of such a class.
///
/// Args:
/// - `name`: Bare name of the type.
///
/// Returns:
/// The bare names of all its base classes and interfaces without `object`, or `None` for a type
/// that is not listed.
pub fn supertypes(name: &str) -> Option<&'static [&'static str]> {
    Some(match name {
        "IDisposable"
        | "IAsyncDisposable"
        | "IEquatable"
        | "IComparable"
        | "IComparer"
        | "IEqualityComparer"
        | "IEnumerable"
        | "IFormattable"
        | "ICloneable"
        | "IConvertible"
        | "IServiceProvider"
        | "IFormatProvider"
        | "INotifyPropertyChanged"
        | "EventArgs"
        | "Attribute"
        | "ISerializable"
        | "IObserver"
        | "IObservable"
        | "IProgress"
        | "IAsyncEnumerable"
        | "ValueType" => &[],
        "IEnumerator" | "IAsyncEnumerator" => &["IDisposable", "IAsyncDisposable"],
        "Enum" => &["ValueType", "IComparable", "IFormattable", "IConvertible"],
        "ICollection" | "IReadOnlyCollection" | "IQueryable" | "IOrderedEnumerable" => {
            &["IEnumerable"]
        }
        "IList" | "ISet" | "IDictionary" => &["ICollection", "IEnumerable"],
        "IReadOnlyList" | "IReadOnlyDictionary" => &["IReadOnlyCollection", "IEnumerable"],
        "string" | "String" => &[
            "IEnumerable",
            "IComparable",
            "IEquatable",
            "IConvertible",
            "ICloneable",
        ],
        "Type" => &["MemberInfo", "ICustomAttributeProvider", "IReflect"],
        _ => return exception_bases(name),
    })
}
