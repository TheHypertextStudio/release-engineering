# The Studio product standard

Read this before you add, change or debug anything that builds, checks, releases, deploys or monitors a Studio product. A product repository holds its code, its tests and one `studio.yaml`. This repository owns everything else, and it is the only place where any of it may change.

On 2026-12-11 the 14 product repositories held 84 hand-written workflow files and 6 local actions. The four LogDate repositories carried byte-identical copies of the same runner plumbing. A 30-line Python check was pasted into 9 jobs. Node ran at 22 and 24, pnpm at four different versions, and the JDK at Temurin 17, Temurin 21 and JetBrains 21. Two repositories ran no CI on pull requests. Agents kept fixing the same problem in one repository at a time, and each fix became another copy. The standard below removes every copy, and it has no exception mechanism.

## Decision

Every product is a configuration of one shared implementation. A product declares facts in `studio.yaml`: its product identifier, its components and their kinds, its distribution channels, its bundle and application identifiers, its domains and its commit scopes. It never declares a command, a toolchain version, a lint rule, a formatter, a Git hook or a workflow step.

We turned down three alternatives:

- **Copying per-stack templates into each repository.** Copies drift, and drift is the defect.
- **Hosting the shared workflows or tools in `product-standards`.** That repository is private, and GitHub does not let the seven public product repositories call workflows in a private repository. Until 2026-12-11 it also installed copies of its formatter, Git hooks and commit policy into products under `.hypertext/`, `.githooks/` and `scripts/hypertext.py`, each with its own formatter pins, so two repositories owned the same versions. `product-standards` now keeps only the written rules and agent skills, and it links here for every implementation.
- **Pinning each product to a release of this repository** with `studio.lock.json` and a pin-update pull request per product. Pins let products lag on different versions, which is the same drift in another form.
- **Allowing per-product exceptions,** such as the old `release.legacy_files` digests or free-form `checks` commands. Every exception became a second implementation. A product that needs something the standard lacks gets a new `studio.yaml` field that every product can use. Otherwise the need goes away.

## What a product repository contains

| Path | Rule |
| --- | --- |
| `studio.yaml` | Product facts only, validated against the schema in `studio/config.py`. It includes `commit_scopes`, the product's registry of commit scopes, an optional `commit_identity`, an optional `generated` list of committed codegen output that no lint or format tool reads, and an optional `frameworks` list (`react`, `next`, `astro`) on each web component. |
| `run` | The launcher. Its bytes are identical in every product, and it runs the current `v1` release of this repository. |
| `.github/workflows/studio.yml` | The only workflow file. Its bytes are identical in every product. |
| `README.md` | The sections Status, Install (when there is something to install), Build, Code, Documentation, Contributing and License, in that order, as the README format in `product-standards` describes. |
| Source, tests, native projects | Owned by the product. Test selection lives in the native test plan, scheme or Gradle source set, never in CI. |

A product repository may not contain any other workflow, composite action, toolchain pin (`.nvmrc`, `.node-version`, `.tool-versions`, `.java-version`, `.xcode-version`, `.python-version`, `.swift-version`, `.sdkmanrc`, a `devEngines.packageManager` field in `package.json`), lint or format configuration (`.swiftlint.yml`, `.swiftformat`, ESLint, Prettier or Ruff configuration, `rust-toolchain.toml`, `clippy.toml`, `rustfmt.toml` or `.shellcheckrc`), `studio.lock.json`, or release, signing or deployment script. It may not contain copied standard code either: anything under `.hypertext/` (including the retired `.hypertext/commits.json` scope registry) or `.githooks/`, `scripts/hypertext.py`, or the `core/format.py`, `core/git_policy.py`, `core/git_setup.py` and `core/gate.py` copies of `product-standards`. A Gradle wrapper, Kotlin or Android Gradle Plugin version that differs from the pin, a Flatpak manifest on another runtime or runtime branch, and an Xcode team that differs from `release.macos.team_id`, also fail. So does a missing README, or one in another shape. The conformance gate (`./run conform`, and the first job of every run) fails the build when any of these exists.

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
  installer["signed installer job"]
  playapp["Play app launch job"]
  promote["promote job"]
  health["health job"]
  caller --> product
  product --> gate
  gate --> lanes
  gate --> emulator
  lanes --> candidate
  emulator --> candidate
  candidate --> installer
  candidate --> playapp
  candidate -. "reviewed candidate id" .-> promote
  gate --> health
```

`studio.yml` calls `product.yml` in this repository for every pull request, every merge queue entry, every push to `main`, every schedule and every manual dispatch. Every box above except the caller is a job inside `product.yml`. `product.yml` runs the conformance gate first, and the same job resolves `v1` to one commit that every later job checks out. For a pull request, a merge queue entry or a push, that job also runs `./run format --check` over the changed files and `./run commits` over the new commits. It then runs the lane for each declared component kind with the standard toolchain. Each lane runs `./run setup`, `./run check`, `./run build` and `./run acceptance`. A merge queue entry runs what the pull request ran, on the commits as they would land, and `studio / studio` is the one check its ruleset requires. A push to `main` also builds a signed candidate and delivers it to the beta channel. When the product ships a `direct` Mac app, the signed installer job then installs that candidate on a fresh hosted Mac. A promotion of a reviewed candidate publishes it to production. The owner starts it with `./run release promote`, which dispatches `studio.yml` with `action=promote`, the candidate id in `promote`, and the review evidence that binds the manifest digest. The same `action` input selects `withdraw`, `reconcile-one`, `health` and `diagnose`. The schedule runs the health lane against every production deployment and App Store reconciliation for products that ship there.

Runner selection, concurrency, cancellation of superseded and closed-pull-request runs, caching, timeouts and retries live once in `product.yml`. No product configures any of them.

A push to `main` skips every lane that a pull request already passed with exactly the same files, and goes straight on to the emulator tests and the candidate. Git gives equal files an equal tree id, so the plan compares the pushed commit's tree with those of the pull request runs that succeeded. The run's summary links the run that passed. Four cases still run the lane:

- The files differ, the pull request did not yet hold everything on `main`, or the pass is more than 24 hours old.
- The lane uses Node. Only `main` writes the [Turbo cache](#turbo-remote-cache) that every other run reads.
- `main` has not saved the tools of this lane's kind since `studio/toolchains.json` last changed. A pull request cannot read the tools another one saved.
- Somebody reruns the whole run, or GitHub does not answer.

A lane is not repeated when only the standard changed in between. The next pull request runs the new standard, and so do the candidate and emulator jobs.

### Runners

GitHub charges for every hosted minute a private repository uses and charges nothing for a public one. So a private product runs on the Studio's self-hosted pools, and a public product runs on hosted runners. The conformance job reads `repository.private` from the event and the plan names every later job's machine from it. Only an event that says the repository is public counts as public. A schedule carries no repository, so it runs on the pool.

`studio/toolchains.json` names the pools once under `runners`: `studio-linux` for Linux jobs and `studio-macos` for Apple jobs. The Linux pool spans ARM64 Macs and an X64 PC, and a job runs on whichever is free. A job names a processor only when its output or host virtualization depends on it, as the `aarch64` Flatpak does through `linux_arm64`, and the `x86_64` Flatpak and private Android emulator jobs do through `linux_x64`. Only one PC has an x64 processor, so `linux_x64` leaves out the `Linux` label: the runner service registers a machine for such a job with exactly the labels the job asks for, and GitHub then can't give that machine to a job that asks for `Linux` and runs anywhere. The conformance job and the summary job run before or without a plan, so `product.yml` repeats the Linux pool as a literal, and a test keeps it equal to the pin. Android lanes and candidates take the Linux pool, because the pinned Android Gradle Plugin (9.5 or later) fetches Google's own Linux `aapt2` for either processor.

Some jobs stay hosted for every product, because no pool can run them:

| Job | Why it stays hosted |
| --- | --- |
| Android emulators | They need x86 KVM. A private product runs them once per push to `main`, before the candidate, and skips them on pull requests. A public product runs them on both, and for each merge queue entry. Either kind also runs its `daily_api_levels` once a day, which a private product pays for. |
| Signed installer and Homebrew tap acceptance | They write `/Applications`, which a pool's job account cannot do. |
| .NET lanes | No Windows pool exists. |
| CodeQL | It runs only for public products. |

The pools run each job in a fresh VM as an account without `sudo`, so a lane step that installs packages runs only when `runner.environment` is `github-hosted`. The pool image carries what those steps would install.

## Toolchains

`studio/toolchains.json` is the only toolchain pin for every product. `./run setup` installs exactly these versions, and `./run doctor` fails on any other. When a component's setup fails, `./run setup` waits 15 seconds and tries it once more, because a package registry sometimes refuses a single download.

| Platform | Pinned tools |
| --- | --- |
| Apple | Xcode 27 on GitHub's `xcode-27` image, the Swift that ships with it, the iOS simulator device that tests run on, SwiftFormat 0.64.8, SwiftLint |
| Android and Kotlin | Temurin JDK 21, the Gradle wrapper version, Android Gradle Plugin, Kotlin, ktlint, detekt, the accepted Android SDK licenses |
| Web and services | Node 24.20.0, pnpm 12.11.2, Turbo, Cloudflare's `cf` CLI with the Wrangler it builds through, ESLint, Prettier |
| .NET | .NET SDK 10, installed by `actions/setup-dotnet` at the pinned version |
| Linux desktop | GNOME runtime 51 on Freedesktop SDK 26.08, Rust 1.99.1 through rustup, ShellCheck |
| Tooling | Python 3.14, Ruff |

The exact versions are in `studio/toolchains.json`. A version bump changes that file once, and every product picks it up on its next run.

Turbo refuses to run a workspace whose `package.json` names no package manager, so the engine owns that field. The `package.json` of every web component declares `packageManager: pnpm@<pnpm pin>`, and any other `package.json` that declares the field uses the same value. `./run setup` writes it, and the gate fails on a missing or different value. When the pnpm pin changes, `./run setup` writes the new value and refreshes that component's lockfile, because pnpm records the package manager there too, and the product commits both with its next change. Every other install, and every install in CI, uses the frozen lockfile.

A `cloudflare.config.ts` imports `cf/config` from the component, and the `cf` command hands a build to the `cf` and Wrangler that the component installs. A product therefore lists `cf` and `wrangler` in its own `package.json`, and those versions decide the build, not the engine's copies. Any `package.json` that lists either package must pin exactly the version in `studio/toolchains.json`. `./run setup` writes both pins in every `package.json` of a web component and refreshes that component's lockfile, and the gate fails on any other version. The two pins move together, because each Wrangler writes one version of the Build Output Specification and each `cf` reads a fixed set of versions. Wrangler 4.173 writes version 1, which `cf` reads from 1.0 on. On 2026-12-11 the standard paired Wrangler 4.173.1 with `cf` 1.0.0-beta.16, which reads only version 0, so every `cloudflare.config.ts` build failed until a product held Wrangler back by hand.

Every tool the engine downloads has a URL and a SHA-256 for each platform in that file, and the engine refuses bytes with another digest. The JDK is the Temurin release archive from `adoptium/temurin21-binaries`, so both local setup and CI's `actions/setup-java` composite action fetch the pinned tarball directly and never ask `api.adoptium.net` which build to download. `studio/toolchains.json` keeps the release's full Temurin semver such as `21.0.13+9.0.LTS` in `setup_java` for workflow pin checks and outputs. Every HTTPS request goes through `studio/network.py`, which names the engine in its user agent and falls back to the operating system's certificate bundle when Python ships none. python.org's macOS build is such a Python until its certificate installer runs.

An `ios` component is an iPhone and iPad app. It declares the same `project` or `workspace`, `scheme` and `test_plan` facts as a `macos` component. A multiplatform Xcode target that ships on the Mac and on iPhone declares one component of each kind with the same scheme, so each platform gets its own lane. Tests run on the `ios_simulator` device that `studio/toolchains.json` pins, on the newest runtime of the pinned Xcode. When the project runs `./gradlew` in a build phase to compile a shared Kotlin framework, its lane and its candidate also get the pinned JDK and Android SDK.

The Apple pin names both the Xcode version and the hosted image that carries it, `xcode_runner`, because GitHub ships one Xcode major per image. Every Apple job runs on that image and selects the pinned Xcode from it. On 2026-12-11 the standard moved every Apple product from Xcode 26.6 on `macos-26` to Xcode 27.2 on `xcode-27` in one change. LogDate's project uses object version 110, which only Xcode 27 opens, and `xcode-27` became generally available on 2026-10-15, so one pin can serve every product. The next Xcode major moves every product the same way.

## Checks

The component kind decides the checks. No product lists commands.

| Kind | `./run check` runs |
| --- | --- |
| `macos` | SwiftFormat lint, SwiftLint strict, `xcodebuild test` on the declared scheme's test plan, then `build` |
| `ios` | SwiftFormat lint, SwiftLint strict, `xcodebuild test` on the declared scheme's test plan on the pinned iPhone simulator, then an unsigned simulator `build` |
| `swiftpm` | SwiftFormat lint, SwiftLint strict, `swift test`, `swift build -c release` |
| `gradle` | ktlint, detekt, then `./gradlew check` with the shared verification script, which includes Android lint, unit tests and every coverage and API verification the build defines. Device tests run as `./run connected` on each declared emulator API level and Gradle Managed Device, once per declared variant. |
| `pnpm`, `cloudflare-worker`, `static-site` | ESLint, Prettier check, `turbo run` on whichever of `typecheck`, `test` and `build` the component defines, then `pnpm audit --prod --audit-level high` |
| `cloud-run` | The same Node checks when the component directory holds a `package.json`, and none otherwise. `./run build` builds the service image. |
| `scripts` | ESLint, Prettier check, `node --test` on every `*.test.mjs`, `*.test.js` and `*.test.cjs`, ShellCheck on every `.sh`, Ruff on every `.py`, `unittest` on every `test_*.py` and `*_test.py` with the pinned Python, and `bash` on every `*.test.sh` |
| `flatpak` | ShellCheck on every `.sh`, then inside the Flatpak SDK: `cargo fmt --check`, `cargo clippy --all-targets -D warnings`, `cargo test` under Xvfb, `cargo doc` with warnings denied and `blueprint-compiler format` on every `.blp`. `./run build` runs `flatpak-builder` on the manifest with its tests, validates every exported desktop file and AppStream metainfo, and writes a `.flatpak` bundle. |
| `homebrew-tap` | `brew style` on every cask in `Casks/`, then `brew ruby` on every `*_test.rb`. Every cask must pin an exact `version` and `sha256`. |
| `dotnet` | `dotnet format --verify-no-changes`, then `dotnet test` in Release with warnings as errors. `./run setup` runs `dotnet restore`, and `./run build` runs `dotnet build` in Release with warnings as errors. |

The `scripts` kind holds a product's own repository tooling, such as release or migration scripts and their tests. It never declares `distribution`, and its setup installs its dependencies only when it has its own `pnpm-lock.yaml`. A test that lives outside every component either moves into a component of the kind that runs it or is deleted with the script it tested. No product runs a test the engine does not know about. Its lane runs on hosted Linux.

The engine runs the pinned Turbo with the component directory as Turbo's root, and it passes `--skip-infer`, so a `turbo` that the product installs never replaces the pin. It asks Turbo only for the standard tasks the component defines, because Turbo fails on a task that nothing defines. A component without a `pnpm-workspace.yaml`, or whose workspace lists only the root package (`packages: ['.']`, kept for pnpm settings), runs in Turbo's single-package mode, where a task is a `package.json` script, so a Worker with `typecheck` and `test` scripts and nothing to build skips `build`. A workspace with a `turbo.json` runs the tasks its packages have scripts for, and a root script counts only when `turbo.json` declares it as `//#<task>`. A workspace without a `turbo.json` runs every package's own scripts, the root's included. A component that defines none of the three tasks skips Turbo.

One pnpm workspace may hold several components, such as a monorepo whose deployable apps are each a component beside the workspace root. Each workspace package then belongs to exactly one component: the innermost one whose folder holds it. A component runs Turbo only on the packages it owns, named with `--filter`, and a component that is a package of an enclosing workspace runs Turbo from that workspace with `--cwd`, so its `turbo.json` and its dependencies' tasks apply. The workspace root component owns the root's `//#<task>` tasks and every package that no nested component holds. ESLint and Prettier skip the folder of every nested component, which lints itself. Every package is therefore checked once, in one lane, and the lanes run side by side.

A `pnpm`, `cloudflare-worker`, `static-site` or `scripts` component whose tests call Apple tools, such as `swift`, `xcrun`, `lipo` or `plutil`, declares `platform: macos` and gets a Mac lane instead. The lane still installs the pinned Node. One rule places every lane: a private repository's lanes run on the Studio pools, and a public repository's lanes run on GitHub-hosted runners, its Mac lanes on the hosted `xcode_runner` image. A run whose repository the plan cannot establish counts as private. On even attempts, trusted runs of public repositories fall back from `xcode-27` to the self-hosted `studio-macos` pool (pinned Xcode 27.2) for non-privileged Apple lanes and `Candidate`, because GitHub sometimes drops Apple silicon jobs before a runner accepts them. A `macos` component that declares `ui_test_plan` stays off headless `studio-macos` because those VMs have no Aqua GUI session to activate the app, and any product with a packaged `privileged: true` component also keeps `Candidate` on hosted `xcode-27`. `Candidate` skips re-running checks for non-packaged `privileged: true` components because their dedicated hosted lane already verified them. Untrusted fork pull requests, privileged components, and Homebrew tap checks never reach a Studio pool; non-app privileged lanes fall back to GitHub's Intel Macs instead. A Studio guest runs as an account without `sudo`, so a component whose tests need root declares `privileged: true` and keeps the hosted image. The installer job of a public repository stays on the hosted image. Promotion moves reviewed bytes, so it runs on Linux unless the product has an App Store component, whose upload needs Apple's tools. Every other kind rejects `platform`, because it already fixes its runner: the Apple kinds need Xcode, Gradle emulators need Linux KVM, Flatpak and Cloud Run need Linux and Docker, .NET runs on Windows and a Homebrew tap runs on a Mac.

`./run setup` signs pnpm in to GitHub Packages whenever `NODE_AUTH_TOKEN` is set. It writes a user config that holds only the registry token and points `NPM_CONFIG_USERCONFIG` at it, so a lane, the candidate job and a developer's machine install `@thehypertextstudio` packages the same way.

`./run acceptance` runs after `build` and also depends only on the kind.

| Kind | `./run acceptance` runs |
| --- | --- |
| `macos`, `ios` | `xcodebuild test` on the declared `ui_test_plan` on the component's platform with its staging build settings, then exports the screenshots and screen recordings the tests attach to `build/screenshots` |
| `static-site` | An internal link check over the built Worker assets: every relative link and every root link to a file must resolve to a built file |
| `static-site`, `cloudflare-worker` | Playwright in every browser its config runs (Chromium, Firefox or WebKit) when the component holds a `playwright.config.*` |
| `homebrew-tap` | On a GitHub-hosted Mac only: every cask from this commit installs, its apps pass `codesign --verify --deep --strict`, `spctl --assess` and `stapler validate`, a second install changes nothing, uninstall removes the apps, and `brew upgrade` moves the cask's previous version to this one |

The shared Homebrew tap is a product too. Its repository is named `homebrew-<tap>` and declares one `homebrew-tap` component, and its lane runs on the pinned `xcode_runner` Mac image without selecting Xcode. Direct Mac promotion moves a cask's `version` and `sha256` on the tap's `main`, so that push runs the tap's own pipeline, and the acceptance above proves the moved cask installs on a clean Mac and upgrades from the version before it, which it reads from the tap's Git history. Acceptance taps the casks with `brew tap-new` and copies them from the checkout, so it installs exactly this commit. It never runs outside a GitHub-hosted Mac, because it writes to `/Applications`.

A UI test plan whose screen capture format is video records each test. `./run acceptance` re-encodes each test's recording with `avconvert` at 960x540 into `build/screenshots/flows/NN-<suite>-<test>.mp4`, numbered in test order, and deletes the raw recordings. The lane uploads UI test screenshots and flow videos even when the tests fail. The engine keeps flow videos first, in test order, then screenshots in name order, until the 20 MB budget is spent, and the upload uses maximum compression and two days of retention, so a month of runs stays inside the 0.5 GB artifact cap.

The signed installer job uses only the candidate's reviewed bytes. It checks the DMG digest against the candidate manifest and copies the app into `/Applications` with `ditto`. It then runs `codesign --verify --deep --strict`, `spctl --assess` and `stapler validate`. It requires `CFBundleIdentifier` to equal `bundle_id`, and `SUFeedURL` and `SUPublicEDKey` to equal the declared Sparkle feed and key. Last, it launches the app by bundle identifier and fails if the app exits within five seconds.

A `gradle` component declares its device suites under `emulator`. `api_levels` lists emulator API levels, which the emulator job boots with the `google_apis` x86_64 image on the AVD hardware profile named by `profile`, `pixel_2` unless the component names another, such as `pixel_6`. Without a profile the emulator boots a small generic screen, and layout tests fail on it. Before the suite starts, the job hides Android's error dialogs, because a cold emulator often raises a System UI "isn't responding" dialog that takes window focus from every test. `managed_devices` lists Gradle Managed Device or device-group names from the product's build, such as `phoneApi34` or `acceptanceGroup`, and Gradle boots those itself with software rendering. `variants` lists the variants every suite runs, such as `plainDebug` and `gmsDebug`. Each API level and each managed device becomes one hosted KVM job per variant. A private product runs these jobs only on a push to `main`, as described under [Runners](#runners). `daily_api_levels` is optional and lists the API levels to test once a day on `main`, so an app that supports many Android versions can keep `api_levels` short. A bug that only a daily version shows is found within about a day, not on the pull request. [Monitoring](#monitoring) describes that run and its alert. An API level without variants runs `connectedCheck` in every module except those under `benchmark/`, which `./run baseline-profile` runs on its own device, and a managed device without variants runs the `debug` variant. Every job keeps its test results and captures for one day, even when the tests fail. GitHub refuses that upload while the organization's artifact storage is used up, so `./run connected` also prints each failed test and the start of its stack trace in the log. A product selects tests inside a suite with its own managed device groups and test filters, never with CI arguments.

Every `gradle` component with `distribution: play` ships a [Baseline Profile](https://developer.android.com/topic/performance/baselineprofiles/overview), which lists the code Android compiles at install so the first launches are fast, and a startup profile, which R8 uses to put launch code first. The app holds its journeys, in a `com.android.test` module that applies `androidx.baselineprofile`, and sets `baselineProfile { mergeIntoMain = true }` in its own build file, because a release that lacks the setting builds without the profile and reports nothing. `./run baseline-profile` records them on the managed device `flagshipPhoneApi36` with the settings in `studio/lint/baseline-profile.init.gradle` and writes `baseline-prof.txt` and `startup-prof.txt` to the app's `src/main/generated/baselineProfiles`. It runs one emulator at a time, refuses to start with less than 20 GB of free disk space, and stops if less than 8 GB is left. Commit both files. [When to update the journeys and record again](https://github.com/TheHypertextStudio/product-standards/blob/main/docs/reference/android/baseline-profiles.md) is part of the product standards. An old profile still works but covers less of the app, so `./run check` says so, without failing, once a tenth of the app's own classes in the profile are gone from its sources. The conformance gate fails when either file is missing, when either holds none of the app's own code, or when the app's build file lacks that setting. The candidate fails when the release bundle has no compiled profile, has one of 1.5 MB or more, or was not ordered for startup by R8. No setting skips this. A version catalog that names `androidxBenchmark` must use the version pinned in `studio/toolchains.json`.

`./run dev` also depends only on the kind. A web component runs its `dev` script. A `gradle` component with an `application_id` installs its first declared device variant, or `debug`, on the connected device or emulator, and any other `gradle` component runs Gradle's `run` task, such as a server built with the `application` plugin. `./run setup` has already started the component's declared test services.

A `gradle` component that uses Firebase sets `google_services` to the path of its `google-services.json` inside the component, such as `src/release/google-services.json`, and also declares its `application_id`. The candidate writes the `staging` environment's `GOOGLE_SERVICES_JSON_BASE64` secret to that path before it builds. It fails first when the secret is missing, is not a `google-services.json`, or has no Android client for the component's `application_id`. Products with several Firebase apps put every client in one file, which is the format Firebase already downloads. Pull request lanes and emulator jobs get no secrets, so a product's debug build must still build without the real file, for example with a placeholder its own build writes.

Kotlin static analysis has two layers. ktlint owns formatting and style. detekt runs from `studio/lint/detekt.yml` and checks only size limits (60 lines per function outside `@Composable` functions, 600 lines per class) and unused imports, parameters and private declarations. A private function that carries a Compose preview annotation, such as `@Preview` or `@PreviewLightDark`, is never reported as unused, because Android Studio and the screenshot tests call it. Every other detekt rule is listed and switched off, so a detekt upgrade cannot turn on a new default. detekt runs in full analysis mode without the build's classpath, which resolves each file's own declarations and never reports an unresolved library symbol as unused. Without that classpath detekt cannot see a call through a local variable whose type comes from a library, such as `val done by rememberUpdatedState(onDone)` followed by `done()`, so it would report the variable as unused. Unused local variables are therefore left to the Kotlin compiler, which reports them with the types resolved. detekt 2 is still an alpha, and the standard pins it because no stable release reads Kotlin 2.4. Products keep no detekt baseline, because a baseline is a per-product exception.

`./gradlew check` runs with `studio/lint/verification.init.gradle`, which makes `check` depend on `apiCheck`, `checkLegacyAbi`, `koverVerify` and `jacocoTestCoverageVerification` in every project that defines them. A product turns a gate on by applying the plugin and setting its thresholds in its own build, and the lane then enforces it the same way it enforces unit tests. The same script adds every `validate<Variant>DebugScreenshotTest` task from the Compose Preview Screenshot Testing plugin, so a product's reference images are a gate as soon as it applies that plugin. Release variants are skipped because they render the same previews again. An app whose previews do not fit in one lane's 90 minutes sets `screenshot_shards` to a number of lanes from 2 to 10. `./run check` then leaves the screenshot tests out, and each extra lane runs `./run screenshots --component <id> --shard 1/3` for its part. The engine splits the preview classes by their number of committed reference images, and the last lane runs every class that no other lane names, so a preview without a reference still fails. Without `--shard`, the command runs them all. Every Gradle lane uploads the plugin's HTML report and its rendered images as the `screenshot-catalog` artifact, even when validation fails, and keeps it for two days. A reviewer opens that report to browse every preview the product renders.

A Gradle build gets three things from the lanes, the emulator jobs and the candidate job. `GITHUB_ACTOR` and `GITHUB_TOKEN` hold the run's own identity and token with `packages: read`, so a build reads GitHub Packages Maven repositories through those two variables. A package in another repository must grant this repository read access in its package settings. `./run setup` writes the Android SDK license digests pinned in `studio/toolchains.json` into the runner's SDK, the Android Studio SDK, or a standard SDK in the tools cache when the machine has none, and it points `ANDROID_HOME` at that SDK. The Android Gradle Plugin then installs the platform, build tools and platform tools that the project's own `compileSdk` names, so no product file and no engine file repeats the SDK level. Accepting the pinned licenses is the same decision the old per-product workflows made with `sdkmanager --licenses`, which no longer writes them.

A `gradle` component's `path` is either the root of a Gradle build or one project inside it. The engine runs the wrapper of the enclosing build from the component's directory, so Gradle runs the tasks of that project and of the projects below it. One build can therefore hold several components, such as a phone app, a Wear OS app and a library, and each gets its own lane, checks and candidate artifact.

A component may declare `inputs`, a mapping of upper-case environment names to non-secret string values such as a public API origin. Every command the engine runs for that component sees them, in CI and locally, and no other component does. The schema rejects names that look like credentials (`*_KEY`, `*_TOKEN`, `*_SECRET`, `*_PASSWORD` and similar) and names that the runner or a toolchain owns (`GITHUB_*`, `ANDROID_*`, `JAVA_*`, `GRADLE_*`, `ORG_GRADLE_*`, `STUDIO_*`, `PATH` and similar). Credentials stay GitHub environment secrets.

The shared lint and format configurations live in `studio/lint/`, and each lane passes them to the tool explicitly, so a product file cannot change a rule. Every lint and format tool, and `./run format`, skips three kinds of files that a tool writes rather than a person, and every lint and format check also skips whatever Git ignores. The first is generated and vendored trees such as `build`, `.build`, `DerivedData`, `node_modules`, `.astro`, `.next`, `.open-next`, `.react-router` and `generated` at any depth. The second is package-manager lock files such as `pnpm-lock.yaml`, which pnpm rewrites in its own format, and conventional generated files such as `worker-configuration.d.ts` from `wrangler types`, `*.gen.*`, and any `docs.json` that sits beside a `docs.site.json` file (which `studio-docs config` generates with exact two-space JSON formatting). A standalone `docs.json` without a sibling `docs.site.json` is still formatted normally. The third is the paths a product lists under `generated` in `studio.yaml`, which are repository-relative paths or globs of committed codegen output, such as `[src/protocol/generated-validators.js, "public/*.bundle.js"]`. The first two lists live once in `studio/toolchains.py` (`GENERATED`, `LOCKFILES`, `GENERATED_FILES`, `DOCS_CONFIG`, and `DOCS_SITE_CONFIG`). The lanes pass all three on the command line, because SwiftFormat and SwiftLint resolve excludes written in a shared configuration against the configuration's own directory. The lanes ask Git for the ignored paths inside the component with `git status --ignored=matching` and pass those as well, so output that a tool writes into an ignored folder, such as the `.cloudflare/` tree that `cf build` writes inside a Worker, never reaches ESLint, Prettier or any other check. A product ignores such output in `.gitignore` and nowhere else.

The shared ESLint configuration needs no product configuration. A component with no JavaScript or TypeScript sources passes ESLint, because there is nothing to lint. ESLint reads only JavaScript, TypeScript and Astro files, whatever folder they sit in, so a shell test such as `scripts/ownership.test.sh` reaches only ShellCheck and `bash`. It declares runtime globals by file: Node for `.mjs` and `.cjs` files, `scripts/`, `bin/`, config files and tests, the browser for `public/`, `static/`, `assets/`, `client/`, `browser/` and JSX files, both Node and the browser for Playwright specs (`*.spec.*` files and files under `e2e/` or `acceptance/`), because a spec runs in Node while its `page.evaluate` callbacks run in the page, and the Workers runtime for `worker/` and `workers/` and for every file of a `cloudflare-worker` component. TypeScript files rely on the compiler for undefined names. An unused variable, argument, caught error or array element is allowed when its name starts with `_`, and so is a property dropped by destructuring into a rest object. Nested inline object types (`{ ... }`) inside TypeScript interfaces or type alias properties, index signatures and methods are banned through `no-restricted-syntax`; extract a named interface or type declaration instead. Top-level exported declarations and entry points must appear before private helper functions, enforced as an error with autofix (`eslint --fix`) through `eslint-plugin-perfectionist`'s `perfectionist/sort-modules` rule (pinned in `studio/toolchains.json`). It preserves author order within each group (`type: 'unsorted'`) and respects dependency order. For Kotlin products, detekt enables `style.ClassOrdering` as a warning so class members stay ordered top-down (properties, initializers, constructors, methods, companion object) without failing existing builds. A web component that lists `frameworks` in `studio.yaml` also gets those rule sets. `react` adds `@eslint-react` and JSX accessibility rules, `next` adds those plus the Next.js and Core Web Vitals rules, and `astro` adds the Astro and Astro accessibility rules. Every plugin version is pinned in `studio/toolchains.json`.

The shared rules leave out any rewrite that can turn valid code into code that does not compile or warns. SwiftFormat skips `trailingClosures`, which cannot tell when a trailing closure would match a different parameter, and `conditionalAssignment`, which leaves a `var` that is never mutated. SwiftLint skips `redundant_sendable`, whose correction deletes a `Sendable` that a conformance in another file needs. SwiftFormat 0.64.8 is the first release that parses a closure such as `{ (x: T) throws in #expect(throws:) ... }` and that does not nest one `#require` inside another.

### .NET and Windows

A `dotnet` component is a directory with one .NET solution or project, such as a Windows client or a decoder that proves a wire format on .NET. Its lane runs on `windows-latest`, where Actions installs the pinned SDK, and every lane step runs in Git Bash, so `./run` and the engine behave as they do on Linux and macOS. The launcher looks for `python3.14`, then `python3`, then `python`, because Windows names its Python `python`. A `global.json` may configure the test runner, but it may not pin another SDK. `dotnet format` reads the product's `.editorconfig`, because the tool cannot take a shared one by path. A .NET test is an MSTest, xUnit or NUnit project that `dotnet test` runs, so a console program that only checks a fixture becomes a test project.

### Flatpak apps

A Linux desktop app is a `flatpak` component. It declares one fact beyond the common ones: `manifest`, the path of its production Flatpak manifest inside the component. The component directory holds `Cargo.toml`, and the last module of the manifest builds the app. The manifest stays a native project file, like an Xcode project. It must run on `org.gnome.Platform` at the pinned GNOME branch, or on `org.freedesktop.Platform` at the pinned Freedesktop branch, and conformance fails it otherwise.

`./run setup` installs the runtime, the SDK and the SDK extensions the manifest names from Flathub, and it installs the pinned Rust with rustfmt and Clippy through a digest-checked `rustup-init`. The checks run that Rust inside the SDK build directory that `flatpak-builder --build-only` prepares, so they see the same system libraries the app ships against. The bundle itself compiles with the manifest's own SDK extension, which the pinned Freedesktop branch fixes. Build state lives in `~/.cache/hypertext-studio/flatpak`, outside the checkout, because a manifest's directory source copies the whole component into the build.

`product.yml` runs every `flatpak` component twice, once for `x86_64` and once for `aarch64`. A public product uses `ubuntu-latest` and `ubuntu-24.04-arm`, and a private product uses the Linux pool's machines with those processors. Each lane builds natively, so no lane emulates the other architecture. The plan names each lane's machine, and `product.yml` only reads it.

## Supply chain

Every product gets the same supply-chain checks, and no product configures them.

- The web lanes end with `pnpm audit --prod --audit-level high`, so a known high or critical advisory in a production dependency fails the change.
- The `codeql` job analyzes JavaScript and TypeScript on every pull request and push of a public product that has a web component. It uses `build-mode: none` on a hosted runner. Swift and Kotlin need a traced build, so CodeQL does not cover them yet. GitHub charges for code scanning on private repositories, so the job skips them.
- The candidate job writes an SPDX SBOM of the product checkout. On a public product it attests the build provenance and the SBOM of every candidate file through GitHub artifact attestations, which `gh attestation verify` checks. GitHub stores attestations for private repositories only on Enterprise Cloud, so a private product's candidate carries neither. The SBOM never becomes a workflow artifact, so it costs no artifact storage.

## Service images

A `cloud-run` component is a container image, whatever builds inside it. `./run build` and the candidate both run `docker build` with the repository root as the context, so a Dockerfile can copy shared modules, Gradle build logic or a pnpm workspace from anywhere in the repository. `build.dockerfile` names the Dockerfile relative to the component directory. The engine passes `NODE_VERSION` and `PNPM_VERSION` from `studio/toolchains.json` as build arguments to every image, so a Dockerfile that declares `ARG NODE_VERSION` builds with the pinned Node. `build.arguments` adds other build arguments, and it cannot set those two names. A service written with Gradle or any other non-Node build declares only the `cloud-run` component, and its lane installs no Node tools.

## Turbo remote cache

Every web lane and every candidate on a push to `main` authenticates to the shared Studio Turbo cache through `actions/turbo-cache`, from the same engine revision as the rest of the run. The action mints a short-lived Google ID token through workload identity, so no static cache token exists. Pull requests and every other event stay on the local cache, because they never receive the signing key or a token. The candidate therefore reuses what the `main` lanes of the same commit built. A product enables the cache with four repository variables, `GCP_TURBO_CACHE_WIF_PROVIDER`, `GCP_TURBO_CACHE_SERVICE_ACCOUNT`, `TURBO_API` and `TURBO_TEAM`, and the `TURBO_REMOTE_CACHE_SIGNATURE_KEY` secret, as `docs/remote-cache.md` describes. A product without them runs with the local cache and nothing fails. A failed cache sign-in also leaves the build on the local cache instead of failing the job.

## Formatting, hooks and commits

`./run format` formats a product with one formatter per language: Prettier for JavaScript, TypeScript, JSON, CSS, HTML, Markdown, YAML and Astro components (with the pinned `prettier-plugin-astro`), SwiftFormat for Swift, ktlint for Kotlin and Ruff for Python. It reads every formatter version and download digest from `studio/toolchains.json` and every style rule from `studio/lint/`. It formats in a private copy of the files, so no configuration a product carries can reach a formatter. Lock files, generated sources and anything `.gitattributes` marks `-format`, `linguist-generated` or `linguist-vendored` stay as they are.

The Prettier check in each web and `scripts` lane runs the command `./run format` runs, with `--check` in place of `--write`: the same Prettier install, the same `prettier-plugin-astro`, the shared configuration and `--no-editorconfig`. Before 2026-12-11 the lane ran a second Prettier from the web tool install without `--no-editorconfig`, and `./run format --check` read the staged copy while `./run format` wrote the working copy, so the two could disagree about an Astro page that one of them had just accepted.

| Command | What it does |
| --- | --- |
| `./run format [PATH...]` | Formats the working files, or the files under these paths |
| `./run format --staged` | Formats what is staged and restages it. Unstaged edits in the same file stay unstaged. |
| `./run format --install` | Installs the pinned formatter for every kind of tracked file. The Conformance job runs it after restoring its cache of these tools, so a run downloads them only after a pin changes, or when GitHub has dropped the cache after seven unused days. In GitHub Actions a tool download retries a failed connection for up to six minutes; on a person's machine it fails at once. |
| `./run format --check [BASE]` | Fails when a tracked file, or a file changed since `BASE`, is not formatted. It reads the working files, which are the bytes `./run format` writes, so a file passes as soon as it is formatted, staged or not. In GitHub Actions `BASE` is the pull request's base or the push's previous commit. |
| `./run commits [BASE..HEAD]` | Checks every commit in the range against the commit policy. In GitHub Actions the range is the pull request or push. |

The commit policy has four rules:

1. A header is `feat(scope): outcome`, `fix(scope): outcome` or `chore(scope): maintenance`, and a `chore` explains itself in a body. A `!` needs a `BREAKING CHANGE:` line.
2. The scope is one the product registers under `commit_scopes` in `studio.yaml`. Each entry maps a kebab-case domain to its description, or to a mapping with `description`, optional `includes` and `excludes` lists, `technical` and `retired`. A `feat` or `fix` in a scope that is not `technical` describes what people can do, without file names, code or framework names. Catch-all names such as `misc` and `general` are rejected.
3. The committer uses an `@hypertext.studio` address, unless `commit_identity` declares `{profile: personal, allowed_emails: [...]}`. `HYPERTEXT_ALLOW_NON_STUDIO_EMAIL=1` allows one authorized exception. Co-author trailers are unrestricted.
4. `main` stays linear. A merge commit fails the check, and the pre-push hook refuses to delete or rewrite `main`, so pull requests merge by rebase.

`./run land` is the one command that puts a branch on `main`. It installs the hooks, rebases the branch onto `origin/main`, checks its commits against the commit policy, pushes only that branch with `--force-with-lease --force-if-includes`, reuses the branch's open pull request (it never creates a second one), and merges by rebase. A branch without an open pull request needs `./run land --body-file PATH`, where the file holds the description, and land stops before pushing without it. It never uses the commit messages as the description, because a pull request exists to give developers understanding. Write the description from [the Studio's pull request template](https://github.com/TheHypertextStudio/.github/blob/main/.github/pull_request_template.md). With an open pull request, `--body-file` replaces its description. It passes `--auto` only where a ruleset on `main` requires status checks. Elsewhere it waits for the checks, then merges. It refuses `main` and `release/*`, a dirty tree and a rebase conflict, and it leaves no rebase half-done.

`./run setup` installs four Git hooks into the clone's own hooks directory, which every worktree of the clone shares. Each hook only runs `./run hook NAME`. Setup also adds `.studio/`, where the engine writes build output and journals in any component, to the clone's `.git/info/exclude`, so no product lists it in `.gitignore`. The pre-commit hook checks the committer and runs `./run format --staged`. The commit-msg hook checks the message, the pre-push hook checks every commit the push publishes, and the post-commit hook finishes formatting after a commit that named its paths. Setup retires the hooks that repositories installed for themselves before the standard existed, in the clone and in every linked worktree. It unsets every `core.hooksPath` in the repository's own Git config and in each worktree's config, such as `.githooks`, `.husky/_` or the `hypertext-formatting-hooks` directory that `.hypertext/formatting/install.py` created. It moves a hook it replaces, and any hook that runs `.hypertext/`, `.githooks` or `scripts/validation/` code, to `NAME.retired` beside it, so Git no longer runs it and nothing is lost. A `core.hooksPath` in your own global Git config still stops setup, because setup does not change configuration outside the repository.

The launcher runs the engine on the Python minor version that `studio/toolchains.json` pins. It looks for `python3.14` and then `python3`, and it stops with an install instruction when neither is 3.14. A hook therefore never runs on the Python 3.9 that macOS ships as `/usr/bin/python3`.

## Release and distribution

Every Studio repository and deliverable uses Semantic Versioning at or above `0.1.0` (`MAJOR.MINOR.PATCH` without leading zeroes or a `v` prefix). Release candidates, `studio.yaml` `release.version`/`release.next_version`, Play bundles, Android `versionName`, and Apple `MARKETING_VERSION` require numeric `MAJOR.MINOR.PATCH` >= `0.1.0` so one reviewed candidate artifact can promote from beta to production without rebuilding. Unpublished package manifests (`package.json`, `Cargo.toml`, `pyproject.toml`) may carry SemVer 2.0.0 pre-release or build metadata at `0.1.0` or higher (for example `0.1.0-dev`), and `./run conform` rejects any non-SemVer or pre-`0.1.0` declaration such as `"1.0"` or `"0.0.19"`. Every candidate autoincrements from Conventional Commits since the previous production record or annotated `build/<number>` candidate tag (`!` or `BREAKING CHANGE:` bumps major, `feat` bumps minor, `fix` or maintenance bumps patch). Rerunning the exact same commit reuses its SemVer and advances only its build number.

Every product follows the same states: a candidate from `main`, then the beta channel, then production on promotion of a reviewed candidate. A component's `distribution` field picks the channels. The steps are identical for every product that uses a channel.

Promotion runs the engine that built the candidate, so a later change to `studio/toolchains.json` does not force a rebuild. Before any credential is available, the live engine checks two things. The candidate's engine must be an ancestor of the live one, which means it reached `main`. The candidate's recorded toolchain must also match the pins in its own engine. A candidate from any other commit is refused.

Each candidate carries one numeric build number, which Apple builds use as `CFBundleVersion` (and so the Sparkle feed and App Store Connect) and which orders candidates for promotion. It is one above every build number the product already used: the `build/<number>` tags earlier candidates created, the build numbers in its promotion and production records, and, for an App Store app, every build App Store Connect holds for it. The candidate claims its number by creating an annotated `build/<number>` tag recording `studio-version: <semver>` at its commit before it builds. A rerun claims the next number, and a candidate that fails after its claim leaves that number unused. A refused App Store Connect read stops the candidate. No product declares a build number or offset.

| Kind | `distribution` | Beta | Production |
| --- | --- | --- | --- |
| `macos` | `direct` | Sparkle beta feed | Notarized Developer ID DMG and Sparkle ZIP on the GitHub Release `v<version>`, Sparkle feed on the update host (pulled into the Homebrew tap automatically) |
| `macos` | `app-store` | TestFlight | App Store |
| `ios` | `app-store` | TestFlight | App Store |
| `gradle` application | `play` | Play internal track | Play alpha, beta, and production tracks |
| `cloudflare-worker`, `static-site` | `workers` | Workers staging | Workers production |
| `cloud-run` | `cloud-run` | Staging revision | Production traffic |
| `pnpm` package | `npm` | none | npm or GitHub Packages |

A phone app and its Wear OS, TV or Automotive companion ship under one Play `application_id` as separate `play` components, each with its own `form_factor` (`phone` by default, `wear`, `tv` or `automotive`). A form factor other than `phone` uses Play's prefixed tracks, such as `wear:internal` and `wear:production`. The schema rejects two components that ship one application on the same form factor.

A Play app with product flavors names the one variant Play ships under `release_variant`, such as `gmsRelease`. The candidate then runs `bundleGmsRelease` and takes the single bundle AGP writes under `build/outputs/bundle/gmsRelease`, and `./run build` runs the same task. Without the fact the candidate runs `bundleRelease`, which suits an app without flavors.

Play version codes come from Play, not from the CI run. Before it builds, the candidate reads every version code Play holds for the application (uploaded bundles, uploaded APKs and track releases) in an edit it discards, and gives the next Play component the highest of them plus one. Components that share an application take consecutive codes in form-factor order: phone, then Wear OS, TV and Automotive. An application with no uploads starts at 1. A rerun reads Play again, so it takes the next free code, and a candidate that fails before it uploads leaves no gap. Candidate runs of one repository queue one at a time and upload in the same job, so no other run can claim the code between the read and the upload. A refused Play read stops the candidate. A held component never leaves the candidate, so it builds with version code 1 and never asks Play. `./run release bundle` follows the same rule; it has no flag to choose a code.

A Play app that is also installed directly, outside Play, names that variant under `sideload_variant`, such as `plainRelease`. The candidate then runs `assemblePlainRelease` in the same Gradle run as the bundle, with the same version code, version name and upload key, and records the one APK AGP writes as a `sideload` artifact named `<component>-<version>.apk`. A signed candidate rejects an APK without an APK signing block, and runs `apksigner verify` when the SDK provides it. A held app without an upload key records the APK with `signed: false`. Play promotion moves only the bundle, so the APK is reached through the candidate artifact and the readiness release.

Any delivered component may declare `hold: true`. The candidate still builds, signs and records its artifact, but the engine delivers nothing for it to beta and skips it on promotion. A Play listing that does not exist yet, or that the owner has not opened to automated uploads, stays on hold until the product removes the fact. A held Play component may build before its `ANDROID_UPLOAD_*` secrets exist. The candidate then records an unsigned bundle with `signed: false`, so `main` stays green while the owner creates the upload key. A Play component that is not held fails the candidate without the upload key.

Play components move across tracks (`internal` → `alpha` → `beta` → `production`) without rebuilding: `./run release promote --candidate <id> --evidence <review.json> --track alpha` promotes the reviewed version code to closed testing, `--track beta` promotes to open testing (activating `https://play.google.com/apps/testing/<application_id>`), and `--track production --rollout 0.05` runs a staged production rollout. `./run release tracks` (or `action=tracks` in GitHub Actions) inspects live track state in a read-only edit. With `--check-text`, which GitHub Actions always passes, it also compares every version a track holds with its candidate's bundle, and fails when the text differs. Run `scripts/bootstrap-play-product.sh` once per Android product to provision GCP Workload Identity Federation, service accounts, GitHub environment bindings, and Play upload secrets.

Play builds the APKs people install from the uploaded bundle, and it can add its own saved text. The candidate uploads the bundle without putting it on a track, downloads those APKs through the Play Developer API and compares every string, plural and string array in every language with the bundle. It gives the version to internal testers only when no text differs, and otherwise fails and lists each difference in the log and the run summary. If Play generates no APKs for a bundle that no track holds, the candidate releases it to internal testing first and then compares. Promotion compares again before it moves the version to another track. Text that Play adds under a name the bundle does not have is listed as unused, because no code in the app can ask for it. The report also names each language Play adds or replaces, even while its words still match, because Play keeps its saved copy when the app's text changes. That comes from Play Console, under Grow users > Translations > App strings. Never list the language the app is written in there. Play also makes a small placeholder for each app that Android archives, and the comparison leaves it out. A product that publishes through its own workflow runs `python -m studio.play_text --application-id <id> <bundle>...` on the bundles it uploaded.

After the upload, a separate job installs those generated APKs on an emulator with the newest Android version in the component's `emulator.api_levels`, and opens the app twice, each time as a new process. It reports a crash, a freeze or an app that closes by itself, with the stack trace. The device tests run a debug build, so this is the only check that opens the shrunk, signed app that testers get. It covers phone apps that declare `emulator.api_levels` and are not on hold, and it needs an `x86_64` build of any native code. A failure fails the run, so that candidate cannot be promoted. The `tracks` action repeats the check for the version internal testers have. `python -m studio.play_launch --application-id <id>` runs the same check on a connected emulator.

Every candidate, promotion, and Play tracks run appends a readable Markdown table of clickable install and tester opt-in links to `GITHUB_STEP_SUMMARY`, writes it into `review.md`, and includes it in the draft candidate GitHub Release notes. On candidate upload, the engine autopopulates TestFlight public invite links from App Store Connect's `betaGroups` API, uploads Play bundles to Google Play Internal App Sharing for a direct `downloadUrl` when enabled, and uploads any `sideload_variant` APK as a standalone release asset for one-click download. Optional `internal_testing_url` (on `play` components) and `testflight_url` (on `app-store` components) overrides in `studio.yaml` remain supported and validated.

An Xcode app declares public per-environment values, such as API origins, under `build_settings` with `staging` and `production` keys. Lanes build and test with the staging values, and the candidate archive uses the production values, because promotion ships the candidate's bytes unchanged. `docs/macos.md` lists the rules.

An App Store app ships once it declares `app_store_id`, the numeric identifier of its App Store Connect record. Until then its lane still runs, but no candidate packages it, because only the owner can create the record. Each candidate uploads its App Store builds to TestFlight, and promotion submits that same build for review.

A Mac app that cannot live in the App Sandbox, such as Curfew with its privileged helper, declares `distribution: direct`. Nothing else about its pipeline differs.

### Direct Mac releases

Promotion of a `direct` app runs two steps in order, and the journal records each one so a retry resumes where the last run stopped. The promotion journal and the `production-<candidate>` record are draft releases, because a public repository's releases page is its changelog.

1. It creates the GitHub Release `v<version>` at the candidate's commit. The notes are `release-notes/<version>.md` at the product root, the one release notes convention for every product. Customers read them on the website and on GitHub, so they say what changed for the person using the product. The conformance gate refuses notes that name a database, server plumbing, an internal design, the release process, a commit or a pull request. The candidate copies that file when it exists, and promotion fails before any production step when it does not. The release carries the DMG as `<App>-v<version>.dmg` and the Sparkle ZIP, and promotion downloads both over HTTPS and compares their SHA-256 to the reviewed bytes. A retry that finds the release must find the same bytes.
2. It deploys the update host. `release.macos.sparkle.host` names the `distribution: workers` component that serves the feed, and the engine adds the candidate's `appcast.xml` to that Worker's production assets at the path of `feed_url`. The host deploys after the release exists, so the feed never names a missing download.

`TheHypertextStudio/homebrew-tap` pulls published GitHub Releases automatically on a schedule using its own built-in `GITHUB_TOKEN`, so no product repository holds cross-repository write credentials to the tap.

`release.macos.sparkle.download_url` defaults to the GitHub Release, so the feed's enclosures point at `https://github.com/<repository>/releases/download/v<version>/`. A product that declares `release.hosting.bucket` keeps the older Cloud Storage feed instead.

### Workers components

Every Cloudflare project in the Studio uses `cf`, Cloudflare's CLI, and describes its Worker in `cloudflare.config.ts`. New projects start that way. Wrangler stays installed beside `cf`, which bundles through it, but no script, workflow or document tells anyone to run it when `cf` has the command. The Wrangler rows below keep an older project shipping until it moves, and nothing new may start on them. `cf migrate` drafts the move.

Three habits keep a `cf` project simple:

- A site or app whose framework `cf` would try to build itself keeps `cloudflare.config.ts`, `wrangler.config.ts` and a `package.json` with the two pins in its own `hosting` directory, which `deploy.config` names.
- One configuration serves every environment through `mode`. An unknown mode fails, and no mode means local development, so forgetting it never reaches a hosted Worker.
- `Env` comes from the configuration with `InferEnv`, so nothing generated needs to be committed or refreshed.

A `cloudflare-worker` or `static-site` component needs no build facts. The engine finds its configuration by name in the component directory, in this order: `cloudflare.config.ts`, `wrangler.jsonc`, `wrangler.json`, `wrangler.toml`, `wrangler.config.ts`. `deploy.config` names a configuration in another directory, such as `hosting/cloudflare.config.ts`. A `build` script in the component's `package.json` runs first when it exists, so a site builds its pages before the Worker output.

| Configuration | Build, once per environment | Promotion |
| --- | --- | --- |
| `cloudflare.config.ts` | `cf build --mode <environment>`, which writes a self-contained `.cloudflare/output/v1` with the static assets | `cf deploy --prebuilt --mode <environment> --provision=false` |
| `cloudflare.config.ts` with a container that has a Dockerfile | The same build, in which `cf` also builds each image, then `cf containers push` to the account's Cloudflare registry, tagged with the source revision. The output names the pushed images instead of the local ones | The same deployment |
| Any Wrangler configuration | `wrangler deploy --dry-run --env <environment> --outdir .studio/worker/<environment>` | `wrangler deploy --no-bundle --env <environment>` with the reviewed configuration |
| A JSON, JSONC or TOML Wrangler configuration with `assets.directory` | The same dry run, then a copy of the assets directory into the output's `assets` | The same deployment with `--assets assets` |
| A JSON, JSONC or TOML Wrangler configuration whose environment declares `containers` built from a Dockerfile | The same dry run, then `docker build --platform linux/amd64` of each image and `wrangler containers push` to the account's Cloudflare registry, tagged with the source revision | The same deployment, with the reviewed configuration naming the pushed images instead of the Dockerfiles |

Each build step of an environment receives `STUDIO_ENVIRONMENT` set to `staging` or `production`. They also receive the plain-text settings that environment's Worker declares, as `bindings.text` in `cloudflare.config.ts` or `vars` in a Wrangler configuration, except names the runner owns, so a framework that inlines public settings at build time, such as Next.js or Vite, builds each environment with the values that environment serves. The values are declared once, beside the Worker that serves them. Because the engine reads `cloudflare.config.ts` before the first build step, that file must not import anything the build creates. A Worker script with an assets directory, such as a Next.js app built by OpenNext, carries its assets in the candidate as an assets-only Worker does. A container image is built once per environment by the candidate and never at promotion.

An assets-only Worker has no script, so it carries no `STUDIO_SOURCE_SHA` variable, and its `health_url` probe checks only that production answers. A repository with several Workers declares one component per Worker, each naming its configuration in `deploy.config`, and the components may share a directory. The environments are always `staging` and `production`. A component that declares no `distribution` ships nowhere, so its lane bundles a Wrangler configuration as written, without `--env`, and the configuration needs neither environment. The candidate builds both outputs, deploys `staging` at once, and keeps `production` for promotion, which deploys it without rebuilding and then probes the component's `health_url`. An update host must use `cloudflare.config.ts`, because only the Build Output Specification carries its static assets with the Worker.

A Worker that needs runtime secrets, such as OAuth or payment provider keys, lists their names under `deploy.secret_names`, one list per environment:

```yaml
deploy:
  secret_names:
    staging: [GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET]
    production: [GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, STRIPE_SECRET_KEY]
```

Each name is a GitHub secret of that environment, or a repository secret, with exactly that name. The credentials step of the candidate (`staging`) and promotion (`production`) jobs receives the job's secrets context as `STUDIO_ENVIRONMENT_SECRETS`. The engine takes that variable out of its own environment, writes only the declared names to a mode-0600 file under `$RUNNER_TEMP/studio-signing`, and masks each value. Every deployment of that environment then passes the file with `--secrets-file` to `cf deploy` or `wrangler deploy`, and the job's cleanup step deletes it. Cloudflare keeps every secret a deployment does not name, so a secret set by hand survives. A declared name that the environment lacks, or that is empty, fails the job by name before anything deploys. The schema rejects the pipeline's own credentials, such as `CLOUDFLARE_API_TOKEN`, so they never reach a Worker.

A Worker that owns a D1 database declares the migrations the engine applies before each deployment:

```yaml
migrations:
  type: d1
  binding: DB            # the D1 binding in cloudflare.config.ts
  directory: drizzle     # inside the component, flat *.sql files
  maintenance: MIGRATION_MAINTENANCE   # optional
```

The candidate packs `directory` next to the Worker outputs, so promotion applies exactly the migrations that were reviewed with those bytes. Migrations need a Worker built from `cloudflare.config.ts`, because its build output names the account and the database. The engine reads both from the reviewed output, then runs `cf d1 get` and refuses to continue unless the database with that id has the name the binding declares. It lists the unapplied migrations with `cf d1 migrations list`, applies them with `cf d1 migrations apply`, and deploys the Worker only afterwards, in staging and again in production.

`maintenance` names a text binding that the Worker reads to refuse writes while its database changes. The reviewed output must bind it to the text `false`, and the engine fails otherwise. When migrations are pending, the engine first deploys a copy of the reviewed output whose only difference is that binding set to `true`, then applies the migrations, then deploys the reviewed output itself. The last deployment is always the reviewed output, so a run that stops halfway leaves the Worker in maintenance until the next deployment applies the rest and ends it. Nothing is pending most of the time, and then the engine deploys once with no maintenance window.

A Worker that reads a Postgres database declares migrations of type `postgres` instead:

```yaml
migrations:
  type: postgres
  directory: dist/migrations   # holds migrate.mjs and every file it reads
deploy:
  secret_names:
    staging: [DATABASE_URL]
    production: [DATABASE_URL]
```

The component's build writes `migrate.mjs` into `directory`, beside every file it reads, as a self-contained Node program. The candidate packs that directory with the Worker outputs. Before each deployment, in staging and again in production, the engine runs `node migrate.mjs` in the reviewed directory with the environment's `deploy.secret_names` values in its environment, so it reaches the same database as the Worker it precedes. The migrator applies only what is pending and exits non-zero on failure, which stops the deployment before the Worker ships. Postgres migrations therefore require `secret_names` for both environments.

A Worker that builds from `build.output` keeps the older `migrations` facts (`database` and `compatible_contract`) that its Wrangler promotion reads.

## Credentials

The pipeline reads only these secret names, listed once in `STANDARD_SECRETS` in `studio/credentials.py`. Each is a repository or environment secret with exactly this name, or a `release.credential_bindings` entry that names a Secret Manager version. The pipeline masks every value and never prints it. A Worker adds the names it lists under `deploy.secret_names`, which deploy as Worker secrets, as the Workers section describes. Cloud access uses workload identity through the `STUDIO_STAGING_*` and `STUDIO_PRODUCTION_*` variables. A job signs in to Google Cloud only when the product uses it: a `credential_bindings` entry, a `hosting.bucket`, a `cloud-run` component, or a Play app. A product whose credentials are all GitHub secrets never signs in, even when those variables exist, so a Google Cloud outage, billing stop or identity change cannot block its candidates or promotions.

| Secret | Holds |
| --- | --- |
| `APPLE_CERTIFICATE` | Base64 Developer ID or Apple Distribution `.p12` |
| `APPLE_CERTIFICATE_PASSWORD` | Its import password |
| `APPLE_PROVISIONING_PROFILES` | JSON list of base64 provisioning profiles |
| `APPLE_API_PRIVATE_KEY`, `APPLE_API_KEY_ID`, `APPLE_API_ISSUER` | App Store Connect API key for notarization and the store |
| `SPARKLE_PRIVATE_KEY` | Sparkle Ed25519 private key |
| `ANDROID_UPLOAD_KEYSTORE_BASE64`, `ANDROID_UPLOAD_KEYSTORE_PASSWORD`, `ANDROID_UPLOAD_KEY_ALIAS`, `ANDROID_UPLOAD_KEY_PASSWORD` | Play upload key |
| `GOOGLE_SERVICES_JSON_BASE64` | Base64 `google-services.json` for the environment's Firebase project |
| `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID` | Workers deployment |
| `STUDIO_DISPATCH_TOKEN` | Cross-repository readiness notification |
| `CLOUDFLARE_ACCESS_CLIENT_ID`, `CLOUDFLARE_ACCESS_CLIENT_SECRET` | A Cloudflare Access service token in the `production` environment, read only by the health probe of a component that declares `health_access` |
| `TURBO_REMOTE_CACHE_SIGNATURE_KEY` | The product's Turbo cache HMAC key, read only by web lanes and the candidate on a push to `main` |

A Mac target never names its own provisioning setting. Its Release configuration sets `PROVISIONING_PROFILE_SPECIFIER` to `$(STUDIO_PROFILE_<BUNDLE>)`, where `<BUNDLE>` is the bundle identifier in upper case with every other character replaced by `_`. The component lists `direct_provisioning_profiles` as bundle identifier to profile name, and the engine passes each name in that setting. The conformance gate rejects any other variable. Every macOS release archive is universal, and the candidate fails if any Mach-O file in the app, including helpers and bundled command-line tools, lacks an `arm64` or `x86_64` slice.

## Monitoring

The health lane runs on a schedule for every product that declares a `health_url` or delivers a Play app. It probes each production deployment over HTTPS and keeps one open issue per failing component in the product repository. It closes that issue when the probe recovers. Every product uses the same probe and the same alert route. A delivered Play component without a `health_url` is judged by Play vitals instead. The lane reads the latest complete day of the user-perceived crash rate and ANR rate from the Play Developer Reporting API, and it fails the component when either rate is above Play's bad behavior threshold of 1.09% or 0.47%. A missing report or a missing permission fails the component too, so the alert never goes quiet. The lane reads vitals with the `staging` workload identity that uploads to Play, so that service account needs the View app information permission in Play Console. A component with `hold: true` is not judged.

An app that declares `daily_api_levels` also tests those Android versions on its first scheduled run of each day, in UTC. The schedule asks for a run every six hours, but GitHub starts them hours late and skips some, so the plan counts that day's earlier runs instead of reading the clock. When the tests do not pass, the `daily` job opens one issue labelled `studio-daily-tests` in the product repository, and it closes the issue when a daily run passes. To repeat the tests, rerun that scheduled run on GitHub, which tests the commit it ran on.

The same job sends store crashes to the crash hub in product-admin, for every component that Google Play or App Store Connect holds crashes for. `studio/crashes.py` turns each store's answer into one strict report: the exception's class name, the stack, and the version, system and device model. It never copies an exception message or a tester's comment, and the hub rejects a report with any other field. The job proves who it is with its own GitHub identity, so no product stores a credential or declares anything. Apple's API holds TestFlight crash logs only, so an App Store version reports through the app itself. What a report may hold, and what the hub does with it, is in product-standards, `docs/production-health.md`.

A component whose production host sits behind Cloudflare Access declares `health_access: cloudflare-access` next to its `health_url`. The probe then sends the `CLOUDFLARE_ACCESS_CLIENT_ID` and `CLOUDFLARE_ACCESS_CLIENT_SECRET` service token from the product's `production` environment secrets, and it reads that environment with `deployment: false`, so the schedule records no deployments. The probe never follows a redirect for such a component, because Access answers a rejected token with a redirect to a login page that returns 200. A redirect, or a missing token, fails the probe and opens the issue. A product whose `production` environment requires a reviewer cannot use `health_access`, because the scheduled probe would wait for approval. The health job enters one environment per run, `production` when any component declares `health_access` and `staging` otherwise, so a product that also ships a Play app keeps its `STUDIO_STAGING_*` variables at the repository level, where the production run can read them.

GitHub cancels a job when no hosted runner takes it in time, which happens when the organization's shared hosted capacity is full. The `studio` job starts a `health` run when it sees a job reported as `cancelled` or `abandoned`, and the `dropped` job in that run restarts the ones GitHub dropped. The schedule runs the same job, so a request that is lost is caught within six hours. It reads GitHub's stated reason, so a run that somebody stopped or a newer push replaced stays stopped. It restarts only the run of a branch that started last, so a rebuild of an older commit counts until a newer push arrives. It does so only while a pull request is open, and at most twice after a person starts the run.

GitHub's Apple silicon Macs run short most often. Its Intel Macs are separate capacity, so every even attempt of a hosted Mac lane, up to the eighth, runs on `spare_mac` from `studio/toolchains.json`, and the others run on `xcode_runner`. Two automatic restarts therefore try both, whichever attempt a person started. The spare image carries an older Xcode, 26.6. Only lanes with no Xcode project to open have a spare: Swift packages, and script or web components with `platform: macos`. `macos` and `ios` components, candidates and installers never leave the pinned Xcode. Swift package tests run one at a time there, because an Intel Mac encodes HEIC images in software and several tests encoding at once stall the whole run. Attempts count for the whole run, so a second attempt that somebody starts by hand uses the spare Mac too.

Promotion accepts a candidate when every job passed in the attempt that built it. It also accepts one whose run finished in a later attempt, such as a rerun of a dropped installer job, when every job of the latest attempt passed and that attempt carried the candidate job over. A rerun that builds the candidate again makes a new candidate with its own id, and the older one stays refused.

## Fixes that merge themselves

A pull request from a branch named `<anything>/crash-<signature>` or `<anything>/bugfix-<name>` merges without a person when CI proves it. Any other branch is left alone.

`fix_proof` runs the pull request's new and changed test files twice: with the fix, and again after putting every other changed file back to the code before it. It runs the pull request's code, so it has read access only and no secrets. `land_fix` starts after the `studio` check and never checks out the pull request. It merges when all of this is true:

- A new test failed on the old code and passes with the fix. For a crash, the failure must be the reported exception, through the function or file that crashed.
- The `studio` check passed.
- The pull request removes no line from an existing test and changes no workflow, `studio.yaml`, dependency, build or test configuration, migration or agent instruction.

Otherwise the pull request stays open, and for a crash the hub writes the reason in its Docket task. A freeze and an out-of-memory crash always wait for a person, because neither stops where its cause is.

GitHub starts no run for a push made with a workflow's own token, so `land_fix` sends the `component-ready` dispatch, which now runs the same lanes as a push to `main` before it builds the candidate. A merge still reaches staging and testers only. Promotion keeps its own approval.

The proof shows that the crash is gone. It can't show that the new behavior is the one people want, and a pull request's own test could be written to mislead it. On private repositories GitHub doesn't stop anyone with write access from merging past it, as the next section explains.

## Enforcement

The conformance gate runs first in every `product.yml` run, so a non-conforming change cannot pass CI. On the public product repositories, a repository ruleset requires the `studio` check, rebase-only merges and no direct pushes to `main`. GitHub enforces that ruleset, so nobody can bypass it.

GitHub Free cannot enforce rules on private repositories, and organization rulesets need GitHub Team. On the seven private product repositories the gate still fails the check, but GitHub does not block the merge. This gap stays open until the organization moves to GitHub Team or those repositories become public.

## Changing the standard

Change it here, in one pull request, with tests. After this repository's own CI passes on `main`, the release workflow moves the `v1` tag to that commit. Every product's next run uses it, so no product can run an older standard than another. A change to `templates/run` or `templates/studio.yml` reaches products through the engine as well. `./run setup` and `./run conform --fix` rewrite both files from the templates of the engine they run, and set the launcher's executable bit, so a product that holds an older copy runs one command and commits the result. The gate accepts the caller that the last template change replaced and prints a notice, so a new template never fails every product at once. An older copy fails. Nobody copies these files by hand. Each candidate manifest records the exact commit that built it, so a release stays traceable without per-product pins. Never change a product repository to work around the standard.

## Open questions

- Android emulator tests need x86 KVM, which only GitHub-hosted Linux provides. A private product therefore runs them only on a push to `main`, so a device-only failure surfaces after merge rather than on the pull request.
- The automatic merge can rerun JavaScript, TypeScript, Kotlin and Java unit tests. A Swift, Flatpak or device-only test cannot prove a fix yet, so those pull requests wait for a person.
- A template change still needs one `./run conform --fix` commit in each product. A scheduled workflow here could open and merge that commit in every product that calls `product.yml@v1`, but GitHub lets no workflow token write another repository's workflow files. It needs a GitHub App with contents, pull requests and workflows write access on the product repositories, and the organization's installed Apps hold only read access.
- SwiftPM cannot follow a moving tag, so a Swift package dependency on this repository still resolves to a commit in `Package.resolved`.
- `docs/rollout.md` records each product's migration as it happens.
