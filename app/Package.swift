// swift-tools-version:6.0
// 视频修复工具 Mac 程序。只用 Command Line Tools（没有 Xcode）构建：bash 打包.sh
import PackageDescription

let package = Package(
    name: "XiufuApp",
    platforms: [.macOS(.v15)],
    targets: [
        .executableTarget(
            name: "XiufuApp",
            path: "Sources/XiufuApp",
            swiftSettings: [.swiftLanguageMode(.v5)]
        )
    ]
)
