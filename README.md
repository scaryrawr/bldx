# bldx — Blood execute

Run Blood projects straight from Git. `bldx` fetches, builds, and caches them—no
manual clone or per-project installation needed. Install executable tools globally
when you want a persistent command on `PATH`.

```sh
bldx git:github.com/owner/tool
```

**Only run code and toolchains you trust. This is not a sandbox.**

## Install

Requires Blood **0.0.26**, Git, and Clang 16+. Supports macOS 15+ arm64 and Linux
x86-64/arm64. Keep Git and Blood on `PATH` for fetching and building projects.

```sh
blood build -o ./bldx
mkdir -p "$HOME/.local/bin"
install -m 755 ./bldx "$HOME/.local/bin/bldx"
```

## Run

```sh
bldx git:github.com/owner/tool#v1.2.0 --help
bldx --path apps/server git:github.com/owner/workspace
bldx --entry server.main git:github.com/owner/workspace
bldx git@github.com:owner/private-tool.git
bldx ./local-repo
```

- `#REF` or `--ref REF` selects a branch, tag, or commit. Use a **full commit SHA**
  for reproducible runs. Local repos run committed files only.
- `--path` selects a nested package; `--entry` selects a workspace binary.
- Put launcher options **before the repo**. Everything after it goes to the program.
- The program keeps your working directory, environment, and standard streams.
- Cached refs stay fixed until `--refresh`. Use `--rebuild` to rebuild without
  updating the ref, or `--offline` to prohibit downloads.

The project's exact toolchain pin is honored, including older versions. Missing
compilers are installed automatically unless you pass `--no-install` or `--offline`.
Without a pin, your default Blood version is used.

See `bldx --help` for all options.

## Globally installed tools

Blood currently installs **compiler toolchains**, not application binaries. `bldx`
provides application installation as explicit subcommands; ordinary `bldx REPO`
still runs a project without installing it. Sources use the same Git syntax as runs,
not a package registry. Libraries cannot be installed.

```sh
bldx install git:github.com/owner/tool
bldx install --locked git:github.com/owner/tool#v1.2.0
bldx install --path apps/server --entry server.main ./workspace
bldx install --name other-tool git:github.com/owner/tool  # optional rename

export PATH="$HOME/.bldx/bin:$PATH"
tool --help

bldx update tool       # refresh the saved source and replace this executable
bldx update            # update all globally installed tools
bldx update --offline tool  # use only cached sources, toolchains and dependencies
```

- The command name defaults to the selected package's `name` in `package.blood`,
  not the repository's name. `--name` is an optional override. Each install selects
  one executable; `--path` and `--entry` work as for runs. At a workspace root without
  a package manifest, use `--path` to select a member, or `--name` when selecting an
  entry from the workspace root. Options go before the repository (or name for `update`).
- The managed root defaults to `~/.bldx`, with executables exposed in its `bin/`.
  Override with `BLDX_INSTALL_ROOT` or `--install-root ROOT` on install and update.
  Add that root's `bin/` to your shell's `PATH`; bldx does not edit shell profiles.
- Executables are **copied**, not linked into the build cache. They run without
  Git, Blood, or bldx, and survive `bldx cache clear` and automatic cache pruning.
- Installation fetches the latest requested ref unless `--offline`. Updates remember
  the installed command name, repository, ref, package path, entry, development profile
  and lock policy. A later package rename does not rename an already-installed command.
  An unqualified source follows remote `HEAD`; a saved tag/commit stays selected
  rather than automatically switching to a newer release tag. Relative local paths
  are saved as absolute paths, so updates work from another directory.
- `--locked` requires a **committed** `package.lock` at the package/workspace root,
  even for projects with no dependencies. A generated cache lock does not count.
  Dependencies may be downloaded, but the committed lock must remain unchanged;
  the build runs with Blood's `--frozen`. Missing or stale locks fail installation.
  This policy is retained for updates; `bldx update --locked tool` can opt an existing
  install into it. It locks dependencies, not the application's Git ref—use a full
  commit SHA and an exact toolchain pin for reproducibility.
- Existing commands are never adopted or overwritten by `install`; use `update`
  for bldx-managed commands. Each binary and its receipt are published together
  through an atomic symlink replacement. Failed fetches/builds leave the installed
  version intact, and already-running processes continue using the old executable.
  Updates serialize per install root; updating all tools stops on the first failure,
  keeping successful earlier updates. This is not a transaction across all tools.

Installation metadata and copied binaries live under the managed root's `packages/`.
Successful updates remove the replaced generation. Interrupted installs can leave
unpublished generations there; cache cleanup deliberately never removes installed
tools or this metadata. Only install repositories and toolchains you trust.

## Cache

Stored in `$XDG_CACHE_HOME/bldx` or `~/.cache/bldx`. Override with `BLDX_CACHE_DIR`
or `--cache-dir`.

```sh
bldx cache info
bldx cache clear --dry-run
bldx cache clear
bldx cache prune --max-gb 2
```

Automatic pruning targets **5 GB**, evicting least-recently-used repositories.
Change it with `BLDX_CACHE_MAX_GB` or `--cache-max-gb`. Active repositories are
skipped, so the limit is soft. Evicted projects may need downloading and rebuilding.
Cleanup only touches bldx-owned caches—not Blood's shared caches or toolchains.

## Develop

```sh
blood test
blood check
blood lint
blood build -o ./bldx
python3 tests/integration.py
python3 tests/cache.py
python3 tests/install.py
```
