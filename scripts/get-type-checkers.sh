#!/usr/bin/env bash
# Download the language servers codalu asks about TypeScript and Rust code, without root.
#
#     scripts/get-type-checkers.sh DIR [clangd]
#
#     DIR/typescript/tsc      the TypeScript compiler with its descriptions of the standard
#                             library (`honesty.codalu.typescript_oracle`), about 30 MB
#     DIR/rust-analyzer       (`honesty.codalu.rust_oracle`), about 46 MB
#     DIR/clangd/bin/clangd   only with the word `clangd`: for C, C++ and CUDA
#                             (`honesty.codalu.cpp_oracle`), about 230 MB. An installation of
#                             calu uses the system's `clangd` instead. For x86_64 only
#
# `install.sh` runs this for an installation, with calu's package as the place. For the tests in
# a checkout use ~/.cache/calu-type-checkers, where they look. Only codalu's own tests
# (lib/codalu/tests) look in another directory when CALU_TYPE_CHECKERS names it. `ty`, for Python, comes with calu's Python packages.
#
# Side effects: downloads the versions below from registry.npmjs.org and github.com, compares
# them with the SHA-256 written here, and replaces these entries in DIR. Runs none of the
# programs. Exits with 1, after saying why, if one of them could not be placed; the others are
# placed all the same.
set -euo pipefail

# codalu reads the texts these programs write about a type (lib/codalu/crates/codalu-cli/src/
# type_oracle). So a new version goes in together with a run of codalu's tests.
# TypeScript: the SHA-256 of the archives npm serves, whose SHA-512 is the `dist.integrity` npm
# publishes.
TYPESCRIPT_VERSION="7.1.2"
TYPESCRIPT_SHA256_X86_64="aebf2043dea481bfe914e5c5243c3cd988ab3b390a412340de0f96583938e866"
TYPESCRIPT_SHA256_AARCH64="4a04ab4ee5df406b2de7fa09e8c32bdb6992d759cb7d646e176e19bbd8f2d7ea"
# rust-analyzer: the digests GitHub shows for the release.
RUST_ANALYZER_VERSION="2026-12-21"
RUST_ANALYZER_SHA256_X86_64="bd94a6cf8f3487179a19b5d3f398670ea21054b0e27c75ca69fae6f2dbd6c84c"
RUST_ANALYZER_SHA256_AARCH64="4f541d0f7a0d2960bceb84429d4bf572ae50bc5aca9dc05034cb5529e3ab257d"
# clangd: the digest GitHub shows for the release.
CLANGD_VERSION="23.1.0"
CLANGD_SHA256_X86_64="e53b1a96196095faedb7642cf64964f7fb9ad4a0c1f00dd2c172a3d9dcbafdfd"

say() { printf 'type checkers: %s\n' "$*" >&2; }

# Download URL $1 to file $2 and compare its SHA-256 with $3. Returns 1, after saying why.
fetch() {
    curl -fsSLo "$2" "$1" || { say "$1 could not be downloaded"; return 1; }
    [ "$(sha256sum "$2" | cut -d' ' -f1)" = "$3" ] \
        || { say "$1 does not have the SHA-256 written in this script; it was not used"; return 1; }
}

# Place the TypeScript compiler. Arguments: npm's name of the processor, the SHA-256.
get_typescript() {
    local package="typescript-linux-$1"
    say "TypeScript $TYPESCRIPT_VERSION"
    fetch "https://registry.npmjs.org/@typescript/$package/-/$package-$TYPESCRIPT_VERSION.tgz" \
        "$work/typescript.tgz" "$2" || return 1
    mkdir -p "$work/typescript" || return 1
    # The licence goes with it, the package's own README and description do not.
    tar -xzf "$work/typescript.tgz" -C "$work/typescript" --strip-components=1 --no-same-owner \
        package/lib package/LICENSE package/NOTICE.txt || return 1
    mv "$work/typescript/LICENSE" "$work/typescript/NOTICE.txt" "$work/typescript/lib/" || return 1
    rm -rf "$DIR/typescript" && mv "$work/typescript/lib" "$DIR/typescript"
}

# Place rust-analyzer. Arguments: Rust's name of the processor, the SHA-256.
get_rust_analyzer() {
    say "rust-analyzer $RUST_ANALYZER_VERSION"
    fetch "https://github.com/rust-lang/rust-analyzer/releases/download/$RUST_ANALYZER_VERSION/rust-analyzer-$1-unknown-linux-gnu.gz" \
        "$work/rust-analyzer.gz" "$2" || return 1
    gzip -dc "$work/rust-analyzer.gz" >"$work/rust-analyzer" || return 1
    chmod 0755 "$work/rust-analyzer" && mv -f "$work/rust-analyzer" "$DIR/rust-analyzer"
}

# Place clangd with the headers of its compiler. Argument: the SHA-256.
get_clangd() {
    say "clangd $CLANGD_VERSION"
    fetch "https://github.com/clangd/clangd/releases/download/$CLANGD_VERSION/clangd-linux-$CLANGD_VERSION.zip" \
        "$work/clangd.zip" "$1" || return 1
    python3 -m zipfile -e "$work/clangd.zip" "$work" || return 1
    chmod 0755 "$work/clangd_$CLANGD_VERSION/bin/clangd" || return 1
    rm -rf "$DIR/clangd" && mv "$work/clangd_$CLANGD_VERSION" "$DIR/clangd"
}

[ $# -eq 1 ] || { [ $# -eq 2 ] && [ "$2" = clangd ]; } || { sed -n '2,/^set /{/^#/s/^# \{0,1\}//p}' "$0" >&2; exit 2; }
umask 022
mkdir -p "$1"
DIR="$(cd "$1" && pwd)"
# On the same file system as DIR, so that `mv` replaces an entry at once.
work="$(mktemp -d "$DIR/.download.XXXXXX")"
trap 'rm -rf "$work"' EXIT
failed=0
case "$(uname -m)" in
    x86_64|amd64)
        get_typescript x64 "$TYPESCRIPT_SHA256_X86_64" || failed=1
        get_rust_analyzer x86_64 "$RUST_ANALYZER_SHA256_X86_64" || failed=1
        if [ $# -eq 2 ]; then get_clangd "$CLANGD_SHA256_X86_64" || failed=1; fi
        ;;
    aarch64|arm64)
        get_typescript arm64 "$TYPESCRIPT_SHA256_AARCH64" || failed=1
        get_rust_analyzer aarch64 "$RUST_ANALYZER_SHA256_AARCH64" || failed=1
        if [ $# -eq 2 ]; then say "no clangd is pinned for $(uname -m)"; failed=1; fi
        ;;
    *) say "no build is pinned for $(uname -m)"; failed=1 ;;
esac
exit "$failed"
