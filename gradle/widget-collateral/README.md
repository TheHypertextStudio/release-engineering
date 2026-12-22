# Widget collateral

A Gradle plugin that makes marketing images and videos of an Android app's widgets. Everything it
produces shows the app's real widgets, so a new run picks up any design change.

| Task | What it makes | Needs an emulator |
| --- | --- | --- |
| `generateWidgetPreviews` | Each widget alone, transparent outside its corners | No |
| `updateWidgetPickerImages` | The app's `previewImage` drawables for Android's widget picker | No |
| `captureWidgetScreens` | Screenshots of the widgets on Android's real home screen | Yes |
| `recordWidgetVideos` | Videos of someone adding or using a widget | Yes |
| `generateWidgetCollateral` | The previews, screenshots and videos | Yes |

Files land in `build/outputs/widget-collateral/`, one per appearance.

## Set up an app

The app needs Glance widgets that implement `providePreview`. Add the repository to
`pluginManagement` in `settings.gradle.kts`:

```kotlin
maven("https://raw.githubusercontent.com/TheHypertextStudio/release-engineering/maven") {
    content { includeGroupByRegex("studio\\.hypertext.*") }
}
```

Then declare the widgets in the app's `build.gradle.kts`:

```kotlin
plugins {
    id("studio.hypertext.widget-collateral") version "0.4.0"
}

widgetCollateral {
    widgets.register("needs-you") {
        receiver = "NeedsYouWidgetReceiver"
        size(4, 2)
        previewImage = "widget_preview_needs_you"
    }
    screens.register("home-screen") {
        wallpaper = file("src/widgetCollateral/wallpaper-light.png")
        darkWallpaper = file("src/widgetCollateral/wallpaper-dark.png")
        place("needs-you", x = 0, y = 1)
        app("com.google.android.calendar", x = 0, y = 3)
        dock("com.android.chrome")
    }
    videos.register("add-needs-you") { addFromPicker("needs-you") }
    videos.register("approve") {
        screen = "home-screen"
        tap("Approve")
    }
}
```

## Customize it

- **Size:** `size(columns, rows)` sets the launcher cells. `previewSize(width, height)` sets the
  standalone picture's size in dp. `place` takes its own `columns` and `rows`.
- **Look:** `appearances` is `light` and `dark` unless you change it. Wallpapers are PNG or JPEG.
- **Language and place:** `locale` applies to the standalone previews, and `timezone` to everything.
- **Phone:** `device { api = 36; width = 1080; height = 2400; dpi = 420 }` shows the defaults.
- **Content:** widgets show their `providePreview` content. To show the app working, for example a
  button that does something, set `demo` to a class in `src/widgetCollateral/kotlin` that implements
  `CollateralDemo`. Its `prepare` fills the app with sample data and runs inside the app on the
  emulator. It runs again before every image and video, in light and in dark, so it must undo what the
  last recording did. Never use a real person's data.
- **Time:** the emulator's own clock is set to 9:41 AM today before each capture, so a widget that
  shows the time agrees with the status bar.
- **Video steps:** `addFromPicker`, `tap`, `type`, `scrollTo`, `waitFor`, `run`, `back`, `home` and
  `pause`, in the order a person does them. Every tap shows as a dot. A video with no `screen` starts
  on an empty home screen with the first declared screen's wallpaper.

### Find controls by name

`tap("Done")` finds a control by its words. `tap(name = "widget-setup.done")` finds it by its
`Modifier.testTag`, which keeps working when the words change or the app is in another language. Android
shows tags to other tools only below a root with `Modifier.semantics { testTagsAsResourceId = true }`.
Dialogs and sheets have their own root.

### Widgets with a setup screen

Say what a person does on the setup screen. The last step must finish it:

```kotlin
videos.register("add-memories") {
    addFromPicker("memories") {
        tap(name = "widget-setup.photos")
        run("app.example.PickFavorites")
        tap(name = "widget-setup.done")
    }
}
```

`run` calls the app's own code, for anything the steps above can't do. The class goes in
`src/widgetCollateral/kotlin` and can use UI Automator:

```kotlin
class PickFavorites : CollateralStep {
    override fun perform(stage: CollateralStage) {
        stage.device.wait(Until.hasObject(By.text("Favorites")), 5_000)
        stage.tap(By.text("Favorites"))
    }
}
```

Home screen captures place widgets without opening setup. If a widget needs its settings first, save
them in `placed(context, widget, appWidgetId)` of the app's `CollateralDemo`.

Android records a window with `FLAG_SECURE` as black. With a `demo` set, the capture clears that flag
in its own test process, so private setup screens can be recorded with sample data. The app you ship
does not change.

The launcher keeps the top row of its first page for the date, so start at `y = 1` there or set
`page = 1`.

## Play and record flows

A second plugin, `studio.hypertext.flows`, operates the app itself. It plays the flow files that
product-standards' [app control standard](https://github.com/TheHypertextStudio/product-standards/blob/main/docs/app-control.md)
defines, with real touches from outside the app.

| Task | What it does |
| --- | --- |
| `playFlows` | Plays every flow as fast as the app settles, and fails when a step does |
| `recordFlows` | Plays every flow at a person's pace and records it, with a picture at each `beat` |

`--flow approve-a-request` runs one flow. Videos land in `build/outputs/flows/videos/`, one per
appearance. A flow that fails leaves a picture of the screen it stopped on, and no video.

```kotlin
plugins {
    id("studio.hypertext.flows") version "0.4.0"
}

flows {
    activity = "studio.hypertext.docket.collateral.CollateralActivity"
}
```

The app needs three things:

- A build type called `capture` with an activity that opens any screen in any scenario. It reads both
  names from the extras `hypertext_collateral_screen` and `hypertext_collateral_scenario`.
- Control names that other programs can read: `Modifier.testTag`, with `testTagsAsResourceId` set at
  the root of every window.
- A line in the device log, tagged `HypertextCollateral`, each time the screen starts or stops
  changing: `{"event":"changing"}` or `{"event":"settled"}`.

The plugin installs the capture build as it is and adds no code to it. It types only plain ASCII,
because that is all Android's `input` command accepts.

## What it leaves behind

Nothing outside `build/`. The capture code and its libraries join the app's test builds only while one
of these tasks runs. The emulator has its own folder, runs without a window, is addressed by its own
serial, and is deleted when the build ends. The Android system image stays installed in the SDK.

## Release a new version

Raise `version` in `build.gradle.kts`. After `main` passes CI, the release workflow publishes that
version to this repository's `maven` branch. A published version never changes.
