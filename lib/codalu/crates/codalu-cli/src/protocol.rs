//! JSON-RPC 2.0 request schema and validator for the `codalu serve` worker.
//!
//! These types are the single source of truth for both runtime request
//! validation in `codalu serve` and the public JSON Schema emitted by
//! `codalu schema`. Validation checks only message shape before any filesystem
//! or view access; semantic checks (whether a view handle is still live, paths
//! stay within the checkout, and target names resolve uniquely) happen in the
//! service layer.
//!
//! All byte positions in requests and responses refer to the decoded UTF-8 text
//! of the referenced view.

use crate::type_oracle::Setup;
use codalu_core::Language;
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;

/// Version of Codalu's own protocol, printed by `codalu protocol-version`.
///
/// Raise it with every change to the requests, to the replies, or to the
/// meaning of either. The schema of `codalu schema` describes requests only,
/// so a changed reply shape is visible to a caller through this number alone.
pub const PROTOCOL_VERSION: u32 = 5;

/// JSON-RPC protocol version accepted by the worker (always `"2.0"`).
#[derive(Deserialize, Serialize, JsonSchema)]
enum Version {
    /// JSON-RPC 2.0 protocol marker (`"2.0"`).
    #[serde(rename = "2.0")]
    V2,
}

/// Request identifier echoed back in the JSON-RPC response.
///
/// Numeric IDs must fit in a signed 64-bit integer (`i64`).
#[derive(Deserialize, Serialize, JsonSchema)]
#[serde(untagged)]
enum Id {
    /// Signed 64-bit integer correlation ID.
    Integer(i64),
    /// String correlation ID.
    Text(String),
}

/// Single JSON-RPC 2.0 request accepted by `codalu serve`.
///
/// Omitting `id` turns the message into a notification: the worker executes it
/// and suppresses both success and error replies, so callers should always
/// include an `id` when opening or deriving view handles. Passing `"id": null`
/// still produces a reply with `"id": null`.
#[derive(Deserialize, Serialize, JsonSchema)]
pub struct Request {
    /// Wire protocol version; must be the string `"2.0"`.
    jsonrpc: Version,
    /// Correlation ID echoed in the response. Omit for a notification with no reply.
    id: Option<Id>,
    /// Method name and its method-specific `params` object.
    #[serde(flatten)]
    command: Command,
}

/// Named import namespace within a multi-project checkout (such as a monorepo).
///
/// All `source_roots` and `test_roots` are relative to `root`. When projects
/// are nested, the longest matching root owns each file. Project names must be
/// unique (alphanumeric, `_`, or `-`), and no two configured source or test
/// roots across all projects may resolve to the same checkout path.
#[derive(Clone, Deserialize, Serialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct Project {
    /// Unique namespace prefix used in qualified unit IDs (for example `orders::store.save`).
    pub name: String,
    /// Project directory relative to the checkout root. Defaults to `""` (the checkout root).
    #[serde(default)]
    pub root: String,
    /// Importable source directories relative to `root`. Omit to default to `[""]` (`root` itself).
    pub source_roots: Option<Vec<String>>,
    /// Additional import roots relative to `root` whose files are marked as tests (`root_kind: "test"`).
    #[serde(default)]
    pub test_roots: Vec<String>,
    /// Python dependency directories (absolute or relative to `root`), searched before top-level `search_roots`.
    #[serde(default)]
    pub search_roots: Vec<String>,
    /// Names of other projects in `projects` allowed to satisfy imports this project does not provide locally.
    #[serde(default)]
    pub depends_on: Vec<String>,
}

/// Matching mode for code references extracted from configuration files (YAML, JSON, XML).
#[derive(Deserialize, Serialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
enum ConfigNames {
    /// Index qualified names, source paths, and bare names in recognized lookup slots (such as Hydra `_target_`).
    Lookups,
    /// Index only qualified names and source paths; ignore bare names even in lookup slots.
    Qualified,
}

/// Caller-supplied call pattern that may invoke a member on an argument or receiver.
///
/// Use `argument` (zero-based positional index) to select which argument receives
/// the member call, or omit `argument` to select the call's own receiver.
#[derive(Deserialize, Serialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Idiom {
    /// Qualified function name after import resolution.
    function: String,
    /// Bare member name that `function` may invoke on the selected value.
    member: String,
    /// Zero-based positional argument index selecting the receiver; omit for the call's own receiver.
    argument: Option<usize>,
}

/// Explicit relationship between an implementing class and a named protocol.
#[derive(Clone, Deserialize, Serialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct ProtocolBinding {
    /// Qualified class ID or unique suffix in the checkout.
    provider: String,
    /// Qualified protocol ID or unique suffix in the checkout.
    protocol: String,
}

/// Programs that can say what a name stands for, by language.
#[derive(Clone, Default, Deserialize, Serialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct TypeOracles {
    /// The program for Python code.
    python: Option<Setup>,
    /// The program for TypeScript and JavaScript code.
    typescript: Option<Setup>,
    /// The program for Rust code.
    rust: Option<Setup>,
    /// The program for C, C++ and CUDA code.
    cpp: Option<Setup>,
}

impl TypeOracles {
    /// List the programs, each once.
    ///
    /// Returns:
    /// The setups that are given, or an error if one stands under a language it doesn't read.
    pub fn all(&self) -> Result<Vec<&Setup>, String> {
        let given = [
            ("python", &self.python, Language::Python),
            ("typescript", &self.typescript, Language::TypeScript),
            ("rust", &self.rust, Language::Rust),
            ("cpp", &self.cpp, Language::CFamily),
        ];
        let mut all = vec![];
        for (name, setup, language) in given {
            if let Some(setup) = setup {
                if !setup.kind.reads(language) {
                    return Err(format!(
                        "the program under `{name}` is for another language"
                    ));
                }
                all.push(setup);
            }
        }
        Ok(all)
    }
}

/// Method name and parameters for one worker command.
///
/// Both `open` and `view` acquire one live reference-counted handle to the
/// resulting content-addressed view ID, even when an identical view is already
/// resident in the worker. Call `release` once per acquisition.
#[derive(Deserialize, Serialize, JsonSchema)]
#[serde(
    tag = "method",
    content = "params",
    rename_all = "lowercase",
    deny_unknown_fields
)]
enum Command {
    /// Scan a checkout and any configured dependency roots, then acquire a handle to the resulting view.
    Open {
        /// Checkout directory to index. Relative paths are resolved against the worker's working directory.
        root: String,
        /// Checkout-relative files or directories to index (including files needed only for name/type resolution).
        analysis: Option<Vec<String>>,
        /// Checkout-relative files or directories whose callers, lint diagnostics, and duck types are reported. Omit to include all indexed checkout files; pass `[]` to include none.
        judgement: Option<Vec<String>>,
        /// Standalone checkout-relative import roots. Cannot be combined with `projects`.
        source_roots: Option<Vec<String>>,
        /// Standalone checkout-relative import roots whose files are classified as tests. Cannot be combined with `projects`.
        test_roots: Option<Vec<String>>,
        /// Checkout-relative files, directory trees or glob patterns (`*`, `?`, `**`; a pattern of one segment matches at any depth) excluded from both disk scans and overlays. Exclusions take precedence over `analysis` and `projects`.
        exclude: Option<Vec<String>>,
        /// How configuration files (YAML, JSON, XML) are matched for code references. Defaults to `"lookups"`; source-code sites are unaffected.
        config_names: Option<ConfigNames>,
        /// Named import namespaces for multi-project checkouts. Must be non-empty when set and restricts discovery to the union of all projects' roots.
        projects: Option<Vec<Project>>,
        /// Qualified decorator names trusted to preserve the wrapped declaration's return type.
        preserving_decorators: Option<Vec<String>>,
        /// Shared Python dependency directories (absolute or checkout-relative), loaded on demand for unresolved imports.
        search_roots: Option<Vec<String>>,
        /// Additional call patterns with known argument or receiver member dispatch.
        idioms: Option<Vec<Idiom>>,
        /// Protocol bindings explicitly confirmed by the caller or an oracle.
        declared_bindings: Option<Vec<ProtocolBinding>>,
        /// `(provider, protocol)` pairs explicitly excluded from structural protocol matching.
        excluded_bindings: Option<Vec<ProtocolBinding>>,
        /// The type checkers that `impact` will be given for this checkout. One that needs long to read a project is started now, so that it is ready later. Changes nothing about the view.
        type_oracles: Option<Box<TypeOracles>>,
    },
    /// Derive a new view from `base` using its checkout and settings, acquiring one handle.
    ///
    /// Supply `files` to apply an in-memory overlay (replacing full file contents
    /// or deleting paths mapped to `null`) without rescanning checkout files on
    /// disk; newly needed Python dependencies may still be read from configured
    /// `search_roots`. Omit `files` (or pass `null`) to reread the checkout
    /// from disk.
    View {
        /// Live view handle supplying the checkout root, settings, and baseline file contents.
        base: String,
        /// When true during a disk refresh on Unix, reread and rehash every discovered file instead of trusting cached filesystem stamps. Ignored on overlays and non-Unix platforms (which always read). Defaults to false.
        full_hash: Option<bool>,
        /// Checkout-relative `/`-separated paths mapped to complete UTF-8 replacement text, or `null` to delete the path from the view. Omit to perform a disk refresh.
        files: Option<BTreeMap<String, Option<String>>>,
        /// Replacement list of caller-confirmed protocol bindings; pass `null` to clear inherited bindings or omit to keep `base`'s list.
        declared_bindings: Option<Vec<ProtocolBinding>>,
        /// Replacement list of excluded protocol pairs; pass `null` to clear inherited exclusions or omit to keep `base`'s list.
        excluded_bindings: Option<Vec<ProtocolBinding>>,
    },
    /// Release one acquired handle for a view. Dropping the last handle evicts the view from memory.
    Release {
        /// Live view ID to release.
        view: String,
    },
    /// Compare unit text, resolved bindings, and obligations between two views of the same checkout.
    Changes {
        /// Baseline view ID from the checkout.
        old: String,
        /// Updated view ID from the same checkout.
        new: String,
    },
    /// Classify uses, obligations, and protocol matches for each target across one or two views of the same checkout.
    ///
    /// When `old` is provided, both views are queried and each returned site,
    /// obligation, and protocol match is tagged with its `view` ID.
    Impact {
        /// Current view ID (also accepted under the alias `new`).
        #[serde(alias = "new")]
        view: String,
        /// Optional baseline view ID from the same checkout. Omit to query only `view`.
        old: Option<String>,
        /// Qualified unit IDs or suffixes that resolve to a single unit across the supplied views.
        targets: Vec<String>,
        /// When true, include selector sites that choose an implementation even for documented declarations. Defaults to false.
        selectors: Option<bool>,
        /// Programs to ask about the `unknown` sites of `view`, by language. The view has to match the checkout on disk; a file that doesn't is not asked about. Codalu starts a program on first use, in the checkout, and keeps it running. Omit to start none.
        type_oracles: Option<Box<TypeOracles>>,
    },
    /// Report file, unit, site, and obligation counts along with stage build timings for a view.
    Stats {
        /// Live view ID to summarize.
        view: String,
    },
    /// List all indexed classes and their direct base types in a view.
    Types {
        /// Live view ID to inspect.
        view: String,
    },
    /// Return lint diagnostics for files in judgement scope without modifying source files.
    Lint {
        /// Live view ID to lint.
        view: String,
    },
    /// Scan files in judgement scope for implicit duck typing on untyped, `Any`,
    /// or factory-derived receivers, grouped by `(owner, receiver)` and ranked origins.
    #[serde(rename = "duck_types")]
    DuckTypes {
        /// Live view ID to scan.
        view: String,
        /// Optional checkout-relative file or directory prefix filter.
        path: Option<String>,
        /// Include calls or reads of members not defined in project classes (for example `obj.close()`). Defaults to true.
        include_external: Option<bool>,
        /// Minimum distinct members observed on one receiver to include its profile. Defaults to 1.
        min_members: Option<usize>,
    },
    /// Return metadata for one declaration, including its file identity and any enclosing class.
    Unit {
        /// Live view ID to query.
        view: String,
        /// Qualified unit ID or unique suffix in `view`.
        target: String,
    },
    /// List expressions owned by a unit and the declarations they resolve to.
    Callees {
        /// Live view ID to query.
        view: String,
        /// Qualified unit ID or unique suffix in `view`.
        target: String,
    },
    /// List obligations and protocol matches, optionally filtered to one unit and/or one file.
    Bindings {
        /// Live view ID whose obligations and protocol matches to inspect.
        view: String,
        /// Restrict results to obligations and protocol matches involving this unit at either endpoint. Omit (or pass `null`) for all pairs.
        target: Option<String>,
        /// Require at least one supporting witness in this path for obligations, or match this path on protocol matches.
        path: Option<String>,
    },
    /// List a file's declarations in source order along with its content hash, module, Python exports, project, and root kind.
    Outline {
        /// Live view ID to query.
        view: String,
        /// Exact indexed path in `view` (checkout-relative with `/` separators, or synthetic `@deps/...`).
        path: String,
    },
    /// List the declarations of a source text that belongs to no view, such as a file as it will be after an edit.
    Parse {
        /// Path of the file the text is for. Only its name matters: it selects the language.
        path: String,
        /// The whole text of the file.
        text: String,
    },
}

/// Check whether `method` is a recognized JSON-RPC worker method name.
///
/// Args:
/// - `method`: Candidate method name from a JSON-RPC request.
///
/// Returns:
/// `true` when `method` matches one of [`Command`]'s RPC methods.
pub fn is_method(method: &str) -> bool {
    matches!(
        method,
        "open"
            | "view"
            | "release"
            | "changes"
            | "impact"
            | "stats"
            | "types"
            | "lint"
            | "duck_types"
            | "unit"
            | "callees"
            | "bindings"
            | "outline"
            | "parse"
    )
}

/// Validate a parsed JSON-RPC message against [`Request`] without touching disk or live views.
///
/// Rejects unknown envelope fields outside `jsonrpc`, `id`, `method`, and
/// `params` as well as unknown parameter fields inside each [`Command`] variant.
///
/// Args:
/// - `request`: Parsed JSON value representing one JSON-RPC message.
///
/// Returns:
/// `Ok(())` when the envelope, method, and parameter types match [`Request`],
/// or the first serde deserialization or unknown-field error message.
pub fn validate(request: &Value) -> Result<(), String> {
    if let Some(obj) = request.as_object() {
        for key in obj.keys() {
            if !matches!(key.as_str(), "jsonrpc" | "id" | "method" | "params") {
                return Err(format!(
                    "unknown field `{key}`, expected one of `jsonrpc`, `id`, `method`, `params`"
                ));
            }
        }
    }
    Request::deserialize(request)
        .map(|_| ())
        .map_err(|e| e.to_string())
}

/// Validate and partition a CLI `codalu query METHOD ROOT [JSON_PARAMS]` payload
/// against [`Request`] before touching disk or building a snapshot.
///
/// `codalu query` accepts a single JSON object combining `open` options, optional
/// `view` overlay options (`files`, `full_hash`), and the target query method's
/// own parameters. This partitions keys into the `open`, optional `view`, and
/// final query parameter objects and validates each step through [`validate`].
///
/// Validation uses copies with empty placeholder handles: `base` for the `view`
/// step, `old` and `new` for `changes`, and `view` for every other query method,
/// plus `old` for `impact` when `files` is given and not null. The returned
/// objects do not contain these placeholders.
///
/// Args:
/// - `method`: CLI query method name (excluding `open`, `view`, `release`, and `parse`).
/// - `root`: Checkout root path passed on the command line.
/// - `params`: Parsed `JSON_PARAMS` object supplied on the command line. The view
///   handles `view`, `old`, `new`, and `base` are refused: the command creates its
///   own views, so a handle given here could only be ignored.
///
/// Returns:
/// `(open_params, view_params, query_params)` template objects ready for
/// execution (with `view`/`base`/`old`/`new` handles filled in once views exist),
/// or an error string describing an invalid method, unknown field, or bad value.
pub fn validate_cli_query(
    method: &str,
    root: &str,
    params: &Value,
) -> Result<(Value, Option<Value>, Value), String> {
    let Some(map) = params.as_object() else {
        return Err("expected parameter object".into());
    };
    let query_fields: &[&str] = match method {
        "changes" => &[],
        "impact" => &["targets", "selectors"],
        "stats" | "types" | "lint" => &[],
        "duck_types" => &["path", "include_external", "min_members"],
        "unit" | "callees" => &["target"],
        "bindings" => &["target", "path"],
        "outline" => &["path"],
        _ if is_method(method) => return Err(format!("cannot run {method} via query")),
        _ => return Err("unknown method".into()),
    };
    if let Some(name) = ["view", "old", "new"]
        .into_iter()
        .find(|name| map.contains_key(*name))
    {
        return Err(format!(
            "`{name}` cannot be set: query opens the checkout and creates its views itself"
        ));
    }
    let is_open_field = |k: &str| {
        matches!(
            k,
            "analysis"
                | "judgement"
                | "source_roots"
                | "test_roots"
                | "exclude"
                | "config_names"
                | "projects"
                | "preserving_decorators"
                | "search_roots"
                | "idioms"
                | "declared_bindings"
                | "excluded_bindings"
        )
    };
    let is_view_field = |k: &str| {
        matches!(
            k,
            "files" | "full_hash" | "declared_bindings" | "excluded_bindings"
        )
    };
    let mut open_map = serde_json::Map::new();
    open_map.insert("root".into(), Value::String(root.to_owned()));
    let mut view_map = serde_json::Map::new();
    let mut query_map = serde_json::Map::new();
    let has_overlay = map.get("files").is_some_and(|v| !v.is_null());
    let has_view_fields = map
        .keys()
        .any(|k| matches!(k.as_str(), "files" | "full_hash"));
    for (k, v) in map {
        let in_open = is_open_field(k);
        let in_view = is_view_field(k);
        let in_query = query_fields.contains(&k.as_str());
        if in_open {
            open_map.insert(k.clone(), v.clone());
        }
        if in_view {
            view_map.insert(k.clone(), v.clone());
        }
        if in_query || (!in_open && !in_view) {
            query_map.insert(k.clone(), v.clone());
        }
    }
    let open_val = Value::Object(open_map);
    validate(&serde_json::json!({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "open",
        "params": &open_val,
    }))?;
    if has_view_fields {
        let mut view_probe = view_map.clone();
        view_probe.insert("base".into(), Value::String(String::new()));
        validate(&serde_json::json!({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "view",
            "params": Value::Object(view_probe),
        }))?;
    }
    let mut query_probe = query_map.clone();
    if method == "changes" {
        query_probe.insert("old".into(), Value::String(String::new()));
        query_probe.insert("new".into(), Value::String(String::new()));
    } else {
        query_probe.insert("view".into(), Value::String(String::new()));
        if method == "impact" && has_overlay {
            query_probe.insert("old".into(), Value::String(String::new()));
        }
    }
    validate(&serde_json::json!({
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": Value::Object(query_probe),
    }))?;
    Ok((
        open_val,
        has_view_fields.then_some(Value::Object(view_map)),
        Value::Object(query_map),
    ))
}
