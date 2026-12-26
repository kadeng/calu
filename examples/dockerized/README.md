# Calu in a long-running Docker container

This example creates a Docker container that keeps running, with one GitHub repository
mounted, and runs Calu and Claude Code inside it. The database stays on the host. It is a
way to try Calu without installing it next to your own work, and to keep the sessions of
several repositories apart, one container each.

`calu container create` does the container part of this from inside Calu, and `calu wizard`
guides through the whole setup with Claude, every command waiting for your approval
([Calu wizard](../../DOCUMENTATION.md#calu-wizard)). This example shows the same steps as a
shell script and commands you run yourself.

The image contains nothing of Calu or Claude Code: Ubuntu 24.04, uv, git, curl and tmux. Calu
is installed afterwards from the host, by `calu container join`, in the host's version. Claude
Code needs no installation of its own, because Calu starts the copy that comes with its Agent
SDK.

```
host: calu setup (the database), calu container join, calu sessions, calu web
 ├─ ~/projects/shop  (your checkout, cloned with your git)
 └─ Docker network "calu"
      calu-db (PostgreSQL) ◄── calu-db:5432 ──┐
                                              │
      container "calu-shop" (restart: unless-stopped)
        /projects/shop  = bind mount of ~/projects/shop
        runs (via docker exec): calu serve, Claude Code, calu start / attach
```

| File | Content |
|---|---|
| [`create-container.sh`](create-container.sh) | Asks for the container's name, the repository's URL and the path on the host; clones, builds the image, creates the container, and prints the next commands |
| [`src/calu/defaults/container/Dockerfile`](../../src/calu/defaults/container/Dockerfile) | Calu's image, the one the wizard builds too: Ubuntu 24.04 with uv 0.12.23 (the version Calu's installer pins), git, curl, tmux and tzdata. The build argument `CALU_USER` adds an unprivileged user |

## What you need on the host

- Docker, and your user in the `docker` group (`create-container.sh` runs without sudo).
- Calu, installed and set up with the local database in Docker
  ([installation](../../DOCUMENTATION.md#installation)):

  ```bash
  calu setup --database docker
  ```

- A key for the checkers, stored in the database, so that the container reads it from there
  with the user password and no file has to be copied into it
  ([keys in the database](../../DOCUMENTATION.md#keys-in-the-database)):

  ```bash
  calu keys set ANTHROPIC_API_KEY    # or: calu keys import, for the keys of your env file
  ```

## 1. Create the container

```bash
examples/dockerized/create-container.sh
```

It asks three questions:

| Question | Example | Used for |
|---|---|---|
| Name of the container | `calu-shop` | the container, its host name, and the volume `calu-shop-home` |
| URL of the GitHub repository | `https://github.com/you/shop` or `git@github.com:you/shop.git` | `git clone` on the host, with your own git and credentials, so private repositories work |
| Path of the checkout on the host | default `~/projects/shop` | the clone; mounted in the container as `/projects/<basename of the path>`, here `/projects/shop` |

An existing checkout of the same repository at that path is used as it is; any other content
there stops the script. Options give the answers in advance: `--name`, `--repo`, `--path`.
Two more options change the container: `--user NAME` ([section 6](#6-root-only-or-root-and-an-unprivileged-user))
and `--no-sandbox-support` ([section 7](#7-claude-codes-sandbox-and-what-it-costs)).

The container is started with `--restart unless-stopped` and `sleep infinity` as its only
process. It runs until you stop it (`docker stop calu-shop`) and comes back after a reboot of
the host. Everything else is started in it with `docker exec`.

## 2. Install Calu in it: `calu container join`

```bash
calu container join calu-shop
```

`join` asks for the calu user password once and then
([what join does](../../DOCUMENTATION.md#what-join-does)):

1. connects the container to the Docker network `calu`, where the database is `calu-db:5432`;
2. installs Calu in the container as root, in the version of the host's Calu (into
   `/usr/local/lib/calu`, the command into `/usr/local/bin`; the installer fetches its own
   pinned uv, it does not use the image's);
3. offers bubblewrap and socat for Claude Code's sandbox; answer yes (or pass `--yes`);
4. stores the database login in the container, encrypted with your user password;
5. runs `calu doctor` in the container and prints its report.

If your host's Calu was installed from a local checkout, the container cannot reach that
source; name a commit or branch it can download:

```bash
calu container join calu-shop --calu-ref main --calu-source https://github.com/kadeng/calu
```

## 3. Claude Code's login in the container

Once per container (the login is kept in the volume `calu-shop-home`):

```bash
docker exec -it calu-shop calu login --user root     # with --user dev in the second arrangement
```

It runs Claude Code's own login for that user. `calu login --user root --status` shows the
login.

## 4. Start the server in the container

```bash
docker exec -it calu-shop calu serve --user root --projects /projects
```

It asks for the calu user password and then serves sessions in `/projects` and below. Keep
this terminal open: Ctrl-C stops the server and its sessions, the container keeps running. To
keep the server running without a terminal, start that command inside `tmux` or `screen` on
the host.

Optional, once per repository: register it as a project, so that it gets its own settings and
network policy. A session in an unregistered folder reaches nothing on the network.

```bash
docker exec -it -w /projects/shop calu-shop calu project add . --name shop
```

## 5. Work with a session

In a second terminal, in the container:

```bash
docker exec -it -w /projects/shop calu-shop calu start     # a new session, full-screen client (add --user dev if the server has it)
docker exec -it -w /projects/shop calu-shop calu attach    # back to a running one
```

Detaching (Ctrl-D) leaves the session running in the server. [Working day to
day](../../DOCUMENTATION.md#working-day-to-day) describes the client.

On the host, the commands that need only the database see the container's sessions like
those of the host, because both use the same database:

```bash
calu sessions        # every session, the container's included
calu escalations     # steps that wait for a decision
calu resolve 12 allow
```

`calu web` on the host lists them too, with their history and escalations. Its live view of a
session does not reach into the container: each session and the server's relay listen on the
container's own loopback address, and `calu web` accepts no other address. For the live
stream, attach in the container as above.

## 6. Root only, or root and an unprivileged user

[Root in the container](../../DOCUMENTATION.md#root-in-the-container-two-arrangements)
describes the two arrangements. The script creates either.

| | Root only (default) | Root and an unprivileged user (`--user dev`) |
|---|---|---|
| Created with | `create-container.sh` | `create-container.sh --user dev` |
| Users in the image | root (the image's user `ubuntu` is removed) | root, and `dev` with your uid and gid on the host, without sudo |
| Server | `calu serve --user root --projects /projects` | `calu serve --user dev --projects /projects` (still started as root) |
| Claude Code's login | `calu login --user root` | `calu login --user dev` |
| A shell | `docker exec -it calu-shop bash` | `docker exec -it -u dev calu-shop bash` |
| The home in the volume `NAME-home` | `/root` | `/home/dev` |
| Protection of Calu's login and keys | Claude Code's sandbox and permission system, Calu's built-in rules and checkers | the operating system: `/etc/calu` and `/var/lib/calu` belong to root; the sandbox and the checkers on top |
| Files Claude creates in the checkout | belong to root on the host too; `sudo chown -R "$(id -u):$(id -g)" ~/projects/shop` gives them back | belong to you, because `dev` has your uid |

Start with root only to try things out. For longer work, the second arrangement is the safer
one, and its files in the checkout stay yours.

## 7. Claude Code's sandbox and what it costs

Claude Code's sandbox uses bubblewrap, and bubblewrap needs user namespaces and a `/proc` of
its own. A container with Docker's defaults allows neither. The script therefore creates the
container with:

| Option | Why |
|---|---|
| `--security-opt seccomp=unconfined` | Docker's seccomp profile forbids creating user namespaces |
| `--security-opt systempaths=unconfined` | Docker masks parts of `/proc`; bubblewrap then cannot mount a `/proc` of its own |
| `--security-opt apparmor=unconfined` | only where Docker uses AppArmor (Ubuntu hosts); Docker's AppArmor profile forbids the mounts bubblewrap makes |

**These options make the container less isolated from the host than a default one.** The
processes in it are no longer filtered by seccomp or confined by AppArmor, and they can read
`/proc` and `/sys` paths that Docker otherwise hides. What still keeps the agent in check is
Claude Code's sandbox and Calu's checkers. In the second arrangement, the unprivileged user
adds the operating system's protection.

With these options, bubblewrap with its own namespaces and `/proc` ran as root and as `dev`
on Docker 29 on an Ubuntu 24.04 host (kernel 6.8, with
`kernel.apparmor_restrict_unprivileged_userns = 1`). `calu container join` checks for user
namespaces and says whether the sandbox can run.

`--no-sandbox-support` creates the container without these options. Claude Code's sandbox
cannot start in it, and a session that finds the sandbox switched on refuses to start. Switch
it off for the project then:

```bash
calu config set claude.sandbox.enabled false --project shop
```

The options cannot be added to an existing container: create it again (section 8).

## 8. Updating, recreating, removing

| What | How |
|---|---|
| Calu on the host was updated | `calu db migrate`, then `calu container join calu-shop` again: it brings the container up to the host's version and changes nothing that is already right |
| A new calu user password | `calu container join calu-shop` again |
| Create the container again | `docker rm -f calu-shop`, then `create-container.sh` with the same name and path (it uses the existing checkout), then `calu container join` |
| Remove everything | `docker rm -f calu-shop && docker volume rm calu-shop-home`; the checkout on the host stays |

What survives what:

| | `docker stop` / `start`, a reboot | `docker rm` and a new container |
|---|---|---|
| The checkout | yes (it is on the host) | yes |
| Claude Code's login and conversations (in the volume `NAME-home`) | yes | yes, if the volume is kept |
| Calu's installation, its login and logs (`/usr/local/lib/calu`, `/etc/calu`, `/var/lib/calu`) | yes | no: run `calu container join` again |
| Sessions, steps, escalations, settings | yes (in the host's database) | yes |

## Security notes

- Membership in the `docker` group is equivalent to root on the host.
- Claude Code trusts every folder a session starts in. Mount only repositories you trust.
- Root in the container is not root on the host. Calu runs as root in the container, and in
  the first arrangement Claude Code does too. Section 7 says how far the sandbox options weaken
  the boundary between container and host.
