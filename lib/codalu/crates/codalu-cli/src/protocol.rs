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
    jsonrpc: Version,
    id: Option<Id>,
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

/// A configured call that may invoke a member. The zero-based argument
/// selects its receiver. With no argument index use the call's own receiver.
#[derive(Deserialize, Serialize, JsonSchema)]
struct Idiom {
    function: String,
    member: String,
    argument: Option<usize>,
}

/// A receiver type supplied by an external tool for one expression.
/// Only the matching view, file and start byte can use this claim.
#[derive(Deserialize, Serialize, JsonSchema)]
struct TypeHint {
    view: String,
    path: String,
    start: u32,
    receiver_type: String,
}

/// A caller observed reaching a target in a particular view. The line is
/// one-based. Observations add positive evidence and never exclude other sites.
#[derive(Deserialize, Serialize, JsonSchema)]
struct Observation {
    view: String,
    owner: String,
    target: String,
    line: usize,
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
        root: String,
        analysis: Option<Vec<String>>,
        judgement: Option<Vec<String>>,
        source_roots: Option<Vec<String>>,
        test_roots: Option<Vec<String>>,
        exclude: Option<Vec<String>>,
        projects: Option<Vec<Project>>,
        preserving_decorators: Option<Vec<String>>,
        search_roots: Option<Vec<String>>,
        idioms: Option<Vec<Idiom>>,
        packages: Option<BTreeMap<String, Vec<String>>>,
    },
    /// Acquire a snapshot with the base's settings. With `files`, replace
    /// whole buffers or delete paths mapped to null. Omit it to reread disk.
    View {
        base: String,
        full_hash: Option<bool>,
        files: Option<BTreeMap<String, Option<String>>>,
    },
    /// Drop one handle. The last release invalidates the view ID.
    Release { view: String },
    /// Compare unit text, resolved bindings and obligations in two views of one checkout.
    Changes { old: String, new: String },
    /// Classify uses of each target in the requested views. The current
    /// view can also be supplied as `new`. Each site identifies its view.
    Impact {
        #[serde(alias = "new")]
        view: String,
        old: Option<String>,
        targets: Vec<String>,
        selectors: Option<bool>,
        observations: Option<Vec<Observation>>,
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
        view: String,
        target: Option<String>,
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
