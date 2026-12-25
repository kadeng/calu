//! A [`TypeOracle`] that asks a language server, with point lookups only.
//!
//! ```text
//!   1. open every asked file with the view's text
//!   2. send all questions at once: `hover`, `typeDefinition` and `definition` per site
//!   3. collect the answers until `DEADLINE`, close the files
//! ```
//!
//! `hover` says how certain the type is, `typeDefinition` where the function or the value's
//! class is defined, and `definition` where the name is declared. References are never asked
//! for.
//!
//! The files are opened before the first question, because a later opening cancels the
//! questions a server is working on. A file is asked about only if its text on disk is the
//! one the view was built from.
//!
//! What differs between servers and languages is in a [`Dialect`].

use super::{Answers, Question, Setup, TypeOracle};
use codalu_core::resolve::{Files, Meaning, Origin, View, last};
use codalu_core::{Facts, Language, digest, join};
use serde_json::{Value as V, json};
use std::collections::{BTreeMap as Map, BTreeSet, HashMap};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{Receiver, RecvTimeoutError, channel};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// What is particular to one language server and its language.
pub trait Dialect {
    /// Prepare the command that starts the server on its standard input and output.
    ///
    /// Args:
    /// - `setup`: The program and the project's layout.
    ///
    /// Returns:
    /// The command. The caller sets the working directory and the pipes.
    fn command(&self, setup: &Setup) -> Command;

    /// Answer the server's question for its settings (`workspace/configuration`).
    ///
    /// Args:
    /// - `setup`: The program and the project's layout.
    /// - `section`: The section the server asks for.
    ///
    /// Returns:
    /// The settings, or null for a section it has no answer for.
    fn settings(&self, setup: &Setup, section: &str) -> V;

    /// Say whether the server reads files of a language.
    ///
    /// Args:
    /// - `language`: A file's language.
    ///
    /// Returns:
    /// True if it does.
    fn reads(&self, language: Language) -> bool;

    /// The protocol's language ID of these files.
    ///
    /// Returns:
    /// For example `python`.
    fn language_id(&self) -> &'static str;

    /// Read how the server writes a type.
    ///
    /// Args:
    /// - `hover`: The text of a hover, in plain text.
    ///
    /// Returns:
    /// The shape, or `None` if any part of the type is unknown or says too little.
    fn shape(&self, hover: &str) -> Option<Shape>;

    /// Read the declarations of a library file.
    ///
    /// Args:
    /// - `path`: The file.
    /// - `bytes`: Its content.
    ///
    /// Returns:
    /// The decoded text and its facts, or `None` if it can't be decoded.
    fn library(&self, path: &Path, bytes: &[u8]) -> Option<(String, Facts)>;

    /// Check that a statement which declares a function or class names it at an offset.
    ///
    /// Args:
    /// - `text`: The file's text.
    /// - `offset`: Byte offset of a name.
    ///
    /// Returns:
    /// True if the name is the one being declared, not one that is assigned or used.
    fn declares(&self, text: &str, offset: usize) -> bool;

    /// Check whether a class can be satisfied by a class that doesn't name it.
    ///
    /// Args:
    /// - `facts`: Facts of the file.
    /// - `class`: The class's unit index.
    ///
    /// Returns:
    /// True for a protocol, or whatever the language calls it.
    fn is_open(&self, facts: &Facts, class: usize) -> bool;
}

/// What is asked about every name.
const LOOKUPS: [&str; 3] = [
    "textDocument/hover",
    "textDocument/typeDefinition",
    "textDocument/definition",
];
/// Longest time one round waits for the server's answers. What has arrived by then counts.
const DEADLINE: Duration = Duration::from_secs(5);
/// Longest time to wait for the server's answer to `initialize`.
const START: Duration = Duration::from_secs(10);

/// A file outside the view that an answer pointed into, with its declarations.
struct Library {
    /// Its text.
    text: String,
    /// Its declarations.
    facts: Facts,
}

/// One running language server for one checkout.
pub struct LanguageServer<D> {
    /// What is particular to this server.
    dialect: Arc<D>,
    /// The server process; killed when this value is dropped.
    child: Child,
    /// Where requests are written. Shared with the reader thread, which answers the server.
    input: Arc<Mutex<ChildStdin>>,
    /// Replies to our requests, in order of arrival.
    replies: Receiver<V>,
    /// Last request ID used.
    id: u64,
    /// Content hash per file as the server was told last. Empty before the first round.
    told: Map<String, String>,
    /// Library files read so far. `None` for one that could not be read.
    libraries: HashMap<PathBuf, Option<Library>>,
    /// Files of the view read in this round, by checkout-relative path. `None` for one whose
    /// text is not the view's.
    texts: HashMap<String, Option<Arc<str>>>,
    /// Paths by which the view's files are imported, below their source roots.
    own: BTreeSet<PathBuf>,
}

impl<D> Drop for LanguageServer<D> {
    /// Kill the server and wait for its end.
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl<D: Dialect + Send + Sync + 'static> LanguageServer<D> {
    /// Start a server for a checkout and wait until it is initialized.
    ///
    /// Starts one process and one thread that reads its output and answers its questions about
    /// its settings.
    ///
    /// Args:
    /// - `dialect`: What is particular to the server.
    /// - `setup`: The program and the project's layout.
    /// - `root`: Canonical checkout root, which becomes the server's working directory.
    ///
    /// Returns:
    /// The running server, or why it can't be used.
    pub fn start(dialect: D, setup: &Setup, root: &Path) -> Result<Self, String> {
        let program = &setup.program;
        let mut command = dialect.command(setup);
        command
            .current_dir(root)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        let dialect = Arc::new(dialect);
        let mut child = command
            .spawn()
            .map_err(|e| format!("{program} did not start: {e}"))?;
        let input = Arc::new(Mutex::new(child.stdin.take().ok_or("no stdin")?));
        let output = child.stdout.take().ok_or("no stdout")?;
        let (sender, replies) = channel();
        let back = input.clone();
        let (speaker, wishes) = (dialect.clone(), setup.clone());
        std::thread::spawn(move || {
            let mut reader = BufReader::new(output);
            while let Some(message) = receive(&mut reader) {
                if message.get("method").is_none() {
                    if sender.send(message).is_err() {
                        break;
                    }
                } else if let Some(id) = message.get("id") {
                    let result = message["params"]["items"].as_array().map(|items| {
                        let section = |item: &V| item["section"].as_str().unwrap_or("").to_owned();
                        items
                            .iter()
                            .map(|item| speaker.settings(&wishes, &section(item)))
                            .collect::<Vec<_>>()
                    });
                    let reply = json!({"jsonrpc":"2.0","id":id,"result":result});
                    if send(&back, &reply).is_err() {
                        break;
                    }
                }
            }
        });
        let mut server = Self {
            dialect,
            child,
            input,
            replies,
            id: 0,
            told: Map::new(),
            libraries: HashMap::new(),
            texts: HashMap::new(),
            own: BTreeSet::new(),
        };
        let uri = uri_of(root);
        let id = server.request(
            "initialize",
            json!({"processId":null,"rootUri":uri,
                "workspaceFolders":[{"uri":uri,"name":"checkout"}],
                "capabilities":{
                    "general":{"positionEncodings":["utf-8"]},
                    "workspace":{"configuration":true},
                    // Diagnostics are pulled, never pushed: opening a file costs no check.
                    "textDocument":{"diagnostic":{},"hover":{"contentFormat":["plaintext"]}}}}),
        )?;
        let reply = server
            .collect(BTreeSet::from([id]), Instant::now() + START)
            .remove(&id)
            .ok_or_else(|| format!("{program} did not answer `initialize`"))?;
        if reply["capabilities"]["positionEncoding"] != "utf-8" {
            return Err(format!("{program} does not count columns in UTF-8"));
        }
        server.notify("initialized", json!({}))?;
        Ok(server)
    }

    /// Send a request.
    ///
    /// Args:
    /// - `method`: The protocol's method name.
    /// - `params`: Its parameters.
    ///
    /// Returns:
    /// The request's ID, or an error if the server's input is closed.
    fn request(&mut self, method: &str, params: V) -> Result<u64, String> {
        self.id += 1;
        let message = json!({"jsonrpc":"2.0","id":self.id,"method":method,"params":params});
        send(&self.input, &message)?;
        Ok(self.id)
    }

    /// Send a notification.
    ///
    /// Args:
    /// - `method`: The protocol's method name.
    /// - `params`: Its parameters.
    ///
    /// Returns:
    /// An error if the server's input is closed.
    fn notify(&self, method: &str, params: V) -> Result<(), String> {
        let message = json!({"jsonrpc":"2.0","method":method,"params":params});
        send(&self.input, &message)
    }

    /// Wait for the replies to some requests.
    ///
    /// Args:
    /// - `wanted`: IDs of the requests.
    /// - `until`: When to stop waiting.
    ///
    /// Returns:
    /// The `result` per request ID. A request that failed or was not answered in time is
    /// missing.
    fn collect(&self, mut wanted: BTreeSet<u64>, until: Instant) -> HashMap<u64, V> {
        let mut found = HashMap::new();
        while !wanted.is_empty() {
            let left = until.saturating_duration_since(Instant::now());
            match self.replies.recv_timeout(left) {
                Ok(mut reply) => {
                    if let Some(id) = reply["id"].as_u64()
                        && wanted.remove(&id)
                        && reply.get("error").is_none()
                    {
                        found.insert(id, reply["result"].take());
                    }
                }
                Err(RecvTimeoutError::Timeout | RecvTimeoutError::Disconnected) => break,
            }
        }
        found
    }

    /// Tell the server which files changed on disk since the last round.
    ///
    /// Args:
    /// - `root`: Canonical checkout root.
    /// - `files`: Files of the present view.
    ///
    /// Returns:
    /// An error if the server's input is closed.
    fn follow(&mut self, root: &Path, files: &Files) -> Result<(), String> {
        let now: Map<String, String> = files
            .iter()
            .filter(|(path, file)| self.dialect.reads(file.language) && !path.starts_with("@deps/"))
            .map(|(path, file)| (path.clone(), file.hash.clone()))
            .collect();
        if !self.told.is_empty() {
            let created = now
                .iter()
                .filter(|(path, hash)| self.told.get(*path) != Some(hash))
                .map(|(path, _)| (path, if self.told.contains_key(path) { 2 } else { 1 }));
            let deleted = self
                .told
                .keys()
                .filter(|path| !now.contains_key(*path))
                .map(|path| (path, 3));
            let changes: Vec<V> = created
                .chain(deleted)
                .map(|(path, kind)| json!({"uri":uri_of(&root.join(path)),"type":kind}))
                .collect();
            if !changes.is_empty() {
                self.notify(
                    "workspace/didChangeWatchedFiles",
                    json!({"changes":changes}),
                )?;
            }
        }
        self.own = now
            .keys()
            .map(|path| {
                let below = Path::new(path);
                let source_root = &files[path].source_root;
                below.strip_prefix(source_root).unwrap_or(below).into()
            })
            .collect();
        self.told = now;
        Ok(())
    }

    /// Do the work of [`TypeOracle::ask`]. Takes [`DEADLINE`] at most, apart from reading files.
    ///
    /// Args:
    /// - `root`: Canonical checkout root.
    /// - `view`: The present view.
    /// - `questions`: The sites.
    /// - `answers`: Gets the meanings, and a problem if the time ran out.
    ///
    /// Returns:
    /// An error if the server has ended.
    fn round(
        &mut self,
        root: &Path,
        view: &View,
        questions: &[Question],
        answers: &mut Answers,
    ) -> Result<(), String> {
        let until = Instant::now() + DEADLINE;
        self.follow(root, &view.files)?;
        self.texts.clear();
        let mut texts: Map<&str, Option<Arc<str>>> = Map::new();
        for question in questions {
            let path = question.path.as_str();
            let read = view
                .files
                .get(path)
                .is_some_and(|file| self.dialect.reads(file.language));
            texts
                .entry(path)
                .or_insert_with(|| read.then(|| self.text(root, view, path))?);
        }
        for (path, text) in &texts {
            if let Some(text) = text {
                self.notify(
                    "textDocument/didOpen",
                    json!({"textDocument":{"uri":uri_of(&root.join(path)),
                        "languageId":self.dialect.language_id(),"version":1,"text":text.as_ref()}}),
                )?;
            }
        }
        let mut asked: HashMap<(&str, usize), [u64; 3]> = HashMap::new();
        let mut places: Vec<Option<(&str, usize)>> = vec![];
        for question in questions {
            let place = texts[question.path.as_str()]
                .as_ref()
                .and_then(|text| name_at(text, question))
                .map(|offset| (question.path.as_str(), offset));
            places.push(place);
            let Some((path, offset)) = place else {
                continue;
            };
            if asked.contains_key(&(path, offset)) {
                continue;
            }
            let mut ids = [0; 3];
            for (id, method) in ids.iter_mut().zip(LOOKUPS) {
                *id = self.request(method, whereabouts(root, view, path, offset))?;
            }
            asked.insert((path, offset), ids);
        }
        answers.asked = places.iter().flatten().count();
        let wanted: BTreeSet<u64> = asked.values().flatten().copied().collect();
        let count = wanted.len();
        let mut replies = self.collect(wanted, until);
        let mut missing = count - replies.len();
        // `ty` unpacks a file of the standard library when an answer names it first. If two
        // answers do so at once, one of them comes back without a place. The file is there now.
        let mut again = BTreeSet::new();
        for ((path, offset), ids) in &mut asked {
            if replies.get(&ids[0]).is_none_or(V::is_null) {
                continue;
            }
            for (id, method) in ids.iter_mut().zip(LOOKUPS).skip(1) {
                if replies.get(id).is_some_and(|r| locations(r).is_empty()) {
                    *id = self.request(method, whereabouts(root, view, path, *offset))?;
                    again.insert(*id);
                }
            }
        }
        missing += again.len();
        for (id, reply) in self.collect(again, until) {
            replies.insert(id, reply);
            missing -= 1;
        }
        if missing > 0 && Instant::now() >= until {
            answers.problem = format!("{missing} lookups were not answered in time");
        }
        for (path, text) in &texts {
            if text.is_some() {
                self.notify(
                    "textDocument/didClose",
                    json!({"textDocument":{"uri":uri_of(&root.join(path))}}),
                )?;
            }
        }
        let mut meanings = HashMap::new();
        for (place, [hover, kind, declared]) in asked {
            let mut take = |id: u64| replies.remove(&id).unwrap_or(V::Null);
            let (hover, kind, declared) = (take(hover), take(kind), take(declared));
            if let Some(meaning) = self.meaning(root, view, &hover, &kind, &declared) {
                meanings.insert(place, meaning);
            }
        }
        for (index, place) in places.iter().enumerate() {
            if let Some(meaning) = place.and_then(|p| meanings.get(&p)) {
                answers.meanings.insert(index, meaning.clone());
            }
        }
        Ok(())
    }

    /// Read a file of the view from disk, once per round.
    ///
    /// Args:
    /// - `root`: Canonical checkout root.
    /// - `view`: The present view.
    /// - `path`: Checkout-relative path.
    ///
    /// Returns:
    /// The text, or `None` if the file changed since the view was built, or is not UTF-8.
    fn text(&mut self, root: &Path, view: &View, path: &str) -> Option<Arc<str>> {
        self.texts
            .entry(path.to_owned())
            .or_insert_with(|| {
                let bytes = std::fs::read(root.join(path)).ok()?;
                if digest(&bytes) != view.files.get(path)?.hash {
                    return None;
                }
                String::from_utf8(bytes).ok().map(Arc::from)
            })
            .clone()
    }

    /// Put the three answers about one name together.
    ///
    /// Args:
    /// - `root`: Canonical checkout root.
    /// - `view`: The present view.
    /// - `hover`: Reply to `hover`: the name's type as text.
    /// - `kind`: Reply to `typeDefinition`: where the function or the value's class is defined.
    /// - `declared`: Reply to `definition`: where the name is declared.
    ///
    /// Returns:
    /// The meaning. `None` if a part of the type is not known to the type checker, or if a
    /// value's type is a function type, a protocol or anything else that says too little.
    fn meaning(
        &mut self,
        root: &Path,
        view: &View,
        hover: &V,
        kind: &V,
        declared: &V,
    ) -> Option<Meaning> {
        let shape = self.dialect.shape(hover["contents"]["value"].as_str()?)?;
        if let Shape::Returns(names) = shape {
            return Some(Meaning {
                values: vec![Origin::Returns(names)],
                declared: vec![],
            });
        }
        let mut values = vec![];
        for place in locations(kind) {
            let named = self.named(root, view, &place)?;
            values.push(match (&shape, named) {
                (Shape::Function, Named::Unit(id, kind)) if kind != "class" => Origin::Unit(id),
                (Shape::Function, Named::Library(origin, false)) => origin,
                (Shape::Class, Named::Unit(id, "class")) => Origin::Unit(id),
                (Shape::Class, Named::Library(_, true)) => Origin::LibraryName,
                (Shape::Value, Named::Unit(id, "class")) => Origin::Instance(id),
                (Shape::Value, Named::Library(Origin::LibraryMember { open: true }, true)) => {
                    return None;
                }
                (Shape::Value, Named::Library(_, true)) => Origin::Plain,
                _ => return None,
            });
        }
        if values.is_empty() {
            return None;
        }
        let declared = locations(declared)
            .iter()
            .map(|place| match self.named(root, view, place)? {
                Named::Unit(id, _) => Some(Origin::Unit(id)),
                Named::Field(class) => Some(Origin::Field(class)),
                Named::Library(origin, _) => Some(origin),
            })
            .collect::<Option<Vec<_>>>()
            .unwrap_or_default();
        Some(Meaning { values, declared })
    }

    /// Find the declaration at a place an answer names.
    ///
    /// Args:
    /// - `root`: Canonical checkout root.
    /// - `view`: The present view.
    /// - `place`: File, line and column.
    ///
    /// Returns:
    /// The declaration, or `None` if there is none with that name, or the file can't be read
    /// or is not the view's.
    fn named(&mut self, root: &Path, view: &View, place: &Place) -> Option<Named> {
        if let Ok(path) = place.file.strip_prefix(root)
            && let Some(path) = path.to_str()
            && let Some(file) = view.files.get(path)
        {
            let text = self.text(root, view, path)?;
            return match declaration(&*self.dialect, &file.facts, &text, place)? {
                Found::Unit(i) => {
                    let unit = &file.facts.units[i];
                    Some(Named::Unit(join(&file.module, &unit.name), unit.kind))
                }
                Found::Field(i) => {
                    Some(Named::Field(join(&file.module, &file.facts.units[i].name)))
                }
            };
        }
        // Another copy of the project, such as the main checkout seen from a worktree, or an
        // installed one. Its classes are the project's, so they are no library classes.
        let mut below = place.file.components();
        while below.next().is_some() {
            if self.own.contains(below.as_path()) {
                return None;
            }
        }
        let library = self
            .libraries
            .entry(place.file.clone())
            .or_insert_with(|| {
                let bytes = std::fs::read(&place.file).ok()?;
                let (text, facts) = self.dialect.library(&place.file, &bytes)?;
                Some(Library { text, facts })
            })
            .as_ref()?;
        let facts = &library.facts;
        let (class, is_class) = match declaration(&*self.dialect, facts, &library.text, place)? {
            Found::Field(i) => (Some(i), false),
            Found::Unit(i) if facts.units[i].kind == "class" => (Some(i), true),
            Found::Unit(i) => (class_around(facts, facts.units[i].start as usize, i), false),
        };
        Some(Named::Library(
            class.map_or(Origin::LibraryName, |i| Origin::LibraryMember {
                open: self.dialect.is_open(facts, i),
            }),
            is_class,
        ))
    }
}

impl<D: Dialect + Send + Sync + 'static> TypeOracle for LanguageServer<D> {
    /// Look up the names at some sites of a view, as [`TypeOracle::ask`] says. The files asked
    /// about are open in the server for the time of the round.
    ///
    /// Args:
    /// - `root`: Canonical checkout root.
    /// - `view`: The present view.
    /// - `questions`: The sites.
    ///
    /// Returns:
    /// The certain answers, and what went wrong if anything did.
    fn ask(&mut self, root: &Path, view: &View, questions: &[Question]) -> Answers {
        let mut answers = Answers::default();
        if let Err(problem) = self.round(root, view, questions, &mut answers) {
            answers.problem = problem;
            answers.ended = true;
        }
        answers
    }
}

/// A declaration an answer points to.
enum Named {
    /// A unit of the checkout: its ID and kind.
    Unit(String, &'static str),
    /// A field of a class of the checkout, by the class's ID.
    Field(String),
    /// A declaration in a library file; true if it is a class. A class counts as a member of
    /// itself here, so that `open` tells whether it is a protocol.
    Library(Origin, bool),
}

/// A place in a file, as the server names it.
struct Place {
    /// The file.
    file: PathBuf,
    /// Zero-based line.
    line: usize,
    /// Zero-based column in UTF-8 bytes.
    column: usize,
}

/// What stands at a place of a file.
enum Found {
    /// The name of the unit with this index.
    Unit(usize),
    /// Another name, in the body of the class with this index or in one of its methods.
    Field(usize),
}

/// What a server says about the value of a name, as far as its text tells.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Shape {
    /// Every alternative is one certain function or method.
    Function,
    /// Every alternative is one certain class.
    Class,
    /// Every alternative is an instance of a named type.
    Value,
    /// Some callable, of which only the return type is known: the bare name of each
    /// alternative.
    Returns(Vec<String>),
}

/// Find the last name of a site's expression in the text.
///
/// Args:
/// - `text`: The file's text.
/// - `question`: The site.
///
/// Returns:
/// Byte offset of the name's first character. `None` if the text at the site is not the
/// expression, as for one that spans lines, or if it does not end with a name.
fn name_at(text: &str, question: &Question) -> Option<usize> {
    let expression = question.expression.as_str();
    text.get(question.start..)?.strip_prefix(expression)?;
    let name = expression
        .char_indices()
        .rev()
        .take_while(|(_, c)| c.is_alphanumeric() || *c == '_')
        .last()?
        .0;
    Some(question.start + name)
}

/// Word a place of the view as the parameters of a lookup.
///
/// Args:
/// - `root`: Canonical checkout root.
/// - `view`: The present view.
/// - `path`: Checkout-relative path of a file of the view.
/// - `offset`: Byte offset in it.
///
/// Returns:
/// The protocol's document and position.
fn whereabouts(root: &Path, view: &View, path: &str, offset: usize) -> V {
    let (line, column) = position(&view.files[path].facts, offset);
    json!({"textDocument":{"uri":uri_of(&root.join(path))},
        "position":{"line":line,"character":column}})
}

/// Give the line and column of an offset.
///
/// Args:
/// - `facts`: Facts of the file, which hold its line ends.
/// - `offset`: Byte offset.
///
/// Returns:
/// Zero-based line, and column in UTF-8 bytes.
fn position(facts: &Facts, offset: usize) -> (usize, usize) {
    let line = facts.newlines.partition_point(|n| (*n as usize) < offset);
    (line, offset - line_start(facts, line).unwrap_or(0))
}

/// Give the offset at which a line starts.
///
/// Args:
/// - `facts`: Facts of the file.
/// - `line`: Zero-based line.
///
/// Returns:
/// The byte offset, or `None` if the file has fewer lines.
fn line_start(facts: &Facts, line: usize) -> Option<usize> {
    match line.checked_sub(1) {
        None => Some(0),
        Some(before) => facts.newlines.get(before).map(|n| *n as usize + 1),
    }
}

/// Find what is declared at a place.
///
/// Args:
/// - `dialect`: What is particular to the language.
/// - `facts`: Facts of the file.
/// - `text`: Its text.
/// - `place`: The place; only its line and column are used.
///
/// Returns:
/// The unit whose name stands there; else the class around the place, whose field the name
/// is. `None` outside every class, and inside a function that is no method.
fn declaration(dialect: &impl Dialect, facts: &Facts, text: &str, place: &Place) -> Option<Found> {
    let offset = line_start(facts, place.line)? + place.column;
    let here = text.get(offset..)?;
    let inside = |u: &codalu_core::Unit| u.start as usize <= offset && offset < u.end as usize;
    let (index, unit) = facts
        .units
        .iter()
        .enumerate()
        .skip(1)
        .rev()
        .find(|(_, u)| inside(u))?;
    let name = last(&unit.name);
    let name = name.split('#').next().unwrap_or(name);
    if here
        .strip_prefix(name)
        .is_some_and(|rest| !rest.starts_with(|c: char| c.is_alphanumeric() || c == '_'))
        && dialect.declares(text, offset)
    {
        return Some(Found::Unit(index));
    }
    if unit.kind == "class" {
        return Some(Found::Field(index));
    }
    class_around(facts, offset, index).map(Found::Field)
}

/// Find the class a method belongs to.
///
/// Args:
/// - `facts`: Facts of the file.
/// - `offset`: A byte offset inside the method.
/// - `index`: The method's unit index.
///
/// Returns:
/// Index of the class directly around the unit, or `None` for a function outside a class.
fn class_around(facts: &Facts, offset: usize, index: usize) -> Option<usize> {
    let (owner, _) = facts.units[index].name.rsplit_once('.')?;
    facts.units.iter().position(|u| {
        u.name == owner
            && u.kind == "class"
            && u.start as usize <= offset
            && offset < u.end as usize
    })
}

/// Read the places of a `definition` or `typeDefinition` reply.
///
/// Args:
/// - `reply`: One location, a list of locations or location links, or null.
///
/// Returns:
/// The places in local files. A place elsewhere becomes one in a file that does not exist, so
/// that it counts as unreadable instead of being dropped.
fn locations(reply: &V) -> Vec<Place> {
    let one = std::slice::from_ref(reply);
    let all = match reply {
        V::Array(all) => all.as_slice(),
        V::Null => &[],
        _ => one,
    };
    all.iter()
        .map(|row| {
            let uri = row["uri"].as_str().or(row["targetUri"].as_str());
            let range = row
                .get("targetSelectionRange")
                .unwrap_or_else(|| &row["range"]);
            Place {
                file: uri.and_then(path_of).unwrap_or_default(),
                line: range["start"]["line"].as_u64().unwrap_or(0) as usize,
                column: range["start"]["character"].as_u64().unwrap_or(0) as usize,
            }
        })
        .collect()
}

/// Write a path as a `file:` URI.
///
/// Args:
/// - `path`: An absolute path.
///
/// Returns:
/// The URI. Every byte that is no letter, digit or one of `/-_.~` is escaped.
fn uri_of(path: &Path) -> String {
    let mut uri = String::from("file://");
    for byte in path.to_string_lossy().bytes() {
        if byte.is_ascii_alphanumeric() || b"/-_.~".contains(&byte) {
            uri.push(byte as char);
        } else {
            uri.push_str(&format!("%{byte:02X}"));
        }
    }
    uri
}

/// Read the path of a `file:` URI.
///
/// Args:
/// - `uri`: The URI.
///
/// Returns:
/// The path, or `None` for another scheme or a broken escape.
fn path_of(uri: &str) -> Option<PathBuf> {
    let raw = uri.strip_prefix("file://")?.as_bytes();
    let mut bytes = Vec::with_capacity(raw.len());
    let mut i = 0;
    while i < raw.len() {
        if raw[i] == b'%' {
            let hex = std::str::from_utf8(raw.get(i + 1..i + 3)?).ok()?;
            bytes.push(u8::from_str_radix(hex, 16).ok()?);
            i += 3;
        } else {
            bytes.push(raw[i]);
            i += 1;
        }
    }
    String::from_utf8(bytes).ok().map(PathBuf::from)
}

/// Write one message with the protocol's length header.
///
/// Args:
/// - `input`: The server's input.
/// - `message`: The message.
///
/// Returns:
/// An error if the server's input is closed.
fn send(input: &Mutex<ChildStdin>, message: &V) -> Result<(), String> {
    let body = message.to_string();
    let mut input = input.lock().map_err(|_| "the reader thread panicked")?;
    write!(input, "Content-Length: {}\r\n\r\n{body}", body.len())
        .and_then(|()| input.flush())
        .map_err(|e| format!("the type checker has ended: {e}"))
}

/// Read one message.
///
/// Args:
/// - `reader`: The server's output.
///
/// Returns:
/// The message, or `None` at the end of the output or if it does not follow the protocol.
fn receive(reader: &mut impl BufRead) -> Option<V> {
    let mut length = None;
    loop {
        let mut line = String::new();
        if reader.read_line(&mut line).ok()? == 0 {
            return None;
        }
        let line = line.trim_end();
        if line.is_empty() {
            break;
        }
        if let Some((name, value)) = line.split_once(':')
            && name.eq_ignore_ascii_case("content-length")
        {
            length = value.trim().parse::<usize>().ok();
        }
    }
    let mut body = vec![0; length?];
    reader.read_exact(&mut body).ok()?;
    serde_json::from_slice(&body).ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A path with a space, a percent sign and a letter outside ASCII survives the round trip.
    #[test]
    fn a_path_survives_its_uri() {
        let path = Path::new("/a b/100%/é.py");
        assert_eq!(uri_of(path), "file:///a%20b/100%25/%C3%A9.py");
        assert_eq!(path_of(&uri_of(path)).as_deref(), Some(path));
        assert_eq!(path_of("vendored://stdlib/os.pyi"), None);
    }
}
