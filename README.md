# bldx — Blood execute

Run Blood projects straight from Git. `bldx` fetches, builds, and caches them—no
manual clone or per-project installation needed.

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
```
