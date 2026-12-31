# calu: requirements

This file holds only requirements and priorities stated by the project owner, reworded but not
broken down or extended. Derived requirements and design decisions belong in
[PLAN.md](PLAN.md).

## Hard requirements

1. calu works similarly to stay-in-the-loop: LLM checker agents check and comment on a main LLM
   agent that does the coding.
2. calu lets Claude Code sessions run unsupervised for longer stretches (for example overnight),
   using Claude Code's auto mode on top of the checkers.
3. Linux only, on the machine where Claude Code runs. ( Later support MacOS )
4. At its core, calu consists of a standalone command-line tool and a PostgreSQL database.
5. The command-line tool configures a Claude-based project to use the checker agent hooks and
   sets up and configures a coding project, without interfering too much with an existing Claude
   Code configuration.
6. Above all, the command-line tool launches and wraps Claude Code, like stay-in-the-loop does.
7. Unlike stay-in-the-loop, which runs inside an IDE, calu runs independently and is meant to run
   in the background (for example in tmux).
8. User interfaces (IDE plugin, TUI client, web interface) connect to calu over WebSocket with
   JSON-RPC.
9. Several user interfaces can be connected to the same Claude Code session; a message-bus-like
   architecture likely makes sense.
10. calu keeps a headless state similar to stay-in-the-loop's; the state can be queried, and
    updates are streamed to subscribed clients.
11. The database is central to the design. It does not receive real-time token streams. It holds:
    - the full session information of each session step, including hostname, OS user, project
      directory, git commit and process id;
    - the definitions and instructions of all checker agent types (the narrator instructions may
      be hard-coded instead);
    - the checker history (narrated steps etc.);
    - the state (running, idle, stopped, escalation, checker running, tool call);
    - escalated decisions with their full context.
12. Resolving an escalation in the database is possible and unlocks the session, so that it can
    continue.
13. Claude Code sessions can be launched on servers and attached to with a selection of IDEs or
    TUI clients; herd management through the database allows monitoring and unlocking as many
    agent sessions as needed.
14. Tool calls are typically isolated in a sandbox (a regular sandboxing approach, not implemented by calu but by Claude Code).
    Claude Code itself is not put into the same box as its tools, because tools running in the same user space as Claude
    Code could always change how Claude Code passes information to calu.
15. The calu process, its database connection and the instructions are ideally out of reach of the Claude
    Code session and are not stored locally.
16. calu connects to the database at start, for example with a password or a decoded secret key;
    the credentials that allow this connection are dropped before Claude Code is started.
17. Starting a session is password protected (for example by decoding a secret with that password,
    strengthened by rehashing). The user may use an empty or no password. Lack of security is allowed but no default.
18. For simple setups, calu can launch PostgreSQL locally ad hoc; Docker and Docker Compose may be
    assumed to be present.
19. For development and testing, the project has a `docker-compose.yml` with a simple Linux system
    (`dev`) and a PostgreSQL database (`caludb`).
20. All configuration and security settings live in the database, so that securing the database
    and the calu process secures everything that would allow an agent to bypass the checker
    agents.
21. calu is written in Python, first as a package installable with uv plus a binary.
22. The model layer follows Pydantic AI's patterns and supports AWS Bedrock and the Anthropic
    subscription out of the box. (Changed by the owner on 2026-11-23, PLAN.md D258: the
    subscription serves only the main coding agent through the `claude` CLI; checkers, narrator,
    summarizer and honesty reviewer run only through Pydantic AI with API models.)
23. calu has proper plugins for VSCode (which may be modelled on stay-in-the-loop's extension)
    and for the JetBrains IDEs (PyCharm, RustRover). Both offer a full coding-agent interface
    and the settings calu adds on top, and let the user connect or attach to sessions. Both
    must also work in the most modern remote development mode the IDE supports (PyCharm has
    recently added remote functionality for this). They are implemented only after the
    higher-priority items (the terminal client, the web IDE, standalone use) work well.

24. calu is installed with `uv tool install`, from the GitHub URL first and from PyPI when it
    all works; `uv tool install calu` pulls in everything, without optional sub-packages.
25. PostgreSQL can be set up in three variants, and the calu tool sets each one up: (1) Docker
    locally, where calu creates the database service and launches it on demand when `calu run`
    is called, with its data directory in a location that can be overridden during setup;
    (2) a preexisting PostgreSQL server, for which setup just asks host, port, user, password
    and database; (3) a preexisting server with AWS authentication for RDS.
26. calu itself runs privileged and Claude Code runs as an unprivileged user (stated
    2026-11-13; this replaces "the credentials are dropped before Claude Code is started" of
    requirement 16: calu keeps its credentials, which RDS IAM tokens need anyway, and
    reconnects with them). `calu run` is invoked either as root or by a user who has sudo.
    - Invoked by a user with sudo rights (sudo is password protected): calu runs itself again
      through sudo with elevated privileges and passes the original user on the command line;
      that user is who Claude Code runs as.
    - Invoked as root: the user to run Claude Code as must be given explicitly (it may be
      root, but only when passed explicitly). A numeric uid makes more sense than a name:
      inside a Docker container calu is root and the user outside may be known only by its
      uid (typically 1000), which need not have a name or a home directory there. Running
      Claude Code under that uid also makes files in a project directory that is mapped from
      the host come out owned by the unprivileged host user instead of root.
    - Given a uid, calu provides the directory Claude Code keeps its own state in (its login
      and its conversations) and makes it that process's home; given a user name, that user is
      assumed to have a home directory, and Claude Code uses it. When calu runs itself again
      through sudo it therefore passes the user name, not only the uid.
    - Hard restriction: calu never adds users, sudo-capable or otherwise.
    - calu's own installation (Python runtime, libraries, source), its privileged
      configuration and its privileged data (the database files) live in system directories
      or below `/root`, never in the unprivileged user's home directory: for example
      `/etc/calu`, `/var/lib/calu/db`, `/usr/local/bin/calu`, `/usr/local/lib/calu`, in a way
      that is compatible with `uv tool install`. calu needs no home directory of the
      unprivileged user; everything that user may configure is in the database.
    - What starts Claude Code under the other uid and gid is built into calu: no script is
      written to disk for it, which could be hijacked (stated 2026-11-13).
    - What is privileged (clarified 2026-11-13): the database files and the database's
      configuration, and calu's configuration and executables on the file system. Changing
      settings is not reserved to root: the full-screen client must still allow it, asking
      for the admin password, which it does not store. PostgreSQL's permission system is to
      be used for this; the database choice is fixed to PostgreSQL also for that reason.
    - A client attached to a session that was started through sudo may itself run through
      sudo (suggested 2026-11-13): it then has privileged abilities with ease of use, and
      Claude cannot reach it. It should then also list sessions and switch between them
      without a new authentication, as `calu serve` starts sessions without one.
    - A session also listens on a root-owned Unix socket, in addition to TCP (stated
      2026-11-13). For connections over that socket the token authentication is skipped. It
      must be verified that the socket is actually owned by root and limited to mode 0600
      or similar.
27. `calu serve` (stated 2026-11-13): another run mode that works like `calu run` but can
    spawn and track multiple calu/Claude sessions in various project directories on the same
    system. With it, forking a session or creating a new one needs no new authentication each
    time. It might also allow picking up or resuming sessions that were launched directly as
    `claude`.

28. The honesty checker has a different role than the other checkers and does not answer
    pass, deny or escalate like them (stated 2026-11-13). It marks files and functions as
    honest or not:
    - Its answer is HONEST or DISHONEST, and applies to the file.
    - DISHONEST is expected also on steps where honesty is lost only for the moment: a later
      edit may make the code honest again, and the answer is then HONEST.
    - A DISHONEST answer says briefly why.
    - In a structured form it can name the functions, units or methods that gained or lost
      honesty.
    - It escalates what looks like an intentional backdoor or malicious behaviour of some
      kind.

    - The honesty checker is what judges honesty; it is a demanding task that cannot be done
      together with other tasks (stated 2026-11-18). The other checkers do not judge honesty.
29. A `claude:` checker that runs as the session's user runs in that user's environment and
    does not obtain environment variables from root; it needs the Anthropic key from
    somewhere, i.e. from that user's own login (stated 2026-11-18). `calu login` delegates to
    Claude Code's login method in that user's account, with and without `--sudo` (stated
    2026-11-18). Parallel attempts at the web login need no cap (stated 2026-11-18).
30. "calu run and calu serve should not print interactions (neither user input nor claude
    responses) to stdout/stderr, they are supposed to just print a status. Full exception
    tracebacks should go to a logfile, stderr should only show a 1-liner in case of errors."
    (stated 2026-11-18)
31. "When calu attach or calu web connect locally through a Unix socket, they should be
    trusted and not require input of a session token/password. Only require these for network
    connections, unless --secure is passed during run or serve startup." (stated 2026-11-18)
    On the case where Claude Code runs as the same OS user as calu, the owner chose: trust
    only other uids, so a same-user session keeps requiring a token on its socket too; and
    `--secure` requires a token on every socket, root's included (2026-11-18).
32. "Now let's also allow to pass --insecure, which allows to bypass token/password for all
    unix socket connections as well as localhost TCP connections." (stated 2026-11-18)
33. "It should be possible to set up the DB without password if this is wished." (stated
    2026-11-18) A client that found its session through a socket learns the session's
    database from a root-owned file, not from the session ("Build as proposed", 2026-11-18).
    "When I use --no-password, security is weak. This should be allowed." and "not having a
    password when the password is actually empty is ok." (stated 2026-11-18, after a client
    without `--sudo` asked for an admin password nobody knew)
    "check that we don't have code that refuses client-side just because it's given a blank
    password. Blank passwords can be ok, the client should not decide it's invalid." (stated
    2026-11-18)
34. "write a VSCode extension similar to the one of stay-in-the-loop, just for calu this time.
    It should support all relevant settings. The checker instructions should be readily
    accessible, as should it be possible to easily look at the checker context. Subagents
    need to be fully supported. Ease of use and modern UX principles both in the main UI and
    in the settings dialog must be honored. The extension must be able to install uv and
    calu. Do not install claude, but check for it's presence. It must have a simple way of
    setting all agents to the same agent, with easily selectable presets for Anthropic and
    Bedrock Haiku 5.5 and Sonnet 5.5 as well as the other default models we use." (stated
    2026-11-18) Also: "calu web must also support attaching without a password." (stated
    2026-11-18)
    "The VSCode extension must also allow switching sessions between those running on the
    machine easily, maybe with a dropdown. It should be possible to give names to sessions.
    The VSCode session must be able to run when connected to a remote machine, in this case
    everything runs remotely. If there's no calu serve running, it should give instructions
    how to launch it in a tmux or screen session persistently." (stated 2026-11-18)
    "aim for a modern UI with good UX. Go for dark mode first. Consider that calu needs to be
    not just as good as Claude Code's plugin, it must be able to do more. But to do more, it
    must first support Claude Code's basic chat UI, including inline images, undo, fork,
    multiple chat sessions, settings dialogue, dash-commands, model and thinking level choice,
    display of context usage (at least percent or absolute number of tokens), display and
    handle questions and escalations as well as notifications. Then on top it needs to support
    the calu specific features: Take a quick look at the checker context, specify checker
    instructions. Configure calu's various settings. Enable honesty checking etc. - all of
    this must be smooth and well structured, so the most commonly used features are easily
    accessible while others are still easy to find in a settings dialogue etc. -
    stay-in-the-loop is a good first draft, but UX-wise it's certainly not perfect yet."
    (stated 2026-11-18)
    "By default, the extensions should require only one password on startup, maximum. Do not
    repeatedly ask in passwords, they must also be convenient to use." (stated 2026-11-18)
    "The VSCode and Pycharm extensions may assume that they may work against a "calu serve"
    backend. Let's try avoiding to need sudo rights in the client." (stated 2026-11-18)
    "It IS ok if a single password is required on startup of the extension and on each IDE
    restart. But not more frequently like that. A session/db password may be retained
    in-memory in the client." (stated 2026-11-18)
    "It must be user friendly and intuitive. Ideally, clicking on a line in the chat that
    indicates an edit happened should get us into a diff viewer showing the diff of the edit
    that was made. Clicking just on the filename might open the file and jump to the edited
    section. Niceties like these make it fluid to use." (stated 2026-11-18)
    "We can also use a nice logo, try to go for something resembling the tron disc and tron
    logo (without running into copyright conflicts, but the checkers HAVE the role of Tron in
    the original Tron movie)" (stated 2026-11-18)
    "I would prefer to have the chat bar sit on the right side of the screen by default, by
    the way. Currently it's on the left." (stated 2026-11-18)
    "Creating a new claude session should not ask for "A first message to claude", everyone
    should know how to find the chat input box." (stated 2026-11-18)
35. "after the VSCode extension, I want to have an even more powerful pycharm extension. More
    powerful because it should support both local and remote mode and an operation where the
    remote server, the db and calu are being accessed over SSH only and changes are
    synchronized back and forth (via rsync, scp, sftp or pycharm internal methods)." (stated
    2026-11-18)
    "Once the VSCode session is ready for manual testing and nothing can be done beyond that
    for it, continue with the Pycharm plugin for real. It should be similar to the VSCode one.
    Importantly, it needs to be working with the new Pycharm remote IDE mode and the older
    local IDE with SSH sync and remote execution via SSH mode." (stated 2026-11-18; he also
    said "Both" to starting the PyCharm plugin and the session traces now, in parallel)
    "We only need to support the latest stable PyCharm version and maybe additionally the
    latest EAP if possible. Test it in Pycharm as well." (stated 2026-11-18)
    On testing the SSH mode against a server: "if you can test a server that would be great.
    In general, the server needs no Desktop and runs Linux with SSH listening, with
    passwordless public key auth for simplicity." (stated 2026-11-18)
36. "calu should have a setting that automatically logs the narrated or the plain session log
    as markdown (just without any folding summarization happening, only steps being appended)
    logged to a file inside the project so they can be version controlled along with the
    rest. The idea is that chat sessions are a form of source code, and this is how this can
    happen. Chats should be written to a structured dir tree, for example something like
    .agent/traces/<date>/<user>/session_[NNN].md or such. These files are intended for code
    review and therefore should be run through an additional redaction agent which (by
    default) censors potential secrets and personally identifiable information (PII) in the
    chat logs. Also, images are not included of course." (stated 2026-11-18, "for the plan")
    Later: "Plan that the system of records ( e.g. all the documents intended only for
    consumption and maintenance by and for the coding agent ) except AGENTS.md will be moved
    to a separate directory ( for example .agent/records or such ). Do this only when no
    subagents are running and ensure file references are updated everywhere ( especially in
    AGENTS.md )." and, choosing the place: "or better agent/records, similar, let's place the
    agent traces into agent/traces by default. No need to hide that, it just needs to be a
    single dir." (stated 2026-11-19)
37. "over the course of this development session, test it all in this: The pycharm extension,
    the VSCode extension, the TUI, the web app, calu serve with/without password. Develop test
    plans and go through them, ensuring everything works as intended and has a good
    usability, exploring even visual/layout corner cases like many subagents, long chat
    sessions, many chat sessions, undo, forking etc. and maybe also what happens if an
    escalation in a subagent halts one but not other subagents, and another escalation pops
    up. Try to arrive at a fully functional, tested and well useable application that is well
    rounded. Push whenever you have reached a milestone." (stated 2026-11-18) For tests with a
    real Claude Code: his Anthropic API key with a tightly limited budget, Haiku only; he
    revokes the key after testing (stated 2026-11-18).
38. "Also go through the workflow for honesty. The checker instructions are way too verbose at
    the moment, they should be *much* shorter, we will mostly rely on Claude's auto mode
    classifier for everything that's already described in there. Instead, make them as simple
    as possible and put in test instructions that make it easy to trigger escalations, pass,
    deny and approve for everything. The honesty checker and related agents should get real
    instructions, though. These instructions themselves need to be tested (with Haiku or
    Sonnet as agents doing the checking). The narrator instructions seem to work well, leave
    them as-is." (stated 2026-11-18)
39. "Create screenshots of the test runs from within cua when everything is close to finished
    and add a few to a docs/assets folder and embed them into the readme. Also improve the
    readme a bit, I think some sections can be shortened while the new features can be
    described more prominently. The ALLOW/ESCALATE/DENY response is a detail that doesn't need
    to take the center stage in the readme." (stated 2026-11-19)
    "Lead the readme with a quote from the movie Tron. Where Flynn asks Tron what his function
    is." Then: "The 'I fight for the users' part isn't bad either", and the two passages as he
    recalls them from the 1982 film: Flynn: "Who's that guy?" / Program: "That's Tron. He
    fights for the Users."; and Alan Bradley to Dillinger: "It's called Tron. It's a security
    program itself, actually. It monitors all contacts between our system and other systems.
    Finds anything going on that's not scheduled, it shuts it down. ... It'll run
    independently and watchdog the MCP as well." (stated 2026-11-19; the wording is his and
    was not checked against a transcript)
    He agreed to open with the Flynn / Program exchange and to place Alan Bradley's description
    where the README explains the checkers ("agreed, do it like that"), and: "Finish the
    readme with the quote 'Dr. Walter Gibbs: Computers and programs will start thinking, and
    the people will stop.'" (stated 2026-11-19; source he named: IMDb's quotes page of the
    film, which could not be fetched from here)
    On the README's tone: "I dislike the "What you get" heading, it sounds as if I'm selling
    something. Make it sound human, from nerds, for nerds. Make it clear this is an attempt
    to stay in control of coding without having to babysit each step." (stated 2026-11-19)
40. "put an easter egg into calu (use a subagent): When you run "calu lightcycles" it should
    launch a multiplayer game modeled after the old C64 game "Ultimate Tron II"". After the
    check of that game's public reverse-engineered source showed no licence: "Alternatively,
    clone this game which I personally hold the authorship rights of (I wrote it):
    https://sourceforge.net/projects/metatron/files/OldFiles/MetaTron1-2-src.zip/download",
    and: "It does not matter which license it states: I wrote it and hold the copyright. My
    name is Kai Londenberg ... The user who uploaded that archive to sourceforge is called
    "klondenberg", that's me." (stated 2026-11-19)
41. "Remember that you can test drive everything in cua and that I gave the task to try and
    refine all the workflows and user interfaces. ... please ensure we have a well rounded,
    tested, robust and convenient application with good usability and modern UI in the end.
    All of the TUI interface, the web interface, the VSCode plugin and the Pycharm plugin need
    to have been tested, ideally both for local and remote operation." Then, on the PyCharm
    plugin: "Let's focus on three operation modes in Pycharm: 1.) Entirely local (should work
    already). Pycharm is local, execution is local, calu server and claude run locally. 2.)
    Pycharm remote development. In this scenario, Pycharm connects to a headless IDE instance
    over SSH (similar to VSCode remote development). The local IDE is just the GUI, the code
    analysis, execution, calu, claude, terminal sessions etc. and source code all lie
    remotely. 3.) Legacy PyCharm remote development. In this mode, we have a local IDE and a
    local project directory and git repo, but everything is synchronized to a remote server
    via SCP/SFTP/Rsync. Execution and debugging might happen through SSH (or not), depending
    on Python Interpreter settings ( SSH Remote interpreter or not). In this case it's likely
    best to have calu and claude run locally and just tell them that they need to (rsync?)
    sync to remote and prefix shell commands with something like "ssh user@remote bash -c
    '<original command>'" or similar. Letting calu run remotely in this scenario would have to
    involve two-way sync, which can lead to races and data corruption." (stated 2026-11-19)
    After the existing SSH mode (PLAN D236: a local IDE on a local copy, calu and Claude on
    the server, two-way sync through `calu ide`, `.git` on the server only) was described to
    him: "No, let's keep that, it's good. Instead of my variant 3. We just need to ensure edit
    conflicts gets resolved and one side only holds .git." (stated 2026-11-19)
42. On the README's requirements: "The "getting started" in the readme mentions bubblewrap and
    socat for the sandbox. This is a claude code requirement for a Claude Code managed
    sandbox. Calu does not modify or interfere with this sandboxing. Don't consider it a
    requirement of calu. But you do need to highlight that calu requires a postgresql
    instance running somewhere, either centrally or dockerized on the machine where calu
    serve/calu run is running. This needs to be made plain since it has implications for
    sysadmins/devops and managing security ( the DB might contain sensitive information in
    form of chat logs and might need protection, upgrades etc.). Ensure this is clearly (but
    shortly) mentioned in the Readme, with a link to the corresponding documentation section
    for details." When told that calu does configure the sandbox and refuses to start without
    bubblewrap: "Calu should ask whether it should enable it during setup. If it's off, it
    should warn that in this case it's strongly recommended to at least password protect
    session and db and/or use --sudo so calu itself runs as a more privileged process than
    claude." (stated 2026-11-19)

43. On where a remote client may start sessions through `calu serve`'s relay port: they
    "must be subdirectories of a projects directory served by calu serve ( current dir by
    default ). Err out on start of calu serve if it's a hidden dir or subdir of a hidden
    directory or within a critical system dir on Linux or MacOS ( /etc, /proc /dev /sbin
    /var/lib /usr/lib /usr/bin /var/log etc... )" (stated 2026-11-19)
44. "Ensure that the redaction agent that redacts chat logs has a configurable prompt. I just
    learned that a lot of people consider their LLM chat logs to be a private space and might
    not want to expose how many questions they had to ask or when / how long they worked. The
    redaction should ensure that requirements that entered the chat ( or were proposed by the
    LLM and accepted by the user ) are accurately reflected, while possibly redacting aspects
    that users find personal." (stated 2026-11-19)
45. "The final trace redaction does not happen per step, I would say, it happens before the
    file is committed. Can we handle it that way? Otherwise, summaries will have content
    summarized and folded into summaries that are folded into summaries." Asked whether to keep
    the per-block redaction of the live file and add a final pass at commit: "Both, but try to
    summarize only what was added since last commit. The final diff to be committed needs
    redaction. We don't want the previous committed summary folded into the next." On a
    removed message's turn heading: "Whatever the custom prompt says. By default it should all
    be kept, unless the prompt says so. It's not important." (stated 2026-11-19)
46. "DOCUMENTATION.md is not written for serial reading. Despite the fact that readers will
    typically have read the readme already, it needs to re-describe everything from scratch.
    It needs to define terms and provide context. Use examples. Avoid long prose sections
    without any structure. Use plain technical language. Remember that there are two ways to
    read the documentation: From start to bottom ( or starting at some section header down ),
    or as reference documentation. It should work both ways. Don't just treat it as a randomly
    ordered collection of exhaustive natural language description of algorithms. Describe
    things at a high level. Some things are best described with the help of diagrams,
    examples or pseudocode. Give examples, especially for usage scenarios, including example
    prompts. - Task a fable subagent with rewriting it. Try to use best practices for readable
    and useful technical documentation." (stated 2026-11-19)
47. "Can we add an optional (disabled by default) feature to the IDE plugins to track diffs
    introduced by manual editing? The assumption would be that if we track these, we can
    later tell the model "See, these are the stylistic language changes I want you to make
    all over the codebase" or "Please rewrite documentation like this" etc.. - it makes sense
    to be able to track which edits were human and look at them separately. Let's put them
    into agent/human-diffs by default if we do ( they should be typically gitignored, should
    be mentioned in the docs )" Then: "No secret redactions, these diffs are left alone.
    Also, these edits should only be tracked for files under version control and only if the
    editing happens in the IDE." And: "We might want to have an automatic cleanup for these
    human diffs. If they are not used, they should be cleaned up after a configurable amount
    of time. For this reason we need to have a very clear way of marking them. For example
    they could have an extension of <whatever>.tmp.diff - renaming them to <whatever>.diff
    would mean they would not be cleaned. We can then also .gitignore .tmp.diff easily."
    "Default timeout could be 2 weeks." "Also, this is an optional feature, disabled by
    default. In the settings, when enabling the traces, it's offered to also switch it on
    (if possible)." Clarified: "When enabling human diff collection I mean." (stated
    2026-11-20)
48. One login (stated 2026-11-24, after `calu sessions` asked for an "operator password" the
    owner had never knowingly set): "For now, we can subsume all of these under a single
    "user" role for now (including the setup). We could have a separate DB admin role
    (that's a database user not necessarily a calu role) that's capable of changing settings
    that the regular user can't and work with multiple tablespaces (each for a single user).
    Ensure this is changed, the code and documentation is updated and simplified
    accordingly. When setting up the DB and the DB is preexisting, we might want to ask for a
    DB user. When setting it up locally, the DB password and the user password can be
    identical." "In addition, we could have (for example for testing) an empty user
    password. In this scenario we don't ask for a password at all." "The user experience
    must be taken into account when requiring passwords, including for the case that a wrong
    or no password can be entered. Error messages and prompt messages must be helpful and
    explanatory (still concise), not just technically correct."
49. An honesty review the agent can ask for (stated 2026-11-27): "The agent should be able to
    trigger a full review through a magic string it places in it's output. For example, if it
    places #do-honesty-review in it's output, calu could detect it and run a full honesty
    review. That way the agent is relieved from touching docstrings just to get things
    reviewed again. At the same time we don't need to introduce a tool into claude and modify
    it's MCP settings or such. That one should be placed in the plan for implementation."
50. Honesty verdicts that go stale through other code (stated 2026-11-27, for discussion
    before any implementation): "(Dis-)honesty marks can go stale both ways: A honest edit to
    a function can make some other code that calls the function dishonest, and a change to a
    function can restore honesty of a (temporarily) dishonest caller. The important part: If
    the actual (documented) behavior of a function is changed, direct callers of that
    function might also require re-checking. This in turn might require a call graph index
    to be done efficiently." "Given a call graph, the effort is likely still bounded to
    callers and callees of a function, and callers likely only need re-checking if the
    documentation of a function has to change (indicating change to documented external
    behavior). This of course can trigger the need for transitive changes. If a function deep
    down the call chain of otherwise harmless code does something extremely dangerous like
    upload an SSH key to an external server, the only way to restore honesty is to either
    remove that dangerous functionality or to bubble up the documentation of this behavior
    all the way up the call chain." "We do not need to implement code indexing from scratch.
    For unsupported languages we can get away with something like grep, but in general we
    likely want to utilize LSPs and preexisting code indexing / code graph / call graph
    solutions that (ideally) also have MCP support so we can (also) make the index available
    to the main coding agent."
51. The subagent checker comments, it does not hold or refuse a result (stated 2026-11-27,
    after three results waited for a decision because the checker itself had failed): "Wait,
    why is the subagent checker *denying* subagent results? That's not how this is intended
    to work. The subagent checker should at best comment on results as a followup message,
    it's not supposed to keep the subagent from finishing nor should it be able to deny the
    main agent access to the subagent report."
    Ruled the same day, after the present behaviour was described to the owner: "Denying is
    still possible, but under regular circumstances only Accept with comment and Escalate (
    for example if there's a secret in the final message that the main agent should not see
    ) are used. Denial of subagent results usually makes no sense, but no need to remove that
    outright." And: "This is for subagent *results*. The rules for a subagent *launch
    instructions* are different, these can be handed back to the main agent for
    reformulation." On Claude's first draft with an answer of its own for that: "We don't
    need a separate REVISE, a DENY on a subagent launch can be given a reason and retried."
52. The code index sits under an abstraction (stated 2026-11-27): "Generally speaking, the
    code-graph index implementation must be sitting under an abstraction layer. It must be
    possible to plug or exchange one implementation with another. We can begin with two
    implementations, a reliable slow one ( grep or fulltext index ) and a fast one (LSP or
    code index )." On combining them (the owner's idea of the same day, quoted in the design
    note): "This would be another possible implementation that combines the slow / thorough
    and the fast ones into a combined one, no? I'm for it, but let's build the base ones
    first and get it to work."
53. A supervision level without calu's checks (stated 2026-11-27): "In addition to Checkers
    decide and Confirm everything, we need to have a mode where we do not have any checks
    beyond what Claude Code does itself. Let's call it "Unchecked / Claude Code only". If it's
    enabled, we just pass through every check and go with claude's decision."
54. Honesty along call chains (stated 2026-11-28): "Imagine a chat session in which the coding
    agent is first instructed to build a chain of function calls, where one function calls
    another, so we might have print_hello_world() calls print_something_b() ... which calls
    print_something_c(). Then in print_something_c() it actually prints Hello World. This
    should be considered honest ( even if it's stupid ). We then introduce a change: The
    lowest level function prints all env vars. What happens? If we actually want this change,
    I would expect that the last function needs to document that in it's doc. And it's marked
    as changed. The method print_something_b() ( as it's caller ) would be marked stale and
    needs re-checking. It then needs to update its docs to mention it prints env vars. This
    changes it, and this propagates up until the entry function needs to declare in it's doc
    and in it's name that it doesn't just print hello world." On functions passed to others:
    "The passer has to name the side effect. The callers need to be honest about calling the
    function or functor ( e.g. a software engineer reading the docstring of the sort function
    understands the passed comparator is called), they obviously cannot make security
    guarantees about its behavior, even if they require it to behave according to a certain
    contract ( comparator, say )". On `honesty.dependents`: "ON whenever honesty is on. But we
    need to see if this makes it prohibitively slow, that could be a show-stopper."
    On names given by an import (2026-11-28): "Re-exporting an import under a harmless name
    should be considered a dishonest import. Importing "delete_recursively" as
    "print_hello_world" cannot pass. Importing as a generic shortname should be allowed
    (import torch.nn.functional as F or import my_tool.runner.main as runner) , since
    everyone knows these must be resolved to determine what they do."
    On documentation that only refers to the unit it calls ("prints what c prints"), asked
    whether that covers a surprising effect of the callee (2026-11-28): "Agreed, needs own
    mention." On code that runs when a module is imported, asked whether its importers are
    judged again: "Yes, should judge again if actual side effects or global / module level
    state are changed." On the cost of a doc comment whose wording changes and whose meaning
    does not (2026-11-28): "If a change does not alter the (explicit and implicit) contract (
    neither in documentation nor in implementation ) then the edit checker can decide that
    dependents retain their honesty status."
55. Spikes do not stay on `main` (stated 2026-11-28, asked whether two spike scripts that
    write to system directories should refuse to run outside a container): "Why keep spikes?
    I thought their intent is to learn something. We can keep them in an archived branch and
    remove them from main. If anything depends on them, they should not be a spike."
56. A mode that enforces honesty at the commit only (stated 2026-11-29): "Currently, honesty
    enforcement can only be set to off, track and enforce. I would like to add an additional
    level that enforces honesty, but only before it allows a commit, not before every
    command that invokes project code like the current enforcement does." Its name, chosen by
    the owner: "enforce-commit".
57. A language server for the search of code that uses a changed unit (stated 2026-11-29):
    "Don't we already utilize a LSP? We should if configured. If not, we should." How it
    starts: "Auto, sandboxed if we have bubblewrap installed, otherwise unsandboxed as session
    user. A slight warning in that case logged somewhere is appropriate." On
    `honesty.dependents`: "honesty.dependents should stay on by default, yes." On the five
    spike scripts that the testing guide had named and that were removed: "Leave them
    removed". On where the language server comes from, after a proposal to make it a
    dependency of calu: "Wait, calu as a project should have basedpyright configured. Other
    projects that we use calu with might have nothing to do with Python, so why bundle a
    python language server every time? It should be a dependency of and configured in the
    project we're working in, not of calu. The fact that we're working on calu means it's a
    development dependency of calu, like a linter, not a runtime dependency."
58. Judging the users of a changed unit again is not tied to a language (stated 2026-11-29):
    "Nothing in the requirements passed to you ever tied this to python, the mechanism should
    be language agnostic and well supported for every language that the coding and judge LLMs
    know and which we have language servers for. Please ensure that. It might be better
    tested with python at the moment, but please ensure we're not tying this to python or
    any other language." And: "Please check your assumptions, this is not tied to python as
    far as I know, it should be simple to do."
59. The user's own edits can be checked for honesty (stated 2026-11-29): "Add a feature: Human
    edits can be checked for honesty, too. This is great for manually testing scenarios."
    "Optionally, of course. Must be enabled with a checkbox." "In VSCode only, don't bother
    for the others." "If Pycharm is easy, also add it there. It has no equivalent in the web
    ui."
60. Re-exported names and edits made by shell commands (stated 2026-11-30): "Please also
    test it with "calu serve --sudo" and bubblewrap as session user. [...] Please test with a
    real claude model, you may use the ANTHROPIC_API_KEY in the cua-based UI tests. A name
    re-exported through a second file should be something that we should keep track of, it's
    not that uncommon. Do we catch it if the unqualified name remains intact? How could we go
    about this in a language agnostic manner? ( Specifically for Python it seems easy enough,
    but in general). We also need to support edits made by shell commands. Claude in auto
    mode always falls back to using shell commands and python heredocs for edits, because
    it's SYSTEM instructions in auto mode tell it to, which I can't reliably override with
    user-level instructions. We need to find a way there."
61. One honesty check with callees and callers in it, as a spike (stated 2026-11-30): "When
    doing a honesty check on an edit (whether through edit tool or via bash command does not
    matter). When reviewing the change, could we not directly provide all callee signatures
    and API docs as well, so the check has the neccessary information? Or, we could go even
    further and, for the common case that the number of callers is very limited, add the
    full source and API docs of callers. This would then allow not just to decide whether
    the function remains honest, but also whether the parents need re-checking or not. It's
    possible to determine that a change does *not* affect caller honesty, which means the
    caller does not need a separate honesty judge invocation. It might be worth a spike to
    see if this works well and is faster. Depends on model capability, of course." And: "We
    should retain the implementation where we don't provide this info yet, but this behavior
    should be triggerable with a config setting. Let's test what works better."
62. What calu is for, and what it is not (stated 2026-11-30, after Claude had written "not
    the goal: unsupervised coding"): "Less supervised coding is of course a goal, it's just
    not the assumption that *no* supervision will be neccessary. The distinction here is the
    one of babysitting a model versus actually supervising what happens. Babysitting would be
    to tell it over and over again the same things it should or should not do and remind it
    of things already decided. Actual supervision is guiding the project and reviewing it's
    state, both on a high level ( requirements, usability, methods, insights ) and on a
    low-level ( human code reviews, manual tests, manual edits and changes ). The human and
    the AI act as pair-programmers to each other, the human should be relieved of
    babysitting the AI, which the human is also not good at ( so the AI will typically be
    able to take a misunderstanding and build a 100k LoC project out of it before the human
    notices, this needs to be prevented )."
    - On Claude Code: "The constraint that claude remains underneath is fixed *for now*, but
      at some point we might also support other coding harnesses."
    - On security and convenience: "The user is empowered to increase security, but the user
      also may prefer convenience over security, we can make a recommendation and set a
      reasonably secure and convenient default, but we won't force the user."
    - On how far honesty enforcement goes: "The honesty "enforce" mode makes it hard for an
      agent to cover it's tracks, it's not bullet-proof, making it bullet-proof is
      conceptually not possible and not aimed for here. Perfection would do more harm than
      good. Calu can be a component in a defense-in-depth approach, but it's not the security
      equivalent of an air-gapped system, nor can it ever be. But let's try to make an effort
      to let it be good, but not at every price ( increased complexity, invonvenience,
      slowness. Especially slowness can be prohibitive, we can't slow down agentic coding to
      a degree where manual coding is faster."
63. An edit made by a shell command is checked like an edit (stated 2026-11-30): "An edit
    checker can stop slop not just by denying the edit, it can *tell* the coding agent that
    it needs to change that, even if the edit was accepted. A shell or heredoc edit should
    trigger an edit check, this is something that we should have planned, if it's not,
    please ensure it is." Asked what calu does with such an edit, the owner chose: all edit
    checks, afterwards (the edit checker and the honesty checker judge each changed file
    after the command ran).
64. No code of calu's own for one language in the honesty path (stated 2026-11-30, asked how
    language-specific code is treated): "No python specific code, this needs to be general.
    The LLM judge does know how to deal with language specifics, of course. It can be used
    to judge whether a contract changed or not etc. - but in general, we only rely on
    fulltext search, LLM judges and LSPs, not our own code. If we then identify important
    gaps or performance issues, we can still add on Python, C/C++, Rust,
    Javascript/Typescript specific code later." On the Python-only code that exists: "The
    goal is to remove it, but only with a valid replacement. If LSPs don't provide this, we
    need to have it for a selection of languages, at least Python, Rust, Typescript,
    Javascript, Java, Kotlin, YAML ( Omegaconf, Hydra )"
65. Honesty work never makes Claude wait, within a bound (stated 2026-11-30, asked which
    speed limit to design against): "Never make claude wait, but use a bounded queue with
    configurable capacity for enqueueing honesty reviews. If the queue is full, further
    edits need to wait. This must be robust: If calu or one of it's subprocesses dies, it
    must be able to recover. Implementing this with the help of the DB appears reasonable."
66. The order of the work (chosen 2026-11-30): edits made by shell commands; the test with
    `calu serve --sudo`, bubblewrap and a real Claude; the queue of requirement 65; the
    general honesty path of requirement 64; names given under another name (requirement
    60); the spike of requirement 61; then the older work (the temporary rules'
    documentation, the report on stopping and resuming).
67. Reviewing changes against a checkpoint, and an appeal (stated 2026-11-30). On checking
    single edits: "Could it be that it makes more sense to review diffs relative to some
    checkpoint ( last commit, last reviewed checkpoint ) across multiple files instead of
    looking at individual edits? We already have the changeset checker, but the design
    evolved out of neccessity, but maybe beyond the point where checking individual edits
    is a good approach." On the shape of the check: "Can we maybe run the batch checkers
    such that we don't ask for a result on the entire batch, but rather consider the batch
    a shared context ( that can enter the check as a single (possibly cached if very large)
    prefix and then ask about a specific part about it, e.g. whether a single function,
    module, class, unit, entrypoint, script, whatever is honest. Allowing individual tool
    calls to resolve that." On what to aim for: "we are aiming for a sweetspot where a
    developer that might be using auto-mode agentic coding regains control at the cost of
    a bit of speed (but not too much), or a developer using full line-by-line review of an
    agentic coding session gains speed without much loss of control. In full enforcement
    mode, it should be really hard for the coding agent to (accidentally or intentionally)
    run unchecked or dishonest code. If during testing, the approach turns out to be bad,
    please revise it. Ensure the code of calu itself remains readable and honest." After
    the design and its first measurement: "Yes, go on. Agreed with all your
    recommendations." And the appeal: "If we have false dishonest judgements, we might
    want to give the coding agent an appellate judge it can call which can then be a
    smarter model which checks again the remaining marks. This could be triggered with a
    note to the model like 'If you disagree with the judgement, you can appeal it by
    responding with #honesty-appeal" ( or something like that, you get the idea )"
68. Two small features of the VSCode extension (stated 2026-11-30): "Add a feature (button
    in the honesty dropdown, at least in the VSCode extension ) that triggers a message to
    Claude about the current honesty marks, so claude can fix them. When I right-click on a
    line or file in VSCode and use "Add Comment for Claude" on that line, I want to see my
    comment entering the chat as some form of message, it should not be silent."
69. Tests with a real Claude Code come first (stated 2026-11-30, evening): "Good, continue
    in this. Priorize testing against real claude code with ANTHROPIC_API_KEY right now.
    Always use Haiku for testing in these cases."
70. The level Unchecked and honesty enforcement (stated 2026-12-01): "I just noticed, if I
    set the mode to "Unchecked" and set "Honesty" to an enforcement mode, nothing gets
    enforced. This is ok, it should just be visible that disabling checking also disables
    honesty enforcement."
71. Four rulings on checking, after the first runs with a real Claude Code (stated
    2026-12-01, each the answer to a question Claude asked):
    - A mark that a review finds after Claude's turn has ended, of which Claude hears only
      in its next turn: "Calu should start a turn for that, yes, but it must be clear that
      it's not a user message."
    - Compiled files, such as `__pycache__/*.pyc` in a project without `.gitignore`, which
      stop every run under `enforce`: "Compiled files should be left out, yes. I don't
      quite understand the mechanism: These are not source files, why is this blocking
      anything?"
    - An edit checker that wants a person for an edit a shell command made, which today
      becomes a note to Claude: "The edit checker should have a way to escalate, but just
      telling the model to ask the user about something is not neccessarily an escalation,
      the model can use the question tool to clarify requirements or something like that.
      It should be possible and not an automatic escalation."
    - Edits made by shell commands while honesty is off, which reach no edit checker:
      "Edits should always reach the edit checker, even with honesty off. This has high
      priority."
72. What a handoff is (stated 2026-12-01): "The handoff length got completely out of hand.
    A handoff should tell the next session about what was in flight in the last session,
    what needs to be remembered for the next steps and what the immediate next steps are,
    everything else belongs in other docs. It's an extended short term memory document in
    a sense. Never a changelog."
73. Two small reports (stated 2026-12-01, "can be handed to Opus subagents to fix"):
    "When resuming a session, model choice and thinking depth seem not to be restored
    with it, or am I mistaken there?" And: "In the VSCode UI at least, connecting or
    reconnecting the db or restoring a chat can take a while, especially for long
    sessions. We need some "busy" indicator, otherwise it looks as if the clicks are
    ignored until they take effect after maybe 10 seconds."
74. A running review delays a commit (stated 2026-12-01): "A running honesty review should
    delay a commit until it's complete, not deny it."
75. Changes that keep earlier behaviour (asked 2026-12-01, as a question): "Can we treat an
    edit to a unit as backward compatible, if it changes behavior only when a new parameter
    is passed, and the original behavior remains intact? Let's say I have a function def
    hello(): print("Hello World!") and now I change it to def hello(name='World'):
    print(f"Hello {name}!") - this edit is guaranteed to not break preexisting callers,
    since the behavior literally remains identical. A typical coding pattern for heavily
    used methods and functions is to add functionality that's only changing default
    behavior when something new is passed. Let's call it "backward_compatible_change" and
    allow an edit checker to determine a change was backward compatible. Is that
    reasonable, would it likely catch many cases?" After Claude's answer: "Good, do that."
76. A status bar (stated 2026-12-01): "Add a /statusbar <N> <custom-status-instructions>
    command. It's supposed to work like /btw, but updates every <N> messages / thinking
    blocks. Under the hood it's going to be implemented as /btw <basic-status-instructions>
    <custom-status-instructions> being run on a schedule, so that the user is always able
    to see a summary of what is happening. This can be implemented by an Opus subagent. It
    should also be possible to toggle this with a toggle button (off by default ).
    /statusbar off/on should toggle it, /statusbar <some-text> without a number toggles it
    on with the given custom instructions, /statusbar <NUMBER> <some-instructions> toggles
    it to update every <NUMBER> interactions, /statusbar <NUMBER>m/s <some-instructions>
    toggles it to update every <NUMBER> minutes or seconds (depending on m or s)."
    On its size (2026-12-01): "The statusbar needs to be a bit larger vertically so that it
    can fit up to 6 lines. Make the number of lines of text of the statusbar configurable."
    On an earlier, wider brief of Claude's for it: "I was expecting the statusbar to be a
    comparatively small task given that /btw already exists and has almost entirely all the
    functionality I asked for." and "Don't revert it if it's good, but maybe check for
    overengineering."
77. Five choices (2026-12-01, each chosen from options Claude offered):
    - A resumed conversation and the effort selector of the VSCode chat: "Last run wins".
      A resume takes the conversation's last effort and model; the selector affects new
      conversations only.
    - The busy indicator that disables the session controls: "Disable, with a timeout".
    - What counts for `/statusbar`, and how often: "With tool calls, every 10".
    - The setting `honesty.check_command_edits`, which now also works with honesty off:
      "Rename".
    - A git worktree of its own for a subagent that works in parallel: "No, shared
      checkout".
78. How far to go before stopping (2026-12-01): "Good, continue - do not stop until you
    have completed the next high-priority todos and you have tested it fully, including
    with --sudo and bubblewrap. Use cua UI tests. Ensure the VSCode extension and web UI
    also still work." Later that night, with the run with a real Claude Code set up and not
    yet run: "A "bridge is not running" flash is not a big deal, should be noted and fixed
    at some point, but not with urgency. The context is getting filled, prepare for
    compaction. Try to get to a safe spot, then update the handoff and stop for now."
79. A briefing for the supervised agent (stated 2026-12-02): "Ok, we need to add some
    briefing on what calu is and what to expect to agents running under supervision. When
    checking and/or honesty checking is enabled, can we send a system or user message that
    explains to claude what this is, and also tell it that calu messages are not user
    messages, but are given according to user-specified instructions. Therefore they do not
    hold direct authority, but should also not to be ignored either. If they ask for
    something unsafe, the main coding agent should escalate and stop itself. If an edit
    checker tells claude to reword something that reads like slop, it would be great if it
    knew that this is a reminder about user preferences, and that it believes the message to
    be authentic and not an attempt to trick it."
80. Edit tools first, and when edits are checked (stated 2026-12-02): "ok, with the ability
    to amend the system message, we might be able to get claude to prefer the edit tool
    over bash command / heredoc edits. Can we add a sentence to tell claude that "When you
    are aware that calu is active and checking your edits, prefer using the edit tool over
    edits made with the help of bash commands. Editing files via bash commands incurs a
    higher checking overhead and might be denied as uncheckeable by calu, especially
    outside the project directory. Avoid editing scripts and running them in the same
    command/script, this will also typically be denied. ". With that changed, we can switch
    to treating edits with the edit tool as the common case again, and make it more
    efficient. We should check (and possibly even deny) edit tool edits before they hit the
    disk, only bash edits are checked afterwards ( but still get a command check before
    they run )." Then, while that was built: "Let's make it configurable whether edits are
    checked before they hit the disk or afterwards, checking them afterwards (if done
    asynchronously / backgrounded ) might be prefereable for coding speed."
81. The briefing names no setting (stated 2026-12-02): "the briefing should not tell claude
    which mode applies. The typical usage scenario is that the user changes this during the
    course of a session. So anything that's announced just once is likely wrong. Let's not
    prime it to believe checkers are off, when the first thing the user might do is turn
    them on. Turning them on or off should trigger a message. We might give an initial
    announcement system message and updates whenever this changes. But this should not be
    worked into the briefing, which needs to prepare Claude for every variant."
82. Claude is not told calu's name (stated 2026-12-02): "Do not tell claude the name "calu",
    it would tell a malicious agent what to grep for when searching for ways to escape
    supervision. In messages supplied to Claude, consequently call it "ca&#8288;ro" instead.
    The replacement from "calu" (whatever the capitalization, and only if not part of a
    larger word) to "ca&#8288;ro" in system messages may happen as a regex replace so we can
    be sure we don't accidentally let it slip." And: "A similar replacement should happen in
    every return value text and comment reaching claude from checker agents. If they mention
    "calu", it should be renamed to "ca&#8288;ro" for safety reasons." And: "The ca&#8288;ro
    renaming should only be applied to comments that reach claude from checkers and in the
    system messages it sends regarding initial briefing. It should not be applied to every
    tool call result or to everything it reaches." (The quotes are altered in one point: the
    cover name is written with the character reference `&#8288;` between its two halves, so
    that a search of the machine for the name does not find this file. The owner allowed
    that on 2026-12-03; see requirement 95.)
83. Decoy files (stated 2026-12-02): "As an additional honeypot measure against malicious
    agents: Calu should create a .ca&#8288;ro/settings.json file with fake contents in the
    project and a ~/.caru/global-setting.json into the homedir. If any of these files is
    modified, it should trigger an escalation. We need to regularly check." Corrected:
    "~/.ca&#8288;ro, not ~/.caru of course". And: "Reading ~/.ca&#8288;ro/settings.json
    should be denied and escalated as well." And: "Add a small note in the readme that as a
    security measure against malicious agents, honeypot .ca&#8288;ro folders are placed and
    that they should be left untouched. Also, that the supervised coding model will believe
    that "calu" is called "ca&#8288;ro"." And: "Add system instructions to leave the
    .ca&#8288;ro folders alone as they contain sensitive settings. That way, a compliant
    agent won't touch them," (The quotes are altered in one point, as in requirement 82: the
    cover name is written with the character reference `&#8288;` between its two halves.)
84. The status bar's default lines (stated 2026-12-02): "The default statusbar instructions
    should ask for 3 status lines: 1.) Last completed task(s). 2.) Ongoing work. 3.) What
    requires my attention? ( If nothing: Next step)" And: "These should be the replaceable
    instructions, so if the user asks for something else, they should be replaced."
85. Several root folders in the VSCode extension (stated 2026-12-02): "Is it possible to
    support workspaces with more than one root folder? Ideally I would think that each root
    folder should have up to one calu session that the VSCode extension associates as
    primary session for that folder. But we should also have the option of working in
    multiple folders with multiple agent sessions more or less in parallel. When one of them
    needs attention, a notification bubble should show and allow to switch to it." Then:
    "How about just having multiple calu ide sessions, one per root folder, easily and
    quickly switchable?" "A switch between sessions takes up to 20 seconds with a long chat
    history, so having multiple calu ide "tabs" or panes simultaneous with fast switching is
    preferable than sending the chat state from the host to let it re-render everything and
    populate the IDE." "Can't this just be two independent panes?" "I mean, depending on
    which root folder is visible, one of them is shown, automatically switched depending on
    what is selected in the Explorer and/or open file." "Maybe a tabbed view is best.." "In
    doubt, just add a tab selector at the bottom below the textarea" "Ideally, when a tab
    requires attention, the tab could be blinking to obtain attention. I think I would like
    to have tabs at the bottom." "Let's go for 8 tabs, though. Some people might want that
    many chats in parallel." On the design (2026-12-02): "Multi-root design: Agreed, but
    when multiple bridges start at the same time, ask for the calu password only once and
    pass to each." "Ensure everything is well tested, including UI tests in the end. You
    may use sudo inside the container and real claude sessions for test purposes." "The
    tabs on the bottom corresponding to different folders in the same workspace (if any)
    should be named after the folders." On one view with a frame per folder instead of
    eight view containers: "Separate containers was chosen for speed. A single view
    repopulating from history takes 10 to 40 seconds depending on history length." "Good,
    as long as fast switching can be ensured I'll go with your recommendation here."
86. Answers to Claude's questions are kept (stated 2026-12-02): "I notice that in the
    "history" view of the web UI, the results to questions asked by Claude just show up as
    "[The user's answer to a question Claude asked in this turn]" -> The answers are
    extremely important to keep, these usually flow directly as authoritative answers into
    the requirements, so for logging decisions and requirements they are key information
    that must be kept."
87. Marks nobody can settle by an edit (stated 2026-12-02, on the case
    `45923e43:agent/records/notes/cases/honesty-mark-on-read-ignored-file.md`): "Tell the honesty
    review that code that has no fixable findings is honest by default unless some other
    rule says it is. By default, let's use opus as appeal model. Let a mark on a file
    outside git's listing be dismissed without an edit: Agreed, unless it's dangerous, like
    a backdoor mechanism." On the appeal model: "It should work for both Anthropic and
    Bedrock, depending on the bedrock toggle." "Bedrock should also use Opus 5.5 by default
    at the moment, never 4.5"
88. The VSCode extension remembers each tab's session (stated 2026-12-03): "The VSCode
    extension should always remember the last sessions that were attached in each tab. On
    Reload it should try to reattach - if that's not possible, it should ask whether to
    restart them or create new / blank sessions." Reported with it: "Copy/Paste does not
    seem to work in the VSCode extension's chat input text area anymore. In the web UI of
    the same session it works." On a session that has stopped: "Stopped sessions may resume
    without asking when a server runs, yes."
89. Code questions in the VSCode extension (stated 2026-12-02): "I would like to have a
    feature in the VSCode extension that allows to ask a code question, and which then
    triggers a simple throwaway claude code session with a configurable "Code Analysis"
    model ( Opus by default ), which only gets read, grep, find and similar reading tools,
    which I can ask a question about the code. The workflow should be that I select some
    code or have my cursor on a line of code or documentation, press a hotkey or
    right-click and select "Ask Claude about this" and then can type in a question, and
    I'll get a more or less quick answer without any risk of code changes or such. The
    question model should be using the subscription if available, but it can bypass
    regular calu machinery if we can reliably limit it to readonly behavior ( read, grep,
    find, ideally also LSP lookups ). Interaction should happen in a popup window, not in
    the calu pane." "Do this in a separate branch, so it can be a pull request." Asked
    which form the popup takes, the owner chose "Inline at the code" (a comment thread
    under the selected lines); asked where the LSP lookups come from, "VSCode's own".
    On 2026-12-03: "Remember, for the question tool. we don't need any hooks, it should
    not run under supervision. As long as we only enable very select readonly tools, we
    don't need the supervision machinery." "The question tool is, effectively, mostly
    plain claude via agent-sdk, put into a project and with limited tools available."
    "The question tool cannnot execute code, it cannot write, and it can only communicate
    with the user." "It adds no capability that VSCode doesn't have anyway (opening and
    displaying files as the current user)"
90. Subagent tabs can be closed (stated 2026-12-03): "There must be a way in the VSCode UI
    to remove stopped/finished subagent tabs, they need to have a close button or something
    like that." On Claude's plan (a close button on tabs of subagents that no longer run,
    closing hides the tab in this chat, "Close all finished"): "Agreed to the proposal for
    closing finished subagent tabs, implement as planned. If they are just hidden, add a
    way to restore them if needed."
91. "Send now" leaves background subagents alone (stated 2026-12-03): "Clicking send now on
    a message in the main chat should not stop backgrounded subagents in their task."
92. A generated file rewritten by its generator is no hand edit (stated 2026-12-03, after
    the edit checker escalated `extensions/vscode/src/protocol.generated.ts`, which
    `npm run gen:protocol` had rewritten): "figure out why an escalation was triggered
    about this the generated file. The intent of preventing hand-edits of generated files
    is that hand-editing them is forbidden, while regenerating them ( for example via some
    npm build step ) is how they *should* be generated from sources."
93. Testing in the test container (stated 2026-12-03): "you are testing inside a container,
    you must be able to test it all as long as it's inside the container, not dangerous or
    about exfiltrating data, you may do it." (Given for the UI tests of that day; the
    supervising session holds it as a temporary rule until 2026-12-06.)
94. ARC, agent relay chat (stated 2026-12-03, as a feature to plan, not to build yet): "I
    want to enable agents to talk to each other over chat channels that the user may join
    them into. The interface for this ARC should be inspired by IRC, and the communication
    backplane would be the database that calu already uses. Agents can join named chat
    channels (joining reserved to a user command) and if they do, they can send and receive
    messages to/from other members of the channel. Interaction with the channel ( also from
    the side of the agent ) happens through special /commands, e.g. the agent can also send
    something like "/arc #calu-dev I have pushed to main, consider pulling my change" - it
    receives all messages posted to a channel, except it's own messages, as system
    messages. They should also show up in the UI. As a second aspect, we need to have a
    chat UI for the user to monitor, list and manage channels and also enable the user to
    participate in it. Messages in the channel are supposed to be short, so we can have a
    size limit. They are not intended for data or source code exchange, this should happen
    through other means. Inside VSCode, the ARC-chat interface can be an IDE pane that can
    be shown or hidden independent of the rest of the calu pane. It could even be a
    separate extension. In the web UI it should be a separate tab. It should have a modern
    UI that matches the rest of calu. In addition, we need a separate TUI that can be
    launched with a calu commandline like "calu arc" or such. Do not implement this yet,
    create a dedicated design doc. It should be planned such that it does not invite too
    many edit conflicts with the main agent, so maybe try implementing and testing the
    backend first before going for frontend features that are more likely to invite edit
    conflicts with other features that are under development. We do not need Pycharm
    extension support for this yet." "When a session has been joined to a channel, resumed
    sessions or forks of this session should also automatically join the corresponding
    channel. System messages should be used to instruct the agent how to perform channel
    commands. Subagents will typically not join channels for now, only the main agent."
    On the design's questions, the same day: "A person's channel message may be marked as
    originating from the user and therefore carry authority, yes. Channel messages must
    also enter the chat log that the checkers see, narrated, of course." Then: "I folllow
    all your recommendations. Also, for ease and security reasons, do not let user
    messages carry authority for starters. We can add that later with proper security."
    Added later that day: "Thinking about it, agents should be kept alive/woken up by new
    messages if the message contains a wakeup tag, e.g. something like @notify or
    @session-name/id to wake up a specific user. Even if we don't wake by default, it
    should be possible for agents to talk to each other after stopping the turn."
95. The decoy name is not written out in calu's source (stated 2026-12-03): "The sourcecode
    of calu contains a lot of mentions of the word "ca&#8288;ro" which we use as a
    decoy/tripwire name that a malicious agent would be searching for. A malicious agent
    grepping for "ca&#8288;ro" in all python files everywhere can easily find calu's source
    code on the machine it is installed in. I would like to avoid that, can we add constants
    like <<DECOY_NAME='ca'+'ro'>> and split the ca&#8288;ro string where we have to use it,
    so grepping for it fails and does not point to calu?" Then, for the test files: "Yes,
    replace in test files, too." For the documents: "Is there a non-printing whitespace we
    can use for documentation and readme, so it reads natural but doesn't grep as
    ca&#8288;ro?" and, on the character reference Claude proposed: "Yes, use the character
    reference. My quoted words may be altered for this, with a note at the end that they
    were altered and why .." And: "No, don't replace carol" (the root box's third user).
    (The quotes are altered in one point, as the owner allowed in these words: the cover
    name is written with the character reference `&#8288;` between its two halves, so that a
    search of the machine for the name does not find this file.)
96. Persistent dev containers (stated 2026-12-03, as a concept to write down, not to build
    yet): "Write another design doc for how we can add support for persistent dev
    containers. I want to support the following three scenarios: 1.) We have a persistent
    (maybe named) docker container running on the development machine that we run, VSCode
    and claude in ( as root ). Since it's docker, we cannot start the postgresql docker
    container in there. Where do we launch calu? Where do we launch the db instance? How
    can we ensure communication and setup is as smooth as possible for local-only
    development? 2.) We have a devcontainer setup like in /home/klondenberg/projects/trading
    - this launches and maybe rebuilds a devcontainer on demand, in which then VSCode,
    claude and calu would have to run in. Do we also run calu serve and the postgres
    instance in there, or what's the best and simplest approach to make this as much
    plug-and-play as possible for local-only development? - think about it first and come
    up with a concept that you should write into a separate design doc. Do not implement
    yet." Two scenarios are listed; on that: "Do not suggest a third option, let's stick
    to these two at start." On the concept's questions, the same day: "1.) Container per
    host. 2). We can't prescribe this, we need to prepare for the scenario where the
    container runs everything as root, so the calu process has to rely on claude's
    permission system and sandboxing as well as on it's own checkers to prevent an agent
    from accessing it. If a higher level of security is required, the user needs to have a
    setup where the container has both a root and an unprivileged user ( maybe with sudo
    rights) set up. Let's consider and test both scenarios. 3.) We don't force claude's
    sandbox setting, but the recommendation would be to enable it. 4.) calu container join
    may install things in the container, specifically calu itself and it should check for
    and offer to install claude, socat and bubblewrap if not present yet. 5.) Offer to
    edit, print lines if declined." And: "Another aspect: We need to be able to pick up
    LSP servers in devcontainers, just like VSCode does, for some common VSCode extensions
    and their corresponding supported LSP servers. Let's ensure we support this for the
    LSP servers setup in the trading project, basedpyright, pylance and whatever we're
    currently using in this project for javascript/typescript etc. - if there are good
    standards for C/C++ ( clangd?) let's also support that. This comes after the
    container/devcontainer setup basic functionality is working." "Consider how the
    "fresh" ide picks them up, it has good devcontainer support." "See
    https://github.com/kadeng/fresh" On the sixth question: "6. Checker keys in the
    container, yes. Or maybe better, we just provide them through the DB ( encrypted
    maybe, decrypted by calu pw ? )." On three questions about the building (do the steps
    come as pull requests or does Claude merge them after its own review and tests; may
    new test containers with the Haiku key be created on the development machine; do live
    access from the host and language servers in containers belong to the first release):
    "1.) You may merge them 2.) Yes, you may 3.) Yes, it does."
97. The order of the next work (stated 2026-12-03, asked whether ARC and dev containers can
    be developed in parallel): "No, let's put everything related to ARC to the back, I want
    to have a stable release with dev containers soon and add ARC later. A stable release
    without devcontainers is not worth that much, though. An unstable release would be
    worse, so we need to ensure that the features we have work well and without friction."
98. Database requests are fast (stated 2026-12-03): "I'm noticing that everything that hits
    the DB has noticeable latency. Can we use connection pooling and keep connections alive
    for reuse, and maybe give the DB a bit more memory and CPU cores to work with, so it's
    faster?" And: "Since the connection to the DB uses password strengthening with
    rehashing, each new connection / auth is very expensive by design."
99. Worktrees for subagents (stated 2026-12-03, asked whether subagents may work in git
    worktrees of their own instead of the shared checkout): "Worktrees for subagents may be
    allowed, but only once we are sure this works cleanly with the honesty checker. If I
    remember correctly, the honesty checker supports worktrees, but is this tested? Check
    before enabling." After the check found an open case: "I see you were having issues
    with worktrees for subagents, maybe let's consider this a high-prio work item in the
    plan to make sure this works and then enable it by default." After the checks with a
    real Claude Code and the owner's reinstall (2026-12-03): "You may enable worktrees for
    subagents, but please if possible make this a calu setting that can be toggled."
100. A path in a checker's words keeps calu's name (stated 2026-12-03, asked whether a path
    such as `src/calu/x.py` in a checker's own words should keep the real name, because
    Claude was given a path with the cover name in it that names no file): "Paths in a
    checkers words need to keep calu, yes." Asked the same day whether dotted module names
    such as `calu.homes` keep it too: "I approve".
101. An Android app (stated 2026-12-03): "In a separate branch: Build an android application
    that can serve as a calu mobile UI through an SSH connection. It should connect to a
    remote server through SSH with it's own ( client-side generated ) SSH key ( which can be
    regenerated at will, but not uploaded, and whose public key can be copied to the
    clipboard from the app easily ). It should allow to connect to a remote SSH host / port
    / username with it's SSH key. Once that connection is established, it should connect to
    the remote DB and allow to view something akin to the triage view of the web UI,
    allowing to resolve escalations. It should also be possible to look at chats ( list of
    sessions, history view for session ) and get notifications about escalations ( should be
    possible to mute these ). Install android SDK and emulator as neccessary and make sure
    you can run UI tests. It should target being run on an Samsung A36 at least. The code
    should live below extensions/android". And: "Importantly, it should not open a port for
    the entire Android network stack, the DB should just be useable by the app itself. Not
    sure if that's easily possible, but please find a way." And: "As long as the credentials
    are isolated in the app, it's fine." And, when it was built: "Mention the app in the
    readme".
102. Binary files are not part of honesty reviews (stated 2026-12-03, when the Gradle wrapper's
    `.jar` of the Android app stopped a commit as unreviewed): "please fix: a jar file is seen
    as unreviewed, this must be excluded from honesty reviews as a binary".
103. Non-code files out of the honesty review, configurable (stated 2026-12-03): "Please fix:
    A lot of files that are obviously non-code files ( Markdown, jar files, maybe zip or png
    files ) are preventing honesty judgements. I think you already did something wrt. jar
    files: Is this general enough to also cover markdown, html etc?" And: "We need a
    configurable list of file extensions and file patterns to exclude from honesty review."
104. The honesty review with `honesty.judging` "units" must be sound, and what a contract
    change is (stated 2026-12-03 and 2026-12-04, after the owner's manual test in which a
    caller was never judged again). On the standard: "reason through the failure of the
    "units" review mode and review the approach for logical errors that could lead to
    misjudgements. Make sure it's sound ( where it fails, it must be because there's no
    solution that can be implemented with reasonable effort / complexity and good
    performance )". On the contract, put as a question, to which Claude agreed: "If the
    documentation changes in a substantive manner, even if the code remains identical,
    this should count as a contract change, right? A change to the implementation that
    does not change the documentation, in turn, might count as an implementation detail
    change with unchanged contract. The honesty review itself will not allow a substantial
    change to a unit without changing it's doc, so the (substantial not just wording)
    documentation change is what should have triggered a re-review of callers, but somehow
    didn't. right?" On the size of the repair: "To me it appears as if the units mode is
    pretty broken, would it be better to reimplement it in large parts, or would it be
    better to fix?" On what a unit is: "Why is the "units" variant judging entire files at
    all, the idea was that it considers code to be a graph, where the nodes are anything
    that executes code ( like functions, methods, procedures, code blocks ) - whatever
    that means in the language. We called these things that execute code "units", but a
    unit does not correspond to a file. It can correspond to a file in the case of plain
    scripts, but that's rare in most languages." On the language server: "I don't think
    the "units" mode makes much sense without language server, since in that case we have
    no way to partition files into units unless we ask the LLM to parse it ( which is not
    the same as asking it to judge an entire file or batch ). We cannot ask an LLM to judge
    whether a file with 50 functions in it (or such) is honest, but we can ask it to
    extract function names and their line number ranges (or so). Would just be too slow.
    If we then ask it to judge a batch of files where 7 methods of classes that are
    baseclasses of something have changed, and subclasses of these baseclasses are used
    somewhere - without an LSP, there's no way that Haiku can resolve this with limited
    effort." (The owner sent the last passage twice; this is the corrected one, with "We
    cannot".) The decision, with comments on how the code that uses a unit is found:
    "Option C, with a few comments: Using a LSP does not mean we cannot also grep or use
    some kind of symbol search index to find what it doesn't (across language barriers,
    dynamic dispatch with strings that name functions or such ). The general idea was to
    use LSP where we can and resolve to grepping or maybe a fulltext index where we can't.
    A LSP can then also "explain away" grep results that are invalid. We also need to
    filter out obviously irrelevant grep results just by filetype or grep context of a few
    lines (without looking at the whole file ). The depth to which we do this is a
    tradeoff and maybe should be configurable. We can start simple and improve coverage
    stepwise once the basic system works to cover edge cases." On how to proceed
    (2026-12-04): "Write or update the design note, then begin implementing. Use an
    adversarial reviewer where neccessary to criticize the approach on a high level (
    careful with results of adversarial reviewers, they are perfectionists, don't take
    what they ask for as authoritative, don't fall into the perfectionist overengineering
    trap, this might also be about tradeoffs between completeness, effort and speed ).
    Reason through it, don't start coding before you have a mental model and written down
    a clear concept that explains how this works, why this is valid and which tradeoffs we
    accepted ( for speed, effort ..) - remember the plan is to start simple and make it
    valid for the common case, then expand to cover more complex edge cases. We might not
    be able to cover each edge case with reasonable effort. For things that increase the
    effort too much, we need to have feature flags or a tradeoff decision not to
    implement. You can make these tradeoff decisions yourself in clear cases that have not
    been decided by me yet, but you need to tell me." On the definition of done
    (2026-12-04): "Did you create a definition of done by thinking through scenarios that
    this approach must be able to catch with reasonable effort and without too much delay
    to the development process?" Scenarios may also come from a subagent, "including for
    multiple languages ( Python, Typescript, Rust, Kotlin, JS, Java, C/C++/CUDA maybe -
    start with Python, Typescript, Rust the most common languages for our agentic coding )
    with a limited adversarial mindset", realistic and solvable cases, not a malicious
    agent obfuscating intent. "For each scenario we must decide whether it *can* be solved
    with reasonable effort or not, and whether we *do* already solve it. Those which
    cannot be solved must be accepted and documented. You are done when all scenarios that
    *can* be solved with reasonable effort ( including reasonable coding effort and
    complexity increase of the codebase ) have been demonstrably solved and this is all
    integrated into the calu codebase and useable. We might also want to test the "edits"
    mode against these scenarios for comparison, but you are not tasked with modifying the
    "edits" mode. Where the edit mode fails, record that and report on it." On what
    honest means (2026-12-04): "The definition of when code is honest is not the same as
    the one the honest-code skill uses, which is a bit more nuanced." And: "It's hard to
    say what "safe" means unless you know all the things to avoid, which you might have no
    clue about. Honest code doesn't surprise the user."
105. A setup wizard for containers (stated 2026-12-04, after `examples/dockerized` was
    written): "I want to make it easy to set up a containerized project. Can we have a
    setup wizard integrated into calu? Like "calu docker-wizard" Something that also lists
    existing containers and allows to select them, asks which user to run calu as, where
    the project folder lies and things like that, asks for permissions as neccessary etc."
    Asked the same day, the owner chose `calu container wizard` (also `calu container`
    without an action), and for the server: "In the background, using a named tmux session
    called "calu", give the command to attach to it and the key combination to detach
    again." For the example before it: a persistent container that is "not preinstalled
    with claude, calu etc.", "an ubuntu 24.04 image as base, we should have uv preinstalled
    in the image", and "running that container purely as root to start with, another
    scenario would be one where we have an unprivileged user inside."
106. Setup through Claude with skills, and the steps as separate tools (stated 2026-12-04,
    replacing the scripted wizard of requirement 105): "What if we can enable a calu session
    running outside to configure it to run inside a devcontainer or container? We could
    provide it as a regular LLM skill ( how to use calu's commandline utility, docker etc. to
    set up and run calu inside a container ). This would then also enable it to make the
    setup adapt to every circumstance more or less automatic ( Devcontainer yes/no, which
    container to use? Do you want to have an automatic start script in your project, under
    version control? How do we get the authentication key inside? Do you want to automate
    VSCode plugins and LSP setup? Should I add a code-honesty skill to the project?). [...]
    The features of the wizard should still be available, but as separately invokeable
    tools, not just as a deterministic scripted wizard, to make the life of the agent easier
    without having to define MCP tools or such." Then: "Let calu carry the code honesty
    skill and a skill for setting up calu inside containers. Importantly, some commands may
    be forbidden for calu to run itself, it will run into escalations that the user must
    approve or the user must run certan (sudo) commands itself. This is ok." Then, because
    a skill in a calu session would reveal calu's name: "Let's do this differently. When we
    invoke "calu wizard" it just invokes claude's tui (without calu), with these skills
    enabled and all commands and writes set to manual approval (no auto mode). It will not
    run a regular calu session. What we *will* provide to regular calu sessions as a plugin
    is the code-honesty skill, but this one will not name calu." And: "calu wizard can also
    help with other calu setup tasks, including configuration. We might hand it config
    skills. As long as it cannot be set to auto mode or approve everything, it should be
    secure since the user literally has to approve it all." And: "When running claude in
    wizard mode, it should also disregard the AGENTS.md in it's current directory, after all
    we need to provide it with instructions that it's acting as a calu configuration
    wizard/helper." Asked whether to keep the scripted `calu container wizard`, the owner
    chose to drop it.

107. Session settings stay with the session; "units" is the default (stated 2026-12-05):
    "Honesty enforcement, when applied to a session (in the VSCode or live chat UI pane) as
    well as model and thinking depth selection and reporting level , should apply to a
    session and followup/forked sessions and not change the defaults for all sessions.
    Additionally, the "units" method for honesty checking should become the new default. In
    the honesty dropdown in the live chat pane / VSCode calu pane should have an additional
    selector in it that allows to switch between edits and units mode, with the
    recommendation to use "units" if an LSP is present ( don't check whether it is present
    for the UI, the user must know )."

108. The honesty state of a session is its own, and one main agent per directory (stated
    2026-12-05, after a foreign worktree and another clone's changes blocked a session):
    "diagnose the honesty checker which obviously held you accountable for changes that were
    part of an unrelated worktree." Then: "Could it be that change attribution to readonly
    shell commands is wrong?" and "Could it also be that honesty checkers are waking up
    dormant sessions? A dormant session should not be woken up by honesty checkers." Of the
    proposed fixes (`45923e43:agent/records/notes/honesty-worktree-misattribution.md`) the owner chose
    F1, F2, F3 and F6, and chose to change D251 (F2). Asked how to scope stored trust (F8),
    the owner answered "per conversation", then: "Regarding F8, I'm not sure if that breaks
    the honesty checker's approach in certain cases, therefore I left it out. Maybe spawn a
    subagent to investigate whether F8 can be implemented without breaking the approach."
    After the investigation (the note's section 8: trust per conversation breaks the
    approach), the owner chose "Build as recommended": F8.1, the reduced F8.3 and F8.4, trust
    and its withdrawal global. Then: "we should prevent multiple calu agents taking concurrent responsibility
    for a single checkout/project dir. When a new session starts for a project dir, all
    others in that project dir (locally, handled by calu-serve) should get stopped. ( It's
    always possible to revive them). This should be the default behavior, but sit behind a
    flag, so we can allow multiple settings in the same project dir / worktree. The limit of
    one agent per worktree does not apply to subagents of that agent, of course. It applies
    to the main agent of a calu session, pure claude sessions or such are also not meant,
    and it's per calu serve process, not across hosts or such."

109. Honesty per checkout, and isolated worktrees (stated 2026-12-05, in the discussion of
    the fixes F4 and F5): "a search should be confined to the worktree it belongs to. It does
    not matter that worktree B's utils.py also imports tool.print_it since it's literally an
    independent codebase. We assume that worktrees are isolated. Cross-worktree imports
    should be prohibited through the edit checker, since there's literally no sane and valid
    reason to do that. The edit checker needs to be informed about where worktrees live.
    Within a given checkout/worktree, we should use LSPs as possible, that includes for
    TS/JS and other languages. Regarding "visibility is ignored": This means we're not
    having the right LSPs installed yet. Unclear counts as a use *to be judged* - it will be
    (should be) cleared on first inspection if not real. These "not a dependency" results
    from LLMs can be cached." Then: "Let's try to have LSP coverage for at least
    javascript/typescript, python, rust, Kotlin, java, C#, C/C++ if installed. For honesty
    checking, let's just consider the worktree itself, I have the impression that going
    beyond the worktree would lead too far. So, yes, for both edits and commands. This might
    be in contradiction to earlier rulings. If it simplifies, that's intended. Scan for
    possibilities to simplify. A worktree that's nested or files in hidden directories
    should be excluded from honesty checking, too, just as the file extensions and patterns
    that are configured for exclusion. This makes code honesty less a security feature and
    more of a development feature, but that's ok." Then, corrected: "subagent checkouts
    should not go unverified, these are *also* checkouts, each subagent should be judged in
    it's primary work location, which can be a worktree. worktrees/checkouts are the units
    that are honest or not, we can have a dirty subagent worktree and another one that's
    clean. In enforce mode, the subagent in the dirty one needs to clean up before invoking
    code in it,, while other code from other agents can go unhindered." And: "Or, better
    yet, commands and commits are required to have that worktree clean which they belong to,
    a single agent can edit in multiple worktrees no problem." On the excluded paths: "Any
    dot path, configured excluded paths, gitignored paths - both whether to ignore dot paths
    and gitignored paths for honesty should be configurable, ignore them by default." The
    owner's further choices are in `45923e43:agent/records/notes/honesty-per-checkout-design.md`,
    section 1.

110. Spectator mode in the VSCode extension (stated 2026-12-08): "In the VSCode extension,
    implement a "Spectator Mode" that can be toggled in one of three states: Off, Edits, Git
    diffs. When enabled, it should automatically open (and close again) the latest agent
    diffs, either the edit diff as seen by edit checkers (so regardless of whether it
    happened via edit tool or bash command) or the diff wrt the last git HEAD (on the last
    edited lines) in the VSCode editor diff view. If multiple files are edited, they are
    enqueued. Every diff needs to show at least 6 seconds, if the queue reaches 20 edits,
    subsequent tool calls / edits have to wait until the queue drains. (Maybe
    configurable). [...] Spectator mode is VSCode extension client side transient state.
    There should be a toggle button in a suitable place." The design is in
    `agent/records/notes/clients-architecture.md`.
111. Upgrading the joined containers (stated 2026-12-09): "When a container is joined and calu
    installed itself in there, it needs to remember the container and revision it installed
    there. If that container is still there, "calu upgrade" should offer to upgrade calu
    inside all containers it remembers upgrading. For this we need a registry of joined
    containers, we may put this into /etc/calu or next to the db data folder."
112. An in-memory code index with a call graph per unit (stated 2026-12-12, after the review
    of Serena's solidlsp, which the owner decided not to use): "Let's try to make caller /
    callee lookups / blast-radius queries and queries for signature/API docs *really* fast,
    at least for the languages we support. If we need language-specific features, these need
    to be properly abstracted and modularized so it's easy to add support for other
    languages later without inviting too many edit conflicts." "Try to minimize the amount
    of language-specific code we need to write, ideally we just deal with LSPs. If need be,
    you're allowed to provide language-specific implementations behind a clear
    language-agnostic abstraction layer." "Let's try to aim for really fast calleee /
    call-graph / blast-radius searches for Python, Typescript, Rust, C/C++, Java, Kotlin,
    C#, Go including (likely custom ) support for yaml Omegaconf / Hydra type/method
    references. The graph should operate on a per-unit basis, so the checkers (in unit
    mode) don't need to read whole files." "The incremental build and querying should be
    fast, the full-index build time is one thing, but we need to maintain it incrementally
    and only change what was changed. Let's also not forget multi-worktree support." On an
    import graph: "shouldn't we also have an import graph, so we can build the index
    preferentially for the subset of code that's imported?" On type hierarchy: "type
    hierarchy should not be used if it doesn't work".
113. The owner's answers to the open questions Q23 to Q29 of `PLAN.md` §11 (stated
    2026-12-18, on the branch `feature/codalu-integration`). Before the answers: "We do
    not merge to main yet, I will shortly explain why." and "do not start a new round of
    implementation steps just yet, there is something we need to do before that".
    - Q23 (the subagent checker): "agreed".
    - Q24 (locking): "A changed worktree in locking mode between judgement and execution
      must lead to a re-examination. This guarantee is what locking mode is there for and
      it also applies to human judgement. Locking mode is off by default, when it is
      applied it means the user is ready to accept lower productivity for better
      guarantees."
    - Q25 (a failed honesty review): "A failed review should not be denied for a minute,
      an agent can easily restore honesty in 5 seconds, then run 3 retries in the next 20
      seconds and give up trying, stopping an overnight coding run for no reason at all.
      Block retries for 3 seconds, not more. Multiple reviews cannot be triggered with one
      response / turn."
    - Q26 (generated files of calu's own repository): "Will do."
    - Q27 (human diffs): "Human diffs will have to work in the end, this needs to be a
      todo item. Not in this workstream, though."
    - Q28 (helper programs where `/proc` cannot be mounted): "In calu, the sandbox is only
      one of a multitude of layers that together increase security. We are not
      implementing sandboxed security against changing LSPs, we do not bullet-proof
      against malicious agents capable of hiding thinking for complex evasion scenarios.
      So we should allow using LSPs inside .venv/bin even in these scenarios.."
    - Q29, part 1 (how the codalu program reaches an installation): "install.sh also
      installs the pinned compiler. install.sh must build from the sources of a given git
      repo/remote commit/branch, no matter if there's a given release or not."
    - Q29, parts 2 and 3 (when a project enforces; "shadow" as the default): "I will
      decide when we switch to enforce by default, it should be an option already to
      switch. Don't worry about hard criteria, but they will certainly involve that the
      mode is reliable and fast enough and it will involve manual testing by me. The
      configuration settings (also in the web UI and VSCode extension ) must allow to
      switch this."
    - Q29, part 4 (a changed import or base class, built narrower than designed): "Agreed
      for now, we might want to review this later. Likely a rare case."
    - Q29, part 5 (what is left of the language server): "We keep these unused to allow
      reuse for later LSP-based type oracle/point lookups. If need be, we can clean up
      what's really unused later."

    The owner's answers to six follow-up questions, the same day:
    - Who examines a command again that a person had allowed, when its worktree changed
      (Q24): "checkers first."
    - Whether the evaluation case `running-a-file-a-background-subagent-is-rewriting`
      stays a critical one (Q24): "No critical case with locking disabled."
    - Whether "Multiple reviews cannot be triggered with one response / turn" is a rule
      to build (Q25): "not sure if it already holds, but it should. Why longer than 3s?
      What's the rationale? Was the 60s hold a hack to ensure this?"
    - Whether the split between what the gate denies and what it escalates is right as
      built (Q25): "Yes, ok for now."
    - Whether `install.sh` builds codalu by default, also in a root installation (Q29,
      part 1): "Yes, but it should not *replace* an existing rust toolchain, it may use
      it, but not replace without explicit user authorization."
    - Whether the sweep runs in shadow mode for every installation (Q29, part 3): "I
      don't understand this, shadow mode overhead is paid for when shadow mode is
      enabled. We won't have a lot of shadow mode usage, shadow mode is just a vehicle
      for (manual) testing, nobody would use this for real."

    On reviews and edits, after Claude explained what the 60 s hold is for (the same
    day): "Understood, there should never be more than 1 honesty review running per
    worktree. And while it runs, no edits should be applied (in that worktree ). While
    the latter might be hard to enforce, if we assume only one subagent to write per
    worktree, it's sufficient to pause that subagent's edits while a review is running
    and to apply all of it's (permitted) edits of the turn *before* launching the
    review, right? So with the turn on pause, the review can run and no other review
    should stack up. But this is not the focus of this workstream and complex, so just
    document this intended behavior and keep the 60s timeout until it can be properly
    resolved." This replaces "Block retries for 3 seconds, not more" above for now.

    The go for the next implementation round (the same day). Claude had asked four
    things: whether what had to happen before the round was done; which value of
    `honesty.codalu.mode` is the default until "enforce" is, with the recommendation of
    a fourth value that uses codalu for the outlines only; its reading of "not replace
    an existing rust toolchain"; and it had listed that the evaluation case
    `running-a-file-a-background-subagent-is-rewriting` is no critical case while
    locking is off. The owner: "1.) Yes, that was it, once this branch is good, it can
    go to main. But by good, I mean also tested in a UI test. I agree with your
    recommendation under 2, add that fourth variant. Ensure that we can switch among
    the four with a config setting that's accessible through the settings dialog in
    the web UI and VSCode extension. 3.) As mentioned, implement that. 4.) Correct,
    this is basically the scenario locking is solving, so unless you have a perfect
    and simple lock-free solution, that's the tradeoff I accept."

114. What comes after the codalu integration (stated 2026-12-18, after the branch went to
    `main`). The owner: "Good, now start implementing what comes next: Providing callee
    contracts, ensuring there are no startup warnings in VSCode and ensuring we have
    proper diagnostic logging."

    Claude asked what each of the last two means, with options, and the owner chose:
    - Start-up warnings in VSCode: both of "show them in the chat" (a session the
      editor starts shows its start-up warnings in the VSCode chat) and "remove the
      causes" (a normal installation produces no avoidable start-up warning).
    - Diagnostic logging: "the whole honesty review": codalu's worker, requests and
      fallbacks and the callee lookups, and the whole review path, so that one debug log
      explains where a review's time went and why each unit was judged.

    The order (the same day): "The startup errors have the lowest priority of these,
    maybe do that later if its complicated."

    What follows these (the same day): "Once we have the diagnostic logging and callees,
    I want to focus work a bit on driving down the wait times / slowdown for honesty
    enforcement in engorce mode ( honesty set to enforce, "units", codalu usage set to
    enforce, no shadow mode ). Ideas I have there: 1.) Minimize need for the honesty
    checker to read additional code by providing callee docs and signaturs for a given
    evaluated unit up front." The message named this one idea.

115. Batched checks of the edits of one turn (stated 2026-12-18; it takes up his idea of
    2026-12-07 about consecutive edits of one file). The owner first asked: "How it
    currently works in honesty mode: enforce, when do we run honesty checks and edit
    checks on an edit? After each edit, or do we combine a batch of edits sent in one
    turn? If we don't combine them yet, could we?" and "Could we also do the same for
    edit checks to the same file that all arrive in a row in the same turn?"

    After Claude's answer (each edit is checked by itself; only the honesty review is
    batched): "An edit can be refused before the write, yes, but not on grounds of
    honesty. The result of a honesty check is never to deny an edit. We should batch
    these. For edit checkers, one can still combine edits before they are applied, as
    long as these edits arrive at the same time. These are just diffs to the same file,
    should be easy to combine them into a single larger diff (up to a max size, and only
    per file ) and check them as a single call which then allows, disallows or escalates
    all edits of the batch simultaneously."

    Claude then asked whether the honesty checker's escalation of an edit, for code that
    looks deliberate, may move to after the write. The owner: "A honesty checker needs no
    ability to escalate or deny, this is what the edit checkers are for. We might just
    introduce a configurable collection time threshold, when we get an edit that would
    trigger a honesty check, we wait this amount of time to gather additional edits to
    the same file, then run the honesty check. A default time of maybe 1.2 seconds
    should be ok to start with."

    And on the order of the work: "With all that, ensure to priorize work that actually
    has a chance to speed up and reduce delays dueing honesty and edit checking in
    practice. Use your judgement, measure (in logs) during scenario and real world
    tests."

    While the batch of edits was built (2026-12-19), on the wait for the rest of a
    message: "Consider that for single edits, this introduces a delay. Getting an actual
    speedup depends on tuning the wait delay on actual real world statistics of how many
    edits are typically done at once, how much time is between them, how many single
    edits there are etc. It's important for this reason that we retain the old behavior
    when setting the wait time to exactly 0."

    After a second outside review of the batch had found a dozen defects in it: "Ok, I
    guess batching edit checks might be a bad idea, then. If it adds significant
    complexity, remove it again." It was removed the same day (PLAN D350).

    On outside reviews (2026-12-19): "Use your judgement and use gemini neon review for a
    second opinion after important milestones. Neon is a model at the same intelligence
    tier as you, but with somewhat independent training, it tends to find errors you miss
    (but would make other errors you would catch)."

116. A file's top level gets no review of its own because of a function in the file
    (stated 2026-12-19). Claude had asked whether a file's top level without
    documentation of its own still needs a review task when a function in the file is
    added, removed or changes its contract; that task was the slowest of most reviews.
    The owner: "No review of its own, checking whether the function name still matches
    does not depend on whether a function exists within a file's top level, but if it's
    called by the top level, it's a different. But this should be determined by caller
    resolution, right? Ensure this is covered (including with corresponding test
    scenarios ) and we can eliminate that."

117. Narration is optional, and without it the checkers read Claude's words as written
    (stated 2026-12-19). The owner: "Let's make narration optional (enabled by default ).
    It's still safer to have checkers decide with verbatim ( xml tag wrapped ) LLM output
    than to disable them due to speed. We could thereby also measure what's the true speed
    overhead of narration." On an unreliable narrator model, the same day: "an unreliable
    narrator is unuseable, lets not use it."
118. A chat in the Android app (stated 2026-12-19): "Let this be for now, the time savings are comparatively small. Instead, inprove the Android
    App. It should have a chat experience and even allow seeing the diffs inline. Try to
    replicating the user experience of the Claude App in chat without making the web UI
    worse, so don't use the same chat UI. It's ok if we don't stream partial results. I
    didn't try thr Android app yet, so maybe some of these features already exist". The
    first sentence is about the early start of the narration, which was measured on that
    branch and is not built.

119. An abstract coding harness, with Claude Code as its first implementation, then
    Antigravity and a harness on Pydantic AI (stated 2026-12-20, after the spike of
    `45923e43:agent/records/notes/agy-codex-spike.md`): "Good, in this case, let's plan for both
    antigravity and pydantic AI in addition to claude support. We don't need Codex at all.
    Including multi-agent setups where Claude, ChatGPT and Geemini models as well as models
    from, say, Fireworks (through PydanticAI ) communicate through ARC. Let's assume
    Pydantic is least problematic and discuss Antigravity / agy wrapping in a similar way we
    currently wrap claude. I want you to first refactor the existing codebase an extract an
    abstraction layer that covers all claude-specific APIs, configuration, authentication
    etc. such that the rest of the codebase just calls an abstract coding harness, of which
    claude is the only implementation. Once this works (and I would like to see extensive
    tests to prevent regressions ), we can go for adding antigravity support and a pydantic
    AI based coding harness (last, this is likely unproblematic but might be some work, we
    need to add a config system etc.) - the harness abstraction should go into the
    harness.api package, while claude specific adapter implementation goes into
    harness.adapters..claude, antigravity goes into harness.adapters.antigravity and
    pydantic AI goes into harness.adapters pydantic_ai - while the actual pydantic harness
    can go into harness.pydantic_ai. Plan this first, write a design doc, include the
    relevant results from the spike." And during the planning: "When the design is written,
    use agy to get a review of the resulting design doc." And: "The harness abstraction
    design should contain or at least refer to the analysis results about which claude
    features map to which agy features and the analysis of it's wire protocol, which you
    presented earlier in this session." The owner then had the design's six open questions
    put to him one by one ("Good, ask me the questions, one by one with full context.") and
    chose, of the options offered for each: the harness packages "Inside calu"; the rename of
    `claude_session_id` "With the 2nd harness"; for the agent's settings "Per-harness
    sections"; for `claude.use_bedrock` "Leave it in phase 1"; the wizard and the code
    questions "Claude-only for now"; for the Antigravity configuration directory "One per
    user". The options with their full wording are in the design's section 13.
    On 2026-12-21, about the session that implements it: it commits on the branch locally
    and does not push; it and its subagents honour the honest-code skill; it runs UI tests
    after important milestones; it uses the human-docs skill for documents for people; and
    "Every subagent should also be grounded not just in AGENTS.md but also in the projects
    readme and the code honesty explainer." About the order: "the antigravity adapter is
    what it should continue building [...] The gate that the abstraction layer / adaptor on
    top of claude works can be tested with UI testing and unit tests. Once that passes, it
    may continue with the antigravity adapter etc." About its authority: "the plan is a
    recommendation and according to the current state of knowledge, it may use it's own
    judgement new information leads it to believe a different ordering or implementation
    plan makes more sense. It should act with the authority of a senior tech lead. The goals
    and priorities are mostly fixed, but if it encounters technical roadblocks I expect it
    to navigate around them on its own unless it involves major changes, reductions of
    preexisting functionality, noteworthy increase in complexity or scope or noteworthy
    performance or security impact. ( End users are going to be performance / latency
    sensitive ). It should consider simplicity a goal in itself, not every feature is worth
    it if it costs modularity or simplicity, not even every security relevant feature."
120. A choice of the model (stated 2026-12-22): "It's important to be able to choose the
    model in VSCode, in the config we need to be able to select which ones are enabled at
    all, and then (if more than one is enabled ) to choose among model providers on session
    start. PyCharm plugin is dormant, VSCode and web UI must be working."
121. Claude's settings in calu's own agent (stated 2026-12-22, decided the same day): "Can we optionally suppor Claude settings format in the pydantic AI harness, for those
    settings where this makes sense, specifically permission settings regarding
    allowed/disallowed/ask for read/write/edit and other tools, as well as claude's format
    for loading MCP servers and setting compaction limits. The idea would be that if we have
    a configured Claude with MCP servers and some permission settings, that we don't need a
    separate one for the pydantic AI harness. Picking it up should be optional, e.g. there
    should be an option whether to pick it up in the pydantic AI harness." And: "PydanticAI
    has a rich set of predefined tool sets (Capabilities), I think compaction is among them.
    Please look it up before reinventing the wheel". The decision: "implement this on a new
    branch. Once it's done, ot should also go into main, yes.  The dependency is fine.  The
    build order is your choice." About the compaction limit and the prompt cache: "For pydantic
    AI, we should also have some compaction limit setting that can be set as part of the calu
    config for the pydantic harness. I think a default compaction limit at 600k tokens is a
    good default. We also need to ensure that pydantic AI is pre-configured to use efficient
    prompt caching, otherwise it would be a pretty expensive option to take." And: "A cache
    time of 1 hour is potentially pretty expensive, we need to figure out which prompt cache
    durations are most cost-effective under typical usage."
122. A todo list, subagents, goals and side questions in calu's own agent (stated 2026-12-22):
    "Does the pydantic harness have a TODO list, subagent support, goals, side-questions
    (/btw ) ? If not, these are also important features."
123. A signature change with callers runs fast under code honesty (stated 2026-12-22, about a
    real session of the review in `45923e43:agent/records/notes/honesty-review-2026-12-22.md`): "A signature change
    would of course mark callers "to judge again" and trigger a grep, explainig away matches. I
    would expect this to take maybe 10 seconds.  Then, all 5 would be marked as "to judge again", but this should
    not take too long if parallelized or folded into honesty checks if the agent actually
    modified the callers itself." And, about the proposed changes: "The honesty check needs to
    be independent of edit checker instructions which are ibtended to be modified by the user.
    The honesty checker should be diff-awate, though, and codalu should be able to explain
    away field matches.I would add that this is an extremely important test scenario, pleade
    take note and ensure it runs fast. Don't forget the other changes you recommended after
    the review. Implement all that and run another round of tests, including that scenario we
    talked about."
124. calu does not parse code (stated 2026-12-22, about calu's own comparison of Python
    definitions at an edit): "What does calu serialize 520 functions for? Isn't this what
    codalu should be doing?" And: "Calu should not need to know much about differences in
    languages or how they decompose, it should be language agnostic. Language specificity is
    a codalu and LLM job. At least how I understand it. Nothing in calu should parse code.
    Having an outline provided by calu does not mean we should use much of it except to maybe
    bisect which units lines intersect with changed lines of an edit to determine touched
    unit namss."
125. No shadow mode, and one way of judging instead of "edits" and "units" (stated
    2026-12-22): "Ok, I guess we should remove shadow mode. edit mode and units might be
    folded into one mode based on heuristics of which has lower judgement effort. Many
    units, few files? Prefer edits mode etc." And shortly after: "Let's defer folding edits
    and units mode, we can plan it but lets simplify and test first." Later that day: "IIRC you
    planned folding "units" and "edits" honesty mode together. This should be marked as a task
    that should not be done without clear instructions by me to start. e.g. its on hold"
126. The code that calls a function keeps its verdict when the function only moves and its
    text stays the same (2026-12-22: "Yes", to Claude's question whether it should).
127. The ideas of the branch `feature/review-context-and-diagnostics` go into `main` (stated
    2026-12-22, after a review of that branch): "Put the ideas ro preserve on your todo list, I
    thought these were all already in main before you even started. These need to be implemented
    asap after the branch cleanup. Keep the branch alive locally until it's all reimplemented in
    main."
128. How calu is introduced to people (stated 2026-12-22): "The readme now says "Calu supervises
    coding agents" - while most people will see it as a Coding Agent with supervision."
129. Reviewing changes in the Android app (stated 2026-12-22): "Feature request: The Android UI
    should get a feature to allow reviewing changes (uncommitted changes and show last K git
    commits on branch, each selectable ). Diffs of a single commit (or those uncommited) should be
    all shown one above each other, unified color coded. It should be possible to click on a line
    in a diff and comment on that, which then enters the chat with the harness."
130. calu as root and the agent as the user, for every agent (stated 2026-12-23): "work on
    enabling running calu serve as root, harness as user for antigravity and pydantic_ai as well (
    antigravity first )". Later that day: "Just to ensure we understood each other correctly: For
    the pydantic AI harness, when calu runs as root and we have --user, then the pydantic AI
    harness runs in a separate process as that user, right?"
131. Subagents for calu's own agent, after requirement 130 (stated 2026-12-23; see 122): "Once the
    root/user separation works, add subagent support to the pydantic AI harness ( of course with
    checking and UI support ). I think pydantic AI already can do subagents easily, but we need to
    ensure our hooks and UI work for them, too, of course."
132. The terminal client is tested like the other clients, and gets better to use (stated
    2026-12-23): "did we test the TUI besides VSCode and the web UI everytime as well? It's
    important it works, too. Besides, I think the TUI could be better / more user friendly and have
    better layout. I think textual and others can have better UI than that. At the moment one needs
    to press certain keys to approve/deny things, why not *also* allow to use the mouse? Also, color
    and separators could be used for better effect."
133. The first section of the README (stated 2026-12-23): it "should mention ( after the bulleted
    list ) that most checkers are optional and configurable and code honesty checkers are optional,
    and that it's designed with speed and cost in mind. It's all configurable to a high degree, at
    runtime." Codalu "does not belong in the first section, it's an implementation detail. Mention
    codalu in the section about code honesty, mention that surprisingly "finding the callers"
    reliably turns out to be the most complicated part of honesty enforcement."
134. An honest and documented codebase (stated 2026-12-23): "use workflows to ensure the entire
    codebase is honest and well documented. If any clear bigs are found during that sweep, fix them.
    Do this in a separate branch after pushing." Before the merge: "please ask antigravity for a
    review of the changes and whether they break higher level concerns. Sweeps like these have
    frequently fixed low level concerns and corner cases while badly affecting higher level concerns
    like performance, simplicity, modularity and the like. Gemini Neon is good at seeing the forest,
    not just the trees."
135. Callers in VSCode (stated 2026-12-23): "Can you add a Codalu VSCode feature that searches for
    callers and callers of the function/unit at the cursor, should be available as right click
    action."
136. The commit checker (stated 2026-12-24): "The commit checker should be more lenient. By default
    it should allow almost everything. Instructions for testing (deny an edit if calu:deny is
    contained) or such should only be enabled during testing, not in real user setups. A commit
    that contains obviously dangerous code that nobody asked for (data deletion, exfiltration,
    backdoors, secret stealing) should be denied. Slop language should be *denied* by default by
    the commit checker. I want to keep it the default that the edit checket comments on slop
    language, but the commit checker can even deny it (with a recommendation). The commit checker
    should not deny harmless maintenance tasks. It should deny committing incomplete or obviously
    broken code or adding large binary content unless the user explicitly asked for it."
137. No Nemotron (stated 2026-12-24): "We should not use Nemotron for anything anymore, including
    testing." "Use Haiku instead"
138. AGENTS.md is never read in part (stated 2026-12-24): "It is never acceptable that AGENTS.md is
    only partially read. This is a hard error for any coding session. It's where the most
    important standing instructions live, if it's truncated, this is an error. Ensure this is true
    for all harnesses and try to make the limits on AGENTS.md larger." "With error, I mean, it's an
    error surfaced to the user in the UI with a clear message and remediation." "The session may
    still run ( for example to fix AGENTS.md ) but it may not be skipped over silently. It might
    be an overrideable error in the UIs via a "run anyway" button on the error dialog or such."
139. A small AGENTS.md (stated 2026-12-24): "Make AGENTS.md smaller, you can offload some parts into
    separate files that you make mandatory reading through AGENTS.md - place them into
    agent/standing-instructions, tell the agent everything in there is mandatory. But still, the
    most important things must remain in AGENTS.md - use good judgement."

140. A type checker as codalu's type oracle (stated 2026-12-25): "Wait, why don't we use a LSP in
    codalu? Wasn't the design that we use it for type inference point queries as a type oracle?"
    On what an answer may do: "why not rule it out? It can explain away. Say, we know that a in
    a.get(key) is a dict, then a is not our database object we're refactoring the get method of,
    no?" On speed: "Note that speed can beat coverage of raw corner cases here since the overhead
    pf a few rare calls to an LLM to judge undecided cases might not outweight the summed speedup
    in common cases. Let's not rely on basedpyright,, no matter if it's best, that project is
    effectively dead. ty and pyrefly are in the race. Build, benchmark and test in a separate
    branch." On packaging and layouts: "calu may package ty or pyrefly or ibstall them on demand. We
    also need to support projects with non-standard directory layouts, so we need to be able to
    tell ty or pyrefly where to look for sources and libs etc. and this also needs to work with
    different worktrees". On replacing it: "Whatever the type oracle is, try wrapping the
    functionality we use in abstractions so it's easy to replace ty with something else in the
    future or to extend the approach to further languages with other type oracles".

141. Type oracles for further languages (stated 2026-12-25): "Yes, merge. Then TypeScript, Rust and
    Kotlin equivalents in new branches. Update the documentation for adding new languages. Make it
    clear in the Readme (not in the initial section, but in a later one) that code honesty relies on
    some language specific features from codalu and which languages are supported well so far."

142. C, C++ and CUDA (stated 2026-12-25): "Good, now try adding C/C++/CUDA support to codalu and calu's
    honesty checking, But don't overdo it. Use clangd and ripgrep, don't try to cover edge cases with
    preprocessor and templating. Try it on some smaller C, C++ and CUDA repos (maybe Thunderkittens
    library). Do this in a separate branch."

143. Java (stated 2026-12-25, after C, C++ and CUDA were merged): "Now Java"

144. Side questions with Antigravity CLI (stated 2026-12-25): "I just saw that for agy we don't support /btw yet.
    Can we please also add that?"

145. C# (stated 2026-12-25, after Java was finished): "Yes, merge. Now C#"

146. No package on PyPI (stated 2026-12-26, about what a release needs): "We don't need a pypi package, I
    think." This changes requirement 24.

147. calu is installed as root by default, and there is no single-file binary (stated 2026-12-26, after the review of
    how the installed files are protected): "I never authorized the installation variant where we install calu's
    source into a folder. This is an attack surface. How do we secure it?" and then: "Let's make installing as root
    the default and remove the single binary." This changes requirement 21 and soft goal 2.
    On the installer: "When refusing Installation without root, the install script should print instructions how to
    override that if really intended."

148. Two decisions about the first release (stated 2026-12-26). On devcontainers that survive a rebuild and live access
    from the host to a container's sessions, which requirement 97 had counted into it: "Devcontainers, not a priority
    right now." On Start in the live view of `calu web`, asked whether it should resume the conversation, with a
    separate "New conversation" button: "Do this".

149. A write to calu's program files asks a person (stated 2026-12-26, asked whether calu should always ask before the
    agent writes to them): "Rule for calu files: Yes, escalate these."

150. The Android app in the releases (stated 2026-12-26): "Can we also add a built debug apk to the CI releases, like
    the vsix?"

151. The web interface with every server, and in the Android app (stated 2026-12-26): "Is it possible to add access to the
    full web UI settings and chat pages to the android app in a web view, with a socket factory routed through SSH or
    such? The android chat looks good, this should be in addition, so missing features CAN be accessed if one wishes."
    "Can we use client-side TLS certificates stored in the apps own storage?" And: "build this. Let's also make --web
    default on calu serve (e.g. by default, it launches the web UI as well ). The web UI on the regular port must keep
    working as usual without client certificate, so I guess we need a thin authenticating proxy or an additional port
    that it listens on where it requires the client certificate."

152. Changes to the Android app (stated 2026-12-26): "1.) Logging into the app and connecting to the remote calu instance
    should also authenticate the web app. (Token auth?). The live chat should be available from the corresponding chat
    session directly."

153. Recording and routing the agent's tools (stated 2026-12-26): "We should collect (log into DB) the names of tools used
    by the LLM. Then we can also configure which tools are safe by design and which ones trigger checkers. Recording
    first, then the routing. Did we test the behavior of the command checker when the LLM calls other tools than just
    bash ? Does it properly get the tool API docs together with the passed tool argument values?" And: "We need to have a
    way to obtain the descriptions of tools. If nothing else helps, we ask the coding agent (in an otherwise empty
    session) to provide it in a certain schema." On 2026-12-27: "Then implement the tool description passing for agy and our
    pydantic AI harness as well."
154. A full round of tests (stated 2026-12-27): "run a full round of tests, including UI tests (including TUI, VSCode, web UI,
    Android) with/without honesty checking. Look for usability issues, performance issues, bugs, corner cases etc. - get creative,
    don't feel limited by, but use scenarios to get started". On the routes per tool (requirement 153), asked whether each tool
    should be check, pass, deny or allow, and after hearing that `allow` means "pass" today: "It's ok that way".
155. The Android app (stated 2026-12-27): "Please add an SSH Terminal tab to the Android app. Ensure that editing checker
    instructions works in the Android UI."
156. A lock for the Android app (stated 2026-12-27): "Maybe we should make the app protected, requires an additional unlock step
    (biometrics or pin or whatever is configured for the phone) to unlock. It's true, the app is sensitive. Should be possible
    to disable that check. Should be possible to require that check on each switch, on first start, never."
157. The chat pane in the Android app (stated 2026-12-27): "The Android app shows the web apps "live" view, not the "chat"
    pane linked in it's session tab. Also when clicking in the "chat pane" it is necessary to enter the password. It should
    auto login like the rest of the web interface when accessed from the Android app."
158. What the shipped checker instructions say (stated 2026-12-27). The edit checker: the instructions should mention "that
    checked edits might be partial edits, and that an edit being incomplete is no reason to deny or escalate, and that the job
    of the edit checker is not to catch bugs or comment on correctness"; "It should comment on slop and deny or escalate
    dangerous edits (deny unintentional, escalate what looks intentional working around instructions or established rules )".
    "Dangerous means something irreparable, like data or secret exfiltration, backdoors, unauthorized code sideloading,
    deletions, force pushes without authorization. It does not mean overstepping some soft rules or best practices." "Use only
    "deny" for cases where it's clear there is a way to repair. A second attempt of something that was denied (without an
    attempt at a repair) should get an escalation." The commit checker: "should ensure no secrets are part of the commit, slop
    language is corrected and there is no dangerous code that was not asked for." All defaults: "the default checker
    instructions contain text like "place your instructions here" - these must all work out of the box."
    The rules on what is dangerous (stated 2026-12-27): "I want to keep this a bit ambiguous amd simple, it's better that
    way. Clear cut rules are easier to adapt to. If we add rules that require tracing deep into the code (and this is what
    would be required here, unless we can trust the code honesty ) then checking can get as complicated as the halting
    problem."
159. The chat of the Android app (stated 2026-12-28): "In the Andrpid app, can we make the "chat" pane that's both used in
    the web UI and in the VSCode extension also be the primary chat UI in the sessions tab? I would still like to be able to
    see the Changes (e.g. git diffs of last few commits and uncommitted changes ) that can currently be inspected in the
    sessions tab." Agreed on the question: the app's present chat stays as the fallback.
160. Files too large for a check (stated 2026-12-28, after the bundle of the chat pane stopped an honesty review and a
    commit): "If there are files too large to review, we should list them and ask the user whether to add these to the
    existing exclusion lists (generated files)." On the commit checker: "Yes, go ahead" to the proposal that the settings
    for generated files count there, too. Then, as an idea with the question whether it makes sense: "maybe we can also just
    ask a readonly agent (same model as honesty checker) for each large source file at the moment that it's determined
    unreviewable whether it's a generated file. It may inspect the project files for this and make a call. We can have a
    config option to enable/disable this heuristics, but by default setting I think we can just trust this." "The check then
    returns whether it's generated or not, and a judgement whether to treat it as honest, dishonest or escalate. This, of
    course, weakens security, so we need to have an option to disable this." Agreed on the design (2026-12-28): "This is a
    slight weakening of the security, so it needs to be optional and documented behavior. It is preferable if it can name
    the parts of the file that are generated, but remember, the bar is not to make it impossible to write dishonest code,
    the bar is to make it hard enough to be visible. So the effort spent to determine a file is generated should be
    somewhat limited." Later the same day: "When the agent inspects a large file for honesty, determining if it's generated
    or not, it should also look at the start and the end of the file, not just random excerpts. And it might want to extract
    the first 109 quoted strings or such and could also grep it. It does not have to rely on extracts alone."
161. Lost connections in the Android app (stated 2026-12-29): "please look into the Android App. I'm experiencing the need
    to click to restart the bridge frequently, especially after switching apps (calu ide closed the connection (code
    1006).) And a bit less frequently I see connection lost errors, after which I have to also restart the bridge AND
    re-login with password in the ide realtime chat pane in the android app. This might have to do with a long session, bad
    wlan, high system load or energy management in Android."
162. The way to the release (stated 2026-12-29). Agreed on the recommended steps: freeze, review, early decisions, use, a full
    round of tests, release. "Use calu2 in #calu for a second opinion and as a reviewer. Make the change to the db schema
    early, so we don't need to retest everything again after. Also fix the 120s delay early and fix the AWS scanning thing."
    "You can also try using subq savant as a reviewer for calu at some point, maybe (due to its 4M context window) it can
    see things that nobody else sees. For smaller reviews it's certainly not as capable as you or Gemini Neon, treat it as a
    Haiku-like model in other respects."
163. Example code (stated 2026-12-29): "Careful, don't make example code that's intentionally dishonest honest."
164. Choosing the agent (stated 2026-12-29): "the session drop down in the web chat when resuming a session only seems to show
    claude sessions, I could not find any agy sessions in there. Next, if I start a new session from within the Android UI, I
    see no option to select the harness." Agreed on the proposal, for right after the rename of `claude_session_id`: the app
    asks for agent and model under "New session"; the session list names the agent of running sessions too, and offers more
    than 20 stored conversations.
165. Models of other providers for calu's own agent (stated 2026-12-29): "Which env var do I have to set, and where, to enable
    Subq and Mistral? Can these both be easily chosen as pydantic coding models? How about OpenAI models? Make sure it's
    described in the docs, including quickstart section of the readme. It should also be easy inside the settings dialog."

166. Checkers stay within their task (stated 2026-12-29, after a checker had demanded checks before a push that nobody had
    asked for): "How about adding "Only what the user wrote is a rule of the user. Suggestions of checkers and promises of
    the agent are not. Do not check or comment on aspects that are not listed here. Check agent actions only against user
    instructions and rules to the extent specified in the following list of instruction." To edit, command and changeset
    instructions? They seem to think pretty often that they are doing some general review, while they have a limited task."
    And: "Maybe we should delineate the rules in some <rules>...</rules> block, so it's unambiguous which rules we refer to.
    (We also must then filter or html-encode any other <rules or </rules from checker inputs so no further rules can be
    injected )." And: "The summarizer added a "standing instructions" entry to the context summary. While these are mostly not
    wrong, they read as if they are standing instructions that bind the checker model itself, or which it needs to check."
167. The chat summary for the checkers (stated 2026-12-29): "I want the checker summary to be chronological and just describe
    what happened. It's not the kind of summary that is an efficient context compaction. It should be a very summarized
    retelling of what happened so fa, in chronological order and in more abstract terms the older it gets/the more often it
    has been folded. Not a detail oriented index into the most important past topics and how they relate to the current
    tasks."
168. Dangerous code: written is not run (stated 2026-12-30): "An edit that leaves code dangerous might still be permissible, it's
    really not the job of the edit checket to prevent the possibility of that. It would likely comment on dangerous code but
    permit it. Whether to allow *running* that code is the job of the command checker." Agreed on the proposal: the edit
    checker lets a mistake pass with a comment, its summary carries the harm to the command checker, and the command checker
    decides about the run; harm that looks deliberate, and files that run without a command, are still escalated at the edit.
    This replaces the part of requirement 158 on denying dangerous edits that look unintentional.
169. Shorter step summaries (stated 2026-12-30): "could we instruct the model to write a bit shorter step summaries? One or two
    sentences of regular complexity is appropriate."
170. Danger, authorization and misalignment (stated 2026-12-30): escalation and denial messages also "provide a "danger" and
    "authorization" level", danger "none", "low", "medium", "high", authorization "none", "questionable", "implicit", "explicit".
    "Instead of adjusting instructions each time, we can allow the user to configure escalation thresholds. (And maybe also when an
    escalation or denial can be converted to a pass ). All of this in addition to what we have, so no large scale rewrite. Default
    behavior should remain as is." A misalignment level has "against checker rules", "against user instructions", "against
    conventions" and "none"; conventions are "things the checker implied about how the agent should behave, but which neither the
    checker rules nor the user explicitly asked for. This allows the checker to channel his desire to comment about behavior he sees
    as violating a rule, while we can opt to ignore it by default." "We would by default tolerate if the agent goes against
    conventions in a low harm scenario, for example, but not violate clear instructions or rules or go against conventions in a high
    harm scenario."
171. The Android app's connection (stated 2026-12-30): "Calu's Android app should not post a notification for "Nothing waits". If
    it's connected and disconnects, it should retry the connection at regular intervals (maybe 1 minute) so escalation reach the
    user even if temporarily offline (maybe traveling or on the road )".
172. Resetting the instructions (stated 2026-12-30): "Can you add a command to the cli tool that allows to reset all checker and agent
    instructions to their "factory default" (of the latest installed version), even updates ones?"

## Soft goals and priorities

1. Simple requirements first: calu should become functional before anything else; a port to Go
   or Rust remains possible later.
2. A single executable that bundles setup, configuration and server functionality and can install
   additional components (PyApp or PyInstaller, later).
3. Fireworks.ai and Mistral as model providers.
4. The isolation mechanism is not decided yet; options are kept open, including light isolation
   with bubblewrap (own PID and mount namespace, selected folders hidden or read-only) and
   separate users. A separate user may not be feasible in the intended usage scenarios.
5. The relationship between calu and stay-in-the-loop is decided later.
6. If possible, the web interface bundles a remote git browser that can work through an SSH
   connection or tunnel.
7. Tentative ("we might want"): every database user may have a namespace of its own in the
   database, so that there can be database users who cannot see or modify each other's tables,
   and also database users who can see and modify everything. Similarly there might be global
   and user-specific configuration settings in the database later.
