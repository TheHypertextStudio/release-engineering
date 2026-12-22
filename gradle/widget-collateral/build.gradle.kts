plugins {
    `kotlin-dsl`
    `maven-publish`
}

group = "studio.hypertext"
version = "0.4.0"

dependencies {
    // The product's own Android Gradle Plugin is on the classpath when this plugin runs.
    compileOnly("com.android.tools.build:gradle-api:9.5.2")
    implementation("org.snakeyaml:snakeyaml-engine:3.2")
    testImplementation("junit:junit:4.13.2")
}

gradlePlugin {
    plugins.register("widgetCollateral") {
        id = "studio.hypertext.widget-collateral"
        implementationClass = "studio.hypertext.widgets.WidgetCollateralPlugin"
        displayName = "Widget collateral"
        description = "Widget previews, home screen screenshots and videos from an app's real widgets."
    }
    plugins.register("flows") {
        id = "studio.hypertext.flows"
        implementationClass = "studio.hypertext.flows.FlowsPlugin"
        displayName = "Flows"
        description = "Plays an app's flows on an emulator, as tests or as videos."
    }
}

publishing {
    repositories {
        // scripts/publish-gradle-plugins.sh passes the checkout of the `maven` branch.
        providers.gradleProperty("studio.maven").orNull?.let { folder ->
            maven {
                name = "studio"
                url = uri(folder)
            }
        }
    }
}
