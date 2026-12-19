# macOS candidate preparation

Studio engineers must declare product facts and supply signing credentials before
preparing a candidate. Reviewers must keep local adapter tests separate from a
signed installation, an updater transition, and Apple approval.

The direct adapter uses the candidate's exact semantic version and positive
integer build number. It archives with Xcode at two jobs, exports with Developer
ID, signs nested Mach-O code before its containing bundles, enables hardened
runtime, and verifies the final signature. Every nested app, XPC service and app
extension needs an explicit entitlement declaration. It rejects debugging
entitlements and checks the signed app against the declared entitlements.

Apple receives a ZIP containing the signed app. The adapter never submits a raw
`.app`. After Apple accepts that ZIP, the adapter staples and validates the app.
It creates a DMG, signs it, obtains separate notarization acceptance, and staples
and validates the DMG. The DMG opens on an installer window built by `dmgbuild`:
the app on the left and an Applications shortcut on the right, at the same height,
so a person drags one onto the other. A product can declare `dmg_background` in its
component's `macos` mapping: a 660 by 400 PNG in the repository, with an optional
`@2x` file beside it for Retina displays. Without one the window shows a plain
arrow. It then creates the final updater ZIP from the stapled app.
Sparkle's official `sign_update` signs and verifies those final ZIP bytes.
`generate_appcast` emits the feed. The adapter checks the feed's version, build,
URL, size and signature against the ZIP and rejects any mutation of the ZIP.

The following sequence diagram shows the direct candidate preparation sequence.

```mermaid
sequenceDiagram
    participant Studio as Studio adapter
    participant Xcode as Xcode tools
    participant Apple as Apple notarization
    participant Sparkle as Sparkle tools
    Studio->>Xcode: Archive exact version and build
    Xcode-->>Studio: Developer ID export
    Studio->>Xcode: Sign nested code and verify app
    Studio->>Apple: Submit app ZIP and wait
    Apple-->>Studio: Accepted
    Studio->>Xcode: Staple app and create signed DMG
    Studio->>Apple: Submit signed DMG and wait
    Apple-->>Studio: Accepted
    Studio->>Xcode: Staple DMG and create final updater ZIP
    Studio->>Sparkle: Sign final ZIP and generate appcast
    Sparkle-->>Studio: Verified update signature and feed
```

## Signing team

Every project configuration declares the same company team as
`release.macos.team_id`. Studio uses `T95VDD3A4W` for Debug, Release and AppStore.
App, helper, extension and test targets inherit that project setting. Remove
personal-team overrides from targets and keep export options on the company
team. Lifecycle conformance rejects missing, empty or conflicting project team
settings before candidate preparation.

A project setting does not move an Apple identifier registration. Preserve the
bundle ID and App Group when correcting signing. Verify their registration and
profile under the company account separately. An unavailable identifier does
not establish who owns it. Do not rename it to make a failed archive pass.

## Declaration

Product facts belong at the macOS component root. The adapter also accepts the
same facts in a component's `macos` mapping for earlier declarations. The root
form wins when both forms declare a value. `nested_binaries` maps paths relative
to the exported app to entitlement plist paths relative to the product repository.
The direct app's `Info.plist` must contain the declared `SUFeedURL` and
`SUPublicEDKey`. Xcode receives matching `INFOPLIST_KEY_*` build settings, and the
adapter verifies the exported values even when a project uses its own plist.

```yaml
components:
  - id: app
    kind: macos
    path: .
    project: App.xcodeproj
    scheme: App
    app_name: App
    bundle_id: studio.hypertext.example.app
    min_system_version: '14.0'
    entitlements:
      direct: App/Direct.entitlements
      store: App/Store.entitlements
    nested_binaries:
      Contents/Library/LoginItems/AppHelper.app: App/Helper.entitlements
    store_configuration: AppStore
    app_store_id: '123456789'
    store_provisioning_profiles:
      studio.hypertext.example.app: Studio App Store profile
    checks: []
release:
  channels: [direct, app-store]
  macos:
    team_id: TEAMID
    developer_id: 'Developer ID Application: Studio (TEAMID)'
    notary_profile: studio-notary
    sparkle:
      feed_url: https://downloads.example.com/app/appcast.xml
      download_url: https://downloads.example.com/app/releases/42-1/
      public_key: DECLARE_THE_REAL_BASE64_PUBLIC_KEY
      tools_path: /trusted/sparkle-2.10.0/bin
    store:
      application_identity: 'Apple Distribution: Studio (TEAMID)'
      installer_identity: '3rd Party Mac Developer Installer: Studio (TEAMID)'
```

`SPARKLE_PRIVATE_KEY` supplies Sparkle's base64 private-key export. The adapter
rejects missing feeds, missing keys, malformed keys and public/private mismatch.
The private key never enters a command argument. Temporary key files have mode
0600 and disappear when their operation ends. Native output stays captured
because Sparkle can print malformed private-key input in its error text.

The runner needs the Developer ID identity and private key in its keychain.
Credential bootstrap owns certificate import and cleanup. Notarization uses
`notary_profile` when declared. Otherwise the adapter requires
`APPLE_API_PRIVATE_KEY`, `APPLE_API_KEY_ID` and `APPLE_API_ISSUER` from the runner.
It writes the API key to a temporary protected file for `notarytool`.

Every release archive builds `arm64` and `x86_64` together. After export the
adapter runs `lipo -archs` on every Mach-O file in the app, including helpers,
frameworks and bundled command-line tools, and fails the candidate when any of
them lacks a slice.

Apps with registered App Groups declare `direct_provisioning_profiles` as bundle
ID to profile name, for example `studio.hypertext.apps.curfew: Curfew Direct`.
The engine passes each name in the build setting `STUDIO_PROFILE_<BUNDLE>`,
here `STUDIO_PROFILE_STUDIO_HYPERTEXT_APPS_CURFEW`, and the target's Release
configuration sets `PROVISIONING_PROFILE_SPECIFIER` to that setting. Each target retains
its own entitlement file. The shared adapter never overrides all targets with
the main app's entitlements.

`APPLE_PROVISIONING_PROFILES` binds one JSON list of base64-encoded Apple
profiles. Credential preparation verifies each profile's team, bundle ID and
declared name before installing it. Cleanup removes only profiles installed by
that run. Direct and Store profiles remain distinct even for the same bundle ID.
PKCS#12 imports must pass a real `security import` check before provisioning.
Mac-compatible OpenSSL exports use `-keypbe PBE-SHA1-3DES`,
`-certpbe PBE-SHA1-3DES` and `-macalg sha1` for that encrypted interchange file.

The lifecycle renders `download_url` to the immutable candidate directory before
calling the adapter. Promotion publishes the returned ZIP and DMG before the
mutable appcast. It verifies the candidate manifest and artifact digests and
never rebuilds during promotion.

## App Store separation

Curfew remains direct-only. Other products must explicitly declare the
`app-store` channel, an AppStore Xcode configuration, sandbox entitlements,
provisioning profiles and Store signing identities. The Store adapter creates a
separate archive and export. It rejects embedded Sparkle and Sparkle feed keys.
It checks sandbox entitlements on the exported app and each nested executable
bundle. It then compares each signed bundle with its declared entitlement file,
and every declared key, such as associated domains or Keychain groups, must
carry its declared value. It verifies signatures and creates a signed PKG with
`productbuild`.

`store.upload` validates that immutable PKG with `altool` before uploading it.
On resume, it queries the exact app, semantic version and build number. A VALID
or PROCESSING build already in Apple avoids a second upload. Each native upload
uses a protected API key file through `API_PRIVATE_KEYS_DIR`.

The App Store Connect client generates ES256 JWTs with native OpenSSL and the
fixed `appstoreconnect-v1` audience. Tokens expire after 600 seconds. The client
uses Apple's current `reviewSubmissions` and `reviewSubmissionItems` endpoints.
It sets `releaseType` to `MANUAL`. It preserves processing and review states as
`apple-pending`. A rejection becomes `failed` and never triggers a resubmission.
Existing review drafts with unrelated items block submission.

Reconciliation only accepts the candidate's exact Apple build. It requests a
manual release only when the parent supplies a fresh authorization callback.
The callback must recheck revocation and whether a newer candidate superseded
this candidate. Without that callback, PENDING_DEVELOPER_RELEASE stays pending.
After the callback passes, the adapter rereads the immutable candidate and the
selected Apple build before requesting release. It records `completed` only
when Apple reports READY_FOR_SALE or READY_FOR_DISTRIBUTION for that exact build.

## iPhone and iPad apps

An `ios` component ships only through the App Store channel, with TestFlight as
its beta. It declares the same facts as a Mac App Store component: `app_name`,
`bundle_id`, `entitlements`, `store_provisioning_profiles` and `app_store_id`.
The Store adapter archives it for `generic/platform=iOS`, exports an IPA with
the `app-store-connect` method and checks the bundle identifier, version and
build inside the IPA. The App Sandbox entitlement and the installer identity are
Mac requirements, so the iOS path asks for neither. Upload, review submission
and reconciliation use the `IOS` platform in App Store Connect and altool's
`ios` upload type.

A multiplatform target that ships on both platforms declares one `macos` and
one `ios` component. A universal purchase gives both the same `app_store_id`.

## Per-environment build settings

An Xcode app component may declare `build_settings` with a `staging` and a
`production` mapping of Xcode build setting names to string values. They carry
public facts that differ by environment, such as an API origin, a WebAuthn
origin or an OAuth client identifier. Lanes on pull requests and pushes build
and test with the staging settings. The candidate archive uses the production
settings, because promotion ships those exact bytes and never rebuilds.

```yaml
    build_settings:
      staging:
        API_ORIGIN: https://api.staging.example.com
      production:
        API_ORIGIN: https://api.example.com
```

The project reads each name as `$(API_ORIGIN)`, for example through an
`INFOPLIST_KEY_*` setting. Names must be uppercase. A name that looks like a
credential, such as one containing `SECRET`, `TOKEN` or `PASSWORD`, fails the
schema, because credentials stay GitHub environment secrets. Settings the
standard owns, such as `CODE_SIGN_*`, `DEVELOPMENT_TEAM`, `MARKETING_VERSION`
and `CURRENT_PROJECT_VERSION`, also fail.

## The App Store record

`app_store_id` is the numeric App Store Connect identifier of the app's record.
Only the owner can create that record. Until a component declares it, the
standard still runs the component's lane, but no candidate signs, packages or
uploads it, and no promotion touches it. Declaring `app_store_id` turns on
TestFlight and App Store delivery with no other change.

Every candidate uploads each delivered App Store build to App Store Connect, so
TestFlight's internal testers receive it as the beta. Promotion then finds the
same build already present, skips a second upload and submits it for review.

## Python integration

The adapters return final artifact `Path` values. Injected runners receive an
argument array and an explicit working directory and return captured text. The
production runner raises on nonzero exit and never invokes a shell.

```python
macos.preflight(config, component, channel='direct')
macos.prepare(config, component, output, version, build_number, 'direct')
store.preflight(config, component)
store.prepare(config, component, output, version, build_number, 'app-store')
store.upload(config, candidate, component, authorized_digest=candidate.digest)
store.submit(config, candidate, component, authorized_digest=candidate.digest)
store.reconcile(config, candidate, component,
                authorized_digest=candidate.digest,
                authorize=validate_current_release_authorization)
```

The parent validates review evidence before passing `authorized_digest` and
persists each upload, review submission and reconciliation operation in the
candidate's promotion journal. No adapter treats possession of Apple credentials
as product release approval.

## Swift integration

The package pins Sparkle 2.10.0. App Store targets depend on `Distribution`, which
has no Sparkle dependency. Direct targets depend on `DirectDistribution`.
`Distribution.BuildInformation` reads the exact embedded version, build and
bundle identifier. `DistributionChannel` declares direct, appStore or development.
`UpdateConfiguration` rejects a non-HTTPS feed and a malformed public key.

A direct app keeps one updater alive and starts it after initializing its app.
The initializer reads `SUFeedURL` and `SUPublicEDKey` from the host bundle.
An explicit `UpdateConfiguration` must match the bundle's declared values.

```swift
import DirectDistribution

@MainActor
func makeUpdater() throws -> DirectUpdater {
    let updater = try DirectUpdater(bundle: .main)
    try updater.start()
    return updater
}
```

`DistributionCommands(updater:)` adds the Check for Updates command to a SwiftUI
app's `.commands`. Its enabled state observes Sparkle's `canCheckForUpdates`.
An app can call `checkForUpdates()` from its own menu instead. The app decides
how a development build handles missing keys. Release candidate preparation
always rejects missing keys.

## Verification limits

Python tests use native-boundary fixtures to check ordering, immutable bytes,
missing keys, entitlements, archive identity and Apple lifecycle states. One
Store test generates a real P-256 key and verifies the generated JWT through
OpenSSL. Swift tests compile the SDK against the official Sparkle binary and
check bundle and update configuration behavior. These tests do not prove a
signed installation or an updater transition on an installed product.

The implementation still needs credentialed Developer ID signing and Apple
notarization runs for each product. It also needs installed-app update evidence
and App Store approval for products that declare Store distribution. A local
machine without the signing identity must report that missing prerequisite.
It must not issue a candidate with an unsigned substitute.
