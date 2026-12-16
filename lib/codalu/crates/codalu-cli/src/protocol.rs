//! Describe the requests accepted by the line-oriented JSON-RPC worker.
//!
//! The same request types drive validation and `codalu schema`. Validation
//! checks the shape of a message before any checkout access. The service
//! checks whether a view exists, paths belong to it and names are unique.
//! All byte positions refer to the decoded UTF-8 text of the specified view.

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;

/// Only JSON-RPC 2.0 messages can enter this worker.
#[derive(Deserialize, Serialize, JsonSchema)]
enum Version {
    #[serde(rename = "2.0")]
    V2,
}

/// Request identifier echoed in a reply. Numbers must fit a signed 64-bit integer.
#[derive(Deserialize, Serialize, JsonSchema)]
#[serde(untagged)]
enum Id {
    Integer(i64),
    Text(String),
}

/// A single command. The server executes notifications without returning
/// a result, so clients should include an ID when acquiring view handles.
#[derive(Deserialize, Serialize, JsonSchema)]
pub struct Request {
    /// Wire protocol version. Send the string `2.0`.
    jsonrpc: Version,
    /// Correlation ID. Omit only for a notification that needs no reply.
    id: Option<Id>,
    /// Method name and its method-specific `params` object.
    #[serde(flatten)]
    command: Command,
}

/// An import namespace within a checkout. Source and test roots are
/// relative to this project's directory. A more specific root owns files
/// under a nested project. Projects need distinct names and roots.
#[derive(Clone, Deserialize, Serialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct Project {
    /// Prefix in qualified IDs such as `orders::store.save`.
    pub name: String,
    /// Directory relative to the checkout. Defaults to the checkout itself.
    #[serde(default)]
    pub root: String,
    /// Importable source directories. Omission includes the project directory.
    pub source_roots: Option<Vec<String>>,
    /// Additional import roots whose files are identified as tests in outlines.
    #[serde(default)]
    pub test_roots: Vec<String>,
    /// Python dependency directories, absolute or project-relative, tried before shared roots.
    #[serde(default)]
    pub search_roots: Vec<String>,
    /// Named projects allowed to satisfy imports this project can't supply.
    #[serde(default)]
    pub depends_on: Vec<String>,
}

/// Scope of short-name searches in configuration files.
#[derive(Deserialize, Serialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
enum ConfigNames {
    /// Keep qualified names, source paths and short names in recognized lookup slots.
    Lookups,
    /// Keep only qualified names and source paths.
    Qualified,
}

/// A configured call that may invoke a member. The zero-based argument
/// selects its receiver. With no argument index use the call's own receiver.
#[derive(Deserialize, Serialize, JsonSchema)]
struct Idiom {
    /// Qualified function name after import resolution.
    function: String,
    /// Bare member the function may call on the selected value.
    member: String,
    /// Zero-based argument position. Omit for the call's receiver.
    argument: Option<usize>,
}

/// A receiver type supplied by an external tool for one expression.
/// Only the matching view, file and start byte can use this claim.
#[derive(Deserialize, Serialize, JsonSchema)]
struct TypeHint {
    /// View ID whose exact contents the external tool inspected.
    view: String,
    /// Checkout-relative file containing the unknown use.
    path: String,
    /// First UTF-8 byte of the indexed expression, counting from zero.
    start: u32,
    /// Candidate type name, resolved in the expression's lexical scope.
    receiver_type: String,
}

/// A caller observed reaching a target in a particular view. The line is
/// one-based. Observations add positive evidence and never exclude other sites.
#[derive(Deserialize, Serialize, JsonSchema)]
struct Observation {
    /// Current view ID for the code that actually ran.
    view: String,
    /// Qualified caller ID from the trace.
    owner: String,
    /// Qualified ID of the invoked implementation.
    target: String,
    /// One-based caller line where the trace observed the invocation.
    line: usize,
    /// Zero-based UTF-8 byte column, if the runtime supplies source positions.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    column: Option<usize>,
    /// Last one-based line in the runtime expression, when available.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    end_line: Option<usize>,
    /// Exclusive zero-based UTF-8 byte column on the last line, when available.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    end_column: Option<usize>,
}

/// The method name determines the shape of `params`. Opening or deriving a
/// view acquires one handle, even when the content ID already exists.
#[derive(Deserialize, Serialize, JsonSchema)]
#[serde(tag = "method", content = "params", rename_all = "lowercase")]
enum Command {
    /// Collect possible dependency member names from supplied buffers without retaining a view.
    Scan { files: BTreeMap<String, String> },
    /// Read a checkout and its configured dependency roots and acquire the resulting view.
    Open {
        /// Checkout directory. Relative paths start at the worker's working directory.
        root: String,
        /// Checkout paths to index, including files used only to resolve other code.
        analysis: Option<Vec<String>>,
        /// Limit reported callers and lint diagnostics to these checkout paths.
        judgement: Option<Vec<String>>,
        /// Standalone import roots, relative to the checkout. Use `projects` for several namespaces.
        source_roots: Option<Vec<String>>,
        /// Standalone import roots whose files are classified as tests.
        test_roots: Option<Vec<String>>,
        /// Checkout files or directory trees omitted from discovery and overlays.
        exclude: Option<Vec<String>>,
        /// How to search config files. Defaults to "lookups". Code use sites are unaffected.
        config_names: Option<ConfigNames>,
        /// Named import namespaces, each with its own source, test and dependency roots.
        projects: Option<Vec<Project>>,
        /// Qualified wrappers trusted to preserve declared return types.
        preserving_decorators: Option<Vec<String>>,
        /// Shared Python declaration directories, absolute or checkout-relative.
        search_roots: Option<Vec<String>>,
        /// Additional calls with known argument or receiver dispatch.
        idioms: Option<Vec<Idiom>>,
        /// Import name to possible attribute spellings from the dependency scan.
        packages: Option<BTreeMap<String, Vec<String>>>,
    },
    /// Acquire a snapshot with the base's settings. With `files`, replace
    /// whole buffers or delete paths mapped to null. Omit it to reread disk.
    View {
        /// Live handle supplying the checkout, settings and unchanged contents.
        base: String,
        /// Reread every indexed checkout file during a disk refresh. Defaults to false.
        full_hash: Option<bool>,
        /// Checkout-relative paths mapped to complete replacement text or null for deletion.
        files: Option<BTreeMap<String, Option<String>>>,
    },
    /// Drop one handle. The last release invalidates the view ID.
    Release { view: String },
    /// Compare unit text, resolved bindings and obligations in two views of one checkout.
    Changes { old: String, new: String },
    /// Classify uses of each target in the requested views. The current
    /// view can also be supplied as `new`. Each site identifies its view.
    Impact {
        /// Current snapshot ID. The worker also accepts `new` here.
        #[serde(alias = "new")]
        view: String,
        /// Previous snapshot of the same checkout. Omit to query just the current view.
        old: Option<String>,
        /// Qualified unit IDs or suffixes unique across the supplied views.
        targets: Vec<String>,
        /// Include implementation choices even for documented declarations. Defaults to false.
        selectors: Option<bool>,
        /// Calls observed in the current view. These only add positive sites.
        observations: Option<Vec<Observation>>,
        /// Candidate receiver types restricted to one version and exact use site.
        type_hints: Option<Vec<TypeHint>>,
    },
    /// Report file, unit, site and obligation counts and indexing times.
    Stats { view: String },
    /// List indexed classes and their direct bases.
    Types { view: String },
    /// Return diagnostics for files in judgement scope without changing their source.
    Lint { view: String },
    /// List final components of dotted uses in this view.
    Attributes { view: String },
    /// Return one declaration with its file identity and any enclosing class.
    Unit { view: String, target: String },
    /// List expressions owned by a unit and the declarations found for them.
    Callees { view: String, target: String },
    /// List obligations, optionally restricted to an endpoint and a witness file.
    Bindings {
        /// Live view whose obligations to inspect.
        view: String,
        /// Return pairs with this unit at either endpoint.
        target: Option<String>,
        /// Require at least one supporting witness in this file.
        path: Option<String>,
    },
    /// List a file's units in source order with its module, project and root kind.
    Outline { view: String, path: String },
}

/// Check the shape of a request without opening files or consulting live views.
///
/// Args:
/// - `request`: One parsed JSON-RPC message.
///
/// Returns:
/// Success or a description of the first deserialization error.
pub fn validate(request: &Value) -> Result<(), String> {
    Request::deserialize(request)
        .map(|_| ())
        .map_err(|e| e.to_string())
}
