//! A [`TypeOracle`] that asks a language server, with point lookups only.
//!
//! ```text
//!   1. open every asked file with the view's text
//!   2. send all questions at once: `hover`, `typeDefinition` and `definition` per site
//!   3. collect the answers until `DEADLINE`, close the files
//! ```
//!
//! A dialect may limit how many files are open at once ([`Dialect::files_at_once`]). Then the
//! steps are done for one group of files after the other, with one `DEADLINE` for all.
//!
//! `hover` gives the type as text, `typeDefinition` where the value's class is defined, and
//! `definition` where the name is declared. References are never asked for.
//!
//! The files are opened before the first question, because a later opening cancels the
//! questions a server is working on. A file is asked about only if its text on disk is the
//! one the view was built from.
//!
//! What differs between servers and languages is in a [`Dialect`], above all how the three
//! answers are read. For that a dialect gets [`Sources`], which finds the declaration at a place
//! an answer names.

use super::{Answers, Question, Setup, TypeOracle};
use codalu_core::resolve::{Files, Meaning, View, last};
use codalu_core::{Facts, Language, Unit, digest, join};
use serde_json::{Value as V, json};
use std::collections::{BTreeMap as Map, BTreeSet, HashMap};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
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
    /// - `section`: The section the server asks for; empty for the options that go with
    ///   `initialize`.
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

    /// The protocol's language ID of a file.
    ///
    /// Args:
    /// - `path`: The file's path.
    ///
    /// Returns:
    /// For example `python`.
    fn language_id(&self, path: &str) -> &'static str;

    /// Say whether the server announces when it has read the project
    /// (`experimental/serverStatus`). Nothing is asked before that.
    ///
    /// Returns:
    /// False for a server that is ready at once, or that reads files as they are asked for.
    fn announces_ready(&self) -> bool {
        false
    }

    /// Prepare the server for a file that is about to be opened.
    ///
    /// Args:
    /// - `path`: Absolute path of the file.
    ///
    /// Returns:
    /// A notification to send first, as method and parameters; `None` for none.
    fn before_open(&self, path: &Path) -> Option<(&'static str, V)> {
        let _ = path;
        None
    }

    /// Say how many files may be open at the same time. The files of a round are taken in groups of
    /// this size, one after the other.
    ///
    /// Returns:
    /// The number; no limit by default.
    fn files_at_once(&self) -> usize {
        usize::MAX
    }

    /// Say whether a file outside the view is installed code for certain, judged by its path.
    ///
    /// Args:
    /// - `path`: Absolute path of the file.
    ///
    /// Returns:
    /// False if it may be another copy of the project.
    fn is_installed(&self, path: &Path) -> bool {
        let _ = path;
        false
    }

    /// Read the declarations of a file outside the view.
    ///
    /// Args:
    /// - `path`: The file.
    /// - `bytes`: Its content.
    ///
    /// Returns:
    /// The decoded text and its facts, or `None` if it can't be decoded.
    fn library(&self, path: &Path, bytes: &[u8]) -> Option<(String, Facts)>;

    /// Put the three answers about one name together.
    ///
    /// Args:
    /// - `sources`: Finds the declarations at the places.
    /// - `answer`: The answers.
    ///
    /// Returns:
    /// The meaning, or `None` if the answers say too little for certain.
    fn meaning(&self, sources: &mut Sources<'_>, answer: &Answer) -> Option<Meaning>;
}

/// The server's three answers about one name.
pub struct Answer {
    /// The text of the hover, in Markdown. Empty without an answer.
    pub hover: String,
    /// Where the types of the name's value are defined.
    pub types: Vec<Place>,
    /// Where the name is declared.
    pub definitions: Vec<Place>,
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

/// The text of a file and its declarations.
type Source = (Arc<str>, Arc<Facts>);

/// Files that answers point into, inside and outside the view.
#[derive(Default)]
struct Read {
    /// Files outside the view, read once. `None` for one that could not be read.
    libraries: HashMap<PathBuf, Option<Source>>,
    /// Files of the view read in this round, by checkout-relative path. `None` for one whose
    /// text is not the view's.
    texts: HashMap<String, Option<Arc<str>>>,
    /// Paths by which the view's files are imported, below their source roots.
    own: BTreeSet<PathBuf>,
}

impl Read {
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
}

/// Finds the declarations at the places that answers name.
pub struct Sources<'a> {
    /// What is particular to the server.
    dialect: &'a dyn Dialect,
    /// Canonical checkout root.
    root: &'a Path,
    /// The present view.
    view: &'a View,
    /// The files read so far.
    read: &'a mut Read,
}

impl Sources<'_> {
    /// Find the type a name stands for at a place of the view.
    ///
    /// Args:
    /// - `spot`: The place, whose file and scope give the name its meaning.
    /// - `name`: The name as written.
    ///
    /// Returns:
    /// The ID of a type of the checkout, or `None` if Codalu finds none.
    pub fn type_named(&self, spot: &Spot, name: &str) -> Option<String> {
        let path = spot.file.strip_prefix(self.root).ok()?.to_str()?;
        self.view.type_named(path, &spot.unit().name, name)
    }

    /// Find what stands at a place.
    ///
    /// Args:
    /// - `place`: File, line and column.
    ///
    /// Returns:
    /// The place with its file. `None` if the file can't be read, is not the view's text, or may
    /// be another copy of a file of the project.
    pub fn find(&mut self, place: &Place) -> Option<Spot> {
        let (module, text, facts) = if let Ok(path) = place.file.strip_prefix(self.root)
            && let Some(path) = path.to_str()
            && let Some(file) = self.view.files.get(path)
        {
            let text = self.read.text(self.root, self.view, path)?;
            (Some(file.module.clone()), text, file.facts.clone())
        } else {
            // Another copy of the project, such as the main checkout seen from a worktree, or an
            // installed one. Its classes are the project's, so they are no library classes.
            if !self.dialect.is_installed(&place.file) {
                let mut below = place.file.components();
                while below.next().is_some() {
                    if self.read.own.contains(below.as_path()) {
                        return None;
                    }
                }
            }
            let (text, facts) = self
                .read
                .libraries
                .entry(place.file.clone())
                .or_insert_with(|| {
                    let bytes = std::fs::read(&place.file).ok()?;
                    let (text, facts) = self.dialect.library(&place.file, &bytes)?;
                    Some((Arc::from(text), Arc::new(facts)))
                })
                .clone()?;
            (None, text, facts)
        };
        let offset = line_start(&facts, place.line)? + place.column;
        text.get(offset..)?;
        let around = facts
            .units
            .iter()
            .rposition(|u| u.start as usize <= offset && offset < u.end as usize)
            .unwrap_or(0);
        Some(Spot {
            file: place.file.clone(),
            module,
            text,
            facts,
            offset,
            around,
        })
    }
}

/// A place in a file that was read, with the declaration around it.
pub struct Spot {
    /// Absolute path of the file.
    pub file: PathBuf,
    /// The file's module if it is of the view, `None` for a library.
    pub module: Option<String>,
    /// The file's text.
    pub text: Arc<str>,
    /// Its declarations.
    pub facts: Arc<Facts>,
    /// Byte offset of the place.
    pub offset: usize,
    /// Index of the innermost unit around it; 0 for the file's top level.
    pub around: usize,
}

impl Spot {
    /// Give the innermost declaration around the place.
    ///
    /// Returns:
    /// The unit.
    pub fn unit(&self) -> &Unit {
        &self.facts.units[self.around]
    }

    /// Check whether the word at the place is the name of the unit around it.
    ///
    /// Returns:
    /// False at the top level and for any other word. True does not say that the word is the
    /// one that declares the unit; it may be another use of the name inside it.
    pub fn is_unit_name(&self) -> bool {
        self.around > 0
            && self.text[self.offset..]
                .strip_prefix(last(&self.unit().name))
                .is_some_and(|rest| !rest.starts_with(|c: char| c.is_alphanumeric() || c == '_'))
    }

    /// Give the ID of a unit of the file.
    ///
    /// Args:
    /// - `index`: The unit's index.
    ///
    /// Returns:
    /// The ID with the file's module; the name in the file for a library.
    pub fn id(&self, index: usize) -> String {
        let module = self.module.as_deref().unwrap_or("");
        join(module, &self.facts.units[index].name)
    }

    /// Find the class whose body holds the place.
    ///
    /// Returns:
    /// Index of the unit around the place if that is a class, or of the class directly around
    /// it. `None` in a function outside a class.
    pub fn class(&self) -> Option<usize> {
        if self.unit().kind == "class" {
            return Some(self.around);
        }
        let (owner, _) = self.unit().name.rsplit_once('.')?;
        self.facts.units.iter().position(|u| {
            u.name == owner
                && u.kind == "class"
                && u.start as usize <= self.offset
                && self.offset < u.end as usize
        })
    }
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
    /// Content hash per file as the server was told last, at first those of the view it was
    /// started for.
    told: Map<String, String>,
    /// The files read so far.
    read: Read,
    /// Set by the reader thread once the server says that it has read the project. True from the
    /// start for a server that doesn't say so.
    ready: Arc<AtomicBool>,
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
    /// - `files`: Files of the present view. The first round announces what changed since then.
    ///
    /// Returns:
    /// The running server, or why it can't be used.
    pub fn start(dialect: D, setup: &Setup, root: &Path, files: &Files) -> Result<Self, String> {
        let program = &setup.program;
        let mut command = dialect.command(setup);
        command
            .current_dir(root)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        let hashes = hashes(&dialect, files);
        let dialect = Arc::new(dialect);
        let mut child = command
            .spawn()
            .map_err(|e| format!("{program} did not start: {e}"))?;
        let input = Arc::new(Mutex::new(child.stdin.take().ok_or("no stdin")?));
        let output = child.stdout.take().ok_or("no stdout")?;
        let (sender, replies) = channel();
        let back = input.clone();
        let (speaker, wishes) = (dialect.clone(), setup.clone());
        let ready = Arc::new(AtomicBool::new(!dialect.announces_ready()));
        let announced = ready.clone();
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
                } else if message["method"] == "experimental/serverStatus"
                    && message["params"]["quiescent"] == true
                {
                    announced.store(true, Ordering::Relaxed);
                }
            }
        });
        let mut server = Self {
            dialect,
            child,
            input,
            replies,
            id: 0,
            told: hashes,
            read: Read::default(),
            ready,
        };
        let uri = uri_of(root);
        let options = server.dialect.settings(setup, "");
        let id = server.request(
            "initialize",
            json!({"processId":null,"rootUri":uri,
                "workspaceFolders":[{"uri":uri,"name":"checkout"}],
                "initializationOptions":options,
                "capabilities":{
                    "general":{"positionEncodings":["utf-8"]},
                    "experimental":{"serverStatusNotification":true},
                    "workspace":{"configuration":true,
                        "didChangeWatchedFiles":{"dynamicRegistration":true}},
                    // Diagnostics are pulled, never pushed: opening a file costs no check.
                    "textDocument":{"diagnostic":{},"hover":{"contentFormat":["markdown"]}}}}),
        )?;
        let reply = server
            .collect(BTreeSet::from([id]), Instant::now() + START)
            .remove(&id)
            .ok_or_else(|| format!("{program} did not answer `initialize`"))?;
        // `clangd` before version 20 says it in its own way.
        let encoding = &reply["capabilities"]["positionEncoding"];
        if encoding != "utf-8" && reply["offsetEncoding"] != "utf-8" {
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

    /// Tell the server which files changed on disk since the last round, or since its start.
    ///
    /// Args:
    /// - `root`: Canonical checkout root.
    /// - `files`: Files of the present view.
    ///
    /// Returns:
    /// An error if the server's input is closed.
    fn follow(&mut self, root: &Path, files: &Files) -> Result<(), String> {
        let now = hashes(&*self.dialect, files);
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
        self.read.own = now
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
        if matches!(self.child.try_wait(), Ok(Some(_))) {
            return Err("the type checker has ended".into());
        }
        self.follow(root, &view.files)?;
        if !self.ready.load(Ordering::Relaxed) {
            answers.problem = "the type checker is still reading the project".into();
            return Ok(());
        }
        let until = Instant::now() + DEADLINE;
        self.read.texts.clear();
        let mut by_path: Map<&str, Vec<(usize, &Question)>> = Map::new();
        for (index, question) in questions.iter().enumerate() {
            let group = by_path.entry(question.path.as_str()).or_default();
            group.push((index, question));
        }
        // The files with the most sites first, in case the time is not enough for all.
        let mut paths: Vec<_> = by_path.into_values().collect();
        paths.sort_by_key(|sites| std::cmp::Reverse(sites.len()));
        for group in paths.chunks(self.dialect.files_at_once()) {
            self.group(root, view, &group.concat(), until, answers)?;
        }
        Ok(())
    }

    /// Ask about the names in a group of files, which are open only meanwhile.
    ///
    /// Args:
    /// - `root`: Canonical checkout root.
    /// - `view`: The present view.
    /// - `questions`: The sites with their places in the round.
    /// - `until`: When to stop waiting. Nothing is asked after that.
    /// - `answers`: Gets the meanings, and a problem if the time ran out.
    ///
    /// Returns:
    /// An error if the server has ended.
    fn group(
        &mut self,
        root: &Path,
        view: &View,
        questions: &[(usize, &Question)],
        until: Instant,
        answers: &mut Answers,
    ) -> Result<(), String> {
        if Instant::now() >= until {
            answers.asked += questions.len();
            answers.problem = "there was no time for all files".into();
            return Ok(());
        }
        let mut texts: Map<&str, Option<Arc<str>>> = Map::new();
        for (_, question) in questions {
            let path = question.path.as_str();
            let read = view
                .files
                .get(path)
                .is_some_and(|file| self.dialect.reads(file.language));
            texts
                .entry(path)
                .or_insert_with(|| read.then(|| self.read.text(root, view, path))?);
        }
        for (path, text) in &texts {
            if let Some(text) = text {
                if let Some((method, params)) = self.dialect.before_open(&root.join(path)) {
                    self.notify(method, params)?;
                }
                self.notify(
                    "textDocument/didOpen",
                    json!({"textDocument":{"uri":uri_of(&root.join(path)),
                        "languageId":self.dialect.language_id(path),"version":1,"text":text.as_ref()}}),
                )?;
            }
        }
        let mut asked: HashMap<(&str, usize), [u64; 3]> = HashMap::new();
        let mut places: Vec<Option<(&str, usize)>> = vec![];
        for (_, question) in questions {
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
        answers.asked += places.iter().flatten().count();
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
        let mut sources = Sources {
            dialect: &*self.dialect,
            root,
            view,
            read: &mut self.read,
        };
        for (place, [hover, types, definitions]) in asked {
            let mut take = |id: u64| replies.remove(&id).unwrap_or(V::Null);
            let text = take(hover)["contents"]["value"].take();
            let answer = Answer {
                hover: text.as_str().unwrap_or_default().to_owned(),
                types: locations(&take(types)),
                definitions: locations(&take(definitions)),
            };
            if let Some(meaning) = self.dialect.meaning(&mut sources, &answer) {
                meanings.insert(place, meaning);
            }
        }
        for ((index, _), place) in questions.iter().zip(&places) {
            if let Some(meaning) = place.and_then(|p| meanings.get(&p)) {
                answers.meanings.insert(*index, meaning.clone());
            }
        }
        Ok(())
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

/// List the files a server reads by itself.
///
/// Args:
/// - `dialect`: What is particular to the server.
/// - `files`: Files of a view.
///
/// Returns:
/// The content hash per checkout-relative path, without other languages and dependencies.
fn hashes(dialect: &dyn Dialect, files: &Files) -> Map<String, String> {
    files
        .iter()
        .filter(|(path, file)| dialect.reads(file.language) && !path.starts_with("@deps/"))
        .map(|(path, file)| (path.clone(), file.hash.clone()))
        .collect()
}

/// A place in a file, as the server names it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Place {
    /// The file.
    pub file: PathBuf,
    /// Zero-based line.
    pub line: usize,
    /// Zero-based column in UTF-8 bytes.
    pub column: usize,
}

/// Find the last name of a site's expression in the text.
///
/// Args:
/// - `text`: The file's text.
/// - `question`: The site.
///
/// Returns:
/// Byte offset of the name's first character: where [`end_of`] finds it, else the site's start
/// if the name stands there. The second is for a site that has no written expression, such as
/// `get` in `const { get } = store`. `None` if the name is in neither place.
fn name_at(text: &str, question: &Question) -> Option<usize> {
    end_of(text, question).or_else(|| {
        let expression = question.expression.as_str();
        let word = |c: char| c.is_alphanumeric() || matches!(c, '_' | '$' | '#');
        let name = expression.rsplit(|c| !word(c)).next()?;
        let rest = text.get(question.start..)?.strip_prefix(name)?;
        (!name.is_empty() && !rest.starts_with(word)).then_some(question.start)
    })
}

/// Follow a site's expression through the text up to its last name.
///
/// An adapter writes an expression in a normal form: `a.b` for `a?.b`, `a!.b`, `a::b` and for a
/// chain over several lines. So the two are compared without spaces, comments and these marks.
/// A site of `new C()` starts at `new`, and its expression is `C`.
///
/// Args:
/// - `text`: The file's text.
/// - `question`: The site.
///
/// Returns:
/// Byte offset of the name's first character. `None` if the text at the site is not the
/// expression, or if it does not end with a name.
fn end_of(text: &str, question: &Question) -> Option<usize> {
    let word = |c: char| c.is_alphanumeric() || matches!(c, '_' | '$' | '#');
    let expression = question.expression.as_str();
    let mut rest = text.get(question.start..)?;
    if let Some(after) = rest.strip_prefix("new")
        && after.starts_with(char::is_whitespace)
        && !expression.starts_with("new ")
    {
        rest = after;
    }
    let last_name = expression.len() - expression.rsplit(|c| !word(c)).next()?.len();
    if last_name == expression.len() {
        return None;
    }
    let mut wanted = expression.char_indices().peekable();
    let mut before = None;
    while let Some(&(at, c)) = wanted.peek() {
        let here = rest.chars().next()?;
        let skipped = if rest.starts_with("//") {
            rest.find('\n').unwrap_or(rest.len())
        } else if rest.starts_with("/*") {
            rest.find("*/")? + 2
        } else if here == c && !(at == last_name && before.is_some_and(word)) {
            if at == last_name {
                return Some(text.len() - rest.len());
            }
            wanted.next();
            before = Some(here);
            here.len_utf8()
        } else if c == '.' && rest.starts_with("::") {
            wanted.next();
            before = Some('.');
            2
        } else if here.is_whitespace() || matches!(here, '?' | '!') {
            before = Some(here);
            here.len_utf8()
        } else if c.is_whitespace() {
            wanted.next();
            0
        } else {
            return None;
        };
        rest = &rest[skipped..];
    }
    None
}

/// Take the declaration out of a hover: its first block of code, or the second if that follows
/// directly.
///
/// Args:
/// - `hover`: The hover in Markdown.
///
/// Returns:
/// The code without the fence. With two blocks one after another it is the second, because
/// `rust-analyzer` writes the path of the item in the first. `None` without a block.
pub fn code_block(hover: &str) -> Option<&str> {
    let block = |text: &str| -> Option<(usize, usize, usize)> {
        let fence = text.find("```")?;
        let start = fence + text[fence..].find('\n')? + 1;
        let end = start + text[start..].find("\n```")?;
        Some((fence, start, end))
    };
    let (_, start, end) = block(hover)?;
    let rest = &hover[end + 4..];
    match block(rest) {
        Some((fence, start, end)) if rest[..fence].trim().is_empty() => Some(&rest[start..end]),
        _ => Some(&hover[start..end]),
    }
}

/// Split a type at a separator that stands outside all brackets and quotes.
///
/// Args:
/// - `text`: The type.
/// - `separator`: `|` or `&`.
///
/// Returns:
/// The trimmed parts.
pub fn split(text: &str, separator: char) -> Vec<&str> {
    let (mut depth, mut start, mut quote) = (0usize, 0, None);
    let mut parts = vec![];
    let mut before = ' ';
    for (i, c) in text.char_indices() {
        match quote {
            Some(q) => {
                if c == q && before != '\\' {
                    quote = None;
                }
            }
            None => match c {
                '"' | '\'' | '`' => quote = Some(c),
                '[' | '(' | '{' | '<' => depth += 1,
                // The `>` of an arrow closes nothing.
                '>' if matches!(before, '=' | '-') => {}
                ']' | ')' | '}' | '>' => depth = depth.saturating_sub(1),
                c if c == separator && depth == 0 => {
                    parts.push(text[start..i].trim());
                    start = i + 1;
                }
                _ => {}
            },
        }
        before = c;
    }
    parts.push(text[start..].trim());
    parts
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

    /// The last name is found behind marks and line breaks the expression leaves out, and not in a
    /// text that says something else.
    #[test]
    fn a_name_is_found_in_the_text_as_it_is_written() {
        for (text, expression, name) in [
            ("a.get(1)", "a.get", Some(2)),
            ("get(1)", "get", Some(0)),
            ("a?.b!.get", "a.b.get", Some(6)),
            ("a\n    // get\n    .get()", "a.get", Some(18)),
            ("codec::encode(1)", "codec.encode", Some(7)),
            ("new shop.Store(1)", "shop.Store", Some(9)),
            ("newer.get", "newer.get", Some(6)),
            ("rows[0].get", "rows[0].get", Some(8)),
            ("this.#key", "this.#key", Some(5)),
            ("f(a, b).get", "f(a, b).get", Some(8)),
            ("get, set } = store", "<destr@1>.get", Some(0)),
            ("b.get(1)", "a.get", None),
            ("a[0]", "a[0]", None),
        ] {
            let question = Question {
                path: String::new(),
                start: 0,
                expression: expression.into(),
            };
            assert_eq!(name_at(text, &question), name, "{text}");
        }
    }

    /// The path `rust-analyzer` writes first is not taken for the declaration, and neither is an
    /// example in the documentation.
    #[test]
    fn a_hover_gives_the_declaration() {
        for (hover, code) in [
            ("```python\nint\n```", Some("int")),
            (
                "```rust\nshop::Row\n```\n\n```rust\npub id: Name\n```\n\n---\n\n```\nlet x = 1;\n```",
                Some("pub id: Name"),
            ),
            ("```rust\nn: u8\n```\ntext\n```\nx\n```", Some("n: u8")),
            ("no code", None),
        ] {
            assert_eq!(code_block(hover), code, "{hover}");
        }
    }

    /// A path with a space, a percent sign and a letter outside ASCII survives the round trip.
    #[test]
    fn a_path_survives_its_uri() {
        let path = Path::new("/a b/100%/é.py");
        assert_eq!(uri_of(path), "file:///a%20b/100%25/%C3%A9.py");
        assert_eq!(path_of(&uri_of(path)).as_deref(), Some(path));
        assert_eq!(path_of("vendored://stdlib/os.pyi"), None);
    }
}
