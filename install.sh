#!/usr/bin/env bash
# Install or update calu with one command line.
#
#   curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | sudo bash
#       as root: only root can change calu then. A coding agent runs as you, so it cannot
#       change the program that supervises it. `calu ... --sudo` needs this installation
#   curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | bash -s -- --without-root
#       for your own user, where you have no root: the agent can change calu then
#
# Options (after `bash -s --`, e.g. `... | sudo bash -s -- --with-sandbox`):
#   --ref REF        install this branch, tag or commit of calu (default: main)
#   --source URL     install from this git repository (default: the GitHub repository; run
#                    from a checkout without --source and --ref, the script asks, step 1a)
#   --without-root   install for your own user. Without this option the script needs root,
#                    except to update an installation your user has already
#   --with-sandbox   also install bubblewrap and socat for command sandboxing (root only)
#   --without-codalu do not build codalu (lib/codalu, Rust), the program `honesty.codalu.mode`
#                    needs. Without this option the script builds it (step 4b)
#   --with-codalu    fail when codalu cannot be built. Without this option a build that fails
#                    is a warning, because calu works without the program
#   --no-harnesses   do not offer to install standalone coding-harness CLIs (`claude`, `agy`)
#   --help           print this text
#
# What it does, in this order (each step is one function below):
#   1. check_system     Linux only; reads the options
#   1b. require_root    as a user without --without-root: stops and prints both commands,
#                       unless calu is installed for this user already; then it warns
#   2. need_tools       as root: installs curl and git with apt, dnf or zypper if missing
#                       (as a user: stops and names them if missing)
#   1a. choose_source   without --source and --ref: run from a git checkout
#                       (`bash ./install.sh`), it asks whether to install from the checkout's
#                       origin at the current branch (the default), from the checkout itself,
#                       or from the default repository. Read from a pipe, it cannot tell
#                       where it came from: it takes the default and says so
#   3. get_uv           uses the `uv` on PATH (as a user), or downloads uv UV_VERSION from
#                       its GitHub release and checks the archive's SHA-256 against the value
#                       written below before anything of it runs. A uv of that version that an
#                       earlier run left in the target directory (~/.local/bin, or
#                       /usr/local/lib/calu/bin as root) is used without a download or a check
#   4. install_calu     `uv tool install --reinstall git+<source>@<ref>`: uv downloads calu's
#                       source from that repository, its Python packages from PyPI and, if
#                       needed, a Python build. From PyPI it takes only files uploaded at least
#                       MIN_AGE ago, which guards against a compromised fresh release.
#                       `uv tool install` does not read calu's uv.lock. As root, everything
#                       goes into /usr/local/lib/calu and the command into /usr/local/bin;
#                       links there into /usr/local/lib/calu are deleted first, since uv
#                       refuses to replace a command its receipt does not name. If the
#                       installation fails, those whose program is still there come back.
#                       Root owns it, and only root can write to it; `calu ... --sudo` checks
#                       this before it runs calu as root. As a user it goes where uv puts tools
#                       (the command into ~/.local/bin, unless UV_TOOL_BIN_DIR, XDG_BIN_HOME
#                       or XDG_DATA_HOME moves it).
#   4a. record_source   writes the source and the ref into calu's own tool environment
#                       (the file calu-install-source there: `source=URL`, `ref=REF`), so that
#                       `calu upgrade` (`sudo calu upgrade` for root's) runs this script again
#                       from the same repository and branch. It goes when calu is uninstalled.
#                       With --with-codalu the file also has `codalu=1`, with
#                       --without-codalu `codalu=0`, and an upgrade passes the same option
#   4b. build_codalu    unless --without-codalu: clones the same repository at the same ref
#                       into a temporary directory, runs `cargo build --locked --release` in
#                       its lib/codalu, with the symbols stripped (the program is 12 MB so,
#                       78 MB with them), and copies the program into calu's package as
#                       `_bin/codalu`, the one place calu looks for it by itself. cargo takes
#                       the crates that lib/codalu/Cargo.lock pins from crates.io and runs
#                       their build scripts, as the user who runs this script: as root in a
#                       root installation. The build takes a few minutes. When it fails, the
#                       script says why and goes on (with --with-codalu it stops): calu is
#                       installed by then, and a session without the program judges every
#                       changed file whole. Then the clone's scripts/get-type-checkers.sh
#                       downloads the language servers codalu asks about TypeScript and Rust
#                       code (26 MB, 76 MB unpacked) into the same directory, in versions and
#                       with SHA-256 sums written there. A failure is a warning.
#       get_rust        the compiler for that build, in the version that
#                       lib/codalu/rust-toolchain.toml pins. The script changes no Rust
#                       installation it finds:
#                         a user with rustup on PATH   that rustup adds the pinned version
#                                                      beside its toolchains (`rustup
#                                                      toolchain install`); its default
#                                                      toolchain stays as it is
#                         a user with cargo on PATH    used if its rustc is the pinned version
#                         otherwise, and as root       rustup RUSTUP_VERSION is downloaded, its
#                                                      SHA-256 checked against the value
#                                                      written below, and it installs the
#                                                      pinned version into a directory of
#                                                      calu's own: ROOT_HOME/rust as root,
#                                                      else $XDG_STATE_HOME/calu/rust
#                                                      (~/.local/state/calu/rust). Nothing is
#                                                      written to ~/.cargo, ~/.rustup, a shell
#                                                      profile or the PATH
#                       rustup downloads the compiler from static.rust-lang.org and checks it
#                       against the hashes of that release's manifest; this script holds no
#                       hash of the compiler itself. As root the script never uses a rustup or
#                       cargo it finds on the PATH: one in a user's directory would let that
#                       user run code as root. calu's own directory (about 800 MB during the
#                       build) is removed when the build ends, so every upgrade downloads
#                       the compiler again; a version your rustup added stays with your
#                       rustup. cargo links with the C compiler `cc`: as root the script
#                       installs gcc if it is missing, a user is told
#   5. add_sandbox      only with --with-sandbox: bubblewrap and socat, and on Ubuntu 23.10 and
#                       later an AppArmor profile that lets bubblewrap create user namespaces
#   5a. offer_harnesses on a terminal, asks (default no, [y/N]) whether to install standalone
#                       coding-harness CLIs (`claude` from claude.ai/install.sh, `agy` from
#                       antigravity.google/cli/install.sh) that are not already installed for
#                       the invoking user. Never runs an upstream CLI installer as root (under
#                       sudo it checks and installs as SUDO_USER; bare root without SUDO_USER
#                       skips). Skipped with --no-harnesses, CALU_INSTALL_SKIP_HARNESSES (set
#                       by `calu upgrade`), CALU_INSTALL_NONINTERACTIVE, or no terminal
#   6. say_next         prints the next commands
#   7. offer_setup      asks whether to run `calu setup` now, with the rights this script has
#                       (run through sudo: as root, as `sudo calu setup` would), on the terminal (/dev/tty, since the script itself arrives on
#                       standard input); not asked when CALU_INSTALL_NONINTERACTIVE is set or
#                       there is no terminal. `calu setup` asks its own questions and creates
#                       or migrates the database
#
# Apart from optional harness CLI installs (step 5a, opt-in and never as root) and setup
# (step 7), the script starts nothing, creates no database, changes no calu setting and writes
# nothing outside the places named above, except, for a user, uv's download cache and, when
# your own rustup or cargo builds codalu, the crates in your cargo home. Steps 5a and 7 run only
# when you answer yes. Running the script again updates calu; `calu upgrade` does that for you (skipping step 5a). `calu
# uninstall` (or `sudo calu uninstall`) removes calu, its logins and its local database, but
# none of the programs of steps 2, 3, 5 and 5a, except root's own uv: it lies in
# /usr/local/lib/calu, which `sudo calu uninstall` deletes. Every function is defined before the
# last line calls `main`, so a download that breaks off runs nothing.
#
# To install exactly what you have read: download the script of one commit, read it, run it.
#   curl -fsSLo install.sh https://raw.githubusercontent.com/kadeng/calu/<commit>/install.sh
#   sudo bash install.sh --ref <commit>

set -euo pipefail

# The path this script was started with, "" when bash reads it from a pipe. It is taken here,
# because inside a function bash gives a piped script the name "main", which may be a file here.
SCRIPT_PATH="${BASH_SOURCE[0]:-}"

CALU_SOURCE_DEFAULT="https://github.com/kadeng/calu"
CALU_SOURCE_DEFAULT_RAW="https://raw.githubusercontent.com/kadeng/calu/main/install.sh"
ROOT_HOME="/usr/local/lib/calu"      # the root installation (agent/records/PLAN.md D212, D264)
ROOT_BIN="/usr/local/bin"
RECORD_NAME="calu-install-source"   # in calu's tool environment; read by `calu upgrade`

# Python packages are taken only when uploaded at least this long ago (D279): a release that
# an attacker publishes is usually found and withdrawn within days.
MIN_AGE="3 days"

# uv, pinned: the version and the SHA-256 of its release archives, as published with the
# release (https://github.com/astral-sh/uv/releases/tag/0.12.23, files *.tar.gz.sha256).
UV_VERSION="0.12.23"
UV_SHA256_X86_64="9167d72b3319674b6303c4cbe071854bba13ebdf3d76b1a7cbdc175471fb66d6"
UV_SHA256_AARCH64="6524bd338177ed50d035d39354e12545e993bbeba2ecbddf0480c5b3a81d313f"

# rustup, pinned the same way: the version and the SHA-256 of its installer `rustup-init`, as
# published with the release
# (https://static.rust-lang.org/rustup/archive/1.29.4/<target>/rustup-init.sha256). It is
# downloaded only where step 4b finds no Rust installation it may use.
RUSTUP_VERSION="1.29.4"
RUSTUP_SHA256_X86_64="dd881cd289f588cae10e098b675fe77e2dc66cba7246a2ef2381f33a0f363c13"
RUSTUP_SHA256_AARCH64="62688ed6e38d7331725d3d7d6029811188350be85d74f07f6edf22929a8a9125"

# Official upstream installers for optional standalone coding-harness CLIs (step 5a).
# Unlike uv and rustup above, these are unpinned vendor scripts, so step 5a defaults to no
# ([y/N]), names the URL before running, and never runs them as root.
CLAUDE_INSTALLER_URL="https://claude.ai/install.sh"
AGY_INSTALLER_URL="https://antigravity.google/cli/install.sh"
TTY_IN="/dev/tty"
TTY_OUT="/dev/tty"

say() { printf 'calu install: %s\n' "$*" >&2; }
fail() { say "error: $*"; exit 1; }
is_root() { [ "$(id -u)" -eq 0 ]; }

usage() {
    sed -n '2,/^$/p' "${SCRIPT_PATH:-/dev/null}" 2>/dev/null | sed 's/^# \{0,1\}//' || true
    cat >&2 <<'EOF'
Usage: install.sh [--without-root] [--ref REF] [--source URL] [--with-sandbox] [--without-codalu | --with-codalu] [--no-harnesses]
  curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | sudo bash
  curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | bash -s -- --without-root
EOF
}

# Install distribution packages (root only). Arguments: the packages.
install_packages() {
    if command -v apt-get >/dev/null 2>&1; then
        DEBIAN_FRONTEND=noninteractive apt-get update -qq
        DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@"
    elif command -v dnf >/dev/null 2>&1; then
        dnf install -y -q "$@"
    elif command -v zypper >/dev/null 2>&1; then
        zypper --non-interactive install "$@"
    else
        fail "no apt-get, dnf or zypper here; install $* yourself and run this again"
    fi
}

# Step 1. Arguments: the script's arguments. Sets REF, SOURCE, SANDBOX, WITHOUT_ROOT (1 when
# --without-root was given, else 0), GIVEN (1 when --source
# or --ref was given, else 0), SKIP_HARNESSES (1 when --no-harnesses was given, else 0) and
# CODALU: "try" (build codalu, a failure is a warning), "must" (--with-codalu: a failure ends
# the script) or "no" (--without-codalu); of the two options the later one counts. Prints the
# usage and exits on --help; fails on an unknown option, a bad --ref, a --source that is empty,
# starts with "-" or holds white space, a system that is not Linux, --with-sandbox without
# root, or --without-root as root.
check_system() {
    REF="main" SOURCE="$CALU_SOURCE_DEFAULT" SANDBOX=0 CODALU="try" GIVEN=0 SKIP_HARNESSES=0 WITHOUT_ROOT=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --ref) [ $# -ge 2 ] || fail "--ref needs a value"; REF="$2"; GIVEN=1; shift 2 ;;
            --source) [ $# -ge 2 ] || fail "--source needs a value"; SOURCE="$2"; GIVEN=1; shift 2 ;;
            --with-sandbox) SANDBOX=1; shift ;;
            --without-root) WITHOUT_ROOT=1; shift ;;
            --with-codalu) CODALU="must"; shift ;;
            --without-codalu) CODALU="no"; shift ;;
            --no-harnesses) SKIP_HARNESSES=1; shift ;;
            -h|--help) usage; exit 0 ;;
            *) usage; fail "unknown option: $1" ;;
        esac
    done
    case "$REF" in *[!A-Za-z0-9._/-]*|-*|"") fail "--ref takes a branch, tag or commit, not '$REF'" ;; esac
    case "$SOURCE" in *[[:space:]]*|-*|"") fail "--source takes a git repository URL, not '$SOURCE'" ;; esac
    [ "$(uname -s)" = "Linux" ] || fail "calu runs on Linux (WSL2, a container or an SSH host count)"
    if [ "$SANDBOX" -eq 1 ] && ! is_root; then
        fail "--with-sandbox installs system packages; run the script with sudo"
    fi
    if [ "$WITHOUT_ROOT" -eq 1 ] && is_root; then
        fail "--without-root installs calu for your own user; run the script without sudo"
    fi
}

# Whether calu is installed for this user as a uv tool, by the uv on PATH or in ~/.local/bin.
has_own_calu() {
    local uv
    uv="$(command -v uv || echo "$HOME/.local/bin/uv")"
    [ -x "$uv" ] && [ -d "$("$uv" tool dir 2>/dev/null)/calu" ]
}

# Step 1b. Arguments: the script's path ("" for a script read from a pipe), then its arguments.
# A path that names no file counts as a pipe.
# Root needs nothing here. A user must have asked for an installation without root, or have one
# already, which `calu upgrade` updates; the script then says what it means. Otherwise it fails
# before anything was downloaded or written, and prints the whole command for both ways, with
# the arguments it was given.
require_root() {
    ! is_root || return 0
    local script="$1" risk as_root as_user
    shift
    risk="calu's program files belong to you then, and a coding agent, which runs as you, can change the program that supervises it"
    if [ "$WITHOUT_ROOT" -eq 1 ] || has_own_calu; then
        say "warning: installing without root. $risk. Installed as root it cannot: curl -fsSL $CALU_SOURCE_DEFAULT_RAW | sudo bash"
        return 0
    fi
    if [ -n "$script" ] && [ -f "$script" ]; then
        as_root="$(printf ' %q' sudo bash "$script" "$@")"
        as_user="$(printf ' %q' bash "$script" "$@" --without-root)"
    else
        as_root=" curl -fsSL $CALU_SOURCE_DEFAULT_RAW | sudo bash"
        [ $# -eq 0 ] || as_root+=" -s --$(printf ' %q' "$@")"
        as_user=" curl -fsSL $CALU_SOURCE_DEFAULT_RAW | bash -s --$(printf ' %q' "$@" --without-root)"
    fi
    cat >&2 <<EOF

calu is installed as root, so that a coding agent, which runs as you, cannot change it:

   $as_root

If you have no root here, or really want to install calu for your own user:

   $as_user

$risk.

EOF
    fail "nothing was installed"
}

# Step 2. curl (to download uv) and git (uv clones calu's repository with it).
need_tools() {
    if ! command -v curl >/dev/null 2>&1; then
        is_root || fail "curl is missing; install it (e.g. sudo apt install curl) and run this again"
        say "installing curl"
        install_packages curl ca-certificates
    fi
    if ! command -v git >/dev/null 2>&1; then
        is_root || fail "git is missing; install it (e.g. sudo apt install git) and run this again"
        say "installing git"
        install_packages git
    fi
}

# Runs git in the checkout CHECKOUT. safe.directory names that checkout only, in git's
# environment config: as root, git otherwise refuses a checkout another user owns.
checkout_git() {
    GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$CHECKOUT" \
        git -C "$CHECKOUT" "$@"
}

# Prints a GitHub URL of the SSH forms (git@github.com:o/r.git, ssh://git@github.com/o/r.git) as
# https://github.com/o/r: root has no SSH key, and `calu upgrade` downloads over https. Other
# URLs are printed as they are.
https_url() {
    case "$1" in
        git@github.com:*) printf 'https://github.com/%s\n' "${1#git@github.com:}" | sed 's/\.git$//' ;;
        ssh://git@github.com/*) printf 'https://github.com/%s\n' "${1#ssh://git@github.com/}" | sed 's/\.git$//' ;;
        *) printf '%s\n' "$1" ;;
    esac
}

# Step 1a. Only when neither --source nor --ref was given. Argument: the script's path, ""
# for a script read from a pipe. A path that names no file counts as a pipe, which cannot tell
# where it came from: then the default stays and a message says so. For a script inside a git
# checkout it asks on the terminal where to install from, and sets SOURCE and REF:
#   1  origin's URL (SSH forms as https) at the current branch (detached: the commit); the
#      default, and the answer without a terminal or with CALU_INSTALL_NONINTERACTIVE
#   2  the checkout itself (file://) at its HEAD commit, unpushed commits included; it also
#      exports the safe.directory of `checkout_git`, so that uv's clone may read it as root
#   3  CALU_SOURCE_DEFAULT at main
# Without an origin, 1 is not offered and 2 is the default. Fails on another answer, or on an
# origin URL or a branch name that step 1 would refuse.
choose_source() {
    [ "$GIVEN" -eq 0 ] || return 0
    local script="$1" pipe_note
    pipe_note="installing from $CALU_SOURCE_DEFAULT at main, the default. A script read from a pipe cannot tell where it came from: for a fork, pass --source <its URL> (... | bash -s -- --source URL), or run the fork's install.sh from its checkout"
    if [ -z "$script" ] || [ ! -f "$script" ]; then
        say "$pipe_note"
        return 0
    fi
    CHECKOUT="$(cd "$(dirname "$script")" && pwd)"
    local top
    if ! top="$(checkout_git rev-parse --show-toplevel 2>/dev/null)"; then
        say "installing from $CALU_SOURCE_DEFAULT at main, the default ($script is in no git checkout)"
        return 0
    fi
    CHECKOUT="$top"
    local origin branch head ref ahead pushed default answer
    origin="$(https_url "$(checkout_git remote get-url origin 2>/dev/null || true)")"
    branch="$(checkout_git symbolic-ref -q --short HEAD || true)"
    head="$(checkout_git rev-parse HEAD)"
    ref="${branch:-$head}"
    if ahead="$(checkout_git rev-list --count '@{u}..HEAD' 2>/dev/null)"; then
        if [ "$ahead" -eq 0 ]; then pushed="everything pushed"; else pushed="$ahead commit(s) not pushed are left out"; fi
    else
        pushed="not known whether it is pushed (no upstream branch)"
    fi
    {
        printf '\nThis script runs from the git checkout %s. Install calu from:\n' "$CHECKOUT"
        if [ -n "$origin" ]; then
            printf '  1) %s at %s (%s); recorded, so `calu upgrade` and containers follow it\n' "$origin" "$ref" "$pushed"
        fi
        printf '  2) this checkout at its commit %s (unpushed commits included, uncommitted changes not); `calu upgrade` and containers cannot reach it\n' "$head"
        printf '  3) %s at main\n' "$CALU_SOURCE_DEFAULT"
    } >&2
    if [ -n "$origin" ]; then default=1; else default=2; fi
    if [ -n "${CALU_INSTALL_NONINTERACTIVE:-}" ] || ! { : </dev/tty; } 2>/dev/null; then
        answer="$default"
        say "no question asked (no terminal, or CALU_INSTALL_NONINTERACTIVE): taking $answer"
    else
        printf 'Choice [%s]: ' "$default" >/dev/tty
        read -r answer </dev/tty || answer=""
        answer="${answer:-$default}"
    fi
    case "$answer" in
        1) [ -n "$origin" ] || fail "the checkout has no origin; choose 2 or 3"
           SOURCE="$origin" REF="$ref" ;;
        2) SOURCE="file://$CHECKOUT" REF="$head"
           export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$CHECKOUT" ;;
        3) SOURCE="$CALU_SOURCE_DEFAULT" REF="main" ;;
        *) fail "no such choice: '$answer'" ;;
    esac
    case "$REF" in *[!A-Za-z0-9._/-]*|-*|"") fail "the branch '$REF' is no name --ref takes; pass --ref" ;; esac
    case "$SOURCE" in *[[:space:]]*|-*|"") fail "the origin URL '$SOURCE' is no URL --source takes; pass --source" ;; esac
}

# Step 3. Sets UV to the uv program to use. As a user, takes the uv on PATH if there is one.
# Otherwise, or as root, it uses the uv in ~/.local/bin (a user) or ROOT_HOME/bin (root) if that
# one reports the version UV_VERSION; its hash is not checked. Without such a uv it downloads uv
# UV_VERSION from GitHub into that directory, and fails before installing anything when the
# archive's SHA-256 differs.
get_uv() {
    if ! is_root && command -v uv >/dev/null 2>&1; then
        UV="$(command -v uv)"
        return
    fi
    local into
    if is_root; then
        # Root's own copy: a uv in a user's directory on root's PATH would let that user run
        # code as root at the next update.
        into="$ROOT_HOME/bin"
        install -d -m 0755 -o root -g root "$ROOT_HOME" "$into"
    else
        into="$HOME/.local/bin"
        mkdir -p "$into"
    fi
    if [ -x "$into/uv" ] && [ "$("$into/uv" --version 2>/dev/null | cut -d' ' -f1,2)" = "uv $UV_VERSION" ]; then
        UV="$into/uv"
        return
    fi
    local arch expected
    case "$(uname -m)" in
        x86_64|amd64) arch="x86_64"; expected="$UV_SHA256_X86_64" ;;
        aarch64|arm64) arch="aarch64"; expected="$UV_SHA256_AARCH64" ;;
        *) fail "no uv build is pinned for $(uname -m); install uv yourself and run this again" ;;
    esac
    local name="uv-$arch-unknown-linux-gnu"
    local work
    work="$(mktemp -d)"
    say "downloading uv $UV_VERSION ($arch) and checking its SHA-256"
    curl -fsSLo "$work/uv.tar.gz" \
        "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/$name.tar.gz"
    if [ "$(sha256sum "$work/uv.tar.gz" | cut -d' ' -f1)" != "$expected" ]; then
        rm -rf "$work"
        fail "the downloaded uv archive does not have the SHA-256 written in this script; nothing was installed"
    fi
    tar -xzf "$work/uv.tar.gz" -C "$work"
    install -m 0755 "$work/$name/uv" "$work/$name/uvx" "$into/"
    rm -rf "$work"
    UV="$into/uv"
}

# Step 4, before the installation as root. uv refuses to replace a command in ROOT_BIN that
# its receipt in ROOT_HOME/calu does not name ("Executable already exists"). A link into
# ROOT_HOME is calu's own, so it is deleted, also when it belongs to a working installation
# that is being updated. uv writes it again; `restore_commands` does if uv fails, from
# REMOVED_COMMANDS, which gets the path and the target of each deleted link. Any other file
# named `calu` or `calu-claude` there is not calu's: the script fails and names it, and leaves
# it as it is.
clear_stale_commands() {
    local name path
    REMOVED_COMMANDS=()
    for name in calu calu-claude; do
        path="$ROOT_BIN/$name"
        if [ -L "$path" ]; then
            case "$(readlink "$path")" in
                "$ROOT_HOME"/*)
                    REMOVED_COMMANDS+=("$path" "$(readlink "$path")")
                    rm -f "$path"
                    continue
                    ;;
            esac
        fi
        [ -e "$path" ] || [ -L "$path" ] || continue
        fail "$path exists and is no command of calu's installation in $ROOT_HOME; remove or rename it, then run this again"
    done
}

# Creates the links of REMOVED_COMMANDS again, except where the program is gone or the path
# is taken. `install_calu` runs it when the script ends before uv has installed calu.
restore_commands() {
    set -- ${REMOVED_COMMANDS[@]+"${REMOVED_COMMANDS[@]}"}
    while [ $# -ge 2 ]; do
        if [ -e "$2" ] && [ ! -e "$1" ] && [ ! -L "$1" ]; then ln -s "$2" "$1"; fi
        shift 2
    done
}

# Step 4. Installs calu with uv, from SOURCE at REF. As root, into ROOT_HOME with the command
# in ROOT_BIN, after clear_stale_commands; if that or uv fails or is interrupted, the deleted
# links come back (`restore_commands`). It then deletes ROOT_HOME/cache and removes the
# other-write bit from everything under ROOT_HOME. As a user, into uv's tool directory.
install_calu() {
    local spec="git+${SOURCE}@${REF}"
    if is_root; then
        trap restore_commands EXIT
        clear_stale_commands
        say "installing calu ($spec) for root into $ROOT_HOME, the command in $ROOT_BIN"
        # umask 022: everything written is root's and not writable by others (`--sudo` checks it).
        (
            umask 022
            env UV_TOOL_DIR="$ROOT_HOME" UV_TOOL_BIN_DIR="$ROOT_BIN" \
                UV_PYTHON_INSTALL_DIR="$ROOT_HOME/python" UV_CACHE_DIR="$ROOT_HOME/cache" \
                "$UV" tool install --reinstall --compile-bytecode --quiet --exclude-newer "$MIN_AGE" "$spec"
        )
        trap - EXIT
        rm -rf "$ROOT_HOME/cache"
        # uv leaves lock files that everybody may write; nobody but root may change anything here.
        find "$ROOT_HOME" -perm -o+w -not -type l -exec chmod o-w {} +
    else
        say "installing calu ($spec) for $(id -un)"
        "$UV" tool install --reinstall --compile-bytecode --quiet --exclude-newer "$MIN_AGE" "$spec"
    fi
}

# Step 4a. Writes `source=SOURCE` and `ref=REF` into RECORD_NAME in calu's tool environment:
# ROOT_HOME/calu as root (root's file, mode 644, like the rest of the installation), else
# `uv tool dir`/calu. Written to a temporary file next to it and moved over, so a reader sees
# the old record or the new one. Fails when that environment is missing.
record_source() {
    local env_dir
    if is_root; then env_dir="$ROOT_HOME/calu"; else env_dir="$("$UV" tool dir)/calu"; fi
    [ -d "$env_dir" ] || fail "calu was installed, but its environment $env_dir is missing"
    (
        umask 022
        printf 'source=%s\nref=%s\n' "$SOURCE" "$REF" >"$env_dir/$RECORD_NAME.tmp"
        case "$CODALU" in
            must) printf 'codalu=1\n' >>"$env_dir/$RECORD_NAME.tmp" ;;
            no) printf 'codalu=0\n' >>"$env_dir/$RECORD_NAME.tmp" ;;
        esac
        mv -f "$env_dir/$RECORD_NAME.tmp" "$env_dir/$RECORD_NAME"
    )
    say "recorded for \`calu upgrade\`: $SOURCE at $REF"
}

# Prints the directory of calu's own rustup and compiler: ROOT_HOME/rust as root, else
# $XDG_STATE_HOME/calu/rust. It exists only while codalu is built.
own_rust_dir() {
    if is_root; then
        printf '%s\n' "$ROOT_HOME/rust"
    else
        printf '%s\n' "${XDG_STATE_HOME:-$HOME/.local/state}/calu/rust"
    fi
}

# Step 4b, the compiler. Argument: the Rust version to build with. Sets CARGO to the words
# that run that version's cargo. Which Rust installation it takes is the table at the top of
# this file. Only its last case downloads rustup: into `own_rust_dir`, which it empties first
# and which the caller removes after the build. Returns 1, after saying why, when no compiler
# is in place. Every command is followed by `||`: the caller runs this where bash does not
# stop at a failing command.
get_rust() {
    local channel="$1" dir arch expected
    if ! is_root; then
        if command -v rustup >/dev/null 2>&1; then
            say "Rust $channel comes from your rustup ($(command -v rustup)), beside the toolchains it has"
            rustup toolchain install "$channel" --profile minimal --no-self-update >/dev/null \
                || { say "rustup could not install Rust $channel"; return 1; }
            CARGO=(rustup run "$channel" cargo)
            return 0
        fi
        if command -v cargo >/dev/null 2>&1 \
            && [ "$(rustc --version 2>/dev/null | cut -d' ' -f2)" = "$channel" ]; then
            CARGO=("$(command -v cargo)")
            return 0
        fi
    fi
    dir="$(own_rust_dir)"
    local -a own=(env "RUSTUP_HOME=$dir/rustup" "CARGO_HOME=$dir/cargo")
    case "$(uname -m)" in
        x86_64|amd64) arch="x86_64"; expected="$RUSTUP_SHA256_X86_64" ;;
        aarch64|arm64) arch="aarch64"; expected="$RUSTUP_SHA256_AARCH64" ;;
        *) say "no rustup build is pinned for $(uname -m)"; return 1 ;;
    esac
    { rm -rf "$dir" && mkdir -p "$dir"; } || return 1
    say "downloading rustup $RUSTUP_VERSION ($arch) and checking its SHA-256"
    # Into calu's own directory: a temporary directory may forbid running programs.
    curl -fsSLo "$dir/rustup-init" \
        "https://static.rust-lang.org/rustup/archive/$RUSTUP_VERSION/$arch-unknown-linux-gnu/rustup-init" \
        || { say "rustup could not be downloaded"; return 1; }
    if [ "$(sha256sum "$dir/rustup-init" | cut -d' ' -f1)" != "$expected" ]; then
        say "the downloaded rustup-init does not have the SHA-256 written in this script; it was not run"
        return 1
    fi
    chmod 0755 "$dir/rustup-init" || return 1
    # --no-modify-path: no shell profile is changed. The path check is skipped because
    # another Rust on the PATH is no obstacle: this one is used by its full path only.
    "${own[@]}" RUSTUP_INIT_SKIP_PATH_CHECK=yes "$dir/rustup-init" -y -q --no-modify-path \
        --profile minimal --default-toolchain none >/dev/null \
        || { say "rustup could not be installed into $dir"; return 1; }
    say "Rust $channel goes into $dir for this build, calu's own; no other Rust installation is changed"
    "${own[@]}" "$dir/cargo/bin/rustup" toolchain install "$channel" --profile minimal \
        --no-self-update >/dev/null \
        || { say "rustup could not install Rust $channel into $dir"; return 1; }
    CARGO=("${own[@]}" "$dir/cargo/bin/rustup" run "$channel" cargo)
}

# Step 4b, the linker. cargo links with the C compiler `cc`. As root, installs gcc when `cc` is
# missing. Returns 1, after saying why, when there is none afterwards.
need_linker() {
    if command -v cc >/dev/null 2>&1; then return 0; fi
    if ! is_root; then
        say "the C compiler \`cc\` is missing, and codalu's build links with it; install it (e.g. sudo apt install gcc)"
        return 1
    fi
    say "installing gcc (codalu's build links with it)"
    if command -v apt-get >/dev/null 2>&1; then
        (install_packages gcc libc6-dev) || return 1
    else
        (install_packages gcc) || return 1
    fi
    command -v cc >/dev/null 2>&1 || { say "gcc was installed, and there is still no \`cc\`"; return 1; }
}

# Step 4b, the build itself. Clones SOURCE at REF, reads the pinned Rust version, gets that
# compiler (`get_rust`) and a linker, builds codalu and copies it into calu's package as
# _bin/codalu. Returns 1, after saying why, when a step fails. The clone and calu's own Rust
# directory (`own_rust_dir`) are removed in both cases, and also on INT or TERM. Call it as
# the condition of an `if`: it relies on bash not stopping at a failure.
codalu_build() {
    local env_dir package work status rust_dir
    if is_root; then env_dir="$ROOT_HOME/calu"; else env_dir="$("$UV" tool dir)/calu"; fi
    # -I: a `calu.py` or a package `calu` in the working directory is not calu, and would run here.
    package="$("$env_dir/bin/python" -I -c 'import calu, os; print(os.path.dirname(calu.__file__))')" \
        || return 1
    [ -d "$package" ] || { say "calu's package directory was not found in $env_dir"; return 1; }
    work="$(mktemp -d)" || return 1
    rust_dir="$(own_rust_dir)"
    trap 'rm -rf "$work" "$rust_dir"; trap - INT TERM; exit 130' INT
    trap 'rm -rf "$work" "$rust_dir"; trap - INT TERM; exit 143' TERM
    (
        umask 022
        local channel
        local -a CARGO
        { git clone --quiet "$SOURCE" "$work/calu" && git -C "$work/calu" checkout --quiet "$REF"; } \
            || { say "$SOURCE at $REF could not be cloned"; exit 1; }
        cd "$work/calu/lib/codalu" || { say "$SOURCE at $REF has no lib/codalu"; exit 1; }
        channel="$(sed -n 's/^channel *= *"\([0-9][0-9.]*\)" *$/\1/p' rust-toolchain.toml 2>/dev/null | head -1)"
        [ -n "$channel" ] || { say "lib/codalu/rust-toolchain.toml names no Rust version"; exit 1; }
        need_linker || exit 1
        get_rust "$channel" || exit 1
        say "building codalu from $SOURCE at $REF with Rust $channel; this takes a few minutes"
        "${CARGO[@]}" build --locked --release --quiet --config profile.release.strip=true \
            || { say "cargo could not build codalu"; exit 1; }
        { install -d -m 755 "$package/_bin" \
            && install -m 755 target/release/codalu "$package/_bin/codalu"; } \
            || { say "the program could not be copied to $package/_bin"; exit 1; }
        # The language servers codalu asks about TypeScript and Rust. The versions and their
        # SHA-256 are in that script. Without them a model reads more of the undecided places.
        bash "$work/calu/scripts/get-type-checkers.sh" "$package/_bin" \
            || say "warning: codalu works without the type checkers that are missing (see above)"
    )
    status=$?
    trap - INT TERM
    rm -rf "$work" "$rust_dir"
    [ "$status" -eq 0 ] || return 1
    say "codalu is at $package/_bin/codalu"
}

# Step 4b. Unless --without-codalu: builds codalu from the same source and ref into calu's
# package (`codalu_build`). A build that fails ends the script with --with-codalu; without
# that option the script says what a session does without the program and goes on. calu
# itself is installed by then in both cases.
build_codalu() {
    if [ "$CODALU" = "no" ]; then
        say "codalu is not built (--without-codalu); an honesty review judges every changed file whole"
        return 0
    fi
    if codalu_build; then return 0; fi
    if [ "$CODALU" = "must" ]; then
        fail "codalu could not be built; calu itself is installed"
    fi
    CODALU="failed"
    say "warning: codalu could not be built (see above). calu itself is installed and works without it: an honesty review then judges every changed file whole. Run this script again when the cause is fixed; --without-codalu skips the build."
}

# Step 5. Only with --with-sandbox (root). Installs bubblewrap and socat. On Ubuntu 23.10 and
# later it also writes /etc/apparmor.d/bwrap and loads it with apparmor_parser, if the profile
# is missing.
add_sandbox() {
    [ "$SANDBOX" -eq 1 ] || return 0
    say "installing bubblewrap and socat for command sandboxing"
    install_packages bubblewrap socat
    # Ubuntu 23.10 and later let only programs with an AppArmor profile create user
    # namespaces; bubblewrap needs one for the sandbox (calu doctor reports the case).
    if [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null || echo 0)" = "1" ] \
        && [ -d /etc/apparmor.d ] && [ ! -e /etc/apparmor.d/bwrap ] && command -v apparmor_parser >/dev/null 2>&1; then
        say "adding the AppArmor profile /etc/apparmor.d/bwrap (user namespaces for bubblewrap)"
        cat >/etc/apparmor.d/bwrap <<'EOF'
abi <abi/4.0>,
include <tunables/global>

profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,

  include if exists <local/bwrap>
}
EOF
        apparmor_parser -r /etc/apparmor.d/bwrap
    fi
}

# True when coding-harness CLI $1 is already installed for user $2 (home $3): either in
# ~/.local/bin (where both upstream installers place it) or on that user's PATH.
has_harness_cli() {
    local cmd="$1" target_user="$2" target_home="$3"
    if [ -x "$target_home/.local/bin/$cmd" ]; then
        return 0
    fi
    if ! is_root; then
        command -v "$cmd" >/dev/null 2>&1
        return $?
    fi
    sudo -u "$target_user" -H bash -lc 'command -v "$1" >/dev/null 2>&1' _ "$cmd" >/dev/null 2>&1
}

# Run an upstream CLI installer script ($1: URL) as $2, never as root.
run_harness_installer() {
    local url="$1" target_user="$2"
    if ! is_root; then
        curl -fsSL "$url" | bash
    else
        sudo -u "$target_user" -H bash -c 'set -o pipefail; curl -fsSL "$1" | bash' _ "$url"
    fi
}

# Step 5a. Offers to install standalone coding-harness CLIs (`claude` and `agy`) for the
# invoking user when they are not already installed. Defaults to no ([y/N]) because each runs
# an unpinned vendor installer script. Never runs an upstream installer as root: under sudo it
# drops privileges to SUDO_USER, and as bare root without SUDO_USER it skips. Also skipped
# with --no-harnesses, CALU_INSTALL_SKIP_HARNESSES (`calu upgrade`),
# CALU_INSTALL_NONINTERACTIVE, or when there is no terminal.
offer_harnesses() {
    if [ "$SKIP_HARNESSES" -eq 1 ] || [ -n "${CALU_INSTALL_SKIP_HARNESSES:-}" ]; then
        return 0
    fi
    if [ -n "${CALU_INSTALL_NONINTERACTIVE:-}" ] || ! { : <"$TTY_IN"; } 2>/dev/null; then
        return 0
    fi
    local target_user target_home
    if is_root; then
        if [ -z "${SUDO_USER:-}" ] || [ "$SUDO_USER" = "root" ] || ! command -v sudo >/dev/null 2>&1; then
            say "running as root without an invoking user: skipping optional CLI installs (claude, agy)"
            return 0
        fi
        target_user="$SUDO_USER"
        target_home="$(getent passwd "$target_user" 2>/dev/null | cut -d: -f6 || true)"
        if [ -z "$target_home" ] || [ ! -d "$target_home" ]; then
            say "could not find home directory for $target_user: skipping optional CLI installs (claude, agy)"
            return 0
        fi
    else
        target_user="$(id -un)"
        target_home="$HOME"
    fi

    local need_claude=0 need_agy=0 answer
    if ! has_harness_cli claude "$target_user" "$target_home"; then
        need_claude=1
    fi
    if ! has_harness_cli agy "$target_user" "$target_home"; then
        need_agy=1
    fi
    if [ "$need_claude" -eq 0 ] && [ "$need_agy" -eq 0 ]; then
        return 0
    fi

    {
        if [ "$need_claude" -eq 1 ]; then
            printf '\nInstall standalone Claude Code CLI (`claude`) for %s from %s?\n' \
                "$target_user" "$CLAUDE_INSTALLER_URL" >&4
            printf '  (Calu already bundles Claude Code for its own use; standalone `claude` is handy for terminal login/trust.) [y/N] ' \
                >&4
            read -r answer <&3 || answer="n"
            case "$answer" in
                [Yy]|[Yy][Ee][Ss])
                    say "installing Claude Code CLI for $target_user from $CLAUDE_INSTALLER_URL"
                    if ! run_harness_installer "$CLAUDE_INSTALLER_URL" "$target_user" </dev/null 3<&- 4>&-; then
                        say "warning: Claude Code CLI install did not finish (see above); continuing"
                    fi
                    ;;
                *) say "skipping standalone Claude Code CLI" ;;
            esac
        fi

        if [ "$need_agy" -eq 1 ]; then
            printf '\nInstall Antigravity CLI (`agy`) for %s from %s? [y/N] ' \
                "$target_user" "$AGY_INSTALLER_URL" >&4
            read -r answer <&3 || answer="n"
            case "$answer" in
                [Yy]|[Yy][Ee][Ss])
                    say "installing Antigravity CLI for $target_user from $AGY_INSTALLER_URL"
                    if ! run_harness_installer "$AGY_INSTALLER_URL" "$target_user" </dev/null 3<&- 4>&-; then
                        say "warning: Antigravity CLI install did not finish (see above); continuing"
                    fi
                    ;;
                *) say "skipping Antigravity CLI" ;;
            esac
        fi
    } 3<"$TTY_IN" 4>"$TTY_OUT"
}

# Prints the directory `install_calu` put the calu command into: ROOT_BIN as root, else the one
# uv names, which follows UV_TOOL_BIN_DIR, XDG_BIN_HOME and XDG_DATA_HOME. uv's answer can be
# relative or contain `..` (`$XDG_DATA_HOME/../bin`), so it is printed resolved.
command_dir() {
    if is_root; then echo "$ROOT_BIN"; else realpath -m -- "$("$UV" tool dir --bin)"; fi
}

# Whether the existing directory $1 is on the PATH, under this or another spelling (a link, `..`,
# a trailing slash).
on_path() {
    local entry entries
    IFS=: read -ra entries <<<"$PATH"
    for entry in "${entries[@]}"; do
        if [ "$entry" -ef "$1" ]; then return 0; fi
    done
    return 1
}

# Step 6. Prints the installed version and the next steps. Fails when the installed calu is
# missing.
say_next() {
    local bin_dir calu_cmd
    bin_dir="$(command_dir)"
    calu_cmd="$bin_dir/calu"
    [ -x "$calu_cmd" ] || fail "calu was installed, but $calu_cmd is missing"
    say "done: $("$calu_cmd" --version 2>/dev/null || echo calu)"
    [ "$CODALU" != "failed" ] \
        || say "warning: without codalu, which could not be built. The reason is above; \`calu upgrade\` tries again"
    if is_root; then
        cat >&2 <<'EOF'

Next steps (as your own user, not as root):
  sudo calu setup          the database and your calu user password (root's logins in /etc/calu)
  calu serve --sudo        the server and the web interface: calu as root, coding agents as you
  calu doctor --sudo .     what is in place and what is missing
`sudo calu upgrade` updates calu from the same repository and branch; `sudo calu uninstall` removes it.
EOF
        local own
        own="$(getent passwd "${SUDO_USER:-root}" | cut -d: -f6 || true)/.local/bin/calu"
        [ "${SUDO_USER:-root}" = "root" ] || [ ! -e "$own" ] \
            || say "warning: $own is an earlier installation of $SUDO_USER, and may be the one the name \`calu\` finds. Remove it as $SUDO_USER: uv tool uninstall calu"
    else
        on_path "$bin_dir" \
            || say "add $bin_dir to your PATH (e.g. in ~/.bashrc) to run calu by name"
        cat >&2 <<'EOF'

Next steps:
  calu setup         the database and your calu user password
  calu serve         the server and the web interface; or the VSCode extension, calu attach
  calu doctor .      what is in place and what is missing
`calu upgrade` updates calu from the same repository and branch; `calu uninstall` removes it.
EOF
    fi
}

# Step 7. Offers to run `calu setup` on the terminal, unless CALU_INSTALL_NONINTERACTIVE is
# set or there is no terminal.
offer_setup() {
    local calu_cmd how rights answer
    calu_cmd="$(command_dir)/calu"
    if is_root; then
        how="sudo calu setup" rights="as root, like this script"
    else
        how="calu setup" rights="as $(id -un), like this script"
    fi
    if [ -n "${CALU_INSTALL_NONINTERACTIVE:-}" ]; then
        say "CALU_INSTALL_NONINTERACTIVE is set: not offering \`$how\`; run it yourself"
        return 0
    fi
    if ! { : </dev/tty; } 2>/dev/null; then
        say "no terminal to ask on: run \`$how\` yourself"
        return 0
    fi
    printf '\nRun `calu setup` now (%s)? It sets up or updates the database and asks for your calu user password. [Y/n] ' "$rights" >/dev/tty
    read -r answer </dev/tty || answer="n"
    case "$answer" in
        ""|[Yy]|[Yy][Ee][Ss]) ;;
        *) say "not run; \`$how\` does it later"; return 0 ;;
    esac
    # Its questions and the password prompt read the terminal, not this script's input.
    if ! "$calu_cmd" setup </dev/tty; then
        say "\`$how\` did not finish (see above); run it again when the cause is fixed"
    fi
}

main() {
    check_system "$@"
    require_root "$SCRIPT_PATH" "$@"
    need_tools
    choose_source "$SCRIPT_PATH"
    get_uv
    install_calu
    record_source
    build_codalu
    add_sandbox
    offer_harnesses
    say_next
    offer_setup
}

main "$@"
