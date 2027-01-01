# Hypertext Studio release tools

The shared build, test and release tooling for [Hypertext Studio](https://hypertext.studio)'s projects.

A project describes itself in one file, `studio.yaml`. From that file, this tooling decides which checks to run, builds a release candidate from every change on `main`, and publishes a candidate after someone reviews it. It handles Mac, iPhone, Android, Linux and .NET apps, websites, Cloudflare Workers, Cloud Run services, and npm and Maven packages.

## Status

The Studio's projects use this today. We made it for our own projects. You are welcome to read it, copy from it or fork it, but we don't support other uses, and it can change without notice.

## Install

A project with one TypeScript package, published to npm, needs this in `studio.yaml`:

```yaml
components:
  - id: typescript
    kind: pnpm
    path: .
    distribution: npm
```

[`curfew-protocols`](https://github.com/TheHypertextStudio/curfew-protocols/blob/main/studio.yaml) has a complete file. The project also carries two files copied from [`templates/`](templates): the `run` command and a GitHub Actions workflow. Then these commands work the same way in every project:

```sh
./run setup    # install the exact tool versions and the Git hooks
./run check    # run the checks that CI runs
./run build    # build what a release would contain
```

`run` needs Python 3.14. It downloads the current version of the tooling from this repository's `v1` release, so projects don't choose a version.

## Build

You need a Mac with Swift 6 or later, and Python 3.11 or later. Building and testing a clone needs no accounts or tokens.

```sh
git clone https://github.com/TheHypertextStudio/release-engineering
cd release-engineering
python3 scripts/setup.py
swift build
.venv/bin/python -m unittest discover -s tests
```

[Development](docs/DEVELOPMENT.md) covers each part.

## Code

| Folder                     | Contents                                                                                                                      |
| -------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `studio`                   | The Python program behind `./run`, with the pinned tool versions and shared lint rules                                        |
| `Sources`                  | Swift libraries for build information, app updates through [Sparkle](https://sparkle-project.org), and repeatable screenshots |
| `gradle/widget-collateral` | A Gradle plugin that takes pictures of an Android app's widgets on a real home screen                                         |
| `actions`                  | GitHub Actions for installing tools and sharing a build cache                                                                 |
| `infra`                    | Terraform modules for hosting                                                                                                 |
| `templates`                | The two files every project copies                                                                                            |

## Documentation

- [The standard](docs/standard.md): what a project may contain, every `studio.yaml` setting and every check
- [The release sequence](docs/release-sequence.md): how a change becomes a release
- [macOS releases](docs/macos.md): signing, notarization, Sparkle and the App Store
- [The shared Turbo cache](docs/remote-cache.md)
- [Development](docs/DEVELOPMENT.md)

## Contributing

Bug reports and pull requests are welcome. Start with the [contributing guide](https://github.com/TheHypertextStudio/.github/blob/main/CONTRIBUTING.md).

Report security problems [privately on GitHub](https://github.com/TheHypertextStudio/release-engineering/security/advisories/new).

## License

[MIT](LICENSE)
