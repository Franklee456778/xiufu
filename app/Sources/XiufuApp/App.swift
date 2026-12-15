// 视频修复工具：入口和菜单。
import SwiftUI

/// 把原片 / 工程文件夹 / 音频拖到程序坞图标上，或在访达里「打开方式」选本程序：和拖进窗口一样处理
final class AppDelegate: NSObject, NSApplicationDelegate {
    @MainActor static var store: AppStore?
    @MainActor static var pending: [URL] = []
    @MainActor static var quitting = false

    /// 关掉窗口 = 退出程序（只有一个窗口；以前关了窗口程序还挂在程序坞里，引擎也一直开着）
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    /// 退出时顺手关掉后台引擎（用户 12-15 定）；引擎有任务在跑就不关，让它跑完。最多等 8 秒，不让退出卡住
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        MainActor.assumeIsolated {
            guard let s = AppDelegate.store, !AppDelegate.quitting else { return .terminateNow }
            AppDelegate.quitting = true
            var replied = false
            func reply() { if !replied { replied = true; NSApp.reply(toApplicationShouldTerminate: true) } }
            Task { @MainActor in _ = await s.engine.stopIfIdle(); reply() }
            DispatchQueue.main.asyncAfter(deadline: .now() + 8) { reply() }
            return .terminateLater
        }
    }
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
        let isLight = UserDefaults.standard.bool(forKey: "外观.亮色模式")
        NSApplication.shared.appearance = NSAppearance(named: isLight ? .aqua : .darkAqua)
    }

    var body: some Scene {
        Window("视频修复工具", id: "main") {
            ContentView()
                .environment(store)
                .font(.system(size: 13.5))
                .buttonStyle(DVButtonStyle())               // 全部按钮：暗色/亮色自适应，悬停描边
                .toggleStyle(DVCheckboxStyle())
                .tint(Theme.tint)
                .preferredColorScheme(store.lightMode ? .light : .dark)
                .onAppear {
                    store.applyAppearance()
                    AppDelegate.store = store; store.pendingOpen = AppDelegate.pending; AppDelegate.pending = []
                }
                .frame(minWidth: 1140, minHeight: 700)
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
                Button("连接智能体（MCP 直连）…") { store.showConnect = true }
                Divider()
                Button("重启后台引擎（清理占用）") { Task { await store.restartEngine() } }
                Button("关闭后台引擎") { Task { await store.stopEngine() } }.disabled(!store.engineReady)
                Divider()
                Button("检查 ffmpeg") { Task { await store.checkFFmpeg(refresh: true); if store.ffmpegStatus == nil { store.alert = "ffmpeg 可以用" } } }
                Button("快捷键一览…") { store.showShortcuts = true }.keyboardShortcut("/", modifiers: [.command])
            }
            CommandMenu("显示") {
                Button(store.lightMode ? "切换暗色模式" : "切换亮色模式") { store.lightMode.toggle() }
                    .keyboardShortcut("l", modifiers: [.command, .shift])
                Divider()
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
