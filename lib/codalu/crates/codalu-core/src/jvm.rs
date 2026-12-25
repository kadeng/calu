//! What Kotlin and Java share: the library they come with, and each other's code.
//!
//! Kotlin code reads `getTitle()` of a Java class as `title`, and Java code reads the property
//! `title` of a Kotlin class as `getTitle()`.

/// Check whether a type belongs to the platform, which knows nothing of any project.
///
/// Nothing in it can derive from a class of the project. For a type of another library or of a
/// package that Codalu has not read that is not certain.
///
/// Args:
/// - `ty`: Resolved name of a type, possibly with a `project::` prefix.
///
/// Returns:
/// True for the packages of Java, Kotlin and Android, and for `library`, which stands for a
/// class that a table of library functions does not name.
pub fn is_platform_type(ty: &str) -> bool {
    let name = ty.rsplit("::").next().unwrap_or(ty);
    let package = name.split_once('.').map_or("", |(first, _)| first);
    matches!(
        package,
        "java" | "javax" | "jakarta" | "kotlin" | "kotlinx" | "android" | "androidx" | "library"
    )
}

/// Check whether every object is of a type.
///
/// Args:
/// - `ty`: Resolved name of a type.
///
/// Returns:
/// True for Kotlin's `Any` and Java's `Object`.
pub fn is_top_type(ty: &str) -> bool {
    matches!(ty, "Any" | "kotlin.Any" | "java.lang.Object")
}

/// Find the property name for a method that is named like a getter or setter.
///
/// Args:
/// - `name`: Method name.
/// - `parameters`: Number of its parameters.
///
/// Returns:
/// `title` for `getTitle()` and `setTitle(x)`, `isEmpty` for `isEmpty()`, else `None`.
pub fn accessor_property(name: &str, parameters: usize) -> Option<String> {
    let starts_upper = |rest: &str| rest.starts_with(char::is_uppercase);
    if parameters == 0 && name.strip_prefix("is").is_some_and(starts_upper) {
        return Some(name.to_owned());
    }
    let prefix = ["get", "set"].get(parameters)?;
    let rest = name
        .strip_prefix(prefix)
        .filter(|rest| starts_upper(rest))?;
    // `getURLPath` is read as `urlPath`.
    let upper = rest.chars().take_while(|c| c.is_uppercase()).count();
    let lowered = if upper > 1 && upper < rest.chars().count() {
        upper - 1
    } else {
        upper
    };
    let small = rest.chars().take(lowered).flat_map(char::to_lowercase);
    Some(small.chain(rest.chars().skip(lowered)).collect())
}

/// Name the methods that the Kotlin compiler makes for a property.
///
/// Args:
/// - `property`: Property name.
///
/// Returns:
/// The getter and the setter: `getTitle` and `setTitle` for `title`, `isOpen` and `setOpen` for
/// `isOpen`.
pub fn property_accessors(property: &str) -> [String; 2] {
    if let Some(rest) = property
        .strip_prefix("is")
        .filter(|rest| rest.starts_with(|c: char| !c.is_lowercase()))
    {
        return [property.to_owned(), format!("set{rest}")];
    }
    let mut chars = property.chars();
    let first = chars.next().map(|c| c.to_ascii_uppercase());
    let name: String = first.into_iter().chain(chars).collect();
    [format!("get{name}"), format!("set{name}")]
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Java's rule for property names keeps the last letter of an abbreviation.
    #[test]
    fn java_accessors_have_property_names() {
        let property = |name, parameters| accessor_property(name, parameters);
        assert_eq!(property("getTitle", 0).as_deref(), Some("title"));
        assert_eq!(property("setTitle", 1).as_deref(), Some("title"));
        assert_eq!(property("getURLPath", 0).as_deref(), Some("urlPath"));
        assert_eq!(property("getURL", 0).as_deref(), Some("url"));
        assert_eq!(property("isEmpty", 0).as_deref(), Some("isEmpty"));
        for (name, parameters) in [("getTitle", 1), ("setTitle", 0), ("get", 0), ("issue", 0)] {
            assert_eq!(property(name, parameters), None, "{name}");
        }
    }

    /// A project's own package is none of the platform, whatever it begins with.
    #[test]
    fn platform_types_have_its_packages() {
        assert!(is_platform_type("java.util.List"));
        assert!(is_platform_type("app::kotlin.collections.Map"));
        for name in ["List", "javassist.CtClass", "shop.java.Store", "kotlin"] {
            assert!(!is_platform_type(name), "{name}");
        }
    }

    /// A property that begins with `is` keeps its name as a getter.
    #[test]
    fn kotlin_properties_have_accessor_names() {
        assert_eq!(property_accessors("title"), ["getTitle", "setTitle"]);
        assert_eq!(property_accessors("isOpen"), ["isOpen", "setOpen"]);
        assert_eq!(property_accessors("issue"), ["getIssue", "setIssue"]);
    }
}
