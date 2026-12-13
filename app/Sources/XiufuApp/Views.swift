// 主窗口：左 镜头（最近的工程）、中 播放器 + 工具条、下 时间轴、右 导出框 / 颜色块 / 导出 / 进度。
import SwiftUI
import UniformTypeIdentifiers

typealias ViewState<V> = SwiftUI.State<V>     // 新 SDK 里 @State 是宏，命令行工具没有它的插件：用属性包装器本身

struct ContentView: View {
    @Environment(AppStore.self) var store

    var body: some View {
        HSplitView {
            if !store.fullscreen { Sidebar().frame(minWidth: 170, idealWidth: 210, maxWidth: 300).background(Theme.base) }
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
                            if store.tool == .region { RegionHint().padding(10) }
                            if store.fullscreen { FullscreenTimeline() }
                        }
                    }
                }
                .frame(minHeight: 300)
                if !store.fullscreen { TimelineView().frame(minHeight: 158, idealHeight: 166, maxHeight: 240) }
            }
            .frame(minWidth: 500)
            if !store.fullscreen { Inspector().frame(minWidth: 300, idealWidth: 340, maxWidth: 460).background(Theme.panel) }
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
        .sheet(isPresented: Binding(get: { store.shotPrompt != nil }, set: { if !$0 { store.shotPrompt = nil } })) { ShotPrompt() }
        .sheet(isPresented: Binding(get: { store.showConnect }, set: { store.showConnect = $0 })) { ConnectSheet().environment(store) }
        .sheet(isPresented: Binding(get: { store.ffmpegStatus != nil }, set: { if !$0 { store.ffmpegStatus = nil } })) { FFmpegSheet().environment(store) }
        .onChange(of: store.layer) { o, n in Task { await store.layerChanged(from: o, to: n) } }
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
            Text((store.shotPrompt ?? "") as String).font(.caption).foregroundStyle(.secondary).lineLimit(2)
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
            HStack(spacing: 10) {
                Text("镜头").font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                Spacer()
                Button { openPanel(dirs: false) } label: { Image(systemName: "plus") }.buttonStyle(DVButtonStyle(kind: .icon)).help("新建：选原片")
                Button { openPanel(dirs: true) } label: { Image(systemName: "folder") }.buttonStyle(DVButtonStyle(kind: .icon)).help("打开已有工程文件夹")
            }
            .foregroundStyle(Theme.text2)
            .padding(.horizontal, 12).padding(.vertical, 10)
            List(store.recent, id: \.self) { d in
                let name = ((d as NSString).deletingLastPathComponent as NSString).lastPathComponent
                HStack(spacing: 8) {
                    RoundedRectangle(cornerRadius: 1.5).fill(d == store.dir ? Theme.accent : .clear).frame(width: 3, height: 26)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(name).font(.system(size: 12.5, weight: d == store.dir ? .semibold : .regular)).foregroundStyle(Theme.text).lineLimit(1)
                        Text((d as NSString).lastPathComponent).font(.system(size: 10.5)).foregroundStyle(Theme.text3).lineLimit(1)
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
                    Text("正在跑").font(.system(size: 11, weight: .semibold)).foregroundStyle(Theme.text2)
                    ForEach(store.activeJobs, id: \.id) { j in
                        VStack(alignment: .leading, spacing: 3) {
                            HStack {
                                Text(store.jobName(j.type)).font(.system(size: 11.5)).foregroundStyle(Theme.text)
                                Spacer()
                                Text(j.state == "queued" ? "排队" : j.total > 0 ? "\(Int(Double(j.done) / Double(j.total) * 100))%" : "")
                                    .font(.system(size: 10.5)).monospacedDigit().foregroundStyle(Theme.text3)
                            }
                            if let d = j.dir { Text(((d as NSString).deletingLastPathComponent as NSString).lastPathComponent).font(.system(size: 10)).foregroundStyle(Theme.text3).lineLimit(1) }
                            DVProgress(done: j.done, total: j.total).controlSize(.small)
                        }
                    }
                }.padding(.horizontal, 12).padding(.vertical, 8)
            }
            Rectangle().fill(Theme.hairline).frame(height: 1)
            HStack(spacing: 6) {
                Circle().fill(store.engineReady ? Theme.good : Theme.warn).frame(width: 6, height: 6)
                Text(store.engineStatus).font(.system(size: 10.5)).foregroundStyle(Theme.text3).lineLimit(2)
            }.padding(.horizontal, 12).padding(.vertical, 8)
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
    var body: some View {
        @Bindable var s = store
        HStack(spacing: 6) {
            DVSegmented(selection: $s.tool, items: [.init(title: "选择", icon: "cursorarrow", tag: .select),
                                                    .init(title: "导出框", icon: "rectangle.dashed", tag: .box),
                                                    .init(title: "颜色块", icon: "square.fill", tag: .block),
                                                    .init(title: "笔刷", icon: "paintbrush.pointed.fill", tag: .brush),
                                                    .init(title: "改替换区", icon: "lasso", tag: .region)],
                        help: "选择 V · 导出框 B · 颜色块 C · 笔刷 P · 改替换区 R").frame(width: 400)
            if store.brushing {
                Slider(value: $s.brushSize, in: 2...400).controlSize(.small).frame(width: 110)
                    .help("笔刷直径（原片像素）· ⌘ 滚轮调 · ⇧ 拖 = 擦")
                Text("\(Int(store.brushSize)) px").font(.caption).monospacedDigit().frame(width: 44, alignment: .leading)
            }
            if store.tool == .box {
                DVSegmented(selection: $s.newOrient, items: [.init(title: "竖 9:16", tag: "竖"), .init(title: "横 16:9", tag: "横")]).frame(width: 130)
            }
            Spacer()
            Group {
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
            VStack(alignment: .trailing, spacing: 1) {
                Text(store.timecode(store.frame)).font(.system(size: 14, weight: .medium, design: .monospaced)).foregroundStyle(Theme.text)
                Text("第 \(store.frame) 帧 / \(store.N)").font(.system(size: 10.5)).foregroundStyle(Theme.text3).monospacedDigit()
            }.frame(width: 100, alignment: .trailing)
            Spacer(minLength: 4)
            if store.data != nil && !store.mediaChecking {
                if store.showsSample {
                    sourceBadge(store.layer.rawValue, Theme.text, "样张（全分辨率），播放时回到原片")
                } else if (store.layer == .sample || store.layer == .diff) && !store.playing {
                    sourceBadge("这帧无样张", Theme.text3, "黄色小三角是有样张的帧，按 , . 跳")
                } else if store.wantsInstant {
                    sourceBadge(store.showRaw ? "处理前" : "这一帧", Theme.text,
                                "停着时按现在的设置实时合成" + (store.data?.工序?.isEmpty == false ? "（不含工序）" : ""))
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
            }.controlSize(.small).frame(width: 62)
            Button { Task { await store.undo() } } label: { Image(systemName: "arrow.uturn.backward") }.buttonStyle(DVButtonStyle(kind: .icon))
                .disabled((store.data?.撤销?.可撤销.isEmpty ?? true)).help("撤销（⌘Z）")
            Button { Task { await store.redo() } } label: { Image(systemName: "arrow.uturn.forward") }.buttonStyle(DVButtonStyle(kind: .icon))
                .disabled((store.data?.撤销?.可重做.isEmpty ?? true)).help("重做（⇧⌘Z）")
        }
        .padding(.horizontal, 12).padding(.vertical, 8)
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
                        Toggle(isOn: Binding(get: { store.showMask }, set: { v in store.showMask = v; if v { store.prefetchOutlines() } })) { Text("遮罩 M") }
                            .toggleStyle(DVToggleButtonStyle()).fixedSize()
                            .help("实线 = 替换区边，虚线 = 羽化外沿")
                    } else {
                        Toggle(isOn: $s.showRegion) { Text("替换区") }.toggleStyle(DVToggleButtonStyle()).fixedSize()
                            .help("替换区（紫）、羽化带（虚线）、颜色块范围（青）")
                    }
                }
                Button { store.toggleFullscreen() } label: { Image(systemName: store.fullscreen ? "arrow.down.right.and.arrow.up.left" : "arrow.up.left.and.arrow.down.right") }
                    .controlSize(.small).help(store.fullscreen ? "退出全屏（F / Esc）" : "全屏（F）")
                if store.patch.map({ !$0.替换区.isEmpty }) == true {
                    Button { store.reportProblem() } label: { Label("这里有问题", systemImage: "exclamationmark.bubble") }.controlSize(.small)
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
                            .overlay(RoundedRectangle(cornerRadius: 2).stroke(.white.opacity(0.6)))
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
                    ctx.draw(Text("\(s)s").font(.system(size: 9)).foregroundStyle(Theme.text3), at: CGPoint(x: px + 2, y: 14), anchor: .leading)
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
                            ctx.draw(Text("\(p.平台) \(sg.段)  \(String(format: "%.2f", sg.时长))s").font(.system(size: 9)).foregroundStyle(.white),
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
                        ctx.fill(d, with: .color(k == store.frame ? .yellow : .white))
                    }
                    if c.isHand {
                        ctx.draw(Text("手画 \(c.编号)" + (c.tracked ? "" : " · 未跟踪")).font(.system(size: 10)).foregroundStyle(.secondary),
                                 at: CGPoint(x: 16, y: y - 10), anchor: .leading)
                    } else if !c.isKeyed { ctx.draw(Text("整段固定").font(.system(size: 10)).foregroundStyle(.secondary), at: CGPoint(x: 16, y: y), anchor: .leading) }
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
                            ctx.draw(Text("\(liveShift > 0 ? "+" : "")\(liveShift) 帧").font(.system(size: 10).bold()).foregroundStyle(.white),
                                     at: CGPoint(x: x(Double(ra), w) + 4, y: y0 - 6), anchor: .leading)
                        }
                    }
                    for (k, st) in starts.enumerated() {
                        guard let a = st else { continue }
                        let b = k + 1 < starts.count ? Double(starts[k + 1] ?? Int(end)) : end
                        let r = CGRect(x: x(Double(a), w), y: y0 + (k % 2 == 0 ? 0 : 7), width: max(2, x(b, w) - x(Double(a), w)), height: 7)
                        ctx.fill(Path(r), with: .color((k % 2 == 0 ? Color.purple : Color.pink).opacity(0.7)))
                        ctx.draw(Text("\(p.名字) \(k + 1)").font(.system(size: 8)).foregroundStyle(.white), at: CGPoint(x: r.minX + 3, y: r.midY), anchor: .leading)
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
                    ctx.draw(Text(lab).font(.system(size: 9)).foregroundStyle(.white), at: CGPoint(x: x(Double(ua), w) + 5, y: r5.midY), anchor: .leading)
                }
                for n in store.samples?.帧 ?? [] {
                    let px = x(Double(n), w), y = lane(3).maxY
                    let t = Path { p in p.move(to: CGPoint(x: px, y: y - 7)); p.addLine(to: CGPoint(x: px + 5, y: y + 1)); p.addLine(to: CGPoint(x: px - 5, y: y + 1)); p.closeSubpath() }
                    ctx.fill(t, with: .color(n == store.frame ? .orange : .yellow))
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
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if let d = store.data {
                    ShotSection(d: d)
                    AudioCard(d: d)
                    BoxSection(d: d)
                    if let b = store.box { BlockSection(b: b) }
                    ExportSection(d: d)
                    PatchSection(d: d)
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
                        Text(store.status).font(.caption).foregroundStyle(Theme.text2).textSelection(.enabled)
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
                Text((d.原片.文件 as NSString).lastPathComponent).font(.system(size: 12)).foregroundStyle(Theme.text).lineLimit(1).truncationMode(.middle)
                    .help(d.原片.文件)
                HStack(spacing: 10) {
                    Label("\(d.原片.宽)×\(d.原片.高)", systemImage: "aspectratio")
                    Label(String(format: "%.3g fps", store.fps), systemImage: "speedometer")
                    Label("\(d.原片.帧数) 帧", systemImage: "square.stack.3d.down.right")
                }.font(.system(size: 11)).foregroundStyle(Theme.text2).labelStyle(.titleAndIcon)
                if let tc = d.原片.时间码 { Text("TC \(tc)").hint() }
                if let j = store.running("pack") {
                    HStack { DVProgress(done: j.done, total: j.total); Text("打包…").font(.caption).foregroundStyle(Theme.text2) }
                }
                if store.relocated > 0 { Label("搬家找回 \(store.relocated) 个文件", systemImage: "arrow.triangle.branch").font(.caption).foregroundStyle(Theme.text2) }
                ForEach(store.missing, id: \.self) { Label("找不到 \($0)", systemImage: "exclamationmark.triangle").font(.caption).foregroundStyle(Theme.bad).lineLimit(2) }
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
                        Text(d.音频.map { ($0 as NSString).lastPathComponent } ?? "原片音轨").font(.system(size: 12)).foregroundStyle(Theme.text)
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
                        Text("起点").font(.caption).foregroundStyle(Theme.text2)
                        TextField("0", text: $audioStart).frame(width: 64).controlSize(.small).multilineTextAlignment(.trailing)
                            .onSubmit { Task { await store.cmd("audio_set", ["file": d.音频!, "start": Double(audioStart) ?? 0]) } }
                        Text("秒").font(.caption).foregroundStyle(Theme.text2)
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
    var body: some View {
        Card(icon: "rectangle.dashed", title: "导出框") {
            Button { store.tool = .box } label: { Label("画导出框", systemImage: "plus") }.controlSize(.small)
        } content: {
          VStack(alignment: .leading, spacing: 6) {
            if d.导出框.isEmpty { Text("按 B 在画面上拖出").hint() }
            ForEach(d.导出框) { b in
                let sel = b.编号 == store.selBox
                VStack(alignment: .leading, spacing: 3) {
                    HStack {
                        Text(b.名字).bold()
                        Text(b.方向 == "竖" ? "竖 9:16" : "横 16:9").font(.caption)
                        Spacer()
                        Text("×\(String(format: "%.2f", b.zoom))").font(.caption).monospacedDigit()
                    }
                    Text("x \(b.框[0])  y \(b.框[1])  \(b.框[2])×\(b.框[3])").font(.caption).foregroundStyle(Theme.text2).monospacedDigit()
                    if sel {
                        HStack(spacing: 6) {
                            Text("\(b.入点.map(String.init) ?? "开头") – \(b.出点.map(String.init) ?? "结尾")").font(.caption).monospacedDigit()
                            Spacer()
                            Button("入点") { Task { await store.setInOut(isIn: true) } }.controlSize(.mini).help("I")
                            Button("出点") { Task { await store.setInOut(isIn: false) } }.controlSize(.mini).help("O")
                            if b.入点 != nil || b.出点 != nil {
                                Button("整条") { Task { await store.cmd("box_set", ["box": b.编号, "in_frame": NSNull(), "out_frame": NSNull()]) } }.controlSize(.mini)
                            }
                        }
                        HStack {
                            Button(b.方向 == "竖" ? "换横版" : "换竖版") {
                                Task { await store.cmd("box_set", ["box": b.编号, "orient": b.方向 == "竖" ? "横" : "竖"]) }
                            }.controlSize(.small)
                            Spacer()
                            Button(role: .destructive) { Task { store.selBlock = nil; await store.deleteSelected() } } label: { Text("删除") }.controlSize(.small)
                        }
                    }
                }
                .rowTile(sel)
                .onTapGesture { store.selBox = b.编号; store.selBlock = nil; Task { await store.refreshPlan() } }
            }
          }
        }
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
            HStack(spacing: 4) {
                Button { store.tool = .block } label: { Label("矩形", systemImage: "plus") }.controlSize(.small).help("C")
                Button { store.selBlock = nil; store.tool = .brush } label: { Label("手画", systemImage: "paintbrush.pointed") }.controlSize(.small)
                    .help("P：画任意形状，可跟踪")
            }
        } content: {
          VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Text("颜色").font(.caption).foregroundStyle(Theme.text2)
                ColorChooser()
            }
            if b.颜色块.isEmpty { Text("C 拖矩形，P 画任意形状").hint() }
            if compact {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 44), spacing: 4)], spacing: 4) {
                    ForEach(b.颜色块) { c in chip(c) }
                }
                if let c = b.颜色块.first(where: { $0.编号 == store.selBlock }) { row(c) }
            } else {
                ForEach(b.颜色块) { c in row(c) }
            }
            HStack {
                Text("显示").font(.caption).foregroundStyle(Theme.text2)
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
            Text("\(c.编号)").font(.system(size: 11, weight: sel ? .semibold : .regular)).monospacedDigit().foregroundStyle(Theme.text)
        }
        .frame(maxWidth: .infinity, minHeight: 24)
        .background(sel ? Theme.selected : Theme.well.opacity(0.6), in: RoundedRectangle(cornerRadius: 4, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 4, style: .continuous).strokeBorder(sel ? Theme.selectedEdge : .clear, lineWidth: 1))
        .overlay(alignment: .topTrailing) { if warn { Circle().fill(Theme.warn).frame(width: 5, height: 5).padding(3) } }
        .contentShape(Rectangle())
        .onTapGesture { store.selBlock = sel ? nil : c.编号 }
        .help("颜色块 \(c.编号) \(c.颜色)" + (c.手画 != nil ? (warn ? " · 手画，要跟踪" : " · 手画") : c.遮罩 != nil ? " · 按遮罩涂" : c.isKeyed ? " · \(c.timed.count) 个关键帧" : ""))
    }

    @ViewBuilder func row(_ c: Block) -> some View {
        let sel = c.编号 == store.selBlock
        let (r, g, bl) = Geometry.colors[c.颜色] ?? (1, 0, 0)
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                RoundedRectangle(cornerRadius: 2).fill(Color(red: r, green: g, blue: bl)).frame(width: 14, height: 14)
                    .overlay(RoundedRectangle(cornerRadius: 2).stroke(.white.opacity(0.6)))
                Text("颜色块 \(c.编号)  \(c.颜色)").foregroundStyle(Theme.text)
                Spacer()
                if let h = c.手画 {
                    if h.旧了 == true { pill("改过没重跟", Theme.warn) }
                    else { pill(c.tracked ? "手画·已跟踪" : "手画·没跟踪", c.tracked ? Theme.good : Theme.text2) }
                }
                else if let m = c.遮罩 { pill("按遮罩涂", Theme.text).help(m.引用.joined(separator: "、")) }
                else { Text(c.isKeyed ? "\(c.timed.count) 个关键帧" : "整段固定").font(.caption).foregroundStyle(Theme.text2) }
            }
            if sel, let h = c.手画 {
                HandBlockDetail(c: c, h: h)
            } else if sel, let m = c.遮罩 {
                Text("外扩 \(m.外扩 ?? 4) px · 框 = 全段范围").hint()
                Button(role: .destructive) { Task { await store.deleteSelected() } } label: { Text("删除") }.controlSize(.small)
            } else if sel {
                let rr = c.rect(at: store.frame)
                Text("第 \(store.frame) 帧：x \(Int(rr.minX)) y \(Int(rr.minY))  \(Int(rr.width))×\(Int(rr.height))").font(.caption).monospacedDigit()
                if let j = store.runningTrack {
                    HStack { ProgressView().controlSize(.small); Text(j.state == "queued" ? "排队中" : "跟踪中…").font(.caption) }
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
                        .font(.caption).foregroundStyle(t.可疑.isEmpty ? Theme.text2 : Theme.warn)
                }
                HStack(spacing: 6) {
                    Button("◀◆") { store.jumpKey(-1) }.controlSize(.mini).help("上一个关键帧（[）")
                    if c.hasKey(at: store.frame) {
                        Button("删关键帧") { Task { await store.removeKeyHere() } }.controlSize(.mini)
                    } else {
                        Button("打关键帧") { Task { await store.keyframeHere() } }.controlSize(.mini).help("⇧K；也可直接拖颜色块")
                    }
                    Button("◆▶") { store.jumpKey(1) }.controlSize(.mini).help("下一个关键帧（]）")
                    Spacer()
                    if c.isKeyed { Button("整段固定") { Task { await store.fixBlock() } }.controlSize(.mini).help("去掉关键帧和跟踪，固定在这一帧的位置") }
                }
                Button(role: .destructive) { Task { await store.deleteSelected() } } label: { Text("删除") }.controlSize(.small)
            }
        }
        .rowTile(sel)
        .onTapGesture { store.selBlock = c.编号 }
    }
}

/// 选中的手画遮罩：提示帧、跟踪、修正、涂法
struct HandBlockDetail: View {
    @Environment(AppStore.self) var store
    let c: Block
    let h: Hand
    var body: some View {
        let ks = h.keys
        VStack(alignment: .leading, spacing: 5) {
            Text("提示帧 " + ks.map(String.init).joined(separator: "、")).font(.caption).foregroundStyle(Theme.text2).lineLimit(2)
            HStack(spacing: 6) {
                Text("模型").font(.caption).foregroundStyle(Theme.text2)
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
                    Text(j.state == "queued" ? "排队中" : j.total > 0 ? "\(Int(Double(j.done) / Double(j.total) * 100))%" : "跟踪中…").font(.caption).monospacedDigit()
                }
            } else {
                Button { Task { await store.handTrack() } } label: {
                    Label(c.tracked ? "重新跟踪" : "跟踪", systemImage: "figure.walk.motion")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(DVButtonStyle(kind: .primary))
                .help("从画过的帧往前后跟着人走。跟偏了：在那帧补画或 ⇧ 擦，再跟踪")
            }
            if let t = h.跟踪 {
                let sus = t.可疑 ?? []
                let how = [t.模型.map { "\($0)模型" }, t.用时.map { String(format: "%.0f 秒", $0) }].compactMap { $0 }.joined(separator: "，")
                Text("已跟踪" + (how.isEmpty ? "" : " · \(how)") + (sus.isEmpty ? "" : " · \(sus.count) 段可疑"))
                    .font(.caption).foregroundStyle(sus.isEmpty ? Theme.text2 : Theme.warn)
            } else {
                Text("未跟踪：每帧涂同一形状").font(.caption).foregroundStyle(Theme.warn)
            }
            HStack(spacing: 6) {
                Button("◀◆") { store.jumpKey(-1) }.controlSize(.mini).help("上一个画过的帧（[）")
                Button("◆▶") { store.jumpKey(1) }.controlSize(.mini).help("下一个画过的帧（]）")
                if h.提示帧["\(store.frame)"] != nil && ks.count > 1 {
                    Button("清掉这帧") { Task { await store.clearStrokesHere() } }.controlSize(.mini).help("这一帧不再当提示帧")
                }
                Spacer()
                Button { store.tool = .brush } label: { Label("笔刷", systemImage: "paintbrush.pointed") }.controlSize(.mini)
            }
            HStack(spacing: 6) {
                Text("外扩").font(.caption).foregroundStyle(Theme.text2)
                Stepper(value: Binding(get: { c.遮罩?.外扩 ?? 4 }, set: { v in Task { await store.setMaskSpec(["外扩": v]) } }), in: 0...16) {
                    Text("\(c.遮罩?.外扩 ?? 4) 像素").font(.caption).monospacedDigit()
                }.controlSize(.mini).help("往外多涂几像素，盖住边上的原色")
                Toggle("补洞", isOn: Binding(get: { c.遮罩?.补洞 ?? true }, set: { v in Task { await store.setMaskSpec(["补洞": v]) } }))
                    .controlSize(.mini).help("形状里的小洞（扣子、缝）一起涂")
            }
            Button(role: .destructive) { Task { await store.deleteSelected() } } label: { Text("删除") }.controlSize(.small)
        }
    }
}

struct ExportSection: View {
    @Environment(AppStore.self) var store
    let d: ProjectData
    var body: some View {
        @Bindable var s = store
        Card(icon: "square.and.arrow.up", title: "导出生成素材") {
          VStack(alignment: .leading, spacing: 8) {
            DVSegmented(selection: $s.platform, items: [.init(title: "H3", tag: "H3"), .init(title: "Flow", tag: "Flow"), .init(title: "SD2.5", tag: "Seedance2.5")],
                        help: "H3 一段整条；Flow 每段 ≤10 秒、重叠 2 秒；Seedance 2.5 单条 ≤30 秒（超长重叠 2 秒），平台时长取整秒")
                .onChange(of: store.platform) { _, _ in Task { await store.refreshPlan() } }
            if let b = store.box {
                if let p = store.plan {
                    Text("\(b.方向 == "竖" ? "1080×1920" : "1920×1080") · ×\(String(format: "%.2f", p.放大倍数)) · \(p.段.count) 段").font(.caption)
                    ForEach(p.段, id: \.段) { sg in
                        Text("\(sg.段).  \(sg.起帧)–\(sg.止帧)  \(String(format: "%.2f", sg.时长))s" + (store.platform == "Seedance2.5" ? "  → 平台填 \(Int(sg.平台时长 ?? 0)) 秒" : ""))
                            .font(.caption).monospacedDigit().foregroundStyle(Theme.text2)
                    }
                    ForEach(p.警告, id: \.self) { Text("⚠ \($0)").font(.caption).foregroundStyle(Theme.warn) }
                } else if let e = store.planError {
                    Text(e).font(.caption).foregroundStyle(Theme.bad)
                }
                HStack {
                    Text("码率").font(.caption)
                    TextField("80M", text: $s.bitrate).frame(width: 60).controlSize(.small).help("H.265 10 位 · AAC 320k")
                    Spacer()
                }
                if let j = store.runningExport {
                    HStack {
                        DVProgress(done: j.done, total: j.total)
                        Text("\(j.done)/\(j.total)").font(.caption).monospacedDigit()
                    }
                } else {
                    Button { Task { await store.export() } } label: { Text("导出 \(store.platform)").frame(maxWidth: .infinity) }
                        .buttonStyle(DVButtonStyle(kind: .primary)).controlSize(.large).disabled(store.plan == nil)
                    if let files = store.justExported {
                        VStack(alignment: .leading, spacing: 6) {
                            Label("导出完成", systemImage: "checkmark.circle.fill").foregroundStyle(Theme.good)
                            ForEach(files, id: \.self) { Text($0).font(.caption2).lineLimit(1).truncationMode(.middle) }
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
                    Text("已导出").font(.subheadline.bold())
                    Spacer()
                    if store.justExported == nil {         // 刚导出完上面已有大按钮：不重复
                        Button { store.openExportFolder() } label: { Label("打开导出文件夹", systemImage: "folder") }.controlSize(.small)
                    }
                }.padding(.top, 4)
                ForEach(d.导出档案.reversed()) { r in
                    VStack(alignment: .leading, spacing: 2) {
                        Text("导出\(String(format: "%02d", r.编号))  \(r.平台)  \(r.时间)").font(.caption)
                        ForEach(r.段, id: \.段) { sg in
                            HStack {
                                Text((sg.文件 as NSString).lastPathComponent).font(.caption2).lineLimit(1).truncationMode(.middle)
                                Spacer()
                                Text("\(sg.起帧)–\(sg.止帧)").font(.caption2).monospacedDigit().foregroundStyle(.secondary)
                                Button { store.revealInFinder(sg.文件) } label: { Image(systemName: "magnifyingglass") }
                                    .buttonStyle(DVButtonStyle(kind: .icon)).help("在访达中显示")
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
                        Text("拖入补丁（Flow 多段一起）").font(.caption).foregroundStyle(Theme.text2)
                    }
                    .frame(maxWidth: .infinity, minHeight: 84)
                    .background(RoundedRectangle(cornerRadius: 8, style: .continuous).strokeBorder(style: StrokeStyle(lineWidth: 1, dash: [5, 3]))
                        .foregroundStyle(dropHover ? Theme.hover : Theme.stroke))
                }
                ForEach(Array(store.patches.enumerated()), id: \.offset) { i, p in
                    PatchCard(i: i, p: p)
                }
                if let j = store.running("solve") {
                    HStack { DVProgress(done: j.done, total: j.total); Text("求解中…").font(.caption).foregroundStyle(Theme.text2) }
                }
              }
            }
            }
            if !(d.工序 ?? []).isEmpty { OpsBox(ops: d.工序 ?? [], assets: d.素材 ?? []) }
            if !store.patches.isEmpty || !(d.工序 ?? []).isEmpty { RenderBox() }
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
                Text("\(p.段.count) 段").font(.caption)
                if p.停用 { Text("已停用").font(.caption).foregroundStyle(Theme.warn) }
                Spacer()
                if let a = p.自动 { Text(a.对齐方式 ?? "").font(.caption).foregroundStyle(.secondary) }
            }
            ForEach(Array(p.段.enumerated()), id: \.offset) { k, sg in
                HStack {
                    Text("\(k + 1). \(((sg.原名 ?? sg.文件) as NSString).lastPathComponent)").font(.caption2).lineLimit(1).truncationMode(.middle)
                    Spacer()
                    Text(sg.起点.map { "起 \($0)" } ?? "起点未定").font(.caption2).monospacedDigit().foregroundStyle(.secondary)
                }
            }
            if let a = p.自动 { ReportView(a: a, p: p) }
            else if !p.替换区.isEmpty { Text("替换区 \(p.替换区.count) 块（手动）").font(.caption) }
            if sel {
                HStack {
                    Button("重新求解") { Task { await store.solve(i) } }.controlSize(.small).disabled(store.running("solve") != nil)
                    Button(p.停用 ? "启用" : "停用") { Task { await store.cmd("param_set", ["path": "补丁.\(i).停用", "value": !p.停用]) } }
                        .controlSize(.small).help("停用的补丁不参与合成（比如换了一整段新补丁）")
                    if let ev = p.自动?.证据图 {
                        Button("证据图") { NSWorkspace.shared.open(URL(fileURLWithPath: ev)) }.controlSize(.small)
                    }
                }
                if !p.替换区.isEmpty { RegionEditBox(p: p) }
            }
        }
        .rowTile(sel)
        .onTapGesture { store.selPatch = i }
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
        .font(.system(size: 11.5)).foregroundStyle(Theme.text)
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
                Text("改替换区").font(.caption.bold()).foregroundStyle(Theme.text)
                Spacer()
                Button { store.tool = store.tool == .region ? .select : .region } label: {
                    Label(store.tool == .region ? "完成" : "笔刷", systemImage: "lasso")
                }.controlSize(.small).help(store.tool == .region ? "Esc" : "R：涂 = 用补丁，⇧ = 用原片")
            }
            HStack(spacing: 6) {
                Text("范围").font(.caption).foregroundStyle(Theme.text2)
                DVSegmented(selection: Binding(get: { store.regionFollow ? 2 : store.regionRange == nil ? 0 : 1 },
                                               set: { v in
                                                   store.regionFollow = v == 2
                                                   store.regionRange = v == 1 ? [store.frame, min(store.N - 1, store.frame + 24)] : nil }),
                            items: [.init(title: "整段", tag: 0), .init(title: "一段", tag: 1), .init(title: "跟人动", tag: 2)],
                            help: "整段：每帧同一位置（墙、地板）· 一段：只改起止帧，头尾 4 帧渐变 · 跟人动：画一处，SAM 2 逐帧跟").frame(width: 200)
                Spacer()
            }
            if let r = store.regionRange {
                HStack(spacing: 4) {
                    TextField("", text: $a).frame(width: 44).controlSize(.small).multilineTextAlignment(.trailing)
                        .onSubmit { set(0, a) }
                    Button("起=这帧") { store.regionRange = [store.frame, max(store.frame, r[1])] }.controlSize(.mini)
                    Text("–").font(.caption)
                    TextField("", text: $b).frame(width: 44).controlSize(.small).multilineTextAlignment(.trailing)
                        .onSubmit { set(1, b) }
                    Button("止=这帧") { store.regionRange = [min(store.frame, r[0]), store.frame] }.controlSize(.mini)
                }
                .onAppear { a = String(r[0]); b = String(r[1]) }
                .onChange(of: store.regionRange) { _, v in if let v { a = String(v[0]); b = String(v[1]) } }
            }
            if store.regionFollow {
                HStack(spacing: 6) {
                    Text("模型").font(.caption).foregroundStyle(Theme.text2)
                    DVSegmented(selection: Binding(get: { store.trackModel }, set: { store.trackModel = $0 }), items: ["大", "中", "小"].map { .init(title: $0, tag: $0) },
                                help: "SAM 2.1：大最准最慢，小最快").frame(width: 120)
                    Spacer()
                }
            }
            if let j = store.running("region_track") {
                HStack { DVProgress(done: j.done, total: j.total); Text(j.state == "queued" ? "排队中" : "跟踪 \(j.total > 0 ? Int(Double(j.done) / Double(j.total) * 100) : 0)%").font(.caption).monospacedDigit() }
            }
            ForEach(p.跟踪修改, id: \.编号) { t in
                HStack {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("第 \(t.帧) 帧 · \(t.擦 ? "擦出" : "圈进") \(t.笔画.count) 笔").font(.caption).foregroundStyle(Theme.text)
                        if let r = t.跟踪 {
                            Text(t.stale ? "画过，要重跟" : "已跟踪" + ((r.可疑 ?? []).isEmpty ? "" : " · \(r.可疑!.count) 段可疑"))
                                .font(.caption2).foregroundStyle(t.stale || !(r.可疑 ?? []).isEmpty ? Theme.warn : Theme.text2)
                        } else { Text("未跟踪").font(.caption2).foregroundStyle(Theme.warn) }
                    }
                    Spacer()
                    Button("跳到") { store.seek(t.帧) }.controlSize(.mini)
                    Button(t.跟踪 == nil ? "跟踪" : "重跟") { Task { await store.regionTrack(t.编号) } }.controlSize(.mini).disabled(store.running("region_track") != nil)
                    Button("去掉") { Task { await store.cmd("region_track_remove", ["patch": store.selPatch, "item": t.编号]); store.schedulePreviewRefresh() } }.controlSize(.mini)
                }
            }
            ForEach(Array(p.editGroups.enumerated()), id: \.offset) { _, g in
                HStack {
                    Text((g.range.map { "第 \($0[0])–\($0[1]) 帧" } ?? "整段") + "：" +
                         [g.add > 0 ? "加 \(g.add) 笔" : nil, g.sub > 0 ? "减 \(g.sub) 笔" : nil].compactMap { $0 }.joined(separator: "、"))
                        .font(.caption).foregroundStyle(Theme.text)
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
                    Text("\(k + 1). \(o.名字)").font(.system(size: 12)).foregroundStyle(o.停用 ? Theme.text3 : Theme.text).strikethrough(o.停用)
                    if o.名字 != o.种类 { pill(o.种类, Theme.text2) }
                    Spacer()
                    Text("#\(o.编号)").font(.caption2).monospacedDigit().foregroundStyle(Theme.text3)
                }
                .help(o.备注 ?? o.种类)
            }
            if !assets.isEmpty {
                Text("素材：" + assets.map { $0.label }.joined(separator: "；"))
                    .font(.caption2).foregroundStyle(Theme.text3).lineLimit(3)
            }
            ForEach(store.untrustedOps, id: \.self) { u in
                HStack(spacing: 6) {
                    Image(systemName: "lock.shield").foregroundStyle(Theme.warn)
                    Text("\(u["种类"] ?? "") 未确认信任（\((u["sha256"] ?? "").prefix(8))）").font(.caption2).foregroundStyle(Theme.warn).lineLimit(1)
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
            Text("V\(v.V)").font(.system(size: 11, weight: .semibold, design: .monospaced)).foregroundStyle(Theme.text).frame(width: 26, alignment: .leading)
            VStack(alignment: .leading, spacing: 2) {
                Text(v.时间 ?? "").font(.system(size: 11)).foregroundStyle(Theme.text2)
                if let q = qcSummary(path) { Text(q).font(.system(size: 10.5)).foregroundStyle(Theme.text3).lineLimit(2) }
            }
            Spacer()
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
            Text(k).font(.caption.bold()).foregroundStyle(Theme.text).frame(width: 52, alignment: .leading)
            Text(v).font(.caption).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true)
        }
    }

    func seamColor(_ v: Double) -> Color { v < 2 ? Theme.good : v < 4 ? Theme.warn : Theme.bad }

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            if let src = a.来源导出 {
                Text("来自 导出\(String(format: "%02d", src.编号)) \(src.平台 ?? "")" +
                     (p.范围.map { " · \($0[0])–\($0[1]) 帧" } ?? "")).font(.caption).help(src.段对应 ?? "")
                if src.段?.contains(where: { $0.时间差分不出 == true }) == true {
                    Text("⚠ 时间差分不出，按 0 帧算：看口型").font(.caption).foregroundStyle(Theme.warn)
                }
            }
            HStack(spacing: 10) {
                if let v = a.接缝可见度 {
                    Text("接缝 \(String(format: "%.2f", v))").font(.caption.bold()).foregroundStyle(seamColor(v))
                        .help("羽化带亮度差（色阶），2 以下看不出")
                }
                if let w = a.最差一段 { Text("最差 \(String(format: "%.1f", w))").font(.caption).foregroundStyle(seamColor(w / 1.5)) }
            }
            Text("替换区 \(p.替换区.count) 块 · 羽化 \(Int(p.羽化 ?? 0)) px").font(.caption2).foregroundStyle(.secondary).help("核心区来自\(a.核心区来自 ?? "")")
            // 软件替你做了的处理：大白话写清楚（用户 10-21：「软件调色了吗？调整清晰度了吗？没看到」）
            VStack(alignment: .leading, spacing: 3) {
                if let c = a.调色 {
                    let g = a.亮度系数 ?? 1
                    let how = abs(g - 1) < 0.005 ? "亮度一致" : "补丁\(g > 1 ? "暗" : "亮") \(String(format: "%.0f", abs(g - 1) * 100))%"
                    row("调色", c == "无" ? "没调" : "\(how)，" + (c == "增益+偏移" ? "逐帧按 RGB 拉回" : "逐帧平移拉回"))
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
                    row("衔接", j?.方式 == "慢衔接" ? "慢衔接（纹理 \(j?.纹理帧 ?? 12) 帧、形状 \(j?.形状帧 ?? 24) 帧）"
                                                       : "叠化（旧设置，重新求解可换慢衔接）")
                }
            }
            .padding(6).background(Theme.well, in: RoundedRectangle(cornerRadius: 4))
            if let q = a.顺带换掉别人, q > 0.05 { Text("⚠ 顺带换掉了别的东西 \(String(format: "%.0f", q * 100))%").font(.caption2).foregroundStyle(Theme.warn) }
            ForEach(a.测量警告 ?? [], id: \.self) { Text("⚠ \($0)").font(.caption2).foregroundStyle(Theme.warn) }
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
                HStack { DVProgress(done: j.done, total: j.total); Text(j.state == "queued" ? "排队中" : "出预览…").font(.caption) }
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
                    .font(.caption).foregroundStyle(info?.fresh == true ? Theme.text2 : Theme.warn)
            }
            if info?.reviewed == true {
                Label("已审核", systemImage: "checkmark.circle").font(.caption).foregroundStyle(Theme.good)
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
            ForEach(store.problems, id: \.self) { Label($0, systemImage: "exclamationmark.triangle").font(.caption).foregroundStyle(Theme.warn) }
            PreviewReview()
            Rectangle().fill(Theme.stroke).frame(height: 0.5)
            HStack {
                if let j = store.running("samples") {
                    DVProgress(done: j.done, total: j.total); Text("渲样张…").font(.caption)
                } else {
                    Button { Task { await store.renderSamples() } } label: { Text("渲样张").frame(maxWidth: .infinity) }
                        .disabled(!store.problems.isEmpty).help("开头、四分点、结尾和这一帧")
                }
            }
            if let sm = store.samples {
                HStack(spacing: 4) {
                    Text("样张 \(sm.帧.count) 帧").font(.caption)
                    if sm.设置没变 == false {
                        Text("· 旧了").font(.caption).foregroundStyle(Theme.warn)
                    }
                    Spacer()
                    Button("◀") { store.jumpSample(-1) }.controlSize(.mini).help("上一张（,）")
                    Button("▶") { store.jumpSample(1) }.controlSize(.mini).help("下一张（.）")
                }
            }
            if let j = store.running("full") {
                HStack { DVProgress(done: j.done, total: j.total); Text("\(j.done)/\(j.total)").font(.caption).monospacedDigit() }
            } else {
                if store.preview?.reviewed != true && store.problems.isEmpty {       // 只提醒、不拦（用户 10-21 定）
                    Label("预览还没审核", systemImage: "eye.trianglebadge.exclamationmark")
                        .font(.caption).foregroundStyle(Theme.warn)
                }
                Button { Task { await store.renderFull() } } label: { Text("出成片").frame(maxWidth: .infinity) }
                    .buttonStyle(DVButtonStyle(kind: .primary)).controlSize(.large).disabled(!store.problems.isEmpty)
                    .help("H.265 10 位，存进 成片/，版本号自动加")
            }
            if let out = store.justRendered {
                Label("成片已出：\((out as NSString).lastPathComponent)", systemImage: "checkmark.circle.fill").font(.caption).foregroundStyle(Theme.good)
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
