// 视频修复工具：入口和菜单。
import SwiftUI

/// 把原片 / 工程文件夹 / 音频拖到程序坞图标上，或在访达里「打开方式」选本程序：和拖进窗口一样处理
final class AppDelegate: NSObject, NSApplicationDelegate {
    @MainActor static var store: AppStore?
    @MainActor static var pending: [URL] = []
    func application(_ application: NSApplication, open urls: [URL]) {
        MainActor.assumeIsolated {
            guard let s = AppDelegate.store else { AppDelegate.pending += urls; return }
            guard s.engineReady else { s.pendingOpen += urls; return }      // 引擎还没连上：连上后再开（以前会报「连不上」）
            for u in urls { Task { await s.dropped(u) } }
        }
    }
}

@main
struct XiufuApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @ViewState private var store = AppStore()

    init() {
        NSApplication.shared.setActivationPolicy(.regular)   // 不是从 Xcode 起的也要有菜单栏和程序坞图标
        NSApplication.shared.appearance = NSAppearance(named: .darkAqua)   // 只有暗色（达芬奇配色），原生控件也按暗色画
    }

    var body: some Scene {
        Window("视频修复工具", id: "main") {
            ContentView()
                .environment(store)
                .buttonStyle(DVButtonStyle())               // 全部按钮：达芬奇式，悬停灰白边，不铺彩色
                .toggleStyle(DVCheckboxStyle())
                .tint(Theme.tint)                           // 进度条、滑块：浅灰
                .onAppear { AppDelegate.store = store; store.pendingOpen = AppDelegate.pending; AppDelegate.pending = [] }
                .frame(minWidth: 1100, minHeight: 680)
        }
        .defaultSize(width: 1500, height: 920)
        .windowResizability(.contentMinSize)     // 只管最小尺寸：右边面板变长时不要自己撑大窗口
        .commands {
            CommandGroup(replacing: .undoRedo) {
                Button("撤销") { Task { await store.undo() } }.keyboardShortcut("z")
                Button("重做") { Task { await store.redo() } }.keyboardShortcut("z", modifiers: [.command, .shift])
            }
            CommandGroup(replacing: .newItem) {
                Button("新建（选原片）…") { Sidebar().openPanel(dirs: false) }.keyboardShortcut("n")
                Button("打开工程…") { Sidebar().openPanel(dirs: true) }.keyboardShortcut("o")
            }
            CommandMenu("工具") {
                Button("连接 Claude Code / Codex…") { store.showConnect = true }
                Button("检查 ffmpeg") { Task { await store.checkFFmpeg(refresh: true); if store.ffmpegStatus == nil { store.alert = "ffmpeg 可以用" } } }
            }
            CommandMenu("显示") {
                Button("适合窗口") { store.fit() }.keyboardShortcut("0")
                Button("100%") { store.actualSize() }.keyboardShortcut("1")
                Button("放大") { store.zoomAround(CGPoint(x: store.viewSize.width / 2, y: store.viewSize.height / 2), to: store.zoom * 2) }.keyboardShortcut("=")
                Button("缩小") { store.zoomAround(CGPoint(x: store.viewSize.width / 2, y: store.viewSize.height / 2), to: store.zoom / 2) }.keyboardShortcut("-")
                Divider()
                Button("打关键帧") { Task { await store.keyframeHere() } }.keyboardShortcut("k", modifiers: [.shift])
                Button("删除选中") { Task { await store.deleteSelected() } }.keyboardShortcut(.delete, modifiers: [.command])
            }
        }
    }
}
