// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "MyFundMac",
    defaultLocalization: "zh-Hans",
    platforms: [
        .macOS(.v14),
    ],
    products: [
        .executable(name: "MyFundMac", targets: ["MyFundMac"]),
    ],
    targets: [
        .executableTarget(
            name: "MyFundMac",
            path: "Sources/MyFundMac"
        ),
        .testTarget(
            name: "MyFundMacTests",
            dependencies: ["MyFundMac"],
            path: "Tests/MyFundMacTests",
            resources: [.copy("Fixtures")]
        ),
    ]
)
