# Curfew release adoption

Studio release maintainers must use this record to distinguish implementation
checks from shipping acceptance. Update it whenever Curfew passes a release
gate or a release operation changes.

## Decision

On October 5, 2026, we constrained the first rollout to shared release
engineering and Curfew direct distribution. The other product migrations
remain local, uncommitted work. They have not passed adoption acceptance.
Curfew cannot use the Mac App Store adapter with its unsandboxed profile.

We chose GitHub reusable workflows and a checksum-pinned zip application.
Product repositories keep native build facts and product tests. They cannot
copy signing, packaging, notarization or deployment implementations.
The [sequence diagram](release-sequence.md) records the approval and channel
boundaries. Existing bootstrap tooling continues to prepare worktrees.

## Studio product standard

The strict standard in [standard.md](standard.md) replaced per-product pins,
free-form checks and `legacy_files` exceptions on 2026-12-11.

### Implementation

These parts are implemented and covered by this repository's tests:

- `studio/toolchains.json` is the single toolchain pin, and `./run setup` and
  `./run doctor` install and verify it.
- The `studio.yaml` schema is closed. It rejects toolchains, checks, legacy
  files, release channels and every command field, and it requires a
  `distribution` for each delivered component.
- The kind decides each component's checks, and the lanes pass the shared lint
  configurations in `studio/lint/`.
- The conformance gate rejects other workflows, template drift, forbidden pin
  and lint files, mismatched Gradle, Kotlin, AGP and Xcode team values, and
  `studio.lock.json`.
- `product.yml` runs conformance, lanes per component, Android emulator jobs on
  hosted KVM, the candidate on `main`, promotion by dispatch, App Store
  reconciliation and scheduled health issues. It uses hosted runners only.
- Gradle lanes validate debug Compose preview screenshots and keep the
  rendered catalog for two days.
- A Gradle component's `google_services` path receives the environment's
  `GOOGLE_SERVICES_JSON_BASE64` secret before the candidate builds.
- The scheduled health lane also judges delivered Play apps by their Play
  crash and ANR rates. The staging Play service account needs View app
  information in Play Console.
- Play candidates upload a signed bundle to the internal track, and promotion
  moves that version code to production without a rebuild. The version code
  is one above the highest code Play already holds for the application, read
  from Play before the build. Each candidate's build number is one above every
  build number the product already used, claimed with an annotated
  `build/<number>` tag carrying `studio-version: <semver>`. SemVer starts at
  `0.1.0` and autoincrements from Conventional Commits against the latest
  production or candidate baseline. Homebrew tap updates authenticate via the
  shared org GitHub App (`HOMEBREW_TAP_APP_ID` and
  `HOMEBREW_TAP_APP_PRIVATE_KEY`), bootstrapped once with
  `python3 -m studio homebrew-auth-setup`. Maven candidates
  stage once and promotion publishes the staged files to GitHub Packages.
- Product workload identities bind `product.yml@refs/tags/v1` and the GitHub
  environment instead of per-product workflow revisions.
- `release.yml` moves `v1` after CI passes on `main`. The pin updater is gone.
- Mac release archives are always universal and every Mach-O file in the app
  is checked for both slices. Direct profiles use the engine-named
  `STUDIO_PROFILE_<BUNDLE>` setting, and the pipeline reads one documented set
  of secret names.
- Every lane runs `./run acceptance`: Mac UI test plans with retained
  screenshots, a link check for static sites and Playwright where a component
  declares it. A direct Mac candidate is installed and launched on a clean Mac.
  Playwright installs OS libraries with `--with-deps` only where the job is
  root or has sudo without a password. Studio's self-hosted Linux guests have
  neither and carry Playwright's system dependencies in their image, so there
  the lane downloads only the browsers.
- The `scripts` kind owns repository tooling tests.
- Direct Mac promotion creates the GitHub Release with notes from
  `release-notes/<version>.md`, updates the shared Homebrew tap and publishes
  the Sparkle feed through the update host. Workers components build and deploy
  from their `cloudflare.config.ts` or Wrangler configuration without build facts.
- Lint and format checks skip generated trees at any depth, and the plan's
  Node and Java lane flags reach the candidate and promote jobs intact.
- `./run format`, the commit policy and the Git hooks live here. Formatter
  versions and digests come from `studio/toolchains.json`, style from
  `studio/lint/`, and commit scopes from `commit_scopes` in `studio.yaml`. The
  conformance job checks formatting and commits on every pull request and push,
  and the gate rejects the `.hypertext/`, `.githooks/` and
  `scripts/hypertext.py` copies that `product-standards` used to install. This
  repository dropped its own `.hypertext/` copy at the same time.
- Gradle lanes, emulator jobs and the candidate job pass `GITHUB_TOKEN` for
  GitHub Packages. `./run setup` accepts the pinned Android SDK licenses, and a
  local probe showed the Android Gradle Plugin 9.5.2 then installing platform
  36, build tools and platform tools into an SDK that held only those licenses.
  Components declare non-secret build values under `inputs`.
- A `gradle` component may point at one project inside a larger build. Play
  components ship phone and Wear OS, TV or Automotive bundles under one
  application id by `form_factor`, and `hold: true` keeps any component's
  candidate from being delivered.
- Gradle lanes run the pinned detekt with `studio/lint/detekt.yml`, and
  `./gradlew check` runs every API and coverage verification the build defines.
- Device suites run per declared variant on emulator API levels and on Gradle
  Managed Devices or groups, and keep their results for two days.

- `health_access: cloudflare-access` lets the scheduled health lane probe a
  production host behind Cloudflare Access with the production environment's
  service token, and it treats an Access redirect as a failure.
- Web lanes audit production dependencies, public products run CodeQL on
  JavaScript and TypeScript, and public candidates carry build provenance and
  SBOM attestations. The canonical `studio.yml` grants `security-events` and
  `attestations`, so every product recopies it.
- `cloud-run` images build from the repository root with the pinned Node and
  pnpm as build arguments. A service without a `package.json` gets no Node
  checks or tools, so a Gradle server builds only inside its image.
- The `flatpak` kind checks a Rust desktop app inside its Flatpak SDK with the
  pinned Rust, ShellCheck and the shared rustfmt and Clippy configurations, and
  bundles it natively on hosted `x86_64` and `aarch64` lanes. Only unit tests
  cover the commands. LogDate for Linux is the first product that will run them.
- Web lanes and candidates on `main` use the shared Turbo remote cache
  through workload identity when the product sets the cache variables.
- Wrangler Workers with an assets directory, with or without a script, carry
  their static files in the candidate and deploy them with `--assets`.
- Several components may share one pnpm workspace. Each package belongs to the
  innermost component that holds it, Turbo runs only that component's packages
  from the workspace root, and ESLint and Prettier skip nested components.
- Worker builds receive `STUDIO_ENVIRONMENT` and, for Wrangler, the
  environment's plain-text `vars`, so build-time public settings follow the
  environment being built.
- Wrangler Workers with Dockerfile containers get each environment's image
  built and pushed to the Cloudflare registry by the candidate, and the
  reviewed configuration names the pushed images.
- Workers that read Postgres declare `migrations.type: postgres`; promotion
  runs the reviewed `migrate.mjs` with the environment's Worker secrets before
  each deployment. Only unit tests cover these four paths; Docket is the first
  product that will exercise them with real credentials.
- A Play component may name a `sideload_variant`. Its candidate assembles that
  APK in the bundle's Gradle run with the same version and upload key and
  records it as a `sideload` artifact. Only unit tests cover it; Curfew for
  Android is the first product that will use it, once its upload key exists.

### Acceptance

No product has adopted the standard yet, and `v1` does not exist until the
first release run. Each migrating product must also delete its copied
`.hypertext/` and `.githooks/` files, move its scope registry into
`commit_scopes`, copy the new `run` and rerun `./run setup` to replace its hooks. Each product needs its own acceptance: conformance passing
on its repository, a candidate built by the shared pipeline, and, for shipping
channels, a promotion with real credentials. The Play, Maven and emulator paths
have only unit tests, and no product has exercised them with real credentials.

## Evidence

Local Python behavior tests cover immutable manifests, failed prerequisites,
exact review digests, revoked and superseded approvals, deployment probes,
interrupted promotion journals, duplicate notifications, store isolation and
conditional update withdrawal. Four Swift SDK tests pass. The real Sparkle
2.10.0 tools have been exercised against a local signed fixture. This fixture
does not prove Developer ID distribution or previous-client acceptance.

Apple issued a Developer ID Application certificate for Hypertext Studio, LLC,
team T95VDD3A4W. Its certificate matches the protected private key. Apple
accepted the new Developer API key for a notarization history request.
Credential bytes remain outside source control.

The release projects are `hypertext-studio-releases` for hosting and
`hypertext-curfew-release` for Curfew workload identities and secrets.
Product access uses a separate namespace and service accounts.

Until the standard retired it, the pin updater used a repository-scoped SSH
deploy key in Secret Manager, readable only by a separate workload identity.
The `pins` identity no longer exists in the product module, so that key can be
deleted. A committed version override is consumed
when that version reaches production, so the next push derives a new version.

An independent review found that repository-wide impersonation grants defeated
phase isolation. The live grants now bind each account to a fixed provider
phase. The module maps that phase separately from repository identity. Review
also corrected target entitlement overrides and stale Swift resolution pins.
The actual Developer ID archive is blocked by missing App Groups profiles.
Apple Developer Support accepted case 102987990794 on October 6, 2026 to
investigate the Curfew identifiers previously provisioned under Personal Team
39AB9DY3K8. Registration and company-team profile creation await Apple's
guidance. Do not remove the existing identifiers or change Curfew's bundle IDs
while that case is open.

On October 6, a local Curfew production plan could not read its GCS state
because Google authentication returned `invalid_rapt`. The shared provision
command previously returned success after Terraform failed. The runtime now
propagates that failure. This attempt does not establish whether production
infrastructure has drifted. A fresh plan must run after Google authentication
is restored.

GitHub Actions was disabled on `TheHypertextStudio/release-engineering` until
October 6, despite the repository API reporting Actions as enabled. A maintainer
enabled it on the Actions page. The v0.1.4 tag predates that change, so its
automatic tag workflow did not run. Maintainers ran CI on the exact tag and
published its verified archive manually. Automatic push and pull-request
triggers passed hosted smoke runs on [PR #2](https://github.com/TheHypertextStudio/release-engineering/pull/2).

The first Curfew credential diagnostic only inspected GitHub secrets. It
reported Apple credentials as absent while Curfew declared Secret Manager
bindings. The shared diagnostic now checks those bindings with the product's
staging workload identity. It records unavailable bindings without printing
secret values. A legacy GitHub secret cannot mask an unavailable declared
binding. The candidate identity also admits the exact pinned diagnostic
workflow when a maintainer invokes it on the default branch. Pull-request refs
cannot assume that identity. A fresh diagnostic after Curfew adopts the new pin
must verify the live credentials before they count as ready.

## Open acceptance

Company websites use their native framework, pnpm and Wrangler commands.
Website deployment is outside this lifecycle engine. Mintlify remains the
product documentation publisher. No company website cutover or legacy hosting
retirement has been accepted by this cleanup.

The first signed Curfew candidate must pass hosted validation, notarization,
installation and launch on supported Macs. The reviewer must inspect its
shipping bytes and record licensed delivery and update evidence. A staging or
unsigned local app cannot replace this review.

The previous release must update through Sparkle without losing settings.
If no previous compatible direct release exists, record that fact and validate
an installed baseline before approving the first public feed.

Curfew supporting services and the website still require real staging and
production bindings before joining assembled candidates. Their old mechanisms
remain preserved. LogDate connected acceptance and migration gates remain
unchanged. Docket, native LogDate, Genny, Plasma and Storyloom require separate
adoption acceptance before their old implementations can be deleted.

## Recovery

The manual promotion workflow accepts `withdraw` for an exact candidate and
manifest digest. Withdrawal revokes its authorization before removing that
build from the current update feed. It keeps immutable download assets and
release history. Generation preconditions stop recovery from overwriting a
concurrent feed or another candidate's current metadata.

Publish a corrected client with a higher build number. Service recovery must
select a compatible previous artifact. Store releases remain subject to Apple
approval and a fresh authorization check.

## Lifecycle workflow compatibility and credential precedence

Candidate and validation workflows now read and validate the declared exact
Node version before selecting the native runtime. Promotion selects the reviewed
candidate's Node pin after source, policy, lock, root and engine preflight. These
checks run with the installed dispatcher in Python isolated mode, before
credential preparation; the exact candidate runtime is restored only for the
final promotion command. Default-root v0.1.7 candidates remain supported without
calling newer helper modules or flags after that boundary. Legacy candidates
cannot claim a newly scoped product root.

Private registry setup receives the job token before dependency preparation.
Candidate signing credentials are prepared before diagnostics and assembly.
Declared managed credentials remain authoritative across later workflow steps;
repository secrets are fallbacks only when no managed binding is declared.
Denied or empty managed bindings fail before stale values can be exported.

Verification includes an offline retained v0.1.7 runtime boundary, source-package
shadowing protection, managed-binding denial and credential export precedence.
The complete 199-test Python suite passes with both native Workers suites enabled
on Node 24.20.0, together with four Swift tests, actionlint, runtime assembly and
`git diff --check`. This includes the independently committed lazy variable API
fix. Hosted workflow execution, real signing, private package delivery and
provider promotion remain external acceptance gates; no push or release was
performed for these changes.

## Website machinery removal (2026-10-11)

The frontend Workers deployment/caching/recovery adapter, Mintlify inspection
client, website fixtures and framework CI job have been removed. Websites now
use official OpenNext/Wrangler output and provider version operations directly;
this repository does not replace them with another archive format, REST client,
cache transport, probe protocol or activation flag. Detailed previous website
experiments remain in Git history and ignored migration acceptance evidence.
Published runtime tags and their archived bytes are unchanged.

Existing native/package candidate and promotion APIs, source/root/lock guards,
credential precedence, signing, macOS SDK, Cloud Run and standalone Worker
adapters, legacy Pages/Vercel adapters and package helpers are preserved. The
website-only identity protocol and its cache/recovery journals have no remaining
execution path. The separate unmerged S3 transport draft is not integrated or
published by this cleanup.

Static source/workflow checks and mandatory commit hooks are recorded separately.
No new/manual tests, dependency installation, provider operation, product
activation, push, PR, runtime publication or website cutover is claimed. The
historical verification counts above describe the earlier source, not this
reduced suite. Existing ordinary CI and release gates remain in their workflows.

## Workers hosting standard and shared cache authentication

Current source removes Pages and Vercel publication commands, Vercel prebuilt assembly, and
credential forwarding. Unsupported website profiles fail before native provider commands;
retained static artifacts and published legacy runtime bytes remain readable. Website frontends
own native Workers configuration/deployment. Cloud Run, standalone Worker, native app, package,
signing, immutable provenance and installed-client compatibility paths retain their contracts.

The independent `actions/turbo-cache` composite supplies short-lived Google authentication to
Studio main workflows. Callers retain local-only defaults, conditionally expose the HMAC key and
use a dedicated exact-repository WIF identity. The action introduces no cache server, static token,
provider permissions or new release workflow. Local checks establish implementation behavior;
consumer integration and credentialed cache acceptance remain separate external observations.

- The `homebrew-tap` kind styles and tests a tap's casks and installs each one
  from the commit on a clean hosted Mac. The `dotnet` kind checks and tests a
  .NET project on hosted Windows. The launcher now also finds `python`, so
  every product copies the new `run` once.