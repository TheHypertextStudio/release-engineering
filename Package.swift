// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "StudioDistribution",
    platforms: [.macOS(.v13), .iOS(.v16)],
    products: [
        .library(name: "Distribution", targets: ["Distribution"]),
        .library(name: "DirectDistribution", targets: ["DirectDistribution"]),
        .library(name: "HypertextCollateral", targets: ["HypertextCollateral"]),
    ],
    dependencies: [
        // A product picks its own Sparkle, so adding a library here never changes its updater.
        .package(url: "https://github.com/sparkle-project/Sparkle", "2.9.4"..<"3.0.0"),
    ],
    targets: [
        .target(name: "Distribution"),
        .target(name: "DirectDistribution", dependencies: ["Distribution", .product(name: "Sparkle", package: "Sparkle")]),
        .target(name: "HypertextCollateral"),
        .testTarget(name: "DistributionTests", dependencies: ["Distribution", "DirectDistribution"]),
        .testTarget(
            name: "HypertextCollateralTests",
            dependencies: ["HypertextCollateral"],
            path: "tests/HypertextCollateralTests"
        ),
    ]
)
