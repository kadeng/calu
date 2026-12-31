#!/usr/bin/env bash
# Create a long-running container to try calu in, with a GitHub repository mounted.
#
#   examples/dockerized/create-container.sh [--name NAME] [--repo URL] [--path DIR]
#                                           [--user USER] [--no-sandbox-support]
#
# Asks for what the options do not give:
#   the container's name   e.g. calu-shop
#   the repository's URL   e.g. https://github.com/you/shop or git@github.com:you/shop.git
#   the path on the host   where the checkout is, default ~/projects/<repository name>
#
# What it does, in this order:
#   1. clones the repository into the path on the host, with your own git and credentials;
#      an existing checkout of the same repository there is used as it is
#   2. builds calu's image from src/calu/defaults/container/Dockerfile of this checkout. It is
#      the image that `calu container create` builds: Ubuntu 24.04 with uv and tmux, nothing
#      of calu or Claude Code. The script sends the Dockerfile to `docker build -` on
#      standard input.
#   3. creates the container, started with --restart unless-stopped, so it runs until you
#      stop it and comes back after a reboot:
#        the checkout       bind-mounted at /projects/<basename of the path>
#        a volume NAME-home at the home of the user Claude Code runs as (its login and
#                           conversations survive a new container)
#        with --security-opt seccomp=unconfined, systempaths=unconfined (and
#                           apparmor=unconfined where Docker uses AppArmor): Claude Code's
#                           sandbox uses bubblewrap. In a default container bubblewrap
#                           cannot create its namespaces or mount a /proc of its own.
#                           These options make the container less isolated from the host
#                           than a default one. --no-sandbox-support leaves them out.
#   4. marks the checkout as a safe git directory for every user of the container (its
#      owner there is your uid, not root)
#   5. prints the next steps: `calu container join` on the host, then calu in the container
#
# --user USER also creates the unprivileged user USER in the image, with your uid and gid,
# so that Claude Code can run as USER and calu as root. Without it everything runs as root.
#
# It changes nothing on the host beyond the checkout, the parent directories it creates for
# the checkout, the image, the container and its volume. Remove the container and its volume
# with the following; the checkout and the image stay:
# docker rm -f NAME; docker volume rm NAME-home

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
dockerfile="$here/../../src/calu/defaults/container/Dockerfile"

die() { echo "error: $*" >&2; exit 1; }

usage() { sed -n '2,/^$/s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"; }

name="" repo="" path="" user="" sandbox=1
while [ $# -gt 0 ]; do
    case "$1" in
        --name) name="${2:?--name needs a value}"; shift 2 ;;
        --repo) repo="${2:?--repo needs a value}"; shift 2 ;;
        --path) path="${2:?--path needs a value}"; shift 2 ;;
        --user) user="${2:?--user needs a value}"; shift 2 ;;
        --no-sandbox-support) sandbox=0; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "unknown option $1 (see --help)" ;;
    esac
done

command -v docker >/dev/null || die "docker is not installed"
command -v git >/dev/null || die "git is not installed"
docker info >/dev/null 2>&1 || die "cannot reach Docker; are you in the docker group?"

# ask PROMPT DEFAULT: one line from the terminal, the default for an empty answer.
ask() {
    local prompt="$1" default="${2:-}" answer
    if [ -n "$default" ]; then prompt="$prompt [$default]"; fi
    read -r -p "$prompt: " answer </dev/tty || die "no answer to: $1"
    echo "${answer:-$default}"
}

# 0. The three answers.
if [ -z "$name" ]; then name="$(ask "Name of the container")"; fi
[[ "$name" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] \
    || die "a container name has letters, digits, '_', '.' and '-', and starts with a letter or digit"
if docker container inspect "$name" >/dev/null 2>&1; then
    die "a container $name exists already (docker rm -f $name removes it)"
fi

if [ -z "$repo" ]; then repo="$(ask "URL of the GitHub repository")"; fi
[ -n "$repo" ] || die "no repository URL"
repo_name="$(basename "${repo%/}" .git)"

if [ -z "$path" ]; then path="$(ask "Path of the checkout on the host" "$HOME/projects/$repo_name")"; fi
case "$path" in "~") path="$HOME" ;; "~/"*) path="$HOME/${path#"~/"}" ;; esac
path="$(realpath -m -- "$path")"
case "$path" in *,*|*:*) die "the path must not contain ',' or ':' (Docker's mount syntax)" ;; esac
base="$(basename "$path")"
[ "$path" != / ] || die "the path must not be /"
target="/projects/$base"

if [ -n "$user" ]; then
    [[ "$user" =~ ^[a-z_][a-z0-9_-]*$ ]] || die "--user takes a lower-case login name, e.g. dev"
    [ "$user" != root ] || die "--user root is the default; leave --user out"
    [ "$(id -u)" != 0 ] || die "--user gives the user your uid; run this script as yourself, not as root"
fi

# 1. The checkout on the host.
if [ -e "$path" ] && [ -n "$(ls -A -- "$path" 2>/dev/null)" ]; then
    git -C "$path" rev-parse --git-dir >/dev/null 2>&1 \
        || die "$path exists and is not a git checkout; choose another path"
    origin="$(git -C "$path" remote get-url origin 2>/dev/null || true)"
    [ "$origin" = "$repo" ] \
        || die "$path is a checkout of '${origin:-no origin}', not of $repo"
    echo "using the existing checkout in $path"
else
    mkdir -p -- "$(dirname "$path")"
    git clone -- "$repo" "$path"
fi

# 2. The image. Its tags match the ones `calu container create` gives the same builds.
[ -f "$dockerfile" ] || die "$dockerfile is missing; run this script from a calu checkout"
if [ -n "$user" ]; then
    image="calu-container:$user-$(id -u)-$(id -g)"
    home="/home/$user"
    build_args=(--build-arg "CALU_USER=$user" --build-arg "CALU_UID=$(id -u)" --build-arg "CALU_GID=$(id -g)")
else
    image="calu-container:root"
    home="/root"
    build_args=()
fi
docker build -t "$image" "${build_args[@]}" - <"$dockerfile"

# 3. The container.
security=()
if [ "$sandbox" = 1 ]; then
    # seccomp: Docker's profile forbids creating user namespaces. systempaths: Docker masks
    # parts of /proc, and bubblewrap then cannot mount a /proc of its own.
    security+=(--security-opt seccomp=unconfined --security-opt systempaths=unconfined)
    if docker info --format '{{.SecurityOptions}}' | grep -q apparmor; then
        security+=(--security-opt apparmor=unconfined)
    fi
fi
docker run -d \
    --name "$name" \
    --hostname "$name" \
    --init \
    --restart unless-stopped \
    "${security[@]}" \
    --mount "type=bind,source=$path,target=$target" \
    --mount "type=volume,source=$name-home,target=$home" \
    --workdir "$target" \
    "$image" >/dev/null

# 4. git refuses a checkout owned by another user unless it is marked safe.
docker exec "$name" git config --system --add safe.directory "$target"

# 5. What next.
if [ -n "$user" ]; then
    serve="calu serve --user $user --projects /projects"
    login="calu login --user $user"
else
    serve="calu serve --user root --projects /projects"
    login="calu login --user root"
fi
cat <<EOF

The container $name runs; $path is $target in it.

Next (examples/dockerized/README.md explains each step):

  # on the host: install calu in the container and give it the database login
  calu container join $name

  # once: Claude Code's login in the container
  docker exec -it $name $login

  # the server; keep this terminal open
  docker exec -it $name $serve

  # in a second terminal: a session in the checkout
  docker exec -it -w $target $name calu start${user:+ --user $user}

A shell in the container: docker exec -it ${user:+-u $user }$name bash
EOF
