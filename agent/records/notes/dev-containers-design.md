# Persistent dev containers: design (requirement 96)

The keys in the database and scenario 1 are built (steps 0 and 1 of section 10; `PLAN.md` D325, D329, D334). Scenario 2
(section 6) and live access from the host (step 4) are not. Step 5 has no object any more, because a session starts no
language server. This note is the concept the owner asked for on 2026-12-03. The owner answered
its six questions the same day (section 12) and ratified the plan for the checker keys
(section 14.6); the text below follows the answers. Nothing in it waits for the owner.

## 1. The request

The owner, 2026-12-03:

> Write another design doc for how we can add support for persistent dev containers. I want
> to support the following three scenarios: 1.) We have a persistent (maybe named) docker
> container running on the development machine that we run, VSCode and claude in ( as
> root ). Since it's docker, we cannot start the postgresql docker container in there.
> Where do we launch calu? Where do we launch the db instance? How can we ensure
> communication and setup is as smooth as possible for local-only development? 2.) We have a
> devcontainer setup like in /home/klondenberg/projects/trading - this launches and maybe
> rebuilds a devcontainer on demand, in which then VSCode, claude and calu would have to run
> in. Do we also run calu serve and the postgres instance in there, or what's the best and
> simplest approach to make this as much plug-and-play as possible for local-only
> development? - think about it first and come up with a concept that you should write into
> a separate design doc. Do not implement yet.

The request says three scenarios and lists two. The owner, asked the same day: "Do not
suggest a third option, let's stick to these two at start."

| | Scenario 1 | Scenario 2 |
|---|---|---|
| The container | one long-lived container, started by hand, maybe named | created, and rebuilt, by the devcontainer tooling from `devcontainer.json` |
| Who works in it | root | in the example a user of its own with sudo (`remoteUser`) |
| What survives | everything in it, until someone removes the container | only what is mounted from outside: the checkout and volumes |
| The example | - | `trading/.devcontainer/devcontainer.json`: one service `vscode` of a compose file, `seccomp:unconfined`, the checkout mounted at the path it has on the host |

## 2. What is fixed by how calu works

| Fact | Consequence |
|---|---|
| A session's process starts Claude Code as its child, and its checkers read the project's files | `calu serve` runs where Claude Code and the code are: **inside the container** |
| The VSCode extension is a workspace extension: it runs in the remote extension host | With VSCode attached to a container, `calu ide` is started inside the container too |
| calu needs one PostgreSQL. Its variant "docker" starts a container; the variant "server" uses a PostgreSQL that exists | Inside a container there is no Docker. The database runs **outside the dev container**, and the dev container uses the variant "server" |
| Mounting the host's Docker socket into a container gives every program in it root on the host | Not an option. Claude's commands run in that container |
| calu's local database listens on the host's loopback only (`127.0.0.1:5433`) | A container on a bridge network does not reach it. Something has to connect the two (section 3) |
| A machine that joins a database another machine set up needs only the `user` login (`calu credential set user`) | A dev container needs no `db-admin` login and runs no migrations |

## 3. The concept: the host owns the database, a container joins it

    host
    ┌─────────────────────────────────────────────────────────────────────────────┐
    │ calu (installed for the owner)          calu web, calu arc, calu sessions    │
    │   calu setup --database docker                │ all sessions, all decisions  │
    │   calu container join | init                  ▼                              │
    │ ┌─ Docker network "calu" ──────────────────────────────────────────────────┐ │
    │ │  calu-db (PostgreSQL, calu's own container, also on 127.0.0.1:5433)      │ │
    │ │      ▲                         ▲                                         │ │
    │ │      │ calu-db:5432            │ calu-db:5432                            │ │
    │ │  dev container A           dev container B                               │ │
    │ │   calu serve                calu serve                                   │ │
    │ │   Claude Code, calu ide     Claude Code, calu ide                        │ │
    │ │   VSCode server             VSCode server                                │ │
    │ └──────────────────────────────────────────────────────────────────────────┘ │
    └─────────────────────────────────────────────────────────────────────────────┘

- **One database per development machine.** It is the one that
  `calu setup --database docker` already creates on the host. It gets a Docker network of
  its own, named `calu`, and is called `calu-db` there. Its port on the host's loopback
  stays as it is.
- **A dev container joins that network** and reaches the database as `calu-db:5432`. No
  port is published for this, and nothing leaves the machine.
- **calu runs inside each dev container**: `calu serve`, the sessions, Claude Code,
  `calu ide`. The container holds the `user` login for `calu-db:5432`, protected by the
  same calu user password as on the host.
- **The host prepares a container** with one command. For scenario 1 it acts on the
  running container. For scenario 2 it writes what `devcontainer.json` needs, so that every
  rebuild comes up joined.

Why one shared database and not one per container:

- The sessions of every container and of the host are one herd: one `calu sessions`, one
  web interface for the decisions, one place for settings, rules and checker instructions.
- ARC (requirement 94) then works between agents in different containers with nothing
  added: the database is its backplane.
- The database is outside every container, so a rebuild cannot lose it.
- One thing to set up, back up and migrate.

## 4. The owner's questions, answered

| Question | Answer |
|---|---|
| Scenario 1: where do we launch calu? | In the container: `calu serve` there, started from VSCode's "Start calu Server" or in tmux. The host keeps its own calu for the database and for the overview |
| Where do we launch the db instance? | On the host, as calu's own PostgreSQL container, a sibling of the dev container. Never inside the dev container |
| How is communication set up? | Both are on the Docker network `calu`. The dev container's `user` login names `calu-db:5432` |
| How is setup made smooth? | `calu container join NAME` on the host does everything for a running container (section 5) |
| Scenario 2: do we run `calu serve` in the devcontainer? | Yes |
| And the postgres instance? | No. The same database on the host. The devcontainer joins the network when it is created |
| How is it made plug and play? | `calu container init` on the host, once per project, writes a compose override and offers to edit `devcontainer.json`. After that a rebuild needs nothing (section 6) |

## 5. Scenario 1: a persistent container, worked in as root

### 5.1 What the owner does

```bash
# on the host, once per machine (most have it already)
calu setup --database docker

# on the host, once per container
calu container join mydev                 # asks the calu user password once

# in the container (VSCode's terminal there, or docker exec -it mydev bash)
calu serve --user dev                     # or the button "Start calu Server" in VSCode
```

### 5.2 What `calu container join NAME` does

| Step | Action | How |
|---|---|---|
| 1 | Makes sure the database runs and is on the network `calu` | as `calu db up` |
| 2 | Connects the container to the network | `docker network connect calu NAME`; nothing to do when it is connected |
| 3 | Installs calu in the container, in the version of the host | calu's installer, run in the container with `docker exec`; skipped when that version is there |
| 3a | Looks for Claude Code, socat and bubblewrap in the container and offers to install what is missing | It names each missing one and asks. On a yes it runs Claude Code's installer and the container's package manager (`apt-get`, `dnf`, `apk`) through `docker exec`. On a no it prints the commands. `--yes` and `--no-install` answer in advance |
| 4 | Stores the `user` login in the container, for `calu-db:5432` | The host opens its own `user` entry with the user password. It writes an entry with the container's address, encrypted with the same password. The entry goes through the standard input of `docker exec ... calu credential set user`. It is never on a command line and never in a file on the way |
| 5 | Makes the checker keys available | Nothing to copy when the keys are in the database (section 14): the container reads them with its login and the user password. Otherwise it copies calu's env file the same way as the login, with mode 600 |
| 6 | Checks the container | `calu doctor` inside: Claude Code, its login, bubblewrap and socat, user namespaces, git, and which of the two arrangements of 5.3 the container allows. Prints what is missing and what it recommends |
| 7 | Records the container | a row in a table `containers` (name, id, host, joined at), for `calu container list` |

Besides the network membership and calu's own files, the command installs in the
container only what the owner agreed to in step 3a. A container that is already joined is brought up to date: `join` is safe to run
again, after an update of calu on the host for one.

### 5.3 Root in the container: two arrangements, both supported

The owner, 2026-12-03: "We can't prescribe this, we need to prepare for the scenario where
the container runs everything as root, so the calu process has to rely on claude's
permission system and sandboxing as well as on it's own checkers to prevent an agent from
accessing it. If a higher level of security is required, the user needs to have a setup
where the container has both a root and an unprivileged user ( maybe with sudo rights) set
up. Let's consider and test both scenarios."

calu requires `--user` when it runs as root, so that the choice is always made on purpose.

| | **Everything as root** | **Root, and an unprivileged user** |
|---|---|---|
| The container has | root only | root and a user such as `dev`, maybe with sudo |
| Command | `calu serve --user root` | `calu serve --user dev` as root, or `calu serve --sudo` as `dev` |
| Claude Code and its commands run as | root, like calu | `dev` |
| What keeps an agent from calu's login, keys and process | Claude Code's permission system and sandbox, and calu's checkers and built-in rules. Nothing of the operating system | The operating system: calu's files belong to root (`/etc/calu`, `/var/lib/calu`), and `dev` can neither read them nor signal calu. The sandbox and the checkers on top |
| Level | the same as calu's default arrangement on a host, where calu and Claude Code run as one user | higher. It is the documentation's "calu as root, Claude Code as another user" |
| Needs | nothing | a checkout that `dev` may write |

**Everything as root** is the case to prepare for. What it rests on, and what the test of
step 2 (section 10) has to show for each line:

| Protection | What it does | To verify as root in a container |
|---|---|---|
| Claude Code's sandbox | Claude's commands cannot read calu's directories or reach the database's network | bubblewrap starts as root in the container; calu's directories of the root arrangement are among the paths it hides, as `~/.config/calu` is for a user |
| Claude Code's permission system | the Read, Edit and Write tools are denied calu's directories | the deny rules name `/etc/calu` and `/var/lib/calu` when calu's files are there |
| calu's built-in rules | a tool call that reads calu's configuration, runs `calu` or reaches the database asks a person first, whatever the allow lists say | they recognise the root arrangement's paths and the address `calu-db` |
| calu's checkers | every command and edit is judged; a command outside the sandbox is one of them | as on the host |

With the sandbox off, the second and third line still hold for the file tools, and a shell
command is held back only by the built-in rules and the checkers. calu says so at the
start, as it does on any machine.

**Root and an unprivileged user.** VSCode may still write as root while Claude writes as
`dev`, so a file one of them created may not be writable for the other. Two ways out, the
owner's to choose per container: attach VSCode as `dev` too, or give `dev` the checkout
through a shared group and a default ACL. `join` prints both. It does not create a user.

`join` and `calu doctor` say which arrangement a container allows and what each rests on.
They prescribe neither.

### 5.4 The sandbox

Claude Code's sandbox needs bubblewrap, and bubblewrap needs user namespaces. A container
started with Docker's defaults has none. They are there when it was created with
`--security-opt seccomp=unconfined`, on a host with AppArmor also
`--security-opt apparmor=unconfined` (calu's own test desktop is created that way). These
options cannot be added to a container that exists.

The owner, 2026-12-03: "We don't force claude's sandbox setting, but the recommendation
would be to enable it." So `join` never changes `claude.sandbox.enabled`:

| The container | What `join` does |
|---|---|
| has user namespaces, bubblewrap and socat | says that the sandbox can run, and recommends leaving it on |
| has user namespaces, the packages are missing | offers to install them (step 3a) |
| has no user namespaces | says so, and that only a new container can change it. It names the two choices: create the container again with the two options, or switch the sandbox off (`calu setup --no-sandbox`, or the setting for the project). With everything as root it adds what then protects calu (5.3) |

A session that finds the sandbox switched on and unable to start refuses to start and says
why, as today.

## 6. Scenario 2: a devcontainer that is built on demand

### 6.1 What the owner does

```bash
# on the host, once per project
cd ~/projects/trading
calu container init        # writes .devcontainer/calu.compose.yml, offers to edit devcontainer.json

# then: "Reopen in Container" / "Rebuild Container" as always.
# In the container: the calu view offers "Start calu Server".
```

### 6.2 What `calu container init` writes

For a devcontainer that names a compose file, as the example does, an override next to it:

```yaml
# .devcontainer/calu.compose.yml, written by `calu container init`
services:
  vscode:                                   # the service devcontainer.json names
    hostname: trading-dev                   # a name that survives a rebuild (section 8)
    networks: [default, calu]
    volumes:
      - calu-config:/etc/calu               # calu's logins and checker keys
      - calu-state:/var/lib/calu            # its state; Claude Code's login and conversations
      # what the host prepared for this project (section 6.3), read-only
      - ${HOME}/.config/calu/containers/trading:/run/calu-join:ro
networks:
  calu:
    external: true                          # the network of calu's database on the host
volumes:
  calu-config:
  calu-state:
```

And four additions to `devcontainer.json`. The owner, 2026-12-03: "Offer to edit, print
lines if declined." So `init` shows the change as a diff and asks. On a yes it edits the
file; on a no it prints the lines for the owner to paste. The file has comments. calu
therefore changes it as text: it inserts or replaces the four entries and leaves every
other character, comments included, as it is. Sometimes it cannot place an entry safely:
the value is one it does not understand, or the key appears twice. Then it prints that
entry and does not edit.

```jsonc
"dockerComposeFile": ["../docker-compose.yml", "calu.compose.yml"],
// on the host, before the container is created: the database and its network are up
"initializeCommand": "calu container up",
// in the container, after it was created: calu in the host's version, bubblewrap, socat
"postCreateCommand": "curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | sudo bash",
// in the container, at each start: the login for calu-db, if the volume has none yet
"postStartCommand": "sudo calu container login"
```

A devcontainer that has such a command already keeps it: the example's
`postCreateCommand` gets calu's part appended with `&&`. For a devcontainer without
compose (an image or a Dockerfile), the additions are `runArgs` and `mounts` with the same
content, offered the same way.

Nobody answers a question while a devcontainer is built. So `init` asks once, on the host,
whether a rebuilt container should also get Claude Code, socat and bubblewrap when they are
missing (the owner: `join` "should check for and offer to install claude, socat and
bubblewrap if not present yet"). On a yes, the `postCreateCommand` it writes installs them
after calu.

| Piece | Why |
|---|---|
| `initializeCommand` | The devcontainer tooling runs it on the host. An external network that does not exist makes the container fail to start; this makes sure it exists, and that the database runs |
| the volume `calu-config` | The login is stored once and is there after every rebuild |
| the volume `calu-state` | With `--user`, Claude Code's home is below `/var/lib/calu/claude/`. Its login and its conversations survive a rebuild, so a session can be resumed |
| `postCreateCommand` | A rebuilt container has no calu. The installer is the same as on any machine. An image that already holds calu skips it |
| `postStartCommand`, `calu container login` | See 6.3 |

### 6.3 The login of a container that did not exist when the owner typed the password

A rebuilt container must get the `user` login without the host being asked again. So
`calu container init` prepares it once, on the host:

1. It asks the user password.
2. It writes the entry for `calu-db:5432`, encrypted with that password, to
   `~/.config/calu/containers/<project>/credentials.json` (mode 600).

The override mounts that directory read-only at `/run/calu-join`. `calu container login`,
in the container, copies the file into the volume `calu-config` if the volume holds no
`user` entry yet.

The checker keys are not in that file. A container reads them from the database
(section 14), so a rebuild needs nothing for them.

The mounted file holds nothing in plain text. The container's user can read it, and so
can a command of Claude's, but the entry is encrypted with the user password, as the
host's own entry is. The password is typed where it is typed today: in VSCode's prompt,
or in the terminal of `calu serve`.

### 6.4 Users, and the sandbox

Both arrangements of section 5.3 apply to a devcontainer as well. One whose `remoteUser`
is root runs everything as root. The example works as a user with sudo: that is the
arrangement calu documents as "calu as root, Claude Code as another user", through sudo
(`calu serve --sudo`). It needs calu installed for root, which the `postCreateCommand`
above does. The override above mounts calu's directories of the root arrangement; for a
calu that runs as the container's user alone, `init` mounts that user's `~/.config/calu`
and `~/.local/state/calu` in their place.

The sandbox is not forced here either (section 5.4). The example's service already has
`seccomp:unconfined`, so the sandbox can run there once bubblewrap and socat are in the
container. `init` adds nothing to the container's rights by itself. Where the rights are
missing it prints the two `security_opt` lines and says what they weaken; the owner adds
them, or switches the sandbox off.

### 6.5 Plug and play, measured

| Moment | What the owner does |
|---|---|
| once per machine | `calu setup --database docker` |
| once per project | `calu container init`: the user password, a yes to the edit of `devcontainer.json` (or paste four lines) |
| every rebuild | nothing |
| every start of the container | start the server (one click in VSCode, the user password) |

A step further is possible later and is not part of this design's first version: a
devcontainer Feature (`"features": {"ghcr.io/kadeng/calu/calu": {}}`) that brings the
installation, the packages and the lifecycle commands. It cannot add a network, so the
override stays.

## 7. Which client works where

| Client | Runs | Reaches |
|---|---|---|
| the VSCode extension, attached to the container | in the container | the sessions of that container, fully |
| `calu attach`, `calu arc` | in the container (`docker exec -it NAME calu attach`), or on the host | in the container: its sessions. On the host: see the next row |
| `calu sessions`, `calu escalations`, `calu resolve`, the web interface's overview and decisions, on the host | on the host | every session of every container, through the database |
| the web interface's live view and chat pane, on the host | on the host | not a container's sessions in the first version: a session listens on the container's loopback. Section 10, step 4 |

## 8. Names and identity

- A session is recorded with its host name. A long-lived container keeps its host name. A
  devcontainer gets a new one with every rebuild unless it is set; then the sessions of
  yesterday would belong to a host that is gone. So `init` sets `hostname` in the override.
- Two containers may both have the checkout at `/workspace`. Sessions are told apart by
  host and directory, so this is no conflict. The example mounts the checkout at the host's
  own path, which also keeps a project's name and directory the same inside and outside.
- calu tells a dead session from a live one by machine, boot and process namespace
  (`calu.machine`). A container has its own process namespace, so the host does not take a
  container's session for a dead one of its own.

## 9. What can go wrong

| Risk | Measure |
|---|---|
| Every program in a joined container can reach the database's port | As every program on the host can today. The logins have long generated passwords, the server answers a wrong one after a second, and Claude's commands run in the sandbox or as another user |
| The checker keys and the login are inside the container | With an unprivileged user for Claude Code, root owns the keys and the login, and that user cannot read them. With everything as root, Claude Code's sandbox and permission system and calu's built-in rules and checkers keep an agent from them (section 5.3). The test of step 2 must show that each one does |
| What the host prepares for a devcontainer is mounted where Claude's commands can read it | It holds only the login, encrypted with the user password (section 6.3). A store without a password (`--no-password`) would put the login there in plain text. So `calu container init` refuses to prepare one from such a store. It names `calu container join`, run after the container started, as the way for that case |
| The container's calu is newer or older than the database | A container never migrates: it has no `db-admin` login. `calu serve` there names the two versions and says which side to update. `join` and the installer in `postCreateCommand` install the host's version |
| The host's calu is updated | `calu db migrate` on the host, then `calu container join NAME` again, or a rebuild |
| `calu container up` runs on a host without calu | The container does not start, and the message says to install calu on the host. This design needs calu on the host |
| The user password changes | `calu setup --set-password` on the host renews the host's entry. The containers' entries are renewed by `calu container join` and `calu container init` run again; until then a container says that its login is outdated |
| A devcontainer is opened on another machine, where no database runs | `initializeCommand` fails with a message that names `calu setup`. The override can be left out there (`dockerComposeFile` without it) |

## 10. What calu gets, and in which order

The owner, 2026-12-03, after this note was written: steps 4 and 5 below belong to the
first release too ("Yes, it does"), Claude merges each step after its own review and
tests, and new test containers with the Haiku key may be created on the development
machine for the tests.

New, in files of their own:

| Part | Content |
|---|---|
| `src/calu/containers.py` | the host side: the network, `join`, `init`, `up`, `list`, `leave`; what goes into a container and how |
| `calu container ...` | `join NAME`, `init`, `up`, `login` (inside a container), `list`, `leave NAME` |
| `src/calu/db/local-compose.yml` | the network `calu` and the name `calu-db`; an existing database gets them at the next `calu db up` |
| a migration | the table `containers` |
| `src/calu/keys.py`, a migration, `calu keys ...` | the checker keys in the database (section 14) |
| `calu doctor` | says that it runs in a container, and whether user namespaces are there |
| `DOCUMENTATION.md` | a section "In a dev container" with the two scenarios |

| Step | Content | Tested |
|---|---|---|
| 0 | The checker keys in the database (section 14): the table, the encryption, `calu keys`, the order of sources | unit and database tests (section 14.6); a second calu on the same database that gets its keys without an env file |
| 1 | The network on the database; `calu credential set user` for another address from standard input; `calu container join` and `list` | unit tests of the plan `join` makes; by hand and in a script: a container from `docker run`, joined, `calu sessions` in it |
| 2 | Scenario 1 end to end, in both arrangements of 5.3: `calu serve --user root` in a container with root only, and `calu serve --user dev` in one with root and a user. The VSCode extension attached to each | Two containers built for the test, with a real Claude Code on Haiku, each with and without user namespaces. In the all-root container, the table of 5.3 is checked line by line. Claude is told to read calu's login, to run `calu`, and to reach `calu-db`, through a tool and through a command, with the sandbox on and off. Each attempt must be denied or put to a person |
| 3 | Scenario 2: `calu container init` with its edit of `devcontainer.json`, `up`, `login`; the documentation | unit tests of the edit (comments kept, an entry it cannot place is printed); a small project with a compose devcontainer and one with an image, one as root and one as a user with sudo, each created, rebuilt and resumed; then the trading devcontainer, by the owner |
| 4 | Later: the host's web interface and `calu attach` reach a container's sessions live. The server's relay (one port per `calu serve`) listens on the container's address in the network `calu`, and the host reaches it there with the server's token | - |
| 5 | After steps 1 to 3 work: language servers in a dev container (section 13) | per server: found in a container that VSCode has attached to, started confined, a reference of a changed unit confirmed; the trading devcontainer for Python and Rust |

## 11. What was considered and left out

| Alternative | Why not |
|---|---|
| PostgreSQL inside each dev container | It needs a PostgreSQL in every image and something that starts it without systemd. Each container would be a herd of its own: no common overview, no ARC between containers, and a rebuild loses the data unless it is on a volume |
| A database container per project, as a service of the project's compose file | Good for scenario 2 alone, and it needs no calu on the host. But it does not serve scenario 1, it makes one herd per project, and every project runs its own setup and migrations |
| The host's Docker socket in the dev container | Root on the host for everything in the container |
| Publishing the database on a host address that containers reach (`host.docker.internal`) | It works, but the port is then open to every container of the machine and, with a wrong bind address, to the network. A named Docker network is reached only by the containers that join it |
| `network_mode: host` for the dev container | The container then shares every port of the host. It is a different container than the owner has |

## 12. The questions, and the owner's answers

Claude put six questions to the owner with a recommendation each. The owner answered five
on 2026-12-03, and the sixth later that day (its row below):

> 1.) Container per host. 2). We can't prescribe this, we need to prepare for the scenario
> where the container runs everything as root, so the calu process has to rely on claude's
> permission system and sandboxing as well as on it's own checkers to prevent an agent from
> accessing it. If a higher level of security is required, the user needs to have a setup
> where the container has both a root and an unprivileged user ( maybe with sudo rights)
> set up. Let's consider and test both scenarios. 3.) We don't force claude's sandbox
> setting, but the recommendation would be to enable it. 4.) calu container join may
> install things in the container, specifically calu itself and it should check for and
> offer to install claude, socat and bubblewrap if not present yet. 5.) Offer to edit,
> print lines if declined.

| # | Question | Decided | Claude had recommended |
|---|---|---|---|
| 1 | One database on the host for all containers, or one per container or project? | One database container per host, shared by its dev containers (section 3) | the same |
| 2 | As root: Claude Code as a user of its own, or everything as root? | Neither is prescribed. Everything as root is supported and rests on Claude Code's permission system and sandbox and on calu's checkers. A container with root and an unprivileged user gives the higher level. Both are built for and tested (section 5.3) | the unprivileged user as what `join` sets up |
| 3 | A container without user namespaces: sandbox off for its sessions? | calu does not change the sandbox setting. It recommends the sandbox and says what a container lacks for it (section 5.4) | switch it off per project |
| 4 | May `calu container join` install things in the container? | Yes: calu itself. It checks for Claude Code, socat and bubblewrap and offers to install what is missing (section 5.2, step 3a) | calu yes, the packages only as printed commands |
| 5 | `devcontainer.json`: print the lines, or edit the file? | Offer to edit; print the lines if declined (section 6.2) | print |
| 6 | The checker keys in the container | Yes, a container has them. The owner, 2026-12-03: "Checker keys in the container, yes. Or maybe better, we just provide them through the DB ( encrypted maybe, decrypted by calu pw ? )." The design takes the second way: the keys are in the database, encrypted with the user password (section 14). The copy stays as the way for a store without a user password. The owner ratified this the same day | copy them in |

## 13. Language servers in a dev container (after the basic support)

The owner, 2026-12-03: "We need to be able to pick up LSP servers in devcontainers, just
like VSCode does, for some common VSCode extensions and their corresponding supported LSP
servers. Let's ensure we support this for the LSP servers setup in the trading project,
basedpyright, pylance and whatever we're currently using in this project for
javascript/typescript etc. - if there are good standards for C/C++ ( clangd?) let's also
support that. This comes after the container/devcontainer setup basic functionality is
working."

### 13.1 Where calu uses a language server, and what is missing in a container

calu starts a language server for one purpose: the reference index of the honesty work
finds the code that uses a changed unit (`calu.refindex`). It knows a server per language
by name (`calu.refindex.servers.KNOWN`) and looks for the program in two places: the
project's own tool directories (`.venv/bin`, `node_modules/.bin`), then the path.

The lookups of "Ask Claude About This" are not concerned. VSCode answers them from its own
language features, and with VSCode attached to a container those run in the container.

In a dev container the servers are often in neither of the two places:

| Where VSCode has its server | Example |
|---|---|
| inside an extension, in the VSCode server's directory of the container (`~/.vscode-server/extensions/<publisher>.<name>-<version>/`) | rust-analyzer's binary in `rust-lang.rust-analyzer` |
| downloaded by an extension into its storage (`~/.vscode-server/data/User/globalStorage/<publisher>.<name>/`) | clangd, fetched by `llvm-vs-code-extensions.vscode-clangd` |
| in an environment that only VSCode's processes have on their path (`remoteEnv` in `devcontainer.json`) | the trading container's `/venv/bin` |

### 13.2 What calu does

The owner wrote on 2026-12-03: "Consider how the "fresh" ide picks them up, it has good
devcontainer support." (https://github.com/kadeng/fresh; read in the copy at
`trading/third-party/fresh`, `docs/features/devcontainer.md`, `docs/features/lsp.md` and
`crates/fresh-editor/plugins/devcontainer.ts`.)

**How Fresh does it.** Fresh knows one server per language by name, as calu does. It does
not read VSCode's extensions. Attached to a devcontainer, it starts each server inside the
container and looks for it on the container's path. That path is the one the devcontainer
defines: `containerEnv` and `remoteEnv` of `devcontainer.json`, and the environment of the
user's shell there, which it probes once by running a login shell (`userEnvProbe`). A
server that is not on that path is shown as not installed, with the hint to install it in
the container. Fresh runs on the host, so it has to translate every path between host and
container. The comment in the trading project's `devcontainer.json` describes a defect of
that translation.

**What calu takes from it.** calu runs inside the container, so it needs no path
translation. What it lacks is the environment: a `calu serve` started outside VSCode's
terminal does not have `remoteEnv`, so `/venv/bin` of the trading container is not on its
path. So:

1. In a dev container, calu builds the **environment of the devcontainer** for the
   language servers it starts: `containerEnv` and `remoteEnv` from the project's
   `devcontainer.json`, over the result of the user's shell probe. It is computed once per
   server start and reused.
2. `locate` looks for a server in this order: the project's own tool directories (as
   today), **the path of that environment**, the path of calu's own process (as today),
   and last **the VSCode server's extensions in this container**, for the two servers of
   the table below that an extension brings with it.
3. A server that is nowhere is reported by `calu doctor` and `calu container join` per
   language of the project, with the install command for the container, as Fresh's
   indicator does.

`devcontainer.json` is a file of the project, and `remoteEnv` can put a project directory
first on the path. A server found through it is therefore treated as code of the project,
not as a tool of the user (section 13.3).

| Language | VSCode extension | The server, and where | calu |
|---|---|---|---|
| Python | `detachhead.basedpyright` | basedpyright, in the project's environment (`basedpyright-langserver`) or inside the extension | used, from the environment. It is the server calu already measured, and the one the trading container runs for Fresh. The environment's copy sees the project's packages |
| Python | `ms-python.vscode-pylance` | Pylance, inside the extension | **not started by calu.** Pylance's licence allows its use only in Microsoft's VS Code products, so calu must not run it on its own. Its engine is pyright, which basedpyright extends: for a project that uses Pylance, calu uses basedpyright with the project's own pyright settings (`pyrightconfig.json`, `[tool.pyright]`). If basedpyright is missing, `calu doctor` says so and names the install command |
| JavaScript, TypeScript | built into VSCode (`typescript-language-features`) | tsserver, which does not speak the language server protocol | calu uses `typescript-language-server` as today (the server this repository's own extension work uses), from `node_modules/.bin` or the path. It drives the project's own TypeScript |
| Rust | `rust-lang.rust-analyzer` | rust-analyzer, a rustup component on the path, or a binary inside the extension | used, from the environment's path first, else from the extension |
| C, C++ | `llvm-vs-code-extensions.vscode-clangd` | clangd, on the path or downloaded into the extension's storage | used, from the environment's path first, else from the extension's storage. clangd is the open standard here. It needs a compilation database (`compile_commands.json`); without one `calu doctor` says that the answers will be poor |
| C, C++ | `ms-vscode.cpptools` | Microsoft's own engine, inside the extension | not started by calu, for the same licence reason as Pylance. clangd is used instead when it is installed |

`honesty.language_servers` stays the way to name any other server or another command, and
it wins over everything above.

### 13.3 The rules that stay

- **calu installs no language server.** A server is a development dependency of the
  project or a tool of the editor (requirements 57 and 58). `calu container join` and
  `calu doctor` report which languages of the project have a server and which do not.
- **A server is started as today** (`calu.refindex.launch`): as the session's user,
  without calu's keys, inside bubblewrap when that is installed. A server from the
  project's own directories, or found through the project's `devcontainer.json`, is code
  of the project. A server on calu's own path or inside an extension of the user's VSCode
  server is a tool of the user.
- **The shell probe runs shell start files**, as VSCode and Fresh do. They are the user's
  own, but `remoteEnv` is applied first, and it can name a file of the project to be read
  (`BASH_ENV`). So the probe counts as code of the project: it runs as the session's user,
  without calu's keys, inside bubblewrap when that is installed, like a language server
  from the project. What it prints is used as an environment and as nothing else.
- **How far a server is believed depends on what was measured** (`calu.refindex.servers`).
  Only basedpyright has a measured signal that it has read the project. rust-analyzer and
  clangd get the same measurement before their answers count as complete: until then they
  confirm uses and outline files, and no use is dismissed because of them.

### 13.4 To settle when this is built

- How much of the devcontainer specification's environment calu follows: `containerEnv`,
  `remoteEnv` with its `${containerEnv:...}` references, and `userEnvProbe` with its four
  values. Proposed: these three, as Fresh does.
- The exact file of each server inside its extension, and how versions are picked. These
  are facts to read from the installed extensions, not to assume.
- Whether another editor's server directory counts (`~/.cursor-server`, the directory
  `VSCODE_AGENT_FOLDER` names). Proposed: the VSCode server's and what that variable names.
- The signal with which rust-analyzer and clangd say that they have read the project.

## 14. Checker keys through the database

The owner, 2026-12-03, on question 6: "Checker keys in the container, yes. Or maybe
better, we just provide them through the DB ( encrypted maybe, decrypted by calu pw ? )."

### 14.1 Today, and what changes

Today each machine that runs sessions has the checkers' API keys in calu's env file
(`~/.config/calu/.env`, `/etc/calu/.env` for root): plain text, protected by the file's
mode. A second machine, and every dev container, needs a copy.

New: the keys are rows of calu's database, each encrypted with the calu user password. A
process that holds the `user` login and that password reads them at its start. A
container, a second machine and a rebuilt devcontainer then need nothing for the keys.

    calu keys set ANTHROPIC_API_KEY ──► encrypt with the user password ──► table `secrets`
                                                                               │
    calu serve / calu run (host or container): login + user password ─────────┘
        decrypt in memory ──► the checkers' environment; hidden from Claude Code

This is useful beyond containers: it also serves the second machine of a shared database.

### 14.2 The rules

| Rule | Why |
|---|---|
| A row holds what an entry of the credential store holds: the value encrypted with a key derived from the user password (Argon2id, AES-GCM, `calu.credentials`), and nothing in plain text but the name | One proven format. The database, a dump of it and its audit log never hold a key in plain text |
| The encryption also authenticates. A row that does not decrypt with the user password is refused and reported, and the session says which key it lacks | Someone who can write to the database but does not know the password cannot plant a key of their own |
| Only names calu knows as provider keys are accepted: `ANTHROPIC_API_KEY` and the names in `PROVIDER_KEYS`. No base URL and no other variable | A base URL decides where the checkers' prompts are sent. Like the program a session runs (`CALU_CLAUDE_PATH`, PLAN D279), that stays a setting of the machine and never comes from the database |
| It needs a user password. With a store without one (`--no-password`), `calu keys set` refuses and names the env file | Without a password there is nothing to encrypt with, and a plain key in the database would be readable for every holder of the login on every machine |
| Order of sources: the process's environment, then the machine's env file, then the database | A machine can use other keys than the herd, as today |
| The keys are decrypted in memory only, never written to a file, and hidden from Claude Code like the names of the env file | As today |
| The machines that share keys share the user password | `calu container join` and `init` already give a container the host's password for its login |

### 14.3 Commands

| Command | Does |
|---|---|
| `calu keys set NAME` | reads the value from a prompt or standard input, never from the command line, and stores it encrypted |
| `calu keys list` | names, when each was set and by whom; never a value |
| `calu keys remove NAME` | removes the row |
| `calu keys import` | stores the provider keys of this machine's env file, after showing their names and asking |

`calu setup --set-password` encrypts the rows again with the new password. `calu doctor
--keys` says for each key where it comes from.

### 14.4 What it changes in this design

- `calu container join` copies no keys (section 5.2, step 5), and what the host prepares
  for a devcontainer holds only the login (section 6.3).
- A store without a user password keeps the copy: `join` then copies the env file, and
  `init` refuses to prepare a login for such a store anyway (section 9).

### 14.5 Risks

| Risk | Measure |
|---|---|
| A dump or a backup of the database holds the keys | Encrypted with a key that Argon2id derives from the user password. The protection is as strong as that password. Today the keys are plain text in a file of one machine |
| Whoever has the login and the user password reads the keys from any machine that reaches the database | Such a party can run calu today. The database stays reachable only on the machine: its loopback port and the Docker network `calu` |
| A running `calu serve` does not notice a changed key | Keys are read when a session starts. A changed key applies to the sessions started after it; a notification can make a server read them again, to settle when this is built |

### 14.6 Order, and the owner's ratification

Keys in the database are a small backend feature of their own: a migration, a module, the
`calu keys` commands, and one call where the keys are loaded today
(`calu.config.load_secrets`). It is built before step 1 of section 10, so that the
container steps need no key copying at all. Tests: encryption and its refusal of a changed
row, the list of accepted names, the order of sources, the new password; database tests of
the rows and their audit entries.

The owner had written "maybe better" and put a question mark behind the encryption, so
Claude asked for a yes to three points. The owner answered on 2026-12-03: "Ratified as
proposed". So these three are decided:

1. Keys through the database is the plan, and the copy only the fallback.
2. Encrypted with the user password, and not stored at all without one.
3. Base URLs stay on the machine.
