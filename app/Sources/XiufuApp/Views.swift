// 主窗口：左 镜头（最近的工程）、中 播放器 + 工具条、下 时间轴、右 导出框 / 颜色块 / 导出 / 进度。
import SwiftUI
import UniformTypeIdentifiers

typealias ViewState<V> = SwiftUI.State<V>     // 新 SDK 里 @State 是宏，命令行工具没有它的插件：用属性包装器本身

struct ContentView: View {
    @Environment(AppStore.self) var store

    var body: some View {
        HSplitView {
            if !store.fullscreen { Sidebar().frame(minWidth: 185, idealWidth: 228, maxWidth: 320).background(Theme.base) }
            VSplitView {
                VStack(spacing: 0) {
                    if !store.fullscreen {
                        ToolbarRow()
                        Rectangle().fill(Theme.hairline).frame(height: 1)
                    }
                    ZStack {
                        Theme.canvas
                        ViewerRepresentable(store: store)
                        if store.data == nil { DropHint() }
                        else if store.mediaChecking { Text("正在核对原片…").padding(10).background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 8)) }
                        else if !store.playingOriginal && store.proxy?.状态 != "有" { ProxyHint() }
                    }
                    .overlay(alignment: .topTrailing) { if store.data != nil { LayerControls().padding(8) } }
                    .overlay(alignment: .bottom) {
                        VStack(spacing: 0) {
                            if store.tool == .track { TrackPointHint().padding(10) }
                            if store.tool == .region { RegionHint().padding(10) }
                            if store.fullscreen { FullscreenTimeline() }
                        }
                    }
                }
                .frame(minHeight: 300)
                if !store.fullscreen { TimelineView().frame(minHeight: 164, idealHeight: 174, maxHeight: 248) }
            }
            .frame(minWidth: 500)
            if !store.fullscreen { Inspector().frame(minWidth: 325, idealWidth: 370, maxWidth: 500).background(Theme.panel) }
        }
        .onDrop(of: [.fileURL], isTargeted: nil) { items in
            for it in items {
                _ = it.loadObject(ofClass: URL.self) { url, _ in
                    guard let url else { return }
                    Task { @MainActor in
                        if store.engineReady { await store.dropped(url) } else { store.pendingOpen.append(url) }
                    }
                }
            }
            return true
        }
        .alert("视频修复工具", isPresented: Binding(get: { store.alert != nil }, set: { if !$0 { store.alert = nil } })) {
            Button("好") { store.alert = nil }
        } message: { Text(store.alert ?? "") }
        .sheet(isPresented: Binding(get: { store.shotPrompt != nil }, set: { if !$0 { store.shotPrompt = nil } })) {
            ShotPrompt().preferredColorScheme(store.lightMode ? .light : .dark)
        }
        .sheet(isPresented: Binding(get: { store.showConnect }, set: { store.showConnect = $0 })) {
            ConnectSheet().environment(store).preferredColorScheme(store.lightMode ? .light : .dark)
        }
        .sheet(isPresented: Binding(get: { store.showShortcuts }, set: { store.showShortcuts = $0 })) {
            ShortcutsSheet().environment(store).preferredColorScheme(store.lightMode ? .light : .dark)
        }
        .sheet(isPresented: Binding(get: { store.ffmpegStatus != nil }, set: { if !$0 { store.ffmpegStatus = nil } })) {
            FFmpegSheet().environment(store).preferredColorScheme(store.lightMode ? .light : .dark)
        }
        .onChange(of: store.layer) { o, n in Task { await store.layerChanged(from: o, to: n) } }
        .onChange(of: store.inspectorMode) { _, mode in
            store.pickingKeyColor = false
            if mode == .keying && store.tool != .select { store.tool = .select }
            if mode == .depth {
                if store.tool != .select && store.tool != .brush { store.tool = .select }
                store.prefetchUpscaleBlurMasks()
            }
        }
        .onChange(of: store.tool) { _, t in
            if t != .select { store.pickingKeyColor = false }
            if [.box, .block, .track, .region].contains(t) && store.inspectorMode != .patch {
                store.inspectorMode = .patch
            } else if t == .brush && store.inspectorMode == .keying {
                store.inspectorMode = .patch
            }
        }
    }
}

extension AppStore {
    /// 换音频：音频文件直接用；视频文件由引擎只把音轨原样提出来（存进 工程/音频/），画面不要
    func setAudio(_ url: URL) async {
        guard let r = await cmd("audio_set", ["file": url.path, "start": data?.音频起点 ?? 0]) else { return }
        if let f = r["从视频提取"] as? String {
            status = "已从视频里提出音轨：\((f as NSString).lastPathComponent)（画面不要），正在重新生成代理"
        } else {
            status = "音频已设为 \(url.lastPathComponent)，正在重新生成代理"
        }
    }

    func dropped(_ url: URL) async {
        var isDir: ObjCBool = false
        FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir)
        if isDir.boolValue {
            if FileManager.default.fileExists(atPath: url.path + "/project.json") { await open(url.path) }
            else { alert = "这个文件夹不是工程（里面没有 project.json）" }
            return
        }
        let ext = url.pathExtension.lowercased()
        if ["wav", "m4a", "mp3", "aac", "aif", "aiff", "flac"].contains(ext) {
            guard dir != nil else { alert = "先打开或新建一个工程，再拖音频进来"; return }
            await setAudio(url)
            return
        }
        await create(original: url.path)
    }
}

/// 全屏时的时间轴：平时藏起来，鼠标移到画面底部才出来
struct FullscreenTimeline: View {
    @ViewState var show = false
    var body: some View {
        ZStack(alignment: .bottom) {
            Color.clear.frame(height: show ? 150 : 36).contentShape(Rectangle())
            if show { TimelineView().frame(height: 166).background(Theme.base.opacity(0.95)) }
        }
        .onHover { show = $0 }
        .animation(.easeOut(duration: 0.12), value: show)
    }
}

struct DropHint: View {
    var body: some View {
        VStack(spacing: 10) {
            Image(systemName: "film.stack").font(.system(size: 44)).foregroundStyle(.white.opacity(0.5))
            Text("把原片拖进来新建工程").font(.title3).foregroundStyle(.white.opacity(0.85))
            Text("或拖入「修复工程」文件夹").foregroundStyle(.white.opacity(0.55))
        }
    }
}

struct ProxyHint: View {
    @Environment(AppStore.self) var store
    var body: some View {
        VStack(spacing: 8) {
            if let j = store.runningProxy {
                Text("正在生成代理…")
                DVProgress(done: j.done, total: j.total).frame(width: 260)
            } else {
                Text("没有代理")
                Button("生成代理") { Task { await store.loadProxy(build: true) } }
            }
        }
        .padding(16).background(.regularMaterial, in: RoundedRectangle(cornerRadius: 10))
    }
}

struct ShotPrompt: View {
    @Environment(AppStore.self) var store
    @ViewState var shot = ""
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("认不出镜号").font(.headline)
            Text((store.shotPrompt ?? "") as String).font(.system(size: 12.5)).foregroundStyle(.secondary).lineLimit(2)
            Text("文件命名要用镜号：")
            TextField("15镜", text: $shot).frame(width: 200)
            HStack {
                Spacer()
                Button("取消") { store.shotPrompt = nil }
                Button("新建") {
                    let o = store.shotPrompt ?? ""; var s = shot.trimmingCharacters(in: .whitespaces)
                    if !s.hasSuffix("镜") { s += "镜" }
                    store.shotPrompt = nil
                    Task { await store.create(original: o, shot: s) }
                }.keyboardShortcut(.defaultAction).disabled(shot.isEmpty)
            }
        }.padding(20).frame(width: 380)
    }
}

// MARK: 左边：镜头

struct Sidebar: View {
    @Environment(AppStore.self) var store
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 6) {
                Text("镜头").font(.system(size: 14.5, weight: .semibold)).foregroundStyle(Theme.text).lineLimit(1).fixedSize()
                Spacer(minLength: 2)
                if !store.recent.isEmpty {
                    Button { store.clearRecentList() } label: {
                        HStack(spacing: 2) { Image(systemName: "trash"); Text("清空").font(.system(size: 12)) }
                    }
                    .buttonStyle(DVButtonStyle(kind: .icon)).fixedSize()
                    .help("一键清空历史工程列表（不删除磁盘上的工程文件）")
                }
                Button { openPanel(dirs: false) } label: { Image(systemName: "plus") }.buttonStyle(DVButtonStyle(kind: .icon)).fixedSize().help("新建：选原片")
                Button { openPanel(dirs: true) } label: { Image(systemName: "folder") }.buttonStyle(DVButtonStyle(kind: .icon)).fixedSize().help("打开已有工程文件夹")
            }
            .foregroundStyle(Theme.text2)
            .padding(.horizontal, 12).padding(.vertical, 10)
            List(store.recent, id: \.self) { d in
                let name = ((d as NSString).deletingLastPathComponent as NSString).lastPathComponent
                HStack(spacing: 8) {
                    RoundedRectangle(cornerRadius: 1.5).fill(d == store.dir ? Theme.accent : .clear).frame(width: 3, height: 26)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(name).font(.system(size: 14, weight: d == store.dir ? .semibold : .regular)).foregroundStyle(Theme.text).lineLimit(1)
                        Text((d as NSString).lastPathComponent).font(.system(size: 12)).foregroundStyle(Theme.text3).lineLimit(1)
                    }
                }
                .padding(.vertical, 3)
                .listRowBackground(d == store.dir ? Theme.selected : Color.clear)
                .contentShape(Rectangle())
                .onTapGesture { Task { await store.open(d) } }
                .contextMenu {
                    Button("在访达中显示") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: d)]) }
                    Button("从列表移除") { store.recent.removeAll { $0 == d }; UserDefaults.standard.set(store.recent, forKey: "recent") }
                }
            }
            .scrollContentBackground(.hidden)
            if !store.activeJobs.isEmpty {
                Rectangle().fill(Theme.hairline).frame(height: 1)
                VStack(alignment: .leading, spacing: 6) {
                    Text("正在跑").font(.system(size: 12.5, weight: .semibold)).foregroundStyle(Theme.text2)
                    ForEach(store.activeJobs, id: \.id) { j in
                        VStack(alignment: .leading, spacing: 3) {
                            HStack {
                                Text(store.jobName(j.type)).font(.system(size: 13)).foregroundStyle(Theme.text)
                                Spacer()
                                Text(j.state == "queued" ? "排队" : j.total > 0 ? "\(Int(Double(j.done) / Double(j.total) * 100))%" : "")
                                    .font(.system(size: 12)).monospacedDigit().foregroundStyle(Theme.text3)
                            }
                            if let d = j.dir { Text(((d as NSString).deletingLastPathComponent as NSString).lastPathComponent).font(.system(size: 11.5)).foregroundStyle(Theme.text3).lineLimit(1) }
                            DVProgress(done: j.done, total: j.total).controlSize(.small)
                        }
                    }
                }.padding(.horizontal, 12).padding(.vertical, 8)
            }
            Rectangle().fill(Theme.hairline).frame(height: 1)
            VStack(alignment: .leading, spacing: 5) {
                Button {
                    store.showConnect = true
                } label: {
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 6) {
                            let online = !store.activeAgents.isEmpty || store.currentAgentUsage != nil
                            let linked = !store.connectedAgents.isEmpty
                            Circle().fill(online || linked ? Theme.good : Theme.warn).frame(width: 7, height: 7)
                            if linked || online {
                                let names = !store.connectedAgents.isEmpty ? store.connectedAgents : store.activeAgents
                                Text("MCP 已连接：" + names.joined(separator: "·"))
                                    .font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.good).lineLimit(1)
                            } else {
                                Text("MCP 未连接 · 点此直连")
                                    .font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.warn).lineLimit(1)
                            }
                            Spacer(minLength: 2)
                            Image(systemName: "chevron.right").font(.system(size: 10)).foregroundStyle(Theme.text3)
                        }
                        if let u = store.currentAgentUsage {
                            HStack(spacing: 4) {
                                Image(systemName: "bolt.fill").font(.system(size: 10)).foregroundStyle(Theme.good)
                                Text("正在使用：\(u.name)（\(u.action)）")
                                    .font(.system(size: 11.5, weight: .semibold)).foregroundStyle(Theme.good).lineLimit(1)
                            }
                        } else if !store.connectedAgents.isEmpty {
                            Text("空闲待命 · 等待智能体调用")
                                .font(.system(size: 11)).foregroundStyle(Theme.text3).lineLimit(1)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .controlSize(.small)
                .help("查看或配置 T3 Code / Claude Code / Codex / Gemini CLI / Cursor 直连状态")

                HStack(spacing: 5) {
                    Circle().fill(store.engineReady ? Theme.good : Theme.text3).frame(width: 6, height: 6)
                    Text(store.engineStatus).font(.system(size: 11.5)).foregroundStyle(Theme.text3).lineLimit(1)
                    Spacer(minLength: 2)
                    if store.engineReady {
                        Button("关后台") { Task { await store.stopEngine() } }
                            .controlSize(.mini).fixedSize()
                            .help("完全关闭后台 Python 引擎进程并释放全部工程锁")
                    } else {
                        Button("开后台") { Task { await store.restartEngine() } }
                            .buttonStyle(DVButtonStyle(kind: .primary))
                            .controlSize(.mini).fixedSize()
                            .help("重新启动后台 Python 引擎")
                    }
                    Button { store.showShortcuts = true } label: {
                        KeyBadge("?")
                    }
                    .buttonStyle(DVButtonStyle(kind: .icon)).fixedSize()
                    .help("查看全部键盘快捷键（? 或 ⌘/）")
                }
            }
            .padding(.horizontal, 10).padding(.vertical, 8)
        }
    }

    func openPanel(dirs: Bool) {
        let p = NSOpenPanel()
        p.canChooseDirectories = dirs; p.canChooseFiles = !dirs; p.allowsMultipleSelection = false
        if !dirs { p.allowedContentTypes = [.movie, .video, .mpeg4Movie, .quickTimeMovie] }
        p.message = dirs ? "选一个「修复工程」文件夹" : "选原片（1080 / 4K / 8K）"
        if p.runModal() == .OK, let u = p.url { Task { await store.dropped(u) } }
    }
}

// MARK: 工具条

struct ToolbarRow: View {
    @Environment(AppStore.self) var store

    @ViewBuilder private var toolPicker: some View {
        @Bindable var s = store
        DVSegmented(selection: $s.tool, items: [.init(title: "选择", icon: "cursorarrow", key: "V", tag: .select),
                                                .init(title: "导出框", icon: "rectangle.dashed", key: "B", tag: .box),
                                                .init(title: "颜色块", icon: "square.fill", key: "C", tag: .block),
                                                .init(title: "跟踪点", icon: "scope", key: "T", tag: .track),
                                                .init(title: "笔刷", icon: "paintbrush.pointed.fill", key: "P", tag: .brush),
                                                .init(title: "改替换区", icon: "lasso", key: "R", tag: .region)],
                    help: "选择 V · 导出框 B · 颜色块 C · 跟踪点 T · 笔刷 P · 改替换区 R").fixedSize()
    }

    @ViewBuilder private var toolExtras: some View {
        @Bindable var s = store
        if store.brushing {
            Slider(value: $s.brushSize, in: 2...400).controlSize(.small).frame(width: 96)
                .help("笔刷直径（原片像素）· ⌘ 滚轮调 · ⇧ 拖 = 擦")
            Text("\(Int(store.brushSize)) px").font(.system(size: 12.5)).monospacedDigit().fixedSize()
        }
        if store.tool == .box {
            DVSegmented(selection: $s.newOrient, items: [.init(title: "竖 9:16", tag: "竖"), .init(title: "横 16:9", tag: "横")]).fixedSize()
        }
    }

    @ViewBuilder private var transportGroup: some View {
        HStack(spacing: 4) {
            Button { store.seek(0) } label: { Image(systemName: "backward.end.fill") }.help("第一帧（Home）").accessibilityLabel("第一帧")
            Button { store.player.step(-1) } label: { Image(systemName: "backward.frame.fill") }.help("上一帧（←）").accessibilityLabel("上一帧")
            Button { store.player.togglePlay() } label: { Image(systemName: store.playing ? "pause.fill" : "play.fill") }
                .help("播放 / 暂停（空格，J/K/L）").accessibilityLabel(store.playing ? "暂停" : "播放")
            Button { store.player.step(1) } label: { Image(systemName: "forward.frame.fill") }.help("下一帧（→）").accessibilityLabel("下一帧")
            Button { store.seek(store.N - 1) } label: { Image(systemName: "forward.end.fill") }.help("最后一帧（End）").accessibilityLabel("最后一帧")
        }
        .buttonStyle(DVButtonStyle(kind: .icon)).foregroundStyle(Theme.text).disabled(!store.mediaReady)
        .padding(.horizontal, 8).padding(.vertical, 4)
        .background(Theme.well, in: Capsule())
        .fixedSize()
    }

    @ViewBuilder private var timecodeView: some View {
        VStack(alignment: .trailing, spacing: 1) {
            Text(store.timecode(store.frame)).font(.system(size: 15, weight: .medium, design: .monospaced)).foregroundStyle(Theme.text).lineLimit(1)
            Text("第 \(store.frame) 帧 / \(store.N)").font(.system(size: 12)).foregroundStyle(Theme.text3).monospacedDigit().lineLimit(1)
        }.fixedSize()
    }

    @ViewBuilder private var badgeAndZoom: some View {
        if store.data != nil && !store.mediaChecking {
            if store.showsSample {
                sourceBadge(store.layer.rawValue, Theme.text, "样张（全分辨率），播放时回到原片")
            } else if (store.layer == .sample || store.layer == .diff) && !store.playing {
                sourceBadge("这帧无样张", Theme.text3, "黄色小三角是有样张的帧，按 , . 跳")
            } else if store.wantsInstant {
                sourceBadge(store.showRaw ? "处理前" : "这一帧", Theme.text,
                            "停着时按现在的设置实时合成" + (!store.untrustedOps.isEmpty ? "（含未信任工序未执行）" : ""))
            } else if store.playingPreview {
                let fresh = store.preview?.fresh == true
                sourceBadge(fresh ? "预览" : "预览（旧了）", fresh ? Theme.text : Theme.warn,
                            fresh ? "整段合成（快速编码，非交付）" : "设置改过，需重出预览")
            } else if store.playingOriginal {
                sourceBadge("原片", Theme.good, store.mediaNote)
            } else if let f = store.fullRes, f.frame == store.frame, !store.playing,
                      store.zoom * store.backing * CGFloat(store.W) / max(1, store.proxySize.width) > 1.01 {
                sourceBadge("原片像素", Theme.good, "放大超过代理，这块换成原片像素")
            } else {
                sourceBadge("代理", Theme.warn, store.mediaNote)
            }
        }
        Menu("\(Int((store.zoom * store.backing * 100).rounded()))%") {
            Button("适合窗口  ⌘0") { store.fit() }
            Button("100%  ⌘1") { store.actualSize() }
            Button("200%") { store.zoomAround(CGPoint(x: store.viewSize.width / 2, y: store.viewSize.height / 2), to: 2 / store.backing) }
        }.controlSize(.small).frame(width: 60).fixedSize()
    }

    @ViewBuilder private var undoRedoButtons: some View {
        Button { Task { await store.undo() } } label: {
            HStack(spacing: 3) { Image(systemName: "arrow.uturn.backward"); Text("⌘Z").font(.system(size: 12, design: .monospaced)).foregroundStyle(Theme.text3) }
        }.buttonStyle(DVButtonStyle(kind: .icon)).fixedSize()
            .disabled((store.data?.撤销?.可撤销.isEmpty ?? true)).help("撤销（⌘Z）")
        Button { Task { await store.redo() } } label: {
            HStack(spacing: 3) { Image(systemName: "arrow.uturn.forward"); Text("⇧⌘Z").font(.system(size: 12, design: .monospaced)).foregroundStyle(Theme.text3) }
        }.buttonStyle(DVButtonStyle(kind: .icon)).fixedSize()
            .disabled((store.data?.撤销?.可重做.isEmpty ?? true)).help("重做（⇧⌘Z）")
        Button { store.lightMode.toggle() } label: {
            HStack(spacing: 3) {
                Image(systemName: store.lightMode ? "moon.fill" : "sun.max.fill")
                Text(store.lightMode ? "暗色" : "亮色")
            }
        }
        .controlSize(.small).fixedSize()
        .help(store.lightMode ? "切换到暗色模式（⇧⌘L）" : "切换到亮色模式（⇧⌘L）")
    }

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 6) {
                toolPicker
                toolExtras
                Spacer(minLength: 8)
                transportGroup
                timecodeView
                Spacer(minLength: 4)
                badgeAndZoom
                undoRedoButtons
            }
            VStack(spacing: 5) {
                HStack(spacing: 6) {
                    toolPicker
                    Spacer(minLength: 4)
                    undoRedoButtons
                }
                HStack(spacing: 6) {
                    transportGroup
                    timecodeView
                    toolExtras
                    Spacer(minLength: 4)
                    badgeAndZoom
                }
            }
        }
        .padding(.horizontal, 12).padding(.vertical, 7)
        .background(Theme.panel)
    }
}

/// 画面右上角：看哪一层（有样张时）、画不画替换区（有补丁时）
struct LayerControls: View {
    @Environment(AppStore.self) var store
    var body: some View {
        @Bindable var s = store
        if store.layers.count > 1 || !store.patches.isEmpty {
            HStack(spacing: 6) {
                if store.layers.count > 1 {
                    DVSegmented(selection: $s.layer, items: store.layers.map { .init(title: $0.rawValue, tag: $0) }).fixedSize()
                        .help("预览能整段播；样张、差分只在有样张的帧（, . 跳）")
                }
                if !store.patches.isEmpty {
                    if store.layer == .preview {
                        Toggle(isOn: Binding(get: { store.showMask }, set: { v in store.showMask = v; if v { store.prefetchOutlines() } })) {
                            HStack(spacing: 4) { Text("遮罩"); KeyBadge("M") }
                        }
                            .toggleStyle(DVToggleButtonStyle()).fixedSize()
                            .help("实线 = 替换区边，虚线 = 羽化外沿（M）")
                    } else {
                        Toggle(isOn: $s.showRegion) {
                            HStack(spacing: 4) { Text("替换区"); KeyBadge("M") }
                        }.toggleStyle(DVToggleButtonStyle()).fixedSize()
                            .help("替换区（紫）、羽化带（虚线）、颜色块范围（青）（M）")
                    }
                }
                Button { store.toggleFullscreen() } label: {
                    HStack(spacing: 4) {
                        Image(systemName: store.fullscreen ? "arrow.down.right.and.arrow.up.left" : "arrow.up.left.and.arrow.down.right")
                        KeyBadge("F")
                    }
                }
                    .controlSize(.small).fixedSize().help(store.fullscreen ? "退出全屏（F / Esc）" : "全屏（F）")
                if store.patch.map({ !$0.替换区.isEmpty || $0.替换区遮罩 != nil }) == true {
                    Button { store.reportProblem() } label: {
                        HStack(spacing: 4) { Label("这里有问题", systemImage: "exclamationmark.bubble"); KeyBadge("Q") }
                    }.controlSize(.small).fixedSize()
                        .help("Q：在这一帧前后 1 秒改替换区")
                }
                if store.patch != nil {
                    Toggle(isOn: $s.showRaw) { Text("处理前") }.toggleStyle(DVToggleButtonStyle()).fixedSize()
                        .help("对比：不调色、不调清晰度、不衔接")
                }
                if store.patch?.自动?.风险图 != nil {
                    Toggle(isOn: $s.showRisk) { Text("穿帮风险") }.toggleStyle(DVToggleButtonStyle()).fixedSize()
                        .help("越红越不能压接缝")
                }
            }
            .controlSize(.small)
            .padding(5).background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 8)).environment(\.colorScheme, .dark)
        }
    }
}

func sourceBadge(_ s: String, _ c: Color, _ help: String) -> some View {
    pill(s, c).fixedSize().help(help)
}

struct ColorChooser: View {
    @Environment(AppStore.self) var store
    var body: some View {
        let cur = store.block?.颜色 ?? store.newColor
        HStack(spacing: 4) {
            ForEach(["红", "黑", "绿"], id: \.self) { c in
                let (r, g, b) = Geometry.colors[c]!
                Button { Task { await store.setColor(c) } } label: {
                    HStack(spacing: 3) {
                        RoundedRectangle(cornerRadius: 2).fill(Color(red: r, green: g, blue: b)).frame(width: 12, height: 12)
                            .overlay(RoundedRectangle(cornerRadius: 2).stroke(Theme.stroke))
                        Text(c)
                    }
                    .padding(.horizontal, 6).padding(.vertical, 2)
                    .background(cur == c ? Theme.selected : .clear, in: RoundedRectangle(cornerRadius: 4))
                }.buttonStyle(DVButtonStyle(kind: .icon))
            }
        }
    }
}

// MARK: 时间轴

/// 时间轴上拖的是什么（按下时看按在哪：第 1 行导出范围两头、第 4 行补丁、第 5 行提升画质范围两头；别处 = 拖播放头）
enum TimelineDrag: Equatable { case scrub, boxIn, boxOut, patchIn, patchOut, patchMove, upIn, upOut }

struct TimelineView: View {
    @Environment(AppStore.self) var store
    @ViewState var mode: TimelineDrag = .scrub
    @ViewState var live: (Int, Int)? = nil          // 拖动中的范围（松手才发给引擎）
    @ViewState var liveShift = 0

    func x(_ n: Double, _ w: CGFloat) -> CGFloat { 12 + CGFloat(n / Double(max(1, store.N))) * (w - 24) }
    func lane(_ i: Int) -> CGRect { CGRect(x: 0, y: 24 + CGFloat(i) * 26, width: 10_000, height: 20) }
    /// 导出范围（含在内），拖动中用拖的值
    func boxRange() -> (Int, Int)? {
        guard let b = store.box else { return nil }
        if [.boxIn, .boxOut].contains(mode), let l = live { return l }
        return (b.入点 ?? 0, b.出点 ?? store.N - 1)
    }
    /// 补丁覆盖的原片范围：有「范围」用它，没有就从第一段起点到末尾
    func patchRange() -> (Int, Int)? {
        guard let p = store.patch, let s0 = p.段.compactMap({ $0.起点 }).min() else { return nil }
        if [.patchIn, .patchOut].contains(mode), let l = live { return l }
        let r = p.范围.map { ($0[0], $0[1]) } ?? (max(0, s0), store.N - 1)
        return mode == .patchMove ? (r.0 + liveShift, r.1 + liveShift) : r
    }
    func upRange() -> (Int, Int) {
        if [.upIn, .upOut].contains(mode), let l = live { return l }
        let r = store.data?.upscale.范围
        return (r?.first ?? 0, r?.last ?? store.N - 1)
    }
    func frameAt(_ px: CGFloat, _ w: CGFloat) -> Int { max(0, min(store.N - 1, Int(((px - 12) / (w - 24) * CGFloat(store.N)).rounded(.down)))) }

    var body: some View {
        GeometryReader { g in
            let w = g.size.width
            Canvas { ctx, size in
                guard let data = store.data else { return }
                let N = store.N, fps = store.fps
                // 刻度：每秒一格，太密就隔几秒
                let secPx = (w - 24) / CGFloat(Double(N) / fps)
                let every = [1, 2, 5, 10, 30].first { CGFloat($0) * secPx >= 40 } ?? 60
                var s = 0
                while Double(s) * fps <= Double(N) {
                    let px = x(Double(s) * fps, w)
                    ctx.stroke(Path { $0.move(to: CGPoint(x: px, y: 0)); $0.addLine(to: CGPoint(x: px, y: 8)) }, with: .color(Theme.text3))
                    ctx.draw(Text("\(s)s").font(.system(size: 10.5)).foregroundStyle(Theme.text3), at: CGPoint(x: px + 2, y: 14), anchor: .leading)
                    s += every
                }
                let lane = { (i: Int) -> CGRect in CGRect(x: 0, y: 24 + CGFloat(i) * 26, width: size.width, height: 20) }
                // 第 1 行：导出范围和分段（选中的导出框、选中的平台）
                if store.box != nil, case let (ra, rb)? = boxRange() {
                    let a = Double(ra), e = Double(rb + 1)
                    ctx.fill(Path(CGRect(x: x(a, w), y: lane(0).minY, width: x(e, w) - x(a, w), height: 20)), with: .color(Theme.text3.opacity(0.25)))
                    for px in [x(a, w), x(e, w)] {          // 两头的把手：拖 = 改入点、出点
                        ctx.fill(Path(CGRect(x: px - 1.5, y: lane(0).minY - 2, width: 3, height: 24)), with: .color(Theme.text2))
                    }
                    if let p = store.plan {
                        for (k, sg) in p.段.enumerated() {
                            let r = CGRect(x: x(Double(sg.起帧), w), y: lane(0).minY + (k % 2 == 0 ? 0 : 10), width: x(Double(sg.止帧 + 1), w) - x(Double(sg.起帧), w), height: 10)
                            ctx.fill(Path(r), with: .color((k % 2 == 0 ? Color.blue : Color.teal).opacity(0.7)))
                            ctx.draw(Text("段\(sg.段)  \(String(format: "%.2f", sg.时长))s").font(.system(size: 10.5)).foregroundStyle(.white),
                                     at: CGPoint(x: r.minX + 3, y: r.midY), anchor: .leading)
                        }
                    }
                }
                // 第 2 行：选中颜色块的关键帧
                if let c = store.block {
                    let y = lane(1).midY
                    ctx.stroke(Path { $0.move(to: CGPoint(x: 12, y: y)); $0.addLine(to: CGPoint(x: w - 12, y: y)) }, with: .color(.secondary.opacity(0.4)))
                    for k in c.keyFrames {
                        let px = x(Double(k), w)
                        let d = Path { p in p.move(to: CGPoint(x: px, y: y - 6)); p.addLine(to: CGPoint(x: px + 6, y: y)); p.addLine(to: CGPoint(x: px, y: y + 6)); p.addLine(to: CGPoint(x: px - 6, y: y)); p.closeSubpath() }
                        ctx.fill(d, with: .color(k == store.frame ? Theme.accent : Theme.text))
                    }
                    if c.isHand {
                        ctx.draw(Text("手画 \(c.编号)" + (c.tracked ? "" : " · 未跟踪")).font(.system(size: 11.5)).foregroundStyle(.secondary),
                                 at: CGPoint(x: 16, y: y - 10), anchor: .leading)
                    } else if !c.isKeyed { ctx.draw(Text("整段固定").font(.system(size: 11.5)).foregroundStyle(.secondary), at: CGPoint(x: 16, y: y), anchor: .leading) }
                    for s in (c.跟踪?.可疑 ?? []) + (c.手画?.跟踪?.可疑 ?? []) {     // 跟踪没把握的帧：红条
                        let r = CGRect(x: x(Double(s[0]), w), y: y + 8, width: max(2, x(Double(s[1] + 1), w) - x(Double(s[0]), w)), height: 4)
                        ctx.fill(Path(r), with: .color(.red))
                    }
                }
                // 第 3 行：这个框已经导出过的
                if let b = store.box {
                    let recs = data.导出档案.filter { $0.导出框 == b.编号 }
                    for (i, r) in recs.suffix(3).enumerated() {
                        for sg in r.段 {
                            let rr = CGRect(x: x(Double(sg.起帧), w), y: lane(2).minY + CGFloat(i) * 6, width: x(Double(sg.止帧 + 1), w) - x(Double(sg.起帧), w), height: 4)
                            ctx.fill(Path(rr), with: .color(.green.opacity(0.7)))
                        }
                    }
                }
                // 第 4 行：选中补丁的各段（起点起，到下一段起点或补丁生效范围的末尾）+ 样张帧（黄色小三角）
                if let p = store.patch {
                    let y0 = lane(3).minY
                    let pr = patchRange()
                    let k0 = mode == .patchMove ? liveShift : 0
                    let end = Double((pr?.1 ?? N - 1) + 1)
                    let starts = p.段.map { $0.起点.map { $0 + k0 } }
                    if case let (ra, rb)? = pr {                 // 补丁用的范围：底下一条灰带，两头把手（拖两头 = 只用这几帧，拖中间 = 整体挪）
                        ctx.fill(Path(CGRect(x: x(Double(ra), w), y: y0 + 14, width: x(Double(rb + 1), w) - x(Double(ra), w), height: 6)), with: .color(Theme.text3.opacity(0.35)))
                        for px in [x(Double(ra), w), x(Double(rb + 1), w)] {
                            ctx.fill(Path(CGRect(x: px - 1.5, y: y0 - 1, width: 3, height: 22)), with: .color(Theme.text2))
                        }
                        if mode == .patchMove, liveShift != 0 {
                            ctx.draw(Text("\(liveShift > 0 ? "+" : "")\(liveShift) 帧").font(.system(size: 11.5).bold()).foregroundStyle(Theme.text),
                                     at: CGPoint(x: x(Double(ra), w) + 4, y: y0 - 6), anchor: .leading)
                        }
                    }
                    for (k, st) in starts.enumerated() {
                        guard let a = st else { continue }
                        let b = k + 1 < starts.count ? Double(starts[k + 1] ?? Int(end)) : end
                        let r = CGRect(x: x(Double(a), w), y: y0 + (k % 2 == 0 ? 0 : 7), width: max(2, x(b, w) - x(Double(a), w)), height: 7)
                        ctx.fill(Path(r), with: .color((k % 2 == 0 ? Color.purple : Color.pink).opacity(0.7)))
                        ctx.draw(Text("\(p.名字) \(k + 1)").font(.system(size: 9.5)).foregroundStyle(.white), at: CGPoint(x: r.minX + 3, y: r.midY), anchor: .leading)
                    }
                    for r in Set(p.修改.compactMap { $0.范围 }) where r.count == 2 {     // 只改一段的替换区修改：紫色细条
                        let rr = CGRect(x: x(Double(r[0]), w), y: y0 + 15, width: max(2, x(Double(r[1] + 1), w) - x(Double(r[0]), w)), height: 3)
                        ctx.fill(Path(rr), with: .color(.purple))
                    }
                }
                // 第 5 行：提升画质处理范围 + 按平台的分段（Seedance 2.5 每段 ≤30 秒）
                do {
                    let (ua, ub) = upRange()
                    let r5 = lane(4)
                    ctx.fill(Path(CGRect(x: x(Double(ua), w), y: r5.minY, width: x(Double(ub + 1), w) - x(Double(ua), w), height: 20)), with: .color(Theme.text3.opacity(0.18)))
                    for px in [x(Double(ua), w), x(Double(ub + 1), w)] {
                        ctx.fill(Path(CGRect(x: px - 1.5, y: r5.minY - 2, width: 3, height: 24)), with: .color(Theme.text2))
                    }
                    if let up = store.upscalePlan, ![.upIn, .upOut].contains(mode) {
                        for (k, sg) in up.段.enumerated() {
                            let rr = CGRect(x: x(Double(sg.起帧), w), y: r5.minY + (k % 2 == 0 ? 2 : 11), width: x(Double(sg.止帧 + 1), w) - x(Double(sg.起帧), w), height: 7)
                            ctx.fill(Path(rr), with: .color((k % 2 == 0 ? Color.orange : Color.yellow).opacity(0.55)))
                        }
                    }
                    let lab = "提升画质 \(store.data?.upscale.路线 ?? "人头模糊")  \(ua)–\(ub)" + (store.upscalePlan.map { p in "  " + p.段.map { "\(Int($0.平台时长))s" }.joined(separator: " / ") } ?? "")
                    ctx.draw(Text(lab).font(.system(size: 10.5)).foregroundStyle(.white), at: CGPoint(x: x(Double(ua), w) + 5, y: r5.midY), anchor: .leading)
                }
                for n in store.samples?.帧 ?? [] {
                    let px = x(Double(n), w), y = lane(3).maxY
                    let t = Path { p in p.move(to: CGPoint(x: px, y: y - 7)); p.addLine(to: CGPoint(x: px + 5, y: y + 1)); p.addLine(to: CGPoint(x: px - 5, y: y + 1)); p.closeSubpath() }
                    ctx.fill(t, with: .color(n == store.frame ? .orange : .yellow))
                }
                // 审片可疑帧：橙红色圆点标在补丁轨顶上，方便一眼定位异常帧
                for sus in store.latestQCSuspects {
                    let px = x(Double(sus.峰值帧), w), y = lane(3).minY + 2
                    ctx.fill(Path(ellipseIn: CGRect(x: px - 3, y: y - 3, width: 6, height: 6)), with: .color(Theme.bad))
                }
                // 播放头：竖线 + 顶上的把手，按住时间轴任意处拖动就跟着走
                let px = x(Double(store.frame), w)
                ctx.stroke(Path { $0.move(to: CGPoint(x: px, y: 0)); $0.addLine(to: CGPoint(x: px, y: size.height)) }, with: .color(Theme.playhead), lineWidth: 1.5)
                let handle = Path { p in
                    p.move(to: CGPoint(x: px - 7, y: 0)); p.addLine(to: CGPoint(x: px + 7, y: 0))
                    p.addLine(to: CGPoint(x: px + 7, y: 9)); p.addLine(to: CGPoint(x: px, y: 16)); p.addLine(to: CGPoint(x: px - 7, y: 9)); p.closeSubpath()
                }
                ctx.fill(handle, with: .color(Theme.playhead))
            }
            .contentShape(Rectangle())
            .onHover { inside in if inside { NSCursor.resizeLeftRight.push() } else { NSCursor.pop() } }
            .gesture(DragGesture(minimumDistance: 0).onChanged { v in
                if v.translation == .zero { mode = pick(v.location, w); live = nil; liveShift = 0 }
                if mode != .scrub { dragTo(v, w); return }
                var n = frameAt(v.location.x, w)
                if let c = store.block, v.translation == .zero,                 // 点在关键帧上：跳到它
                   let k = c.timed.first(where: { abs(x(Double($0.帧!), w) - v.location.x) <= 6 && abs(v.location.y - 63) < 12 }) { n = k.帧! }
                if v.translation == .zero, abs(v.location.y - 116) < 10,       // 点在样张小三角上：跳到它
                   let k = store.samples?.帧.first(where: { abs(x(Double($0), w) - v.location.x) <= 6 }) { n = k }
                store.scrub(n)
            }.onEnded { _ in commit() })
        }
        .background(Theme.base)
    }

    /// 按下的位置在哪个把手上（离边 6 像素以内）
    func pick(_ p: CGPoint, _ w: CGFloat) -> TimelineDrag {
        let near = { (n: Int) in abs(x(Double(n), w) - p.x) <= 6 }
        if lane(0).insetBy(dx: 0, dy: -3).contains(CGPoint(x: 1, y: p.y)), case let (a, b)? = boxRange() {
            if near(b + 1) { return .boxOut }
            if near(a) { return .boxIn }
        }
        if lane(3).insetBy(dx: 0, dy: -3).contains(CGPoint(x: 1, y: p.y)), case let (a, b)? = patchRange() {
            if near(b + 1) { return .patchOut }
            if near(a) { return .patchIn }
            if p.x > x(Double(a), w), p.x < x(Double(b + 1), w) { return .patchMove }
        }
        if lane(4).insetBy(dx: 0, dy: -3).contains(CGPoint(x: 1, y: p.y)) {
            let (a, b) = upRange()
            if near(b + 1) { return .upOut }
            if near(a) { return .upIn }
        }
        return .scrub
    }

    func dragTo(_ v: DragGesture.Value, _ w: CGFloat) {
        let n = frameAt(v.location.x, w), N = store.N
        switch mode {
        case .boxIn, .boxOut:
            guard case let (a, b)? = boxRange() else { return }
            live = mode == .boxIn ? (min(n, b), b) : (a, max(a, min(N - 1, n)))
        case .patchIn, .patchOut:
            guard case let (a, b)? = patchRange() else { return }
            live = mode == .patchIn ? (min(n, b), b) : (a, max(a, min(N - 1, n)))
        case .patchMove:
            liveShift = Int((v.translation.width / (w - 24) * CGFloat(N)).rounded())
        case .upIn, .upOut:
            let (a, b) = upRange()
            live = mode == .upIn ? (min(n, b), b) : (a, max(a, min(N - 1, n)))
        case .scrub: return
        }
        if let l = live { store.scrub(mode == .boxIn || mode == .patchIn || mode == .upIn ? l.0 : l.1) }   // 画面跟着把手走，好对帧
    }

    /// 松手：发给引擎（可撤销）
    func commit() {
        let m = mode, l = live, k = liveShift
        mode = .scrub; live = nil; liveShift = 0
        Task {
            switch m {
            case .boxIn, .boxOut: if let l { await store.setBoxRange(l.0, l.1) }
            case .patchIn, .patchOut: if let l { await store.setPatchRange(range: [l.0, l.1]) }
            case .patchMove: if k != 0 { await store.setPatchRange(shift: k) }
            case .upIn, .upOut: if let l { await store.setUpscale(["范围": [l.0, l.1]]) }
            case .scrub: break
            }
        }
    }
}

// MARK: 右边：导出框、颜色块、导出

struct Inspector: View {
    @Environment(AppStore.self) var store
    var body: some View {
        @Bindable var s = store
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if let d = store.data {
                    ShotSection(d: d)
                    AudioCard(d: d)
                    DVSegmented(selection: $s.inspectorMode,
                                items: [.init(title: "打补丁", icon: "bandage", tag: .patch),
                                        .init(title: "转深度", icon: "cube.transparent", tag: .depth),
                                        .init(title: "抠像", icon: "person.crop.rectangle", tag: .keying)],
                                help: "切换工作流程：打补丁与审片 / 转深度视频与深度模糊 / 多色抠像（绿幕、蓝幕、自选色 → 透明 ProRes 4444）")
                    switch store.inspectorMode {
                    case .patch:
                        BoxSection(d: d)
                        if let b = store.box { BlockSection(b: b) }
                        ExportSection(d: d)
                        PatchSection(d: d)
                    case .depth:
                        UpscaleSection(d: d)
                    case .keying:
                        KeyingSection(d: d)
                    }
                } else {
                    VStack(spacing: 8) {
                        Image(systemName: "film.stack").font(.system(size: 30)).foregroundStyle(Theme.text3)
                        Text("没有打开工程").foregroundStyle(Theme.text2)
                        Text("拖入原片，或在左边选").hint()
                    }.frame(maxWidth: .infinity).padding(.top, 60)
                }
                if !store.status.isEmpty {
                    HStack(alignment: .top, spacing: 6) {
                        Image(systemName: "info.circle").foregroundStyle(Theme.text3)
                        Text(store.status).font(.system(size: 12.5)).foregroundStyle(Theme.text2).textSelection(.enabled)
                    }.padding(.horizontal, 4)
                }
            }.padding(12)
        }
        .scrollContentBackground(.hidden)
    }
}

struct ShotSection: View {
    @Environment(AppStore.self) var store
    let d: ProjectData
    var body: some View {
        Card(icon: "film", title: d.镜号) {
            Menu {
                Button("打包交接…") { Task { await store.pack() } }
                    .help("把工程外的文件拷进工程，整个文件夹交给同事")
                Button("在访达中显示工程") { if let d = store.dir { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: d)]) } }
            } label: { Image(systemName: "ellipsis.circle") }
            .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize().foregroundStyle(Theme.text2)
        } content: {
            VStack(alignment: .leading, spacing: 4) {
                Text((d.原片.文件 as NSString).lastPathComponent).font(.system(size: 13.5)).foregroundStyle(Theme.text).lineLimit(1).truncationMode(.middle)
                    .help(d.原片.文件)
                HStack(spacing: 10) {
                    Label("\(d.原片.宽)×\(d.原片.高)", systemImage: "aspectratio")
                    Label(String(format: "%.3g fps", store.fps), systemImage: "speedometer")
                    Label("\(d.原片.帧数) 帧", systemImage: "square.stack.3d.down.right")
                }.font(.system(size: 12.5)).foregroundStyle(Theme.text2).labelStyle(.titleAndIcon)
                if let tc = d.原片.时间码 { Text("TC \(tc)").hint() }
                if let j = store.running("pack") {
                    HStack { DVProgress(done: j.done, total: j.total); Text("打包…").font(.system(size: 12.5)).foregroundStyle(Theme.text2) }
                }
                if store.relocated > 0 { Label("搬家找回 \(store.relocated) 个文件", systemImage: "arrow.triangle.branch").font(.system(size: 12.5)).foregroundStyle(Theme.text2) }
                ForEach(store.missing, id: \.self) { Label("找不到 \($0)", systemImage: "exclamationmark.triangle").font(.system(size: 12.5)).foregroundStyle(Theme.bad).lineLimit(2) }
            }
        }
    }
}

/// 音频：原片自带，或换成别的音频（也可以给带声音的视频：只取音轨，画面不要）；可以把文件直接拖到这张卡片上
struct AudioCard: View {
    @Environment(AppStore.self) var store
    let d: ProjectData
    @ViewState var audioStart = ""
    @ViewState var hover = false
    var body: some View {
        Card(icon: "waveform", title: "音频") {
            Button { pick() } label: { Label("换音频…", systemImage: "arrow.triangle.2.circlepath") }.controlSize(.small)
                .help("音频，或带声音的视频（只取音轨）；可直接拖到这里")
        } content: {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    Image(systemName: d.音频 == nil ? "film" : "music.note").foregroundStyle(Theme.text2).frame(width: 16)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(d.音频.map { ($0 as NSString).lastPathComponent } ?? "原片音轨").font(.system(size: 13.5)).foregroundStyle(Theme.text)
                            .lineLimit(1).truncationMode(.middle)
                    }
                    Spacer(minLength: 4)
                    if d.音频 != nil {
                        Button { Task { await store.cmd("audio_set", [:]) } } label: { Image(systemName: "xmark.circle.fill") }
                            .buttonStyle(DVButtonStyle(kind: .icon)).foregroundStyle(Theme.text3).help("改回原片音轨")
                    }
                }
                .padding(8)
                .background(Theme.well.opacity(hover ? 1 : 0.6), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).strokeBorder(hover ? Theme.hover : .clear, style: StrokeStyle(lineWidth: 1, dash: [4, 3])))
                if d.音频 != nil {
                    HStack(spacing: 6) {
                        Text("起点").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                        TextField("0", text: $audioStart).frame(width: 64).controlSize(.small).multilineTextAlignment(.trailing)
                            .onSubmit { Task { await store.cmd("audio_set", ["file": d.音频!, "start": Double(audioStart) ?? 0]) } }
                        Text("秒").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                        Spacer()
                    }
                    .help("原片第 0 帧在音频里的秒数（本镜音频填 0）")
                    .onAppear { audioStart = String(d.音频起点 ?? 0) }
                    .onChange(of: d.音频起点) { _, v in audioStart = String(v ?? 0) }
                }
            }
        }
        .onDrop(of: [.fileURL], isTargeted: $hover) { items in
            _ = items.first?.loadObject(ofClass: URL.self) { u, _ in
                guard let u else { return }
                Task { @MainActor in await store.setAudio(u) }
            }
            return true
        }
    }
    func pick() {
        let p = NSOpenPanel(); p.allowedContentTypes = [.audio, .movie]
        p.message = "选音频，或带声音的视频"
        p.prompt = "用这个"
        if p.runModal() == .OK, let u = p.url { Task { await store.setAudio(u) } }
    }
}

struct BoxSection: View {
    @Environment(AppStore.self) var store
    let d: ProjectData
    @ViewState var editX = ""
    @ViewState var editY = ""
    @ViewState var editW = ""

    var body: some View {
        Card(icon: "rectangle.dashed", title: "导出框") {
            Button { store.tool = .box } label: {
                HStack(spacing: 4) { Label("画导出框", systemImage: "plus"); KeyBadge("B") }
            }.controlSize(.small).help("在画面上拖出严格比例、像素级对齐的导出框（B）")
        } content: {
          VStack(alignment: .leading, spacing: 6) {
            if d.导出框.isEmpty {
                Text("按 B 在画面上拖出导出框（四角像素级锁定）；无导出框时也可直接全画面自动找脸").hint()
                HStack(spacing: 6) {
                    Button { Task { await store.runFaceDetect(inBox: false) } } label: {
                        Label("全画面自动找脸", systemImage: "face.smiling").frame(maxWidth: .infinity)
                    }
                    .controlSize(.small).disabled(store.running("face") != nil)
                    .help("当前没有导出框：在整个画面上高精度自动识别所有人物人脸并叠加绿脸椭圆")
                }
                if let jf = store.running("face") {
                    HStack { DVProgress(done: jf.done, total: jf.total); Text("全画面找脸…").font(.system(size: 12.5)).fixedSize() }
                }
                if !store.facePeople.isEmpty {
                    FaceListView(showRescan: true, inBox: false)
                }
            }
            ForEach(d.导出框) { b in
                let sel = b.编号 == store.selBox
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Text(b.名字).bold()
                        Text(b.方向 == "竖" ? "竖 9:16" : "横 16:9").font(.system(size: 12.5))
                        Spacer()
                        Text("×\(String(format: "%.2f", b.zoom))").font(.system(size: 12.5)).monospacedDigit()
                    }
                    Text("像素 [\(b.框[0])..\(b.框[0] + b.框[2]), \(b.框[1])..\(b.框[1] + b.框[3])]  \(b.框[2])×\(b.框[3])")
                        .font(.system(size: 12.5)).foregroundStyle(Theme.text2).monospacedDigit()
                    if sel {
                        HStack(spacing: 4) {
                            Text("x").font(.system(size: 11.5)).foregroundStyle(Theme.text3)
                            TextField("\(b.框[0])", text: $editX).frame(width: 42).controlSize(.mini).monospacedDigit()
                                .onSubmit { applyPixelBox(b) }
                            Text("y").font(.system(size: 11.5)).foregroundStyle(Theme.text3)
                            TextField("\(b.框[1])", text: $editY).frame(width: 42).controlSize(.mini).monospacedDigit()
                                .onSubmit { applyPixelBox(b) }
                            Text("宽").font(.system(size: 11.5)).foregroundStyle(Theme.text3)
                            TextField("\(b.框[2])", text: $editW).frame(width: 44).controlSize(.mini).monospacedDigit()
                                .onSubmit { applyPixelBox(b) }
                            Button("对齐") { applyPixelBox(b) }.controlSize(.mini).fixedSize().help("按输入的整数像素精确对齐导出框")
                        }
                        .onAppear { syncFields(b) }
                        .onChange(of: b.框) { _, _ in syncFields(b) }
                        HStack(spacing: 5) {
                            Text("\(b.入点.map(String.init) ?? "开头")–\(b.出点.map(String.init) ?? "结尾")").font(.system(size: 12.5)).monospacedDigit().lineLimit(1)
                            Spacer(minLength: 2)
                            Button { Task { await store.setInOut(isIn: true) } } label: { HStack(spacing: 3) { Text("入点"); KeyBadge("I") } }
                                .controlSize(.mini).fixedSize().help("设入点（I），清掉（⌥I）")
                            Button { Task { await store.setInOut(isIn: false) } } label: { HStack(spacing: 3) { Text("出点"); KeyBadge("O") } }
                                .controlSize(.mini).fixedSize().help("设出点（O），清掉（⌥O）")
                            if b.入点 != nil || b.出点 != nil {
                                Button("整条") { Task { await store.cmd("box_set", ["box": b.编号, "in_frame": NSNull(), "out_frame": NSNull()]) } }.controlSize(.mini).fixedSize()
                            }
                        }
                        HStack {
                            Button(b.方向 == "竖" ? "换横版" : "换竖版") {
                                Task { await store.cmd("box_set", ["box": b.编号, "orient": b.方向 == "竖" ? "横" : "竖"]) }
                            }.controlSize(.small)
                            Spacer()
                            Button(role: .destructive) { Task { store.selBlock = nil; await store.deleteSelected() } } label: {
                                HStack(spacing: 3) { Text("删除"); KeyBadge("⌫") }
                            }.controlSize(.small)
                        }
                    }
                }
                .rowTile(sel)
                .onTapGesture { store.selBox = b.编号; store.selBlock = nil; syncFields(b); Task { await store.refreshPlan() } }
            }
          }
        }
    }

    func syncFields(_ b: ExportBox) {
        editX = "\(b.框[0])"; editY = "\(b.框[1])"; editW = "\(b.框[2])"
    }

    func applyPixelBox(_ b: ExportBox) {
        let x = Double(editX) ?? Double(b.框[0])
        let y = Double(editY) ?? Double(b.框[1])
        let w = Double(editW) ?? Double(b.框[2])
        Task { await store.cmd("box_set", ["box": b.编号, "rect": [x, y, w]]) }
    }
}

struct BlockSection: View {
    @Environment(AppStore.self) var store
    let b: ExportBox
    @AppStorage("颜色块.整行列表") var listMode = false
    static let compactOver = 6               // 超过这么多块默认收成小色块

    var body: some View {
        @Bindable var s = store
        let compact = b.颜色块.count > Self.compactOver && !listMode
        Card(icon: "square.fill", title: b.颜色块.isEmpty ? "颜色块" : "颜色块 \(b.颜色块.count)") {
          VStack(alignment: .leading, spacing: 7) {
            VStack(spacing: 5) {
                HStack(spacing: 6) {
                    Button { store.tool = .block } label: {
                        HStack(spacing: 4) { Label("矩形块", systemImage: "plus"); KeyBadge("C") }.frame(maxWidth: .infinity)
                    }
                    .buttonStyle(DVButtonStyle(kind: store.tool == .block ? .primary : .normal))
                    .controlSize(.small).help("在导出框里拖出矩形颜色块（C）")

                    Button { store.selBlock = nil; store.tool = .brush } label: {
                        HStack(spacing: 4) { Label("手画遮罩", systemImage: "paintbrush.pointed"); KeyBadge("P") }.frame(maxWidth: .infinity)
                    }
                    .buttonStyle(DVButtonStyle(kind: store.tool == .brush ? .primary : .normal))
                    .controlSize(.small).help("用画笔涂任意形状，支持 SAM 2 跟踪（P）")
                }
                HStack(spacing: 6) {
                    Button { store.selBlock = nil; store.tool = (store.tool == .track ? .select : .track) } label: {
                        HStack(spacing: 4) { Label("选跟踪点", systemImage: "scope"); KeyBadge("T") }.frame(maxWidth: .infinity)
                    }
                    .buttonStyle(DVButtonStyle(kind: store.tool == .track ? .primary : .normal))
                    .controlSize(.small).help("直接在目标部位点 1~3 个跟踪点（⇧/右键=排除背景），精准扣边+防跑偏锁定（T）")

                    Button { Task { await store.runFaceDetect(inBox: true) } } label: {
                        Label("自动找脸", systemImage: "face.smiling").frame(maxWidth: .infinity)
                    }
                    .controlSize(.small).disabled(store.running("face") != nil)
                    .help("自动识别全片人脸并加绿脸椭圆遮罩（给 Flow / Kling / H3 换脸）")
                }
            }
            HStack(spacing: 6) {
                Text("颜色").font(.system(size: 12.5)).foregroundStyle(Theme.text2).fixedSize()
                ColorChooser()
                Spacer()
            }
            if let jf = store.running("face") {
                HStack { DVProgress(done: jf.done, total: jf.total); Text(store.jobName(jf.type) + "…").font(.system(size: 12.5)).fixedSize() }
            }
            if b.颜色块.isEmpty { Text("点上方按钮新建：C 拖矩形 · P 手画形状 · T 点选跟踪点 · 自动找脸").hint() }
            if compact {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 44), spacing: 4)], spacing: 4) {
                    ForEach(b.颜色块) { c in chip(c) }
                }
                if let c = b.颜色块.first(where: { $0.编号 == store.selBlock }) { row(c) }
            } else {
                ForEach(b.颜色块) { c in row(c) }
            }
            HStack {
                Text("显示").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                Slider(value: $s.blockOpacity, in: 0.2...1).controlSize(.small).help("画面上颜色块的不透明度（导出一律实心）")
                if b.颜色块.count > Self.compactOver {
                    Button(listMode ? "收成小块" : "展开列表") { withAnimation(.easeOut(duration: 0.12)) { listMode.toggle() } }.controlSize(.mini)
                }
            }
          }
        }
    }

    /// 收起时的一个小色块：颜色 + 编号；手画没跟踪 / 改过没重跟的右上角一个橙点
    func chip(_ c: Block) -> some View {
        let sel = c.编号 == store.selBlock
        let (r, g, bl) = Geometry.colors[c.颜色] ?? (1, 0, 0)
        let warn = c.手画.map { $0.旧了 == true || !c.tracked } ?? false
        return HStack(spacing: 4) {
            RoundedRectangle(cornerRadius: 2).fill(Color(red: r, green: g, blue: bl)).frame(width: 10, height: 10)
            Text("\(c.编号)").font(.system(size: 12.5, weight: sel ? .semibold : .regular)).monospacedDigit().foregroundStyle(Theme.text)
        }
        .frame(maxWidth: .infinity, minHeight: 24)
        .background(sel ? Theme.selected : Theme.well.opacity(0.6), in: RoundedRectangle(cornerRadius: 4, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 4, style: .continuous).strokeBorder(sel ? Theme.selectedEdge : .clear, lineWidth: 1))
        .overlay(alignment: .topTrailing) { if warn { Circle().fill(Theme.warn).frame(width: 5, height: 5).padding(3) } }
        .contentShape(Rectangle())
        .onTapGesture { store.selBlock = sel ? nil : c.编号 }
        .help("颜色块 \(c.编号) \(c.颜色)" + (c.isFace ? " · 人脸涂绿" : c.手画 != nil ? (warn ? " · 手画，要跟踪" : " · 手画") : c.遮罩 != nil ? " · 按遮罩涂" : c.isKeyed ? " · \(c.timed.count) 个关键帧" : ""))
    }

    @ViewBuilder func row(_ c: Block) -> some View {
        let sel = c.编号 == store.selBlock
        let (r, g, bl) = Geometry.colors[c.颜色] ?? (1, 0, 0)
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                RoundedRectangle(cornerRadius: 2).fill(Color(red: r, green: g, blue: bl)).frame(width: 14, height: 14)
                    .overlay(RoundedRectangle(cornerRadius: 2).stroke(Theme.stroke))
                Text("颜色块 \(c.编号)  \(c.颜色)").foregroundStyle(Theme.text)
                Spacer()
                if c.isFace {
                    pill("人脸涂绿", Theme.good)
                } else if let h = c.手画 {
                    if h.旧了 == true { pill("改过没重跟", Theme.warn) }
                    else { pill(c.tracked ? "手画·已跟踪" : "手画·没跟踪", c.tracked ? Theme.good : Theme.text2) }
                }
                else if let m = c.遮罩 { pill("按遮罩涂", Theme.text).help(m.引用.joined(separator: "、")) }
                else { Text(c.isKeyed ? "\(c.timed.count) 个关键帧" : "整段固定").font(.system(size: 12.5)).foregroundStyle(Theme.text2) }
            }
            if sel, c.isFace {
                FaceBlockDetail()
            } else if sel, let h = c.手画 {
                HandBlockDetail(c: c, h: h)
            } else if sel, let m = c.遮罩 {
                Text("外扩 \(m.外扩 ?? 4) px · 框 = 全段范围").hint()
                Button(role: .destructive) { Task { await store.deleteSelected() } } label: {
                    HStack(spacing: 3) { Text("删除"); KeyBadge("⌫") }
                }.controlSize(.small)
            } else if sel {
                let rr = c.rect(at: store.frame)
                Text("第 \(store.frame) 帧：x \(Int(rr.minX)) y \(Int(rr.minY))  \(Int(rr.width))×\(Int(rr.height))").font(.system(size: 12.5)).monospacedDigit()
                if let j = store.runningTrack {
                    HStack { ProgressView().controlSize(.small); Text(j.state == "queued" ? "排队中" : "跟踪中…").font(.system(size: 12.5)) }
                } else {
                    Button { store.tool = store.tool == .track ? .select : .track } label: {
                        Label(store.tool == .track ? "点画面上要跟的位置" : (c.跟踪 == nil ? "设跟踪点" : "重设跟踪点"), systemImage: "scope")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(DVButtonStyle(kind: .primary))
                    .help("点脸或衣服花纹，颜色块跟着走（Esc 取消）")
                }
                if let t = c.跟踪 {
                    Text("已跟踪 \(t.范围[0])–\(t.范围[1]) 帧" + (t.可疑.isEmpty ? "" : " · \(t.可疑.count) 段没把握"))
                        .font(.system(size: 12.5)).foregroundStyle(t.可疑.isEmpty ? Theme.text2 : Theme.warn)
                }
                HStack(spacing: 6) {
                    Button { store.jumpKey(-1) } label: { HStack(spacing: 2) { Text("◀◆"); KeyBadge("[") } }.controlSize(.mini).fixedSize().help("上一个关键帧（[）")
                    if c.hasKey(at: store.frame) {
                        Button("删关键帧") { Task { await store.removeKeyHere() } }.controlSize(.mini).fixedSize()
                    } else {
                        Button { Task { await store.keyframeHere() } } label: { HStack(spacing: 3) { Text("打关键帧"); KeyBadge("⇧K") } }
                            .controlSize(.mini).fixedSize().help("⇧K；也可直接拖颜色块")
                    }
                    Button { store.jumpKey(1) } label: { HStack(spacing: 2) { Text("◆▶"); KeyBadge("]") } }.controlSize(.mini).fixedSize().help("下一个关键帧（]）")
                    Spacer()
                }
                HStack(spacing: 6) {
                    if c.isKeyed {
                        Button("整段固定") { Task { await store.fixBlock() } }.controlSize(.small).fixedSize()
                            .help("去掉关键帧和跟踪，固定在这一帧的位置")
                    }
                    Spacer()
                    Button(role: .destructive) { Task { await store.deleteSelected() } } label: {
                        HStack(spacing: 3) { Text("删除"); KeyBadge("⌫") }
                    }.controlSize(.small).fixedSize()
                }
            }
        }
        .rowTile(sel)
        .onTapGesture { store.selBlock = c.编号 }
    }
}

/// 可折叠的人脸列表：默认收起（只显示汇总条），点一下展开/收起；多于几人时限高滚动，绝不占满侧栏
struct FaceListView: View {
    @Environment(AppStore.self) var store
    var showRescan: Bool = false
    var inBox: Bool = true
    @ViewState var expanded = false

    var body: some View {
        let total = store.facePeople.count
        let onCount = store.facePeople.filter(\.涂).count
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Button {
                    withAnimation(.easeOut(duration: 0.14)) { expanded.toggle() }
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: "chevron.right")
                            .font(.system(size: 11.5, weight: .semibold))
                            .rotationEffect(.degrees(expanded ? 90 : 0))
                        Text("已识别 \(total) 张脸 · 已涂 \(onCount) 张")
                            .font(.system(size: 12.5)).foregroundStyle(Theme.text)
                        Spacer(minLength: 4)
                        Text(expanded ? "收起" : "展开").font(.system(size: 11.5)).foregroundStyle(Theme.text2)
                    }
                    .padding(.horizontal, 8).padding(.vertical, 5)
                    .background(Theme.well, in: RoundedRectangle(cornerRadius: 4, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: 4, style: .continuous).strokeBorder(Theme.stroke, lineWidth: 0.5))
                }
                .buttonStyle(.plain)
                .help(expanded ? "收起人脸遮罩列表" : "展开逐人勾选或切换大椭圆")
            }
            if expanded {
                HStack(spacing: 6) {
                    Button("全选") { Task { await store.setAllFacePaint(true) } }.controlSize(.mini).fixedSize()
                    Button("全不选") { Task { await store.setAllFacePaint(false) } }.controlSize(.mini).fixedSize()
                    Spacer()
                    if showRescan {
                        Button("重新找脸") { Task { await store.runFaceDetect(inBox: inBox) } }
                            .controlSize(.mini).fixedSize().disabled(store.running("face") != nil)
                    }
                }
                ScrollView {
                    VStack(alignment: .leading, spacing: 5) {
                        ForEach(store.facePeople) { p in
                            HStack(spacing: 6) {
                                Toggle("人物 #\(p.编号)（\(p.帧范围.first ?? 0)–\(p.帧范围.last ?? 0) 帧）",
                                       isOn: Binding(get: { p.涂 }, set: { v in Task { await store.setFacePerson(p.编号, paint: v) } }))
                                    .lineLimit(1)
                                Spacer(minLength: 4)
                                Button((p.大小 ?? "标准") == "大" ? "大椭圆" : "标准") {
                                    Task { await store.setFacePerson(p.编号, size: (p.大小 ?? "标准") == "大" ? "标准" : "大") }
                                }.controlSize(.mini).fixedSize().help("低头露额角可切「大椭圆」")
                            }
                        }
                    }
                    .padding(6)
                }
                .frame(maxHeight: 210)
                .background(Theme.well.opacity(0.6), in: RoundedRectangle(cornerRadius: 4, style: .continuous))
            }
        }
    }
}

/// 人脸涂绿详情：可折叠的人物列表 + 框内重新找脸 + 删除
struct FaceBlockDetail: View {
    @Environment(AppStore.self) var store
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if store.facePeople.isEmpty {
                Text("尚未加载人脸轨迹").hint()
                Button("重新找脸") { Task { await store.runFaceDetect(inBox: true) } }.controlSize(.small)
            } else {
                FaceListView(showRescan: false, inBox: true)
                HStack(spacing: 6) {
                    Button("重新找脸（框内）") { Task { await store.runFaceDetect(inBox: true) } }
                        .controlSize(.mini).fixedSize().disabled(store.running("face") != nil)
                    Spacer()
                    Button(role: .destructive) { Task { await store.deleteSelected() } } label: {
                        HStack(spacing: 3) { Text("删除"); KeyBadge("⌫") }
                    }.controlSize(.mini).fixedSize()
                }
            }
        }
    }
}

/// 选中的手画 / 点选遮罩：提示帧、手动跟踪锚点、跟踪、修正、涂法
struct HandBlockDetail: View {
    @Environment(AppStore.self) var store
    let c: Block
    let h: Hand
    var body: some View {
        let ks = h.keys
        let hfHere = h.提示帧["\(store.frame)"]
        let posCount = h.提示帧.values.reduce(0) { $0 + ($1.点?.count ?? 0) }
        let negCount = h.提示帧.values.reduce(0) { $0 + ($1.排除?.count ?? 0) }
        VStack(alignment: .leading, spacing: 5) {
            Text("提示帧 " + ks.map(String.init).joined(separator: "、")
                 + (posCount + negCount > 0 ? " · 锚点 🟢\(posCount) 🔴\(negCount)" : ""))
                .font(.system(size: 12.5)).foregroundStyle(Theme.text2).lineLimit(2)
            HStack(spacing: 5) {
                Button {
                    store.tool = store.tool == .track ? .select : .track
                } label: {
                    Label(store.tool == .track ? "点目标 · ⇧排除" : "加跟踪点（防跑偏）", systemImage: "scope")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(DVButtonStyle(kind: store.tool == .track ? .primary : .normal))
                .controlSize(.small)
                .help("在目标上点 1~3 个正跟踪点（绿），紧挨着不能吃进去的背景按住 ⇧ 或右键点排除点（红），自动锁定目标连通域不跑飞")
                if (hfHere?.点?.isEmpty == false) || (hfHere?.排除?.isEmpty == false) {
                    Button("清本帧点") {
                        Task { await store.cmd("hand_point_clear", ["block": c.编号, "frame": store.frame]) }
                    }.controlSize(.mini).fixedSize()
                }
            }
            HStack(spacing: 6) {
                Text("模型").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                DVSegmented(selection: Binding(get: { h.模型 ?? "大" },
                                               set: { v in Task { await store.cmd("block_set", ["block": c.编号, "model": v]) } }),
                            items: ["大", "中", "小"].map { .init(title: $0, tag: $0) },
                            help: "SAM 2.1：大最准最慢，小最快；下次跟踪起用")
                    .frame(width: 120)
                Spacer()
            }
            if let j = store.runningHand {
                HStack {
                    DVProgress(done: j.done, total: j.total)
                    Text(j.state == "queued" ? "排队中" : j.total > 0 ? "\(Int(Double(j.done) / Double(j.total) * 100))%" : "跟踪中…").font(.system(size: 12.5)).monospacedDigit()
                }
            } else {
                Button {
                    if store.tool == .track { store.tool = .select }
                    Task { await store.handTrack() }
                } label: {
                    Label(c.tracked ? "重新跟踪（含锚点防跑飞）" : "开始跟踪（含锚点防跑飞）", systemImage: "figure.walk.motion")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(DVButtonStyle(kind: .primary))
                .help("结合 SAM 2 与多帧光流锚点栓绳跟踪；某帧若偏了，跳到该帧点一下正确位置再点重新跟踪即可双向拉回")
            }
            if let t = h.跟踪 {
                let sus = t.可疑 ?? []
                let how = [t.模型.map { "\($0)模型" }, t.用时.map { String(format: "%.0f 秒", $0) }].compactMap { $0 }.joined(separator: "，")
                Text("已跟踪" + (how.isEmpty ? "" : " · \(how)") + (sus.isEmpty ? "" : " · \(sus.count) 段可疑"))
                    .font(.system(size: 12.5)).foregroundStyle(sus.isEmpty ? Theme.text2 : Theme.warn)
            } else {
                Text("未跟踪：每帧涂同一形状").font(.system(size: 12.5)).foregroundStyle(Theme.warn)
            }
            HStack(spacing: 6) {
                Button { store.jumpKey(-1) } label: { HStack(spacing: 2) { Text("◀◆"); KeyBadge("[") } }.controlSize(.mini).fixedSize().help("上一个画过的帧（[）")
                Button { store.jumpKey(1) } label: { HStack(spacing: 2) { Text("◆▶"); KeyBadge("]") } }.controlSize(.mini).fixedSize().help("下一个画过的帧（]）")
                Spacer()
                Button { store.tool = .brush } label: { HStack(spacing: 3) { Label("笔刷", systemImage: "paintbrush.pointed"); KeyBadge("P") } }.controlSize(.mini).fixedSize()
            }
            HStack(spacing: 6) {
                Text("外扩").font(.system(size: 12.5)).foregroundStyle(Theme.text2).fixedSize()
                Stepper(value: Binding(get: { c.遮罩?.外扩 ?? 4 }, set: { v in Task { await store.setMaskSpec(["外扩": v]) } }), in: 0...16) {
                    Text("\(c.遮罩?.外扩 ?? 4) 像素").font(.system(size: 12.5)).monospacedDigit()
                }.controlSize(.mini).fixedSize().help("往外多涂几像素，盖住边上的原色")
                Toggle("补洞", isOn: Binding(get: { c.遮罩?.补洞 ?? true }, set: { v in Task { await store.setMaskSpec(["补洞": v]) } }))
                    .controlSize(.mini).fixedSize().help("形状里的小洞（扣子、缝）一起涂")
                Spacer()
            }
            HStack(spacing: 6) {
                if h.提示帧["\(store.frame)"] != nil && ks.count > 1 {
                    Button("清掉这帧") { Task { await store.clearStrokesHere() } }.controlSize(.small).fixedSize().help("这一帧不再当提示帧")
                }
                Spacer()
                Button(role: .destructive) { Task { await store.deleteSelected() } } label: { HStack(spacing: 3) { Text("删除"); KeyBadge("⌫") } }.controlSize(.small).fixedSize()
            }
        }
    }
}

/// 手动切分时间点输入区（导出生成素材与转深度共用）：支持填写如 "6" 或 "6, 14"，以及一键填入当前播放头秒数
struct ManualCutsEditor: View {
    @Binding var cutsText: String
    let currentTimeSec: Double?
    var overlap: Binding<Bool>? = nil
    let hintText: String
    let onCommit: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 5) {
                Text("切分点").font(.system(size: 12.5)).foregroundStyle(Theme.text2).fixedSize()
                TextField("如 6 或 6, 14", text: $cutsText)
                    .controlSize(.small).monospacedDigit()
                    .onSubmit { onCommit() }
                Text("秒").font(.system(size: 11.5)).foregroundStyle(Theme.text3).fixedSize()
                Button("确定") { onCommit() }.controlSize(.mini).fixedSize()
            }
            HStack(spacing: 6) {
                if let ov = overlap {
                    Toggle("留 2s 重叠（平滑剪辑）", isOn: ov).font(.system(size: 12.5)).fixedSize()
                }
                Spacer(minLength: 2)
                if let cur = currentTimeSec, cur > 0.2 {
                    Button("+当前 \(String(format: "%.1f", cur))s") {
                        let s = String(format: "%.1f", cur)
                        let t = cutsText.trimmingCharacters(in: .whitespaces)
                        cutsText = t.isEmpty ? s : "\(t), \(s)"
                        onCommit()
                    }
                    .controlSize(.mini).fixedSize()
                    .help("把当前播放头所在的秒数加进切分时间点")
                }
            }
            Text(hintText).font(.system(size: 11.5)).foregroundStyle(Theme.text3)
        }
        .padding(8).background(Theme.well, in: RoundedRectangle(cornerRadius: 5))
    }
}

struct ExportSection: View {
    @Environment(AppStore.self) var store
    let d: ProjectData
    var body: some View {
        @Bindable var s = store
        let boxStartFrame = store.box?.入点 ?? 0
        let curRelSec = max(0.0, Double(store.frame - boxStartFrame) / max(1.0, store.fps))
        let emptyManual = store.exportMode == "手动" && store.exportCuts.trimmingCharacters(in: .whitespaces).isEmpty
        Card(icon: "square.and.arrow.up", title: "导出生成素材") {
          VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 4) {
                Text("分段方式").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                DVSegmented(selection: $s.exportMode,
                            items: [.init(title: "自动 ≤8s", tag: "自动"),
                                    .init(title: "整条", tag: "整条"),
                                    .init(title: "手动分段", tag: "手动")],
                            help: "自动 ≤8s：每段不超过 8 秒并留 2 秒重叠供平滑剪辑；整条：不切分；手动分段：输入切分时间点（如 6 或 6, 14）")
            }
            .onChange(of: store.exportMode) { _, _ in Task { await store.refreshPlan() } }
            .onChange(of: store.exportOverlap) { _, _ in Task { await store.refreshPlan() } }
            .onChange(of: store.exportCuts) { _, _ in Task { await store.refreshPlan() } }

            if store.exportMode == "手动" {
                ManualCutsEditor(
                    cutsText: $s.exportCuts,
                    currentTimeSec: curRelSec,
                    overlap: $s.exportOverlap,
                    hintText: store.exportOverlap
                        ? "例：14s 视频填 6 → 主段 0–6s 与 6–14s（自动留 2s 重叠供合成光流平滑剪辑）"
                        : "例：14s 视频填 6 → 第 1 段 6s（0–6s）、第 2 段 8s（6–14s）；多段用逗号隔开"
                ) {
                    Task { await store.refreshPlan() }
                }
            }

            if let b = store.box {
                if let p = store.plan {
                    Text("\(b.方向 == "竖" ? "1080×1920" : "1920×1080") · ×\(String(format: "%.2f", p.放大倍数)) · \(p.段.count) 段").font(.system(size: 12.5))
                    let ruleText = switch store.exportMode {
                    case "整条": "整条一段导出（不切分）"
                    case "手动": emptyManual ? "请输入切分秒数（如 6 或 6, 14）"
                        : (store.exportOverlap ? "按切分时间点分段（段间留 2 秒重叠供光流平滑剪辑）" : "按切分时间点紧挨分段（不留重叠）")
                    default: "每段 ≤8 秒自动分段（段间留 2 秒重叠供光流平滑剪辑）"
                    }
                    Text(ruleText).font(.system(size: 11.5)).foregroundStyle(emptyManual ? Theme.warn : Theme.text3)
                    ForEach(p.段, id: \.段) { sg in
                        Text("\(sg.段).  \(sg.起帧)–\(sg.止帧)  \(String(format: "%.2f", sg.时长))s")
                            .font(.system(size: 12.5)).monospacedDigit().foregroundStyle(Theme.text2)
                    }
                    ForEach(p.警告, id: \.self) { Text("⚠ \($0)").font(.system(size: 12.5)).foregroundStyle(Theme.warn) }
                } else if let e = store.planError {
                    Text(e).font(.system(size: 12.5)).foregroundStyle(Theme.bad)
                }
                HStack {
                    Text("码率").font(.system(size: 12.5))
                    TextField("80M", text: $s.bitrate).frame(width: 60).controlSize(.small).help("H.265 10 位 · AAC 320k")
                    Spacer()
                }
                if let j = store.runningExport {
                    HStack {
                        DVProgress(done: j.done, total: j.total)
                        Text("\(j.done)/\(j.total)").font(.system(size: 12.5)).monospacedDigit()
                    }
                } else {
                    Button { Task { await store.export() } } label: { Text("导出素材").frame(maxWidth: .infinity) }
                        .buttonStyle(DVButtonStyle(kind: .primary)).controlSize(.large).disabled(store.plan == nil || emptyManual)
                    if let files = store.justExported {
                        VStack(alignment: .leading, spacing: 6) {
                            Label("导出完成", systemImage: "checkmark.circle.fill").foregroundStyle(Theme.good)
                            ForEach(files, id: \.self) { Text($0).font(.system(size: 11.5)).lineLimit(1).truncationMode(.middle) }
                            Button { store.openExportFolder() } label: { Label("打开导出文件夹", systemImage: "folder").frame(maxWidth: .infinity) }
                        }
                        .padding(8).background(Theme.well, in: RoundedRectangle(cornerRadius: 4))
                    }
                }
            } else {
                Text("先画一个导出框").hint()
            }
            if !d.导出档案.isEmpty {
                HStack {
                    Text("已导出").font(.system(size: 13.5, weight: .semibold))
                    Spacer()
                    if store.justExported == nil {         // 刚导出完上面已有大按钮：不重复
                        Button { store.openExportFolder() } label: { Label("打开导出文件夹", systemImage: "folder") }.controlSize(.small).fixedSize()
                    }
                }.padding(.top, 4)
                ForEach(d.导出档案.reversed()) { r in
                    VStack(alignment: .leading, spacing: 2) {
                        Text("导出\(String(format: "%02d", r.编号)) · \(r.段.count)段  \(r.时间)").font(.system(size: 12.5))
                        ForEach(r.段, id: \.段) { sg in
                            HStack {
                                Text((sg.文件 as NSString).lastPathComponent).font(.system(size: 11.5)).lineLimit(1).truncationMode(.middle)
                                Spacer()
                                Text("\(sg.起帧)–\(sg.止帧)").font(.system(size: 11.5)).monospacedDigit().foregroundStyle(.secondary).fixedSize()
                                Button { store.revealInFinder(sg.文件) } label: { Image(systemName: "magnifyingglass") }
                                    .buttonStyle(DVButtonStyle(kind: .icon)).fixedSize().help("在访达中显示")
                            }
                        }
                    }
                }
            }
          }
        }
    }
}

// MARK: 右边：补丁与合成

struct PatchSection: View {
    @Environment(AppStore.self) var store
    let d: ProjectData
    @ViewState var dropHover = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if !(d.isYUV && store.patches.isEmpty) {        // 成片接缝修整这类只用工序的工程不用补丁
            Card(icon: "bandage", title: "补丁") {
                Button { pick() } label: { Label("导入补丁…", systemImage: "square.and.arrow.down") }.controlSize(.small).disabled(store.running("solve") != nil)
            } content: {
              VStack(alignment: .leading, spacing: 8) {
                if store.patches.isEmpty {
                    VStack(spacing: 6) {
                        Image(systemName: "tray.and.arrow.down").font(.system(size: 20)).foregroundStyle(dropHover ? Theme.hover : Theme.text3)
                        Text("拖入补丁（Flow 多段一起）").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                    }
                    .frame(maxWidth: .infinity, minHeight: 84)
                    .background(RoundedRectangle(cornerRadius: 8, style: .continuous).strokeBorder(style: StrokeStyle(lineWidth: 1, dash: [5, 3]))
                        .foregroundStyle(dropHover ? Theme.hover : Theme.stroke))
                }
                ForEach(Array(store.patches.enumerated()), id: \.offset) { i, p in
                    PatchCard(i: i, p: p)
                }
                if let j = store.running("solve") {
                    HStack { DVProgress(done: j.done, total: j.total); Text("求解中…").font(.system(size: 12.5)).foregroundStyle(Theme.text2) }
                }
              }
            }
            }
            RecolorCard(d: d)
            if !(d.工序 ?? []).isEmpty { OpsBox(ops: d.工序 ?? [], assets: d.素材 ?? []) }
            if !store.patches.isEmpty || !(d.工序 ?? []).isEmpty {
                RenderBox()
                if !(d.成片 ?? []).isEmpty { ReviewCard() }
            }
        }
        .onDrop(of: [.fileURL], isTargeted: $dropHover) { items in
            Task { @MainActor in
                var urls: [URL] = []
                for it in items {
                    if let u = await withCheckedContinuation({ (k: CheckedContinuation<URL?, Never>) in
                        _ = it.loadObject(ofClass: URL.self) { u, _ in k.resume(returning: u) }
                    }) { urls.append(u) }
                }
                await store.importPatches(urls)
            }
            return true
        }
    }

    func pick() {
        let p = NSOpenPanel()
        p.allowedContentTypes = [.movie, .video, .mpeg4Movie, .quickTimeMovie]
        p.allowsMultipleSelection = true
        p.message = "选补丁（Flow 多段一起选）"
        if p.runModal() == .OK { let urls = p.urls; Task { await store.importPatches(urls) } }
    }
}

struct PatchCard: View {
    @Environment(AppStore.self) var store
    let i: Int
    let p: Patch

    var body: some View {
        let sel = i == store.selPatch
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(p.名字).bold().strikethrough(p.停用)
                Text("\(p.段.count) 段").font(.system(size: 12.5))
                if p.停用 { Text("已停用").font(.system(size: 12.5)).foregroundStyle(Theme.warn) }
                Spacer()
                if let a = p.自动 { Text(a.对齐方式 ?? "").font(.system(size: 12.5)).foregroundStyle(.secondary) }
            }
            ForEach(Array(p.段.enumerated()), id: \.offset) { k, sg in
                HStack {
                    Text("\(k + 1). \(((sg.原名 ?? sg.文件) as NSString).lastPathComponent)").font(.system(size: 11.5)).lineLimit(1).truncationMode(.middle)
                    Spacer()
                    Text(sg.起点.map { "起 \($0)" } ?? "起点未定").font(.system(size: 11.5)).monospacedDigit().foregroundStyle(.secondary)
                }
            }
            if let a = p.自动 { ReportView(a: a, p: p) }
            else if let em = p.替换区遮罩 { Text("替换区遮罩：\(em)（外部软 Alpha）").font(.system(size: 12.5)) }
            else if !p.替换区.isEmpty { Text("替换区 \(p.替换区.count) 块（手动）").font(.system(size: 12.5)) }
            if sel {
                if p.段.count > 1 {
                    let isSmooth = (p.衔接?.方式 ?? "慢衔接") == "慢衔接"
                    HStack(spacing: 6) {
                        Text("多段衔接").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                        DVSegmented(selection: Binding(get: { isSmooth ? "慢衔接" : "叠化" },
                                                       set: { v in
                                                           Task {
                                                               let val: Any = (v == "慢衔接") ? ["方式": "慢衔接", "纹理帧": 12, "形状帧": 24] : NSNull()
                                                               await store.cmd("param_set", ["path": "补丁.\(i).衔接", "value": val])
                                                               store.schedulePreviewRefresh()
                                                           }
                                                       }),
                                    items: [.init(title: "光流平滑剪辑", tag: "慢衔接"), .init(title: "交叉叠化", tag: "叠化")],
                                    help: "光流平滑剪辑：双向稠密光流中间形变 + 时域流场平滑 + 低频色差过渡（类似达芬奇平滑剪辑，消除叠影）")
                    }
                }
                HStack {
                    Button("重新求解") { Task { await store.solve(i) } }.controlSize(.small).disabled(store.running("solve") != nil)
                    Button(p.停用 ? "启用" : "停用") { Task { await store.cmd("param_set", ["path": "补丁.\(i).停用", "value": !p.停用]) } }
                        .controlSize(.small).help("停用的补丁不参与合成（比如换了一整段新补丁）")
                    if let ev = p.自动?.证据图 {
                        Button("证据图") { NSWorkspace.shared.open(URL(fileURLWithPath: ev)) }.controlSize(.small)
                    }
                }
                if !p.替换区.isEmpty || p.替换区遮罩 != nil { RegionEditBox(p: p) }
            }
        }
        .rowTile(sel)
        .onTapGesture { store.selPatch = i }
    }
}

/// 设跟踪点时画面下方的操作提示条：左键绿点选目标、⇧/右键红点排除背景、一键启动遮罩跟踪
struct TrackPointHint: View {
    @Environment(AppStore.self) var store
    var body: some View {
        let isRectTrack = (store.block != nil && store.block?.isHand == false && store.block?.isFace == false && store.block?.遮罩 == nil)
        HStack(spacing: 12) {
            if isRectTrack {
                Image(systemName: "scope").foregroundStyle(Theme.good)
                Text("点画面上的目标花纹，矩形块自动跟随平移")
            } else {
                HStack(spacing: 4) { Circle().fill(Color.green).frame(width: 8, height: 8); Text("左键点目标") }
                HStack(spacing: 4) { Circle().fill(Color.red).frame(width: 8, height: 8); Text("⇧ / 右键排除背景") }
                if let c = store.block, c.isHand {
                    let posN = c.手画?.提示帧.values.reduce(0) { $0 + ($1.点?.count ?? 0) } ?? 0
                    let negN = c.手画?.提示帧.values.reduce(0) { $0 + ($1.排除?.count ?? 0) } ?? 0
                    if posN + negN > 0 {
                        Text("已标 \(posN) 绿 \(negN) 红").foregroundStyle(Theme.text2).monospacedDigit()
                    }
                    Button("开始跟踪遮罩") {
                        store.tool = .select
                        Task { await store.handTrack() }
                    }
                    .buttonStyle(DVButtonStyle(kind: .primary)).controlSize(.small).fixedSize()
                    .disabled(store.runningHand != nil)
                }
            }
            Button("完成 Esc") { store.tool = .select }.controlSize(.small).fixedSize()
        }
        .font(.system(size: 13)).foregroundStyle(Theme.text)
        .padding(.horizontal, 12).padding(.vertical, 6)
        .background(Theme.panel.opacity(0.94), in: RoundedRectangle(cornerRadius: 6))
        .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(Theme.stroke, lineWidth: 0.6))
    }
}

/// 改替换区时画面下方的提示条：现在涂下去是什么效果、改的是哪几帧
struct RegionHint: View {
    @Environment(AppStore.self) var store
    var body: some View {
        let r = store.regionRange
        HStack(spacing: 14) {
            Text("紫 = 补丁").foregroundStyle(Theme.text2)
            Label("涂", systemImage: "plus")
            Label("⇧ 擦", systemImage: "minus")
            Text(store.regionFollow ? "跟人动" : r.map { "第 \($0[0])–\($0[1]) 帧" } ?? "整段").foregroundStyle(r == nil ? Theme.text : Theme.warn)
            if store.regionFollow, let t = store.pendingTrack {
                Button("开始跟踪") { Task { await store.regionTrack(t.编号) } }.buttonStyle(DVButtonStyle(kind: .primary)).controlSize(.small)
                    .disabled(store.running("region_track") != nil)
            }
            Button("完成，重出预览") { Task { await store.finishRegionEdit() } }.controlSize(.small)
        }
        .font(.system(size: 13)).foregroundStyle(Theme.text)
        .padding(.horizontal, 12).padding(.vertical, 6)
        .background(Theme.panel.opacity(0.92), in: RoundedRectangle(cornerRadius: 5))
        .overlay(RoundedRectangle(cornerRadius: 5).strokeBorder(Theme.stroke, lineWidth: 0.5))
    }
}

/// 改替换区（人工审核）：看预览发现替换区不对，用笔刷加减；整段或只改一段
struct RegionEditBox: View {
    @Environment(AppStore.self) var store
    let p: Patch
    @ViewState var a = ""
    @ViewState var b = ""

    var body: some View {
        @Bindable var s = store
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text("改替换区").font(.system(size: 12.5, weight: .semibold)).foregroundStyle(Theme.text)
                Spacer()
                Button { store.tool = store.tool == .region ? .select : .region } label: {
                    HStack(spacing: 3) {
                        Label(store.tool == .region ? "完成" : "笔刷", systemImage: "lasso")
                        KeyBadge(store.tool == .region ? "Esc" : "R")
                    }
                }.controlSize(.small).help(store.tool == .region ? "Esc" : "R：涂 = 用补丁，⇧ = 用原片")
            }
            HStack(spacing: 6) {
                Text("范围").font(.system(size: 12.5)).foregroundStyle(Theme.text2).fixedSize()
                DVSegmented(selection: Binding(get: { store.regionFollow ? 2 : store.regionRange == nil ? 0 : 1 },
                                               set: { v in
                                                   store.regionFollow = v == 2
                                                   store.regionRange = v == 1 ? [store.frame, min(store.N - 1, store.frame + 24)] : nil }),
                            items: [.init(title: "整段", tag: 0), .init(title: "一段", tag: 1), .init(title: "跟人动", tag: 2)],
                            help: "整段：每帧同一位置（墙、地板）· 一段：只改起止帧，头尾 4 帧渐变 · 跟人动：画一处，SAM 2 逐帧跟")
            }
            if let r = store.regionRange {
                HStack(spacing: 4) {
                    TextField("", text: $a).frame(width: 38).controlSize(.mini).multilineTextAlignment(.trailing)
                        .onSubmit { set(0, a) }
                    Button("设入") { store.regionRange = [store.frame, max(store.frame, r[1])] }.controlSize(.mini).fixedSize()
                    Text("–").font(.system(size: 12.5))
                    TextField("", text: $b).frame(width: 38).controlSize(.mini).multilineTextAlignment(.trailing)
                        .onSubmit { set(1, b) }
                    Button("设出") { store.regionRange = [min(store.frame, r[0]), store.frame] }.controlSize(.mini).fixedSize()
                }
                .onAppear { a = String(r[0]); b = String(r[1]) }
                .onChange(of: store.regionRange) { _, v in if let v { a = String(v[0]); b = String(v[1]) } }
            }
            if store.regionFollow {
                HStack(spacing: 6) {
                    Text("模型").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                    DVSegmented(selection: Binding(get: { store.trackModel }, set: { store.trackModel = $0 }), items: ["大", "中", "小"].map { .init(title: $0, tag: $0) },
                                help: "SAM 2.1：大最准最慢，小最快").frame(width: 120)
                    Spacer()
                }
            }
            if let j = store.running("region_track") {
                HStack { DVProgress(done: j.done, total: j.total); Text(j.state == "queued" ? "排队中" : "跟踪 \(j.total > 0 ? Int(Double(j.done) / Double(j.total) * 100) : 0)%").font(.system(size: 12.5)).monospacedDigit() }
            }
            ForEach(p.跟踪修改, id: \.编号) { t in
                HStack {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("第 \(t.帧) 帧 · \(t.擦 ? "擦出" : "圈进") \(t.笔画.count) 笔").font(.system(size: 12.5)).foregroundStyle(Theme.text)
                        if let r = t.跟踪 {
                            Text(t.stale ? "画过，要重跟" : "已跟踪" + ((r.可疑 ?? []).isEmpty ? "" : " · \(r.可疑!.count) 段可疑"))
                                .font(.system(size: 11.5)).foregroundStyle(t.stale || !(r.可疑 ?? []).isEmpty ? Theme.warn : Theme.text2)
                        } else { Text("未跟踪").font(.system(size: 11.5)).foregroundStyle(Theme.warn) }
                    }
                    Spacer()
                    Button("跳到") { store.seek(t.帧) }.controlSize(.mini).fixedSize()
                    Button(t.跟踪 == nil ? "跟踪" : "重跟") { Task { await store.regionTrack(t.编号) } }.controlSize(.mini).fixedSize().disabled(store.running("region_track") != nil)
                    Button("去掉") { Task { await store.cmd("region_track_remove", ["patch": store.selPatch, "item": t.编号]); store.schedulePreviewRefresh() } }.controlSize(.mini).fixedSize()
                }
            }
            ForEach(Array(p.editGroups.enumerated()), id: \.offset) { _, g in
                HStack {
                    Text((g.range.map { "第 \($0[0])–\($0[1]) 帧" } ?? "整段") + "：" +
                         [g.add > 0 ? "加 \(g.add) 笔" : nil, g.sub > 0 ? "减 \(g.sub) 笔" : nil].compactMap { $0 }.joined(separator: "、"))
                        .font(.system(size: 12.5)).foregroundStyle(Theme.text)
                    Spacer()
                    if let r = g.range { Button("跳到") { store.seek(r[0]) }.controlSize(.mini) }
                    Button("清掉") { Task { await store.clearRegionEdits(g.range) } }.controlSize(.mini)
                }
            }
        }
        .padding(8).background(Theme.well, in: RoundedRectangle(cornerRadius: 4))
    }

    func set(_ k: Int, _ t: String) {
        guard var r = store.regionRange, let v = Int(t) else { return }
        r[k] = max(0, min(store.N - 1, v)); if r[0] > r[1] { r.swapAt(0, 1) }
        store.regionRange = r
    }
}

/// 修改衣服颜色：选一份跟好的衣服遮罩（手画遮罩跟踪后的「手画N#遮罩」，或 SAM 2 做的遮罩素材）+ 要改成的颜色
/// → 加一道「换色」工序（ops/recolor.py：线性光下每通道乘系数，明暗褶皱保留；没有补丁也能只改原片）。
/// 已有的换色工序在这里直接改颜色（停一下才提交，拖色盘不会每一下都改工程）、删掉。
struct RecolorCard: View {
    @Environment(AppStore.self) var store
    let d: ProjectData
    @ViewState var maskRef = ""
    @ViewState var color = Color(.sRGB, red: 0.27, green: 0.45, blue: 0.82)

    /// 原片上的遮罩素材，每个对象一项（名字#对象）
    var maskRefs: [String] {
        (d.素材 ?? []).filter { ($0.种类 ?? "遮罩") == "遮罩" && ($0.画面 ?? "原片") == "原片" }
            .flatMap { a in (a.对象 ?? []).isEmpty ? [a.名字] : (a.对象 ?? []).map { "\(a.名字)#\($0)" } }
    }

    var body: some View {
        let refs = maskRefs
        let ops = (d.工序 ?? []).filter { $0.种类 == "换色" }
        Card(icon: "paintpalette", title: "修改衣服颜色") {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(ops, id: \.编号) { o in
                    VStack(alignment: .leading, spacing: 5) {
                        HStack(spacing: 6) {
                            Text("#\(o.编号) \(o.名字)").font(.system(size: 12.5)).foregroundStyle(o.停用 ? Theme.text3 : Theme.text2)
                                .strikethrough(o.停用).lineLimit(1)
                            Spacer()
                            Button { Task { await store.cmd("op_remove", ["op": o.编号]) } } label: { Image(systemName: "trash") }
                                .buttonStyle(DVButtonStyle(kind: .icon)).foregroundStyle(Theme.text2).help("删掉这道改色（可撤销）")
                        }
                        ForEach(Array((o.换色对象 ?? []).enumerated()), id: \.offset) { j, ob in
                            RecolorTargetRow(op: o, j: j, obj: ob)
                        }
                    }
                    .rowTile(false)
                }
                if refs.isEmpty {
                    Text("先把衣服圈出来：左边颜色块用「手画」笔刷涂衣服、点跟踪；或让 Claude 用 SAM 2 做遮罩素材。跟好了这里就能选。").hint()
                        .fixedSize(horizontal: false, vertical: true)
                } else {
                    HStack(spacing: 6) {
                        Text("衣服遮罩").font(.system(size: 12.5)).foregroundStyle(Theme.text2).fixedSize()
                        Menu(maskRef.isEmpty ? "选一份" : maskRef) {
                            ForEach(refs, id: \.self) { r in Button(r) { maskRef = r } }
                        }.controlSize(.small)
                    }
                    HStack(spacing: 6) {
                        Text("改成").font(.system(size: 12.5)).foregroundStyle(Theme.text2).fixedSize()
                        ColorPicker("", selection: $color, supportsOpacity: false).labelsHidden()
                        Text(rgbText(color)).font(.system(size: 11.5)).monospacedDigit().foregroundStyle(Theme.text3)
                        Spacer()
                    }
                    Text("颜色按衣服整体的中间调选（色盘里的吸管能吸参考图上的颜色）；亮处、暗处、褶皱跟着原片走。").hint()
                        .fixedSize(horizontal: false, vertical: true)
                    Button {
                        let ref = maskRef
                        Task {
                            let r = await store.cmd("op_add", ["kind": "换色", "name": "修改衣服颜色",
                                                               "params": ["对象": [["遮罩": ref, "目标": rgb255(color)]]]])
                            if r != nil { store.status = "加好了「修改衣服颜色」：点工序里的「渲这帧每一步」看这一帧，或出预览整段看" }
                        }
                    } label: { Text("加上修改衣服颜色").frame(maxWidth: .infinity) }
                    .buttonStyle(DVButtonStyle(kind: .primary)).controlSize(.small)
                    .disabled(maskRef.isEmpty || !refs.contains(maskRef))
                }
            }
            .onAppear { if maskRef.isEmpty || !refs.contains(maskRef) { maskRef = refs.first ?? "" } }
            .onChange(of: refs) { _, rs in if !rs.contains(maskRef) { maskRef = rs.first ?? "" } }
        }
    }
}

/// 换色工序里一个对象的颜色：改了停 0.4 秒才写进工程（拖色盘时不连发）
struct RecolorTargetRow: View {
    @Environment(AppStore.self) var store
    let op: OpItem
    let j: Int
    let obj: RecolorObj
    @ViewState var color: Color = .gray
    @ViewState var pending: Task<Void, Never>?
    @ViewState var loaded = false

    var body: some View {
        HStack(spacing: 6) {
            Text(obj.遮罩 ?? "遮罩").font(.system(size: 12)).foregroundStyle(Theme.text3).lineLimit(1).truncationMode(.middle)
            Spacer()
            if obj.目标 != nil {
                ColorPicker("", selection: $color, supportsOpacity: false).labelsHidden()
                Text(rgbText(color)).font(.system(size: 11.5)).monospacedDigit().foregroundStyle(Theme.text3)
            } else {
                Text("按系数（Claude 量的）").font(.system(size: 11.5)).foregroundStyle(Theme.text3)
            }
        }
        .onAppear { sync() }
        .onChange(of: obj) { _, _ in sync() }
        .onChange(of: color) { _, c in
            guard loaded, let t = obj.目标, rgb255(c) != t.map({ $0.rounded() }) else { return }
            pending?.cancel()
            pending = Task {
                try? await Task.sleep(nanoseconds: 400_000_000)
                if Task.isCancelled { return }
                var objs = op.换色对象 ?? []
                guard j < objs.count else { return }
                objs[j].目标 = rgb255(c)
                await store.cmd("op_set", ["op": op.编号, "params": ["对象": objs.map(recolorJSON)]])
            }
        }
    }

    func sync() {
        if let t = obj.目标, t.count == 3 {
            let c = Color(.sRGB, red: t[0] / 255, green: t[1] / 255, blue: t[2] / 255)
            if rgb255(c) != rgb255(color) { color = c }
        }
        loaded = true
    }
}

/// Color → 0–255 sRGB 三个整数（换色工序的「目标」）
func rgb255(_ c: Color) -> [Double] {
    let n = NSColor(c).usingColorSpace(.sRGB) ?? NSColor(srgbRed: 0.5, green: 0.5, blue: 0.5, alpha: 1)
    return [n.redComponent, n.greenComponent, n.blueComponent].map { (max(0, min(1, Double($0))) * 255).rounded() }
}

func rgbText(_ c: Color) -> String { rgb255(c).map { String(Int($0)) }.joined(separator: " / ") }

func recolorJSON(_ o: RecolorObj) -> [String: Any] {
    var m: [String: Any] = [:]
    if let v = o.遮罩 { m["遮罩"] = v }
    if let v = o.目标 { m["目标"] = v }
    if let v = o.系数 { m["系数"] = v }
    if let v = o.扣掉, !v.isEmpty { m["扣掉"] = v }
    return m
}

/// 工序（0.5）：矩形替换之后按顺序做的处理。这里能看、能开关；加和调参数由 Claude 通过 MCP 做
struct OpsBox: View {
    @Environment(AppStore.self) var store
    let ops: [OpItem]
    let assets: [AssetItem]

    var body: some View {
        Card(icon: "list.number", title: "工序") {
            EmptyView()
        } content: {
          VStack(alignment: .leading, spacing: 6) {
            ForEach(Array(ops.enumerated()), id: \.offset) { k, o in
                HStack(spacing: 6) {
                    Toggle("", isOn: Binding(get: { !o.停用 }, set: { v in Task { await store.cmd("op_set", ["op": o.编号, "enabled": v]) } }))
                        .labelsHidden()
                    Text("\(k + 1). \(o.名字)").font(.system(size: 13.5)).foregroundStyle(o.停用 ? Theme.text3 : Theme.text).strikethrough(o.停用)
                    if o.名字 != o.种类 { pill(o.种类, Theme.text2) }
                    Spacer()
                    Text("#\(o.编号)").font(.system(size: 11.5)).monospacedDigit().foregroundStyle(Theme.text3)
                }
                .help(o.备注 ?? o.种类)
            }
            if !assets.isEmpty {
                Text("素材：" + assets.map { $0.label }.joined(separator: "；"))
                    .font(.system(size: 11.5)).foregroundStyle(Theme.text3).lineLimit(3)
            }
            ForEach(store.untrustedOps, id: \.self) { u in
                HStack(spacing: 6) {
                    Image(systemName: "lock.shield").foregroundStyle(Theme.warn)
                    Text("\(u["种类"] ?? "") 未确认信任（\((u["sha256"] ?? "").prefix(8))）").font(.system(size: 11.5)).foregroundStyle(Theme.warn).lineLimit(1)
                    Spacer()
                    if let f = u["文件"] {
                        Button("看代码") { store.revealInFinder(f) }.controlSize(.mini)
                    }
                    Button("信任…") { Task { await store.trustOp(u) } }.controlSize(.mini)
                }
            }
            HStack {
                if store.running("samples") != nil { ProgressView().controlSize(.small) }
                Button("渲这帧每一步") { Task { await store.renderSteps() } }.controlSize(.small)
                    .disabled(!store.problems.isEmpty || store.running("samples") != nil)
                    .help("每道工序之后的画面和证据图")
                Button("样张文件夹") { store.openFolder("样张") }.controlSize(.small)
            }
          }
        }
    }
}

/// 一版成片：文件名、时间；有验收数字（_质检.json）就摘几个关键的
struct VersionRow: View {
    @Environment(AppStore.self) var store
    let v: Version
    var body: some View {
        let path = store.dir.map { $0 + "/" + v.文件 } ?? v.文件
        HStack(alignment: .top, spacing: 8) {
            Text("V\(v.V)").font(.system(size: 12.5, weight: .semibold, design: .monospaced)).foregroundStyle(Theme.text).frame(width: 26, alignment: .leading)
            VStack(alignment: .leading, spacing: 2) {
                Text(v.时间 ?? "").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                if let q = qcSummary(path) { Text(q).font(.system(size: 12)).foregroundStyle(Theme.text3).lineLimit(2) }
            }
            Spacer()
            Button("审片") { Task { await store.runQC(video: v.文件) } }
                .controlSize(.mini).disabled(store.running("qc") != nil)
                .help("对这一版成片运行量化审片（检测跳变、漂移、接缝与越界改动）")
            Button { store.revealInFinder(v.文件) } label: { Image(systemName: "magnifyingglass") }.buttonStyle(DVButtonStyle(kind: .icon)).foregroundStyle(Theme.text2)
                .help("在访达中显示")
        }
        .padding(.vertical, 3)
    }

    func qcSummary(_ video: String) -> String? {
        let f = (video as NSString).deletingPathExtension + "_质检.json"
        guard let d = FileManager.default.contents(atPath: f), let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else { return nil }
        var parts: [String] = []
        if let r1 = j["①背景低频残差"] as? [String: Any] {
            let m = r1.values.compactMap { (($0 as? [String: Any])?["修后"] as? [String: Any])?["95%"] as? [Double] }.flatMap { $0 }.max()
            if let m { parts.append(String(format: "背景残差 95%% ≤ %.2f", m)) }
        }
        if let r2 = (j["②相邻帧变化"] as? [String: Any])?["修后"] as? [String: Any], let a = r2["中位"] as? Double, let b = r2["最大"] as? Double {
            parts.append(String(format: "帧间变化 %.3f / %.3f", a, b))
        }
        if let r4 = j["④人物改动"] as? [String: Any] {
            let n = r4.values.compactMap { ($0 as? [String: Any])?["离边缘内"] as? Int }.reduce(0, +)
            parts.append("人物身上改动 \(n) 像素")
        }
        return parts.isEmpty ? "有验收数字" : parts.joined(separator: " · ")
    }
}

/// 一键求解的结果：怎么对齐的、替换区、接缝、清晰度、调色、警告
struct ReportView: View {
    let a: AutoReport
    let p: Patch

    func row(_ k: String, _ v: String) -> some View {
        HStack(alignment: .top, spacing: 6) {
            Text(k).font(.system(size: 12.5, weight: .semibold)).foregroundStyle(Theme.text).frame(width: 52, alignment: .leading)
            Text(v).font(.system(size: 12.5)).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true)
        }
    }

    func seamColor(_ v: Double) -> Color { v < 2 ? Theme.good : v < 4 ? Theme.warn : Theme.bad }

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            if let src = a.来源导出 {
                Text("来自 导出\(String(format: "%02d", src.编号)) \(src.平台 ?? "")" +
                     (p.范围.map { " · \($0[0])–\($0[1]) 帧" } ?? "")).font(.system(size: 12.5)).help(src.段对应 ?? "")
                if src.段?.contains(where: { $0.时间差分不出 == true }) == true {
                    Text("⚠ 时间差分不出，按 0 帧算：看口型").font(.system(size: 12.5)).foregroundStyle(Theme.warn)
                }
            }
            HStack(spacing: 10) {
                if let v = a.接缝可见度 {
                    Text("接缝 \(String(format: "%.2f", v))").font(.system(size: 12.5, weight: .semibold)).foregroundStyle(seamColor(v))
                        .help("羽化带亮度差（色阶），2 以下看不出")
                }
                if let w = a.最差一段 { Text("最差 \(String(format: "%.1f", w))").font(.system(size: 12.5)).foregroundStyle(seamColor(w / 1.5)) }
            }
            Text("替换区 \(p.替换区.count) 块 · 羽化 \(Int(p.羽化 ?? 0)) px").font(.system(size: 11.5)).foregroundStyle(.secondary).help("核心区来自\(a.核心区来自 ?? "")")
            // 软件替你做了的处理：大白话写清楚（用户 10-21：「软件调色了吗？调整清晰度了吗？没看到」）
            VStack(alignment: .leading, spacing: 3) {
                if let c = a.调色 {
                    let g = a.亮度系数 ?? 1
                    let how = abs(g - 1) < 0.005 ? "亮度一致" : "补丁\(g > 1 ? "暗" : "亮") \(String(format: "%.0f", abs(g - 1) * 100))%"
                    row("调色", c == "无" ? "没调" : "\(how)，" + (c == "增益+偏移" ? "逐帧按 RGB 拉回" : "逐帧平移拉回")
                        + (a.调色说明.map { "（\($0)）" } ?? ""))
                }
                if let sh = a.清晰度, let r = sh.比 {
                    let d = String(format: "%.0f", abs(r - 1) * 100)
                    if let b = sh.模糊, b > 0 {
                        row("清晰度", "补丁清楚 \(d)%，已柔化")
                    } else if let k = sh.锐化, k > 0 {
                        row("清晰度", "补丁糊 \(d)%，已锐化")
                    } else { row("清晰度", "一致，没处理") }
                }
                if p.段.count > 1 {
                    let j = p.衔接
                    row("衔接", j?.方式 == "慢衔接" ? "光流平滑剪辑（形变 \(j?.形状帧 ?? 24) 帧 · 纹理 \(j?.纹理帧 ?? 12) 帧）"
                                                       : "普通叠化（建议上方切为光流平滑剪辑）")
                }
            }
            .padding(6).background(Theme.well, in: RoundedRectangle(cornerRadius: 4))
            if let q = a.顺带换掉别人, q > 0.05 { Text("⚠ 顺带换掉了别的东西 \(String(format: "%.0f", q * 100))%").font(.system(size: 11.5)).foregroundStyle(Theme.warn) }
            ForEach(a.测量警告 ?? [], id: \.self) { Text("⚠ \($0)").font(.system(size: 11.5)).foregroundStyle(Theme.warn) }
        }
    }
}

/// 预览（整段合成好、能播）和人工审核：出预览 → 看预览 → 看过了没问题
struct PreviewReview: View {
    @Environment(AppStore.self) var store
    var body: some View {
        let info = store.preview
        VStack(alignment: .leading, spacing: 6) {
            if let j = store.running("preview") {
                HStack { DVProgress(done: j.done, total: j.total); Text(j.state == "queued" ? "排队中" : "出预览…").font(.system(size: 12.5)) }
            } else {
                HStack(spacing: 6) {
                    Button { Task { await store.renderPreview() } } label: {
                        Text(info?.预览 == nil ? "出预览" : "重出预览").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(DVButtonStyle(kind: info?.fresh == true ? .normal : .primary)).disabled(!store.problems.isEmpty)
                    .help("同成片的合成，快速编码")
                    if info?.预览?.存在 == true {
                        Button { store.layer = .preview; store.seek(0) } label: { Label("看预览", systemImage: "play.fill").frame(maxWidth: .infinity) }
                            .help("从头播（空格）")
                    }
                }
            }
            if let pv = info?.预览, pv.存在 == true {
                Text(info?.fresh == true ? "预览是最新的" : "设置改过，预览旧了")
                    .font(.system(size: 12.5)).foregroundStyle(info?.fresh == true ? Theme.text2 : Theme.warn)
            }
            if info?.reviewed == true {
                Label("已审核", systemImage: "checkmark.circle").font(.system(size: 12.5)).foregroundStyle(Theme.good)
            } else if info?.fresh == true {
                Button { Task { await store.reviewOK() } } label: { Label("看过了，没问题", systemImage: "checkmark").frame(maxWidth: .infinity) }
                    .help("整段播过、没问题再点")
            }
        }
    }
}

/// 样张、出成片
struct RenderBox: View {
    @Environment(AppStore.self) var store
    var body: some View {
      Card(icon: "play.rectangle", title: "预览与出片") {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(store.problems, id: \.self) { Label($0, systemImage: "exclamationmark.triangle").font(.system(size: 12.5)).foregroundStyle(Theme.warn) }
            PreviewReview()
            Rectangle().fill(Theme.stroke).frame(height: 0.5)
            HStack {
                if let j = store.running("samples") {
                    DVProgress(done: j.done, total: j.total); Text("渲样张…").font(.system(size: 12.5))
                } else {
                    Button { Task { await store.renderSamples() } } label: { Text("渲样张").frame(maxWidth: .infinity) }
                        .disabled(!store.problems.isEmpty).help("开头、四分点、结尾和这一帧")
                }
            }
            if let sm = store.samples {
                HStack(spacing: 4) {
                    Text("样张 \(sm.帧.count) 帧").font(.system(size: 12.5))
                    if sm.设置没变 == false {
                        Text("· 旧了").font(.system(size: 12.5)).foregroundStyle(Theme.warn)
                    }
                    Spacer()
                    Button { store.jumpSample(-1) } label: { HStack(spacing: 2) { Text("◀"); KeyBadge(",") } }.controlSize(.mini).help("上一张（,）")
                    Button { store.jumpSample(1) } label: { HStack(spacing: 2) { Text("▶"); KeyBadge(".") } }.controlSize(.mini).help("下一张（.）")
                }
            }
            if let j = store.running("full") {
                HStack { DVProgress(done: j.done, total: j.total); Text("\(j.done)/\(j.total)").font(.system(size: 12.5)).monospacedDigit() }
            } else {
                if store.preview?.reviewed != true && store.problems.isEmpty {       // 只提醒、不拦（用户 10-21 定）
                    Label("预览还没审核", systemImage: "eye.trianglebadge.exclamationmark")
                        .font(.system(size: 12.5)).foregroundStyle(Theme.warn)
                }
                Button { Task { await store.renderFull() } } label: { Text("出成片").frame(maxWidth: .infinity) }
                    .buttonStyle(DVButtonStyle(kind: .primary)).controlSize(.large).disabled(!store.problems.isEmpty)
                    .help("H.265 10 位，存进 成片/，版本号自动加")
            }
            if let out = store.justRendered {
                Label("成片已出：\((out as NSString).lastPathComponent)", systemImage: "checkmark.circle.fill").font(.system(size: 12.5)).foregroundStyle(Theme.good)
            }
            let vs = (store.data?.成片 ?? []).suffix(4).reversed()
            if !vs.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(Array(vs), id: \.V) { v in VersionRow(v: v) }
                }
            }
            if store.justRendered != nil || !(store.data?.成片 ?? []).isEmpty {
                Button { store.openFolder("成片") } label: { Label("打开成片文件夹", systemImage: "folder").frame(maxWidth: .infinity) }
            }
        }
      }
    }
}

// MARK: 审片（直接叫「审片」）

struct ReviewCard: View {
    @Environment(AppStore.self) var store
    var body: some View {
        Card(icon: "checkmark.magnifyingglass", title: "审片") {
            if store.running("qc") == nil {
                Button("开始审片") { Task { await store.runQC() } }.controlSize(.small)
                    .help("对最新成片做量化审片（跳变、漂移、抖动、接缝、越界改动），可疑帧同步标在时间轴上")
            }
        } content: {
            VStack(alignment: .leading, spacing: 8) {
                if let j = store.running("qc") {
                    HStack {
                        DVProgress(done: j.done, total: j.total)
                        Text(j.state == "queued" ? "排队中…" : "审片中…").font(.system(size: 12.5)).monospacedDigit()
                    }
                }
                if let qc = store.latestQC {
                    let runDir = qc["审片"] as? String
                    let sum = qc["摘要"] as? [String: Any] ?? [:]
                    let nSus = (sum["可疑条数"] as? Int) ?? store.latestQCSuspects.count
                    let outMod = (qc["改动图"] as? [String: Any])?["替换区外块数"] as? Int ?? 0
                    HStack(spacing: 8) {
                        pill(nSus == 0 ? "可疑 0 条（通过）" : "可疑 \(nSus) 条", nSus == 0 ? Theme.good : Theme.warn)
                        if outMod > 0 { pill("区外改动 \(outMod) 块", Theme.bad) }
                        else { pill("区外 0 越界", Theme.good) }
                    }
                    if !store.latestQCSuspects.isEmpty {
                        Text("点条目直接跳到对应帧（按 Q 可改替换区）：").hint()
                        ForEach(store.latestQCSuspects.prefix(8)) { s in
                            Button {
                                store.seek(s.峰值帧)
                            } label: {
                                HStack(spacing: 6) {
                                    Text("第 \(s.峰值帧) 帧").font(.caption.monospacedDigit().bold()).foregroundStyle(Theme.warn)
                                    Text(s.说明).font(.system(size: 12.5)).foregroundStyle(Theme.text2).lineLimit(1)
                                    Spacer()
                                    Image(systemName: "arrow.right.circle").font(.system(size: 12.5)).foregroundStyle(Theme.text3)
                                }
                            }
                            .buttonStyle(DVButtonStyle(kind: .normal))
                            .controlSize(.small)
                        }
                    }
                    HStack(spacing: 6) {
                        if let rd = runDir, let d = store.dir {
                            let base = d + "/审片/" + rd
                            if FileManager.default.fileExists(atPath: base + "/接触表.png") {
                                Button("看接触表") { NSWorkspace.shared.open(URL(fileURLWithPath: base + "/接触表.png")) }.controlSize(.small)
                            }
                            if FileManager.default.fileExists(atPath: base + "/接缝热力图.png") {
                                Button("接缝热力图") { NSWorkspace.shared.open(URL(fileURLWithPath: base + "/接缝热力图.png")) }.controlSize(.small)
                            }
                        }
                        Button("审片文件夹") { store.openFolder("审片") }.controlSize(.small)
                    }
                } else if store.running("qc") == nil {
                    Text("出成片后点「开始审片」，自动检测接缝、闪烁、跳变与区外越界改动，并在时间轴标出异常帧。").hint()
                }
            }
        }
    }
}

// MARK: 转深度视频 / 深度模糊

struct UpscaleSection: View {
    @Environment(AppStore.self) var store
    let d: ProjectData
    @ViewState var cutsInput = ""
    @ViewState var manualSplit = false

    var body: some View {
        @Bindable var s = store
        let up = d.upscale
        let route = up.路线 ?? "人头模糊"
        let lvl = up.模糊档 ?? 7
        let autoFace = up.自动找脸 ?? true
        let blurCount = up.模糊笔画?.count ?? 0
        let maskAssets = (d.素材 ?? []).filter { ($0.种类 ?? "遮罩") == "遮罩" && ($0.画面 ?? "原片") == "原片" }
        let startFrame = up.范围?.first ?? 0
        let curRelSec = max(0.0, Double(store.frame - startFrame) / max(1.0, store.fps))
        let outSuffix = route == "人头模糊" ? "深度模糊" : (route == "原片" ? "原片直切" : "深度视频")

        Card(icon: "cube.transparent", title: "转深度 · 深度模糊") {
            Button("重新检查") { Task { await store.refreshUpscalePlan() } }.controlSize(.mini)
        } content: {
            VStack(alignment: .leading, spacing: 9) {
                if let p = store.upscalePlan {
                    HStack(spacing: 6) {
                        Circle().fill(p.深度环境.可用 ? Theme.good : Theme.warn).frame(width: 7, height: 7)
                        Text(p.深度环境.可用 ? "Depth-Anything-V2-Small（Apache-2.0）已就绪" : (p.深度环境.问题 ?? "深度环境未安装"))
                            .font(.system(size: 12.5)).foregroundStyle(p.深度环境.可用 ? Theme.text2 : Theme.warn)
                    }
                    if !p.深度环境.可用 && route != "原片" {
                        Button("一键打开终端安装深度环境") { store.installDepthInTerminal() }
                            .buttonStyle(DVButtonStyle(kind: .primary)).controlSize(.small)
                    }
                }
                VStack(alignment: .leading, spacing: 4) {
                    Text("路线").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                    DVSegmented(selection: Binding(get: { route },
                                                   set: { v in
                                                       if v != "人头模糊" && store.tool == .brush { store.tool = .select }
                                                       Task { await store.setUpscale(["路线": v]); await store.refreshUpscalePlan() }
                                                   }),
                                items: [.init(title: "人头模糊+深度", tag: "人头模糊"),
                                        .init(title: "全帧深度", tag: "全帧深度"),
                                        .init(title: "原片直切", tag: "原片")],
                                help: "人头模糊+深度 → 命名结尾「_深度模糊」；全帧深度 → 命名结尾「_深度视频」")
                }
                if route == "人头模糊" {
                    HStack(spacing: 6) {
                        Text("模糊档").font(.system(size: 12.5)).foregroundStyle(Theme.text2).fixedSize()
                        Slider(value: Binding(get: { lvl },
                                              set: { v in Task { await store.setUpscale(["模糊档": (v * 2).rounded() / 2]); await store.refreshUpscalePlan() } }),
                               in: 0...10, step: 0.5).controlSize(.small)
                        Text(String(format: "%.1g", lvl)).font(.system(size: 12.5)).monospacedDigit().frame(width: 26)
                    }
                    if let p = store.upscalePlan {
                        Text(p.派生.档位说明).font(.system(size: 11.5)).foregroundStyle(Theme.text3)
                    }
                    Toggle("自动识别人头加模糊（Vision）",
                           isOn: Binding(get: { autoFace },
                                         set: { v in Task { await store.setUpscale(["自动找脸": v]); await store.refreshUpscalePlan() } }))
                        .font(.system(size: 12.5))

                    VStack(alignment: .leading, spacing: 6) {
                        HStack(spacing: 6) {
                            Button {
                                store.tool = (store.tool == .brush) ? .select : .brush
                            } label: {
                                Label(store.tool == .brush ? "完成手涂模糊区" : "画笔手涂模糊区",
                                      systemImage: "paintbrush.pointed.fill")
                                    .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(DVButtonStyle(kind: store.tool == .brush ? .primary : .normal))
                            .controlSize(.small)
                            if blurCount > 0 {
                                Button("清空(\(blurCount))") {
                                    store.upscaleBlurMasks.removeAll()
                                    Task { await store.cmd("upscale_stroke_clear", [:]); await store.refreshUpscalePlan() }
                                }.controlSize(.mini).fixedSize()
                            }
                        }
                        if store.tool == .brush {
                            HStack(spacing: 6) {
                                Text("笔刷").font(.system(size: 11.5)).foregroundStyle(Theme.text2).fixedSize()
                                Slider(value: $s.brushSize, in: 8...300).controlSize(.mini)
                                Text("\(Int(store.brushSize))px").font(.system(size: 11.5)).monospacedDigit().frame(width: 38)
                            }
                        }
                        if blurCount > 0 {
                            let trackedFresh = store.upscalePlan?.派生.模糊已跟踪 == true
                            let trackMethod = up.模糊跟踪?.方法 ?? "光流跟踪"
                            if let jt = store.running("upscale_blur_track") {
                                HStack(spacing: 6) {
                                    DVProgress(done: jt.done, total: jt.total)
                                    Text("跟踪选区…").font(.system(size: 12.5)).fixedSize()
                                }
                            } else {
                                HStack(spacing: 6) {
                                    Button {
                                        if store.tool == .brush { store.tool = .select }
                                        Task { await store.runUpscaleBlurTrack() }
                                    } label: {
                                        Label(trackedFresh ? "重新跟踪选区" : "跟踪手涂选区", systemImage: "figure.walk.motion")
                                            .frame(maxWidth: .infinity)
                                    }
                                    .buttonStyle(DVButtonStyle(kind: trackedFresh ? .normal : .primary))
                                    .controlSize(.small)
                                    .help("让手涂的青色模糊选区逐帧跟着画面走（每块手涂区单独跟特征点，形状不变）；哪一帧偏了，跳到那一帧补涂或 ⇧ 擦掉多的，再点一次跟踪")
                                    pill(trackedFresh ? "已跟踪 · \(trackMethod)" : "未跟踪", trackedFresh ? Theme.good : Theme.warn)
                                }
                            }
                        }
                        Text("直接在画面上涂不想转深度的区域（青色显示，⇧ 拖动擦除）。画完点「跟踪手涂选区」即可预览逐帧跟随效果，直接导出也会自动跟踪。")
                            .font(.system(size: 11.5)).foregroundStyle(Theme.text3)
                    }
                    .padding(8).background(Theme.well, in: RoundedRectangle(cornerRadius: 5))

                    if !maskAssets.isEmpty {
                        HStack(spacing: 6) {
                            Text("叠加跟踪遮罩").font(.system(size: 12.5)).foregroundStyle(Theme.text2).fixedSize()
                            Menu(up.人头?.整头 ?? "不叠加") {
                                Button("不叠加") {
                                    Task { await store.setUpscale(["人头": ["来源": "Vision"]]); await store.refreshUpscalePlan() }
                                }
                                ForEach(maskAssets) { a in
                                    let ref = (a.对象?.first).map { "\(a.名字)#\($0)" } ?? a.名字
                                    Button(ref) {
                                        Task { await store.setUpscale(["人头": ["来源": "Vision", "整头": ref]]); await store.refreshUpscalePlan() }
                                    }
                                }
                            }.controlSize(.small)
                        }
                    }
                }

                VStack(alignment: .leading, spacing: 5) {
                    Text("分段方式").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                    DVSegmented(selection: Binding(get: { manualSplit ? "手动" : "整条" },
                                                   set: { v in
                                                       manualSplit = (v == "手动")
                                                       if !manualSplit {
                                                           cutsInput = ""
                                                           Task {
                                                               await store.setUpscale(["单段秒数": 0, "切分点": NSNull()])
                                                               await store.refreshUpscalePlan()
                                                           }
                                                       }
                                                   }),
                                items: [.init(title: "整条", tag: "整条"),
                                        .init(title: "手动分段时间", tag: "手动")],
                                help: "默认整条输出；也可手动输入切分秒数（如 14s 视频填 6 → 第 1 段 6s、第 2 段 8s）")
                    if manualSplit {
                        ManualCutsEditor(
                            cutsText: $cutsInput,
                            currentTimeSec: curRelSec,
                            overlap: nil,
                            hintText: "例：14s 视频填 6 → 第 1 段 6s（0–6s）、第 2 段 8s（6–14s）；多段用逗号隔开"
                        ) {
                            Task { await commitCuts() }
                        }
                    }
                }

                if let p = store.upscalePlan {
                    Text("范围 \(p.派生.入点)–\(p.派生.出点) 帧（可在底部时间轴第 5 轨拖入出点）· 共 \(p.段.count) 段").font(.system(size: 12.5))
                    ForEach(p.段, id: \.段) { sg in
                        Text("\(sg.段).  \(sg.起帧)–\(sg.止帧)  \(String(format: "%.2f", sg.时长))s")
                            .font(.system(size: 12.5)).monospacedDigit().foregroundStyle(Theme.text2)
                    }
                    ForEach(p.警告, id: \.self) { Text("⚠ \($0)").font(.system(size: 12.5)).foregroundStyle(Theme.warn) }
                } else if let e = store.upscaleError {
                    Text(e).font(.system(size: 12.5)).foregroundStyle(Theme.bad)
                }
                if let j = store.runningUpscale {
                    HStack { DVProgress(done: j.done, total: j.total); Text("\(j.done)/\(max(1, j.total))").font(.system(size: 12.5)).monospacedDigit() }
                } else {
                    Button {
                        Task {
                            if manualSplit { await commitCuts() }
                            if store.upscaleError == nil { await store.runUpscale() }
                        }
                    } label: {
                        Text("生成 \(outSuffix) (.mp4)").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(DVButtonStyle(kind: .primary)).controlSize(.large)
                    .disabled(store.upscalePlan == nil || (route != "原片" && store.upscalePlan?.深度环境.可用 == false))
                }
                let recs = (d.提升画质记录 ?? []).reversed()
                if !recs.isEmpty {
                    Divider()
                    HStack {
                        Text("已生成").font(.system(size: 12.5, weight: .semibold))
                        Spacer()
                        Button("打开文件夹") { store.openFolder("提升画质") }.controlSize(.mini).fixedSize()
                            .help("在访达中打开并自动高亮生成的文件")
                    }
                    ForEach(Array(recs.prefix(4))) { r in
                        let fname = (r.文件?.first as NSString?)?.lastPathComponent ?? "#\(r.编号)"
                        HStack {
                            Text(fname).font(.system(size: 11.5)).lineLimit(1).truncationMode(.middle)
                            Spacer()
                            if let g = r.验收图 {
                                Button("验收图") {
                                    let p = (g as NSString).isAbsolutePath ? g : ((store.dir ?? "") + "/" + g)
                                    NSWorkspace.shared.open(URL(fileURLWithPath: p))
                                }.controlSize(.mini).fixedSize()
                            }
                            if let f = r.文件?.first {
                                Button { store.revealInFinder(f) } label: { Image(systemName: "magnifyingglass") }
                                    .buttonStyle(DVButtonStyle(kind: .icon)).fixedSize().help("在访达中高亮显示此文件")
                            }
                        }
                    }
                }
            }
        }
        .onAppear { syncCutsFromData() }
        .onChange(of: store.dir) { _, _ in syncCutsFromData() }
        .onChange(of: up.切分点) { _, _ in syncCutsFromData() }
        .task { await store.refreshUpscalePlan() }
    }

    private func syncCutsFromData() {
        if let cs = d.upscale.切分点, !cs.isEmpty {
            cutsInput = cs.map { String(format: "%g", $0) }.joined(separator: ", ")
            manualSplit = true
        } else {
            cutsInput = ""
            manualSplit = false
        }
    }

    private func commitCuts() async {
        let t = cutsInput.trimmingCharacters(in: .whitespaces)
        let saved = (d.upscale.切分点 ?? []).map { String(format: "%g", $0) }.joined(separator: ", ")
        if t == saved { return }
        await store.setUpscale(["切分点": t.isEmpty ? NSNull() : t, "单段秒数": t.isEmpty ? 0 : NSNull()])
        await store.refreshUpscalePlan()
    }
}

// MARK: 多色抠像（内置免 Fusion 发丝抠像 + Fusion Delta Keyer，支持绿幕 / 蓝幕 / 画面吸管自选任意色）

struct KeyingSection: View {
    @Environment(AppStore.self) var store
    let d: ProjectData
    @ViewState var keyName = "多色抠像"
    @ViewState var engineKind = "内置"
    @ViewState var screenMode = "自动绿幕"
    @ViewState var rText = "0.0"
    @ViewState var gText = "0.75"
    @ViewState var bText = "0.12"
    @ViewState var lowThresh = 0.05
    @ViewState var highThresh = 0.96
    @ViewState var protectPerson = true
    @ViewState var solidShrink = 8
    @ViewState var solidMaskRef = ""
    @ViewState var despill = 0.97
    @ViewState var useRemap = false
    @ViewState var remapLo = "0.4"
    @ViewState var remapHi = "0.8"

    private var currentRGB: [Double] {
        if let p = store.pickedKeyRGB, p.count == 3 { return p }
        return [Double(rText) ?? 0, Double(gText) ?? 0.75, Double(bText) ?? 0.12]
    }

    var body: some View {
        let fusionOK = store.keyingStatus["Fusion可用"] as? Bool == true
        let keyAssets = (d.素材 ?? []).filter { $0.种类 == "抠像" }
        let maskAssets = (d.素材 ?? []).filter { ($0.种类 ?? "遮罩") == "遮罩" }
        VStack(alignment: .leading, spacing: 12) {
            Card(icon: "person.crop.rectangle", title: "多色抠像") {
                Button("重查环境") { Task { await store.refreshKeyingStatus() } }.controlSize(.mini)
            } content: {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 6) {
                        Circle().fill(Theme.good).frame(width: 7, height: 7)
                        Text(fusionOK ? "内置发丝抠像 + Fusion Studio 双引擎就绪" : "内置多色发丝抠像引擎已就绪（免装 Fusion）")
                            .font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                    }
                    if fusionOK {
                        HStack(spacing: 6) {
                            Text("引擎").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                            DVSegmented(selection: $engineKind,
                                        items: [.init(title: "内置引擎（推荐）", tag: "内置"),
                                                .init(title: "Fusion Studio", tag: "Fusion")])
                        }
                    }

                    VStack(alignment: .leading, spacing: 5) {
                        Text("背景幕色").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                        DVSegmented(selection: $screenMode,
                                    items: [.init(title: "自动绿幕", tag: "自动绿幕"),
                                            .init(title: "自动蓝幕", tag: "自动蓝幕"),
                                            .init(title: "吸管自选色", tag: "吸管自选")],
                                    help: "支持绿幕、蓝幕，或点下方吸管在视频画面上点选任意背景颜色")
                            .onChange(of: screenMode) { _, m in
                                if m == "吸管自选" && store.pickedKeyRGB == nil { store.pickingKeyColor = true }
                            }

                        HStack(spacing: 6) {
                            Button {
                                screenMode = "吸管自选"
                                store.pickingKeyColor.toggle()
                                if store.pickingKeyColor { store.status = "请在左侧视频画面的背景颜色处点一下取色…" }
                            } label: {
                                Label(store.pickingKeyColor ? "请点画面背景取色…" : "吸管点选画面颜色",
                                      systemImage: "eyedropper.halffull")
                            }
                            .buttonStyle(DVButtonStyle(kind: store.pickingKeyColor ? .primary : .normal))
                            .controlSize(.small)

                            let c = currentRGB
                            RoundedRectangle(cornerRadius: 4)
                                .fill(Color(.sRGB, red: c[0], green: c[1], blue: c[2]))
                                .frame(width: 24, height: 18)
                                .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(.white.opacity(0.5), lineWidth: 0.8))
                            if let hx = store.pickedKeyHex, screenMode == "吸管自选" {
                                Text(hx).font(.system(size: 12, design: .monospaced)).foregroundStyle(Theme.text2)
                            }
                            Spacer()
                        }

                        if screenMode == "吸管自选" {
                            HStack(spacing: 5) {
                                Text("RGB(0–1)").font(.system(size: 11.5)).foregroundStyle(Theme.text3)
                                TextField("R", text: $rText).frame(width: 46).controlSize(.mini).onSubmit { syncManualRGB() }
                                TextField("G", text: $gText).frame(width: 46).controlSize(.mini).onSubmit { syncManualRGB() }
                                TextField("B", text: $bText).frame(width: 46).controlSize(.mini).onSubmit { syncManualRGB() }
                            }
                            .onChange(of: store.pickedKeyRGB) { _, v in
                                if let v, v.count == 3 {
                                    rText = String(format: "%.3f", v[0])
                                    gText = String(format: "%.3f", v[1])
                                    bText = String(format: "%.3f", v[2])
                                }
                            }
                        }
                    }

                    HStack(spacing: 6) {
                        Text("背景干净度").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                        Slider(value: $lowThresh, in: 0.0...0.35, step: 0.01).controlSize(.small)
                        Text(String(format: "%.2f", lowThresh)).font(.system(size: 12.5)).monospacedDigit().frame(width: 34)
                    }
                    .help("调高可彻底清干净背景噪点残影（默认 0.05）")

                    HStack(spacing: 6) {
                        Text("前景实心度").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                        Slider(value: $highThresh, in: 0.70...1.0, step: 0.01).controlSize(.small)
                        Text(String(format: "%.2f", highThresh)).font(.system(size: 12.5)).monospacedDigit().frame(width: 34)
                    }
                    .help("调低可让主体边缘更厚实，调高保留更多发丝半透明细节（默认 0.96）")

                    if engineKind == "内置" {
                        Toggle("自动保护人物内部（防蓝/绿衣服被同色抠穿）", isOn: $protectPerson)
                            .font(.system(size: 12.5))
                    }

                    if !maskAssets.isEmpty {
                        HStack(spacing: 6) {
                            Text("实心核心遮罩").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                            Menu(solidMaskRef.isEmpty ? "自动" : solidMaskRef) {
                                Button("自动") { solidMaskRef = "" }
                                ForEach(maskAssets) { a in
                                    let ref = (a.对象?.first).map { "\(a.名字)#\($0)" } ?? a.名字
                                    Button(ref) { solidMaskRef = ref }
                                }
                            }.controlSize(.small)
                        }
                    }

                    // 单帧实时棋盘格预览（免等整条渲染，0.1 秒看抠像与去绿/去蓝边效果）
                    HStack {
                        Button {
                            syncManualRGB()
                            Task {
                                await store.refreshKeyPreview(screenMode: screenMode, rgb: currentRGB,
                                                              low: lowThresh, high: highThresh, despill: despill)
                            }
                        } label: {
                            Label(store.keyPreviewBusy ? "生成预览中…" : "预览当前帧抠像效果", systemImage: "eye")
                                .frame(maxWidth: .infinity)
                        }
                        .controlSize(.small)
                        .disabled(store.keyPreviewBusy)
                    }
                    if let prevIm = store.keyPreviewImage {
                        Image(nsImage: prevIm)
                            .resizable()
                            .aspectRatio(contentMode: .fit)
                            .frame(maxHeight: 165)
                            .clipShape(RoundedRectangle(cornerRadius: 6))
                            .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(Theme.stroke, lineWidth: 0.8))
                    }

                    HStack(spacing: 6) {
                        Text("素材名").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                        TextField("多色抠像", text: $keyName).controlSize(.small)
                    }

                    if let j = store.running("asset") {
                        HStack { DVProgress(done: j.done, total: j.total); Text("逐帧抠像中 \(j.done)/\(max(1, j.total))…").font(.system(size: 12.5)).monospacedDigit() }
                    } else {
                        Button {
                            syncManualRGB()
                            Task {
                                await store.runKeyBuild(name: keyName.isEmpty ? "多色抠像" : keyName,
                                                        engineKind: fusionOK ? engineKind : "内置",
                                                        screenMode: screenMode,
                                                        rgb: screenMode == "吸管自选" ? currentRGB : nil,
                                                        low: lowThresh, high: highThresh,
                                                        protectPerson: protectPerson,
                                                        shrink: solidShrink,
                                                        solidMask: solidMaskRef.isEmpty ? nil : solidMaskRef)
                            }
                        } label: {
                            Text("第 1 步：开始整条抠像").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(DVButtonStyle(kind: .primary)).controlSize(.large)
                    }
                }
            }

            Card(icon: "sparkles.tv", title: "第 2 步：导出透明视频（ProRes 4444）") {
                EmptyView()
            } content: {
                VStack(alignment: .leading, spacing: 8) {
                    if keyAssets.isEmpty {
                        Text("完成上方「第 1 步：开始整条抠像」后，在此一键导出带 12 位透明通道的 ProRes 4444 (.mov)。").hint()
                    } else {
                        let chosen = keyAssets.last!.名字
                        Text("已就绪抠像通道：\(chosen)").font(.system(size: 12.5)).foregroundStyle(Theme.good)
                        HStack(spacing: 6) {
                            Text("边缘仿色去溢色").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                            Slider(value: $despill, in: 0.85...0.99, step: 0.01).controlSize(.small)
                            Text(String(format: "%.2f", despill)).font(.system(size: 12.5)).monospacedDigit().frame(width: 34)
                        }
                        .help("将半透明发丝边缘的绿边/蓝边自动替换为内部不透明像素外推色")
                        Toggle("收紧半透明宽边（如 0.4–0.8，专治压缩视频虚边）", isOn: $useRemap).font(.system(size: 12.5))
                        if useRemap {
                            HStack(spacing: 6) {
                                Text("范围").font(.system(size: 11.5)).foregroundStyle(Theme.text2)
                                TextField("0.4", text: $remapLo).frame(width: 48).controlSize(.mini)
                                Text("–").font(.system(size: 12.5))
                                TextField("0.8", text: $remapHi).frame(width: 48).controlSize(.mini)
                            }
                        }
                        if let jf = store.running("full") {
                            HStack { DVProgress(done: jf.done, total: jf.total); Text("导出 ProRes 4444 \(jf.done)/\(max(1, jf.total))").font(.system(size: 12.5)).monospacedDigit() }
                        } else {
                            Button {
                                let rm = useRemap ? [Double(remapLo) ?? 0.4, Double(remapHi) ?? 0.8] : nil
                                Task { await store.renderTransparentKey(keyAsset: chosen, despill: despill, remap: rm) }
                            } label: {
                                Text("导出透明 ProRes 4444 (.mov)").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(DVButtonStyle(kind: .primary)).controlSize(.large)
                        }
                        if !(d.成片 ?? []).isEmpty {
                            Button { store.openFolder("成片") } label: { Label("打开成片文件夹（高亮文件）", systemImage: "folder").frame(maxWidth: .infinity) }
                        }
                    }
                }
            }
        }
        .task { await store.refreshKeyingStatus() }
    }

    private func syncManualRGB() {
        if screenMode == "吸管自选",
           let r = Double(rText), let g = Double(gText), let b = Double(bText) {
            store.pickedKeyRGB = [min(max(r, 0), 1), min(max(g, 0), 1), min(max(b, 0), 1)]
        }
    }
}
