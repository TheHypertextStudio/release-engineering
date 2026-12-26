# Development

## Quickstart

These commands build and test a fresh clone with no accounts, sign-ins or
package tokens.

Install Python 3.11 or newer (CI uses the version in `studio/toolchains.json`) and a Swift 6.0
or newer toolchain from Xcode on macOS 13 or newer. The native Sparkle test
generates an Ed25519 key, which the LibreSSL that ships with macOS cannot do, so
also install OpenSSL 3 or newer (`brew install openssl`) and put its `openssl` first on
`PATH`. Then, from the repository root:

```sh
python3 scripts/setup.py
swift build --jobs 2
swift test --jobs 2
.venv/bin/python -m unittest discover -s tests
.venv/bin/python scripts/build-release.py
```

`scripts/setup.py` creates `.venv`, installs the Python package into it and
resolves the Swift package dependencies that the native Sparkle test reads.
Setup is the same for maintainers and outside contributors, and it needs no
account or package token. The pull request checks decide everything else.

## Changing the product standard

Everything a product runs comes from this repository, so a change here reaches
every product on its next run after `v1` moves. These files own each part:

| Path                                    | Owns                                                                                                                                                                                                                     |
| --------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `studio/toolchains.json`                | Every tool version for every product and for this repository's CI                                                                                                                                                        |
| `studio/lint/`                          | The shared SwiftLint, SwiftFormat, ktlint, ESLint, Prettier and Ruff rules                                                                                                                                               |
| `studio/formatting.py`                  | `./run format`, which every product's pre-commit hook and conformance job runs                                                                                                                                           |
| `studio/commits.py`                     | The commit policy and the `commit_scopes` registry facts                                                                                                                                                                 |
| `studio/hooks.py`                       | The Git hooks `./run setup` installs                                                                                                                                                                                     |
| `studio/config.py`                      | The closed `studio.yaml` schema                                                                                                                                                                                          |
| `studio/lifecycle.py`                   | The checks each component kind runs                                                                                                                                                                                      |
| `studio/conformance.py`                 | The gate that rejects anything a product may not contain                                                                                                                                                                 |
| `studio/plan.py`                        | The lanes, emulator matrix and release jobs a product's facts select                                                                                                                                                     |
| `templates/run`, `templates/studio.yml` | The two files every product carries byte for byte                                                                                                                                                                        |
| `.github/workflows/product.yml`         | Runners, concurrency, timeouts, caching and release jobs                                                                                                                                                                 |
| `.github/workflows/release.yml`         | Moving `v1` after CI passes on `main`                                                                                                                                                                                    |
| `.github/workflows/ci.yml`              | This repository's checks: the Python suite on Linux for every change, and `swift test` with the native Sparkle test on hosted macOS only when a change touches the Swift package, `studio/macos.py` or `studio/tools.py` |

To bump a tool, change its entry in `studio/toolchains.json`, including the
SHA-256 for a downloaded binary, and run the tests. No workflow, template or
module may repeat a version, and `tests/test_toolchains.py` fails if one does.
To give products a new capability, add a `studio.yaml` fact that every product
can use, never a per-product command or exception.

## Other checks

Run these when you change a workflow or the Terraform modules:

```sh
actionlint
terraform -chdir=infra/modules/product init -backend=false
terraform -chdir=infra/modules/product validate
```

## The bootstrap mirror

This repository's `v0.1.0` release holds unchanged copies of the Studio's `bootstrap`
binaries, version 0.1.0. The `bootstrap` launcher in a product downloads them from here
and checks them against the original checksums, so a pull request needs no access to
another repository. Keep that release and its files.
