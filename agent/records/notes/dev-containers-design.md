# Persistent dev containers: design (requirement 96)

Not built. This note is the concept the owner asked for on 2026-12-03. The questions that
wait for the owner are in section 12.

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
| How is it made plug and play? | `calu container init` on the host, once per project, writes a compose override and names the lines for `devcontainer.json`. After that a rebuild needs nothing (section 6) |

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
| 4 | Stores the `user` login in the container, for `calu-db:5432` | The host opens its own `user` entry with the user password. It writes an entry with the container's address, encrypted with the same password. The entry goes through the standard input of `docker exec ... calu credential set user`. It is never on a command line and never in a file on the way |
| 5 | Copies calu's env file with the checker keys | the same way, with mode 600 |
| 6 | Checks the container | `calu doctor` inside: Claude Code, its login, bubblewrap and socat, user namespaces, git. Prints what is missing and the command for it |
| 7 | Records the container | a row in a table `containers` (name, id, host, joined at), for `calu container list` |

The command changes nothing but the network membership and files of calu's own inside the
container. A container that is already joined is brought up to date: `join` is safe to run
again, after an update of calu on the host for one.

### 5.3 Root in the container

The owner works as root there. calu refuses to start Claude Code as root by accident:
`--user` is required when calu runs as root. Two arrangements:

| Arrangement | Command | Protection | Needs |
|---|---|---|---|
| **A. Claude Code as a user of its own** (recommended) | `calu serve --user dev` (or a uid, `--user 1000`) | calu, its logins and the checker keys belong to root (`/etc/calu`, `/var/lib/calu`). Claude Code and its commands run as `dev` and cannot read them. This holds without bubblewrap | a user `dev` in the container (`join` offers to create one), and a checkout that `dev` may write |
| B. Everything as root | `calu serve --user root` | none between Claude and calu: a command of Claude's can read calu's login and decide its own escalations, unless the sandbox is on | nothing. calu warns at the start, as it does today |

The file ownership is the price of A. VSCode writes as root, Claude as `dev`, so a file
one of them created may not be writable for the other. Two ways out, both the owner's to
choose per container: attach VSCode as `dev` too (`remoteUser` in an attached container's
configuration), or give `dev` the checkout through a shared group and a default ACL. `join`
prints both.

### 5.4 The sandbox

Claude Code's sandbox needs bubblewrap, and bubblewrap needs user namespaces. A container
started with Docker's defaults has none. They are there when it was created with
`--security-opt seccomp=unconfined`, on a host with AppArmor also
`--security-opt apparmor=unconfined` (calu's own test desktop is created that way). These
options cannot be added to a container that exists.

| The container | What `join` sets |
|---|---|
| has user namespaces, bubblewrap and socat | the sandbox stays on |
| has user namespaces, the packages are missing | prints the install command; the sandbox stays on |
| has no user namespaces | says so, says that only a new container can change it, and recommends arrangement A, where the separation comes from the operating system. The sandbox is off for sessions of this container only (question 3) |

## 6. Scenario 2: a devcontainer that is built on demand

### 6.1 What the owner does

```bash
# on the host, once per project
cd ~/projects/trading
calu container init        # writes .devcontainer/calu.compose.yml, prints the lines below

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

And four additions to `devcontainer.json`, printed for the owner to paste (the file has
comments, so calu does not rewrite it):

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
compose (an image or a Dockerfile), `init` prints `runArgs` and `mounts` with the same
content.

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
3. It adds the content of calu's env file, with the checker keys, as a second entry of
   that file, encrypted with the same password.

The override mounts that directory read-only at `/run/calu-join`. `calu container login`,
in the container, copies the file into the volume `calu-config` if the volume holds no
`user` entry yet. The first `calu serve` there has the password: it writes the env file
from the second entry into calu's own directory, which belongs to root.

The mounted file holds nothing in plain text. The container's user can read it, and so
can a command of Claude's, but both entries are encrypted with the user password, as the
host's own entries are. The password is typed where it is typed today: in VSCode's
prompt, or in the terminal of `calu serve`.

### 6.4 Users, and the sandbox

The example works as a user with sudo. That is the arrangement calu documents as "calu as
root, Claude Code as another user", through sudo: `calu serve --sudo`. It needs calu
installed for root, which the `postCreateCommand` above does.

The example's service already has `seccomp:unconfined`, so the sandbox can run there once
bubblewrap and socat are in the image. `init` adds nothing to the container's rights by
itself. Where the rights are missing it prints the two `security_opt` lines and says what
they weaken; the owner adds them or leaves the sandbox off (section 5.4).

### 6.5 Plug and play, measured

| Moment | What the owner does |
|---|---|
| once per machine | `calu setup --database docker` |
| once per project | `calu container init`, paste four lines |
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
| The checker keys and the login are inside the container | In arrangement A and with `--sudo` they belong to root, as on the host. In arrangement B they are readable for Claude's commands; calu says so at the start |
| What the host prepares for a devcontainer is mounted where Claude's commands can read it | It holds only entries encrypted with the user password (section 6.3). A store without a password (`--no-password`) would put the login and the keys there in plain text. So `calu container init` refuses to prepare one from such a store. It names `calu container join`, run after the container started, as the way for that case |
| The container's calu is newer or older than the database | A container never migrates: it has no `db-admin` login. `calu serve` there names the two versions and says which side to update. `join` and the installer in `postCreateCommand` install the host's version |
| The host's calu is updated | `calu db migrate` on the host, then `calu container join NAME` again, or a rebuild |
| `calu container up` runs on a host without calu | The container does not start, and the message says to install calu on the host. This design needs calu on the host |
| The user password changes | `calu setup --set-password` on the host renews the host's entry. The containers' entries are renewed by `calu container join` and `calu container init` run again; until then a container says that its login is outdated |
| A devcontainer is opened on another machine, where no database runs | `initializeCommand` fails with a message that names `calu setup`. The override can be left out there (`dockerComposeFile` without it) |

## 10. What calu gets, and in which order

New, in files of their own:

| Part | Content |
|---|---|
| `src/calu/containers.py` | the host side: the network, `join`, `init`, `up`, `list`, `leave`; what goes into a container and how |
| `calu container ...` | `join NAME`, `init`, `up`, `login` (inside a container), `list`, `leave NAME` |
| `src/calu/db/local-compose.yml` | the network `calu` and the name `calu-db`; an existing database gets them at the next `calu db up` |
| a migration | the table `containers` |
| `calu doctor` | says that it runs in a container, and whether user namespaces are there |
| `DOCUMENTATION.md` | a section "In a dev container" with the two scenarios |

| Step | Content | Tested |
|---|---|---|
| 1 | The network on the database; `calu credential set user` for another address from standard input; `calu container join` and `list` | unit tests of the plan `join` makes; by hand and in a script: a container from `docker run`, joined, `calu sessions` in it |
| 2 | Scenario 1 end to end: `calu serve --user` in a joined container, the VSCode extension attached to it | a container built for the test, with a real Claude Code on Haiku; the sandbox with and without user namespaces |
| 3 | Scenario 2: `calu container init`, `up`, `login`; the documentation | a small project with a compose devcontainer and one with an image, each created, rebuilt and resumed; then the trading devcontainer, by the owner |
| 4 | Later: the host's web interface and `calu attach` reach a container's sessions live. The server's relay (one port per `calu serve`) listens on the container's address in the network `calu`, and the host reaches it there with the server's token | - |

## 11. What was considered and left out

| Alternative | Why not |
|---|---|
| PostgreSQL inside each dev container | It needs a PostgreSQL in every image and something that starts it without systemd. Each container would be a herd of its own: no common overview, no ARC between containers, and a rebuild loses the data unless it is on a volume |
| A database container per project, as a service of the project's compose file | Good for scenario 2 alone, and it needs no calu on the host. But it does not serve scenario 1, it makes one herd per project, and every project runs its own setup and migrations |
| The host's Docker socket in the dev container | Root on the host for everything in the container |
| Publishing the database on a host address that containers reach (`host.docker.internal`) | It works, but the port is then open to every container of the machine and, with a wrong bind address, to the network. A named Docker network is reached only by the containers that join it |
| `network_mode: host` for the dev container | The container then shares every port of the host. It is a different container than the owner has |

## 12. Questions for the owner

Each has a recommendation; the design above assumes it.

1. **One database on the host for all containers, or one per container or project?**
   Recommended: one on the host. It gives one herd and lets ARC cross containers. The
   price: calu must be installed on the host.
2. **Scenario 1, root: Claude Code as a user of its own (arrangement A), or everything as
   root (B)?** Recommended: A as what `join` sets up, B allowed with calu's warning. A
   needs the checkout to be writable for that user.
3. **A container without user namespaces: sandbox off for its sessions only?** The
   setting `claude.sandbox.enabled` is global or per project today. Recommended: `join`
   and `init` register the container's checkout as a project and set it there, so the
   host's sessions keep the sandbox.
4. **May `calu container join` install calu and packages in the container?**
   Recommended: yes for calu itself, and only print the command for bubblewrap and socat
   (a package manager run by calu in a container it does not own is a surprise).
5. **`devcontainer.json`: print the four lines, or edit the file?** Recommended: print.
   The file has comments, and calu would have to rewrite it without losing them.
6. **The checker keys in the container:** `join` copies them in. For a devcontainer the
   host prepares an encrypted copy that the container takes over at its first start
   (section 6.3). Recommended as written. The alternative is that containers get no keys and their
   checkers call the models through the host, which calu cannot do today.
