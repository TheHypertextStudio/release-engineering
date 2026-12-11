# The Studio product standard

Read this before you add, change or debug anything that builds, checks, releases, deploys or monitors a Studio product. A product repository holds its code, its tests and one `studio.yaml`. This repository owns everything else, and it is the only place where any of it may change.

On 2026-12-11 the 14 product repositories held 84 hand-written workflow files and 6 local actions. The four LogDate repositories carried byte-identical copies of the same runner plumbing. A 30-line Python check was pasted into 9 jobs. Node ran at 22 and 24, pnpm at four different versions, and the JDK at Temurin 17, Temurin 21 and JetBrains 21. Two repositories ran no CI on pull requests. Agents kept fixing the same problem in one repository at a time, and each fix became another copy. The standard below removes every copy, and it has no exception mechanism.

## Decision

Every product is a configuration of one shared implementation. A product declares facts in `studio.yaml`: its product identifier, its components and their kinds, its distribution channels, its bundle and application identifiers, and its domains. It never declares a command, a toolchain version, a lint rule or a workflow step.

We turned down three alternatives:

- **Copying per-stack templates into each repository.** Copies drift, and drift is the defect.
- **Hosting the shared workflows in `product-standards`.** That repository is private, and GitHub does not let the seven public product repositories call workflows in a private repository. `product-standards` keeps the written rules and links here for the implementation.
- **Pinning each product to a release of this repository** with `studio.lock.json` and a pin-update pull request per product. Pins let products lag on different versions, which is the same drift in another form.
- **Allowing per-product exceptions,** such as the old `release.legacy_files` digests or free-form `checks` commands. Every exception became a second implementation. A product that needs something the standard lacks gets a new `studio.yaml` field that every product can use. Otherwise the need goes away.

## What a product repository contains

| Path | Rule |
| --- | --- |
| `studio.yaml` | Product facts only, validated against the schema in `studio/config.py`. |
| `run` | The launcher. Its bytes are identical in every product, and it runs the current `v1` release of this repository. |
| `.github/workflows/studio.yml` | The only workflow file. Its bytes are identical in every product. |
| Source, tests, native projects | Owned by the product. Test selection lives in the native test plan, scheme or Gradle source set, never in CI. |

A product repository may not contain any other workflow, composite action, toolchain pin (`.nvmrc`, `.node-version`, `.tool-versions`, `.java-version`, `.xcode-version`, `.python-version`, `.swift-version`, `.sdkmanrc`, a `packageManager` field in `package.json`), lint or format configuration (`.swiftlint.yml`, `.swiftformat`, ESLint or Prettier configuration), `studio.lock.json`, or release, signing or deployment script. A Gradle wrapper, Kotlin or Android Gradle Plugin version that differs from the pin, and an Xcode team that differs from `release.macos.team_id`, also fail. The conformance gate (`./run conform`, and the first job of every run) fails the build when any of these exists.

## The pipeline

This is a component diagram of the pieces and the calls between them.

```mermaid
flowchart LR
  caller["studio.yml in the product<br/>(identical bytes everywhere)"]
  product["product.yml"]
  gate["conformance gate"]
  lanes["platform lane per component kind"]
  emulator["Android emulator lane"]
  candidate["candidate job"]
  promote["promote job"]
  health["health job"]
  caller --> product
  product --> gate
  gate --> lanes
  gate --> emulator
  lanes --> candidate
  emulator --> candidate
  candidate -. "reviewed candidate id" .-> promote
  gate --> health
```

`studio.yml` calls `product.yml` in this repository for every pull request, every push to `main`, every schedule and every manual dispatch. Every box above except the caller is a job inside `product.yml`. `product.yml` runs the conformance gate first, and the same job resolves `v1` to one commit that every later job checks out. It then runs the lane for each declared component kind with the standard toolchain. Each lane runs `./run setup`, `./run check` and `./run build`. A push to `main` also builds a signed candidate and delivers it to the beta channel. A promotion of a reviewed candidate publishes it to production. The owner starts it with `./run release promote`, which dispatches `studio.yml` with `action=promote`, the candidate id in `promote`, and the review evidence that binds the manifest digest. The same `action` input selects `withdraw`, `reconcile-one`, `health` and `diagnose`. The schedule runs the health lane against every production deployment and App Store reconciliation for products that ship there.

Runner selection, concurrency, cancellation of superseded and closed-pull-request runs, caching, timeouts and retries live once in `product.yml`. No product configures any of them.

## Toolchains

`studio/toolchains.json` is the only toolchain pin for every product. `./run setup` installs exactly these versions, and `./run doctor` fails on any other.

| Platform | Pinned tools |
| --- | --- |
| Apple | Xcode 26, the Swift that ships with it, SwiftFormat 0.64.1, SwiftLint |
| Android and Kotlin | Temurin JDK 21, the Gradle wrapper version, Android Gradle Plugin, Kotlin, ktlint |
| Web and services | Node 24.20.0, pnpm 12.11.2, Turbo, Wrangler, ESLint, Prettier |
| Tooling | Python 3.14 |

The exact versions are in `studio/toolchains.json`. A version bump changes that file once, and every product picks it up on its next run.

## Checks

The component kind decides the checks. No product lists commands.

| Kind | `./run check` runs |
| --- | --- |
| `macos` | SwiftFormat lint, SwiftLint strict, `xcodebuild test` on the declared scheme's test plan, then `build` |
| `swiftpm` | SwiftFormat lint, SwiftLint strict, `swift test`, `swift build -c release` |
| `gradle` | ktlint, then `./gradlew check`, which includes Android lint and unit tests. Emulator tests run as `./run connected` on each declared `emulator.api_levels` entry. |
| `pnpm`, `cloudflare-worker`, `cloud-run`, `static-site` | ESLint, Prettier check, then `turbo run typecheck test build` |

The shared lint and format configurations live in `studio/lint/`, and each lane passes them to the tool explicitly, so a product file cannot change a rule. Every lint and format tool skips generated and vendored trees such as `build`, `.build`, `DerivedData` and `node_modules` at any depth. The list lives once in `GENERATED` in `studio/toolchains.py`, and the lanes pass it on the command line, because SwiftFormat and SwiftLint resolve excludes written in a shared configuration against the configuration's own directory.

## Release and distribution

Every product follows the same states: a candidate from `main`, then the beta channel, then production on promotion of a reviewed candidate. A component's `distribution` field picks the channels. The steps are identical for every product that uses a channel.

| Kind | `distribution` | Beta | Production |
| --- | --- | --- | --- |
| `macos` | `direct` | Sparkle beta feed | Developer ID DMG, notarized, Sparkle production feed, Homebrew cask |
| `macos` | `app-store` | TestFlight | App Store |
| `gradle` application | `play` | Play internal track | Play production track |
| `cloudflare-worker`, `static-site` | `workers` | Workers staging | Workers production |
| `cloud-run` | `cloud-run` | Staging revision | Production traffic |
| `pnpm` package | `npm` | none | npm or GitHub Packages |

A Mac app that cannot live in the App Sandbox, such as Curfew with its privileged helper, declares `distribution: direct`. Nothing else about its pipeline differs.

## Monitoring

The health lane runs on a schedule for every product that declares a `health_url`. It probes each production deployment over HTTPS and keeps one open issue per failing component in the product repository. It closes that issue when the probe recovers. Every product uses the same probe and the same alert route.

## Enforcement

The conformance gate runs first in every `product.yml` run, so a non-conforming change cannot pass CI. On the public product repositories, a repository ruleset requires the `studio` check, rebase-only merges and no direct pushes to `main`. GitHub enforces that ruleset, so nobody can bypass it.

GitHub Free cannot enforce rules on private repositories, and organization rulesets need GitHub Team. On the seven private product repositories the gate still fails the check, but GitHub does not block the merge. This gap stays open until the organization moves to GitHub Team or those repositories become public.

## Changing the standard

Change it here, in one pull request, with tests. After this repository's own CI passes on `main`, the release workflow moves the `v1` tag to that commit. Every product's next run uses it, so no product can run an older standard than another. Each candidate manifest records the exact commit that built it, so a release stays traceable without per-product pins. Never change a product repository to work around the standard.

## Open questions

- LogDate's Apple jobs use GitHub's Xcode 27 preview image. If a LogDate app needs the 27 SDK, the standard moves every Apple product to Xcode 27 together.
- Android emulator tests need x86 KVM, which only GitHub-hosted Linux provides. The Android lane runs them there for every product.
- The health lane does not yet read store or crash reports. It probes HTTPS endpoints only.
- SwiftPM cannot follow a moving tag, so a Swift package dependency on this repository still resolves to a commit in `Package.resolved`.
- `docs/rollout.md` records each product's migration as it happens.
