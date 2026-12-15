//! Request types used both to validate incoming messages and to emit JSON Schema.
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;

#[derive(Deserialize, Serialize, JsonSchema)]
enum Version {
    #[serde(rename = "2.0")]
    V2,
}

#[derive(Deserialize, Serialize, JsonSchema)]
#[serde(untagged)]
enum Id {
    Integer(i64),
    Text(String),
}

#[derive(Deserialize, Serialize, JsonSchema)]
pub struct Request {
    jsonrpc: Version,
    id: Option<Id>,
    #[serde(flatten)]
    command: Command,
}

#[derive(Deserialize, Serialize, JsonSchema)]
struct Idiom {
    function: String,
    member: String,
    argument: Option<usize>,
}

#[derive(Deserialize, Serialize, JsonSchema)]
struct TypeHint {
    view: String,
    path: String,
    start: u32,
    receiver_type: String,
}

#[derive(Deserialize, Serialize, JsonSchema)]
struct Observation {
    view: String,
    owner: String,
    target: String,
    line: usize,
}

#[derive(Deserialize, Serialize, JsonSchema)]
#[serde(tag = "method", content = "params", rename_all = "lowercase")]
enum Command {
    Scan {
        files: BTreeMap<String, String>,
    },
    Open {
        root: String,
        analysis: Option<Vec<String>>,
        judgement: Option<Vec<String>>,
        source_roots: Option<Vec<String>>,
        search_roots: Option<Vec<String>>,
        idioms: Option<Vec<Idiom>>,
        packages: Option<BTreeMap<String, Vec<String>>>,
    },
    View {
        base: String,
        full_hash: Option<bool>,
        files: Option<BTreeMap<String, Option<String>>>,
    },
    Release {
        view: String,
    },
    Changes {
        old: String,
        new: String,
    },
    Impact {
        #[serde(alias = "new")]
        view: String,
        old: Option<String>,
        targets: Vec<String>,
        selectors: Option<bool>,
        observations: Option<Vec<Observation>>,
        type_hints: Option<Vec<TypeHint>>,
    },
    Stats {
        view: String,
    },
    Types {
        view: String,
    },
    Lint {
        view: String,
    },
    Attributes {
        view: String,
    },
    Unit {
        view: String,
        target: String,
    },
    Callees {
        view: String,
        target: String,
    },
    Bindings {
        view: String,
        target: Option<String>,
        path: Option<String>,
    },
    Outline {
        view: String,
        path: String,
    },
}

/// Reject malformed parameters before touching the filesystem or an existing view.
pub fn validate(request: &Value) -> Result<(), String> {
    Request::deserialize(request)
        .map(|_| ())
        .map_err(|e| e.to_string())
}
