// 程序状态：当前工程、选中的框和颜色块、工具、播放位置、任务进度。
// 程序本身不做计算：所有修改都发给引擎（Project.apply，带版本号、来源记用户），引擎改完推事件，这里再整份重读。
// 智能体通过 MCP 改了工程，引擎同样推事件，界面马上刷新。
import Foundation
import AppKit
import Observation

enum Tool: String, CaseIterable { case select = "选择", box = "导出框", block = "颜色块", track = "设跟踪点", brush = "笔刷", region = "改替换区" }

/// 右栏工作模式：打补丁（含绿脸、审片）/ 转深度（深度视频与深度模糊）/ 抠像（绿幕、蓝幕、吸管自选色 + ProRes 4444）
enum InspectorMode: String, CaseIterable { case patch = "打补丁", depth = "转深度", keying = "抠像" }

/// 画面显示哪一层：原片（播放）/ 预览（整段合成好的，能播）/ 成片样张 / 差分（样张和原片差在哪，热力图）
enum Layer: String, CaseIterable { case orig = "原片", preview = "预览", sample = "成片样张", diff = "差分" }

struct JobInfo: Equatable {
    var id: String
    var type: String
    var state: String
    var dir: String? = nil
    var done: Int = 0
    var total: Int = 0
    var error: String?
}

/// 拖动中的本地预览（松手才发给引擎）
struct Drag: Equatable {
    enum Kind: Equatable { case pan, moveBox, resizeBox, newBox, moveBlock, resizeBlock, newBlock, stroke }
    var kind: Kind
    var id: Int = 0              // 框或颜色块的编号；newBlock 时是所在导出框
    var handle: Int = 0          // 0–3 四角（左上、右上、右下、左下），4–7 四边（上、右、下、左）
    var start: CGPoint           // 原片坐标
    var startRect: CGRect = .zero
    var rect: CGRect = .zero     // 现在的预览位置（原片坐标）
    var startOffset: CGPoint = .zero
    var moved = false
    var points: [CGPoint] = []   // 笔刷：这一笔的点（原片坐标）
    var erase = false            // 笔刷：⇧ 拖 = 橡皮
}

/// 按遮罩涂 / 手画遮罩某一帧的形状（引擎 /block/mask 给的透明度图），rev = 取的时候工程的版本
struct MaskImage {
    var rev: Int
    var key = ""                 // 取的时候这块形状依赖的设置的指纹（maskKeys / blurMaskKey）：对得上就不用重取
    var image: CGImage
    var rect: CGRect             // 原片坐标（裁切）
}

@Observable @MainActor
final class AppStore {
    let engine = EngineClient()
    let player = Player()
    var engineStatus = "正在连接引擎…"
    var engineReady = false
    var dir: String?
    var data: ProjectData?
    var proxy: ProxyStatus?
    var proxySize = CGSize.zero          // 正在播的片源的尺寸（原片或代理）
    var playingOriginal = false          // 直接播原片（默认）；false = 播代理
    var mediaReady: Bool { playingOriginal || proxy?.状态 == "有" }
    var mediaChecking = false
    var mediaNote = ""                   // 片源说明：直接播原片 / 为什么改用代理
    private var checks: [String: MediaCheck] = [:]
    private var mediaRecheck = false            // 上次核对原片时引擎连不上：下次 reload（含重连后）再核一次
    private var mediaRetries = 0
    var jobs: [String: JobInfo] = [:]
    var status = ""
    var alert: String?
    var recent: [String] = UserDefaults.standard.stringArray(forKey: "recent") ?? []
    var shotPrompt: String?      // 认不出镜号的原片路径：弹窗让用户填一次
    var pendingOpen: [URL] = []  // 引擎还没连上时就收到的「打开」（拖到程序坞图标上）

    var tool: Tool = .select
    var inspectorMode: InspectorMode = .patch
    var newOrient = "竖"
    var newColor = "红"
    var selBox: Int?
    var selBlock: Int?
    var exportMode = "自动"              // "自动"（默认 ≤8s 重叠 2s）| "整条" | "手动"（按切分时间点）
    var exportOverlap = true             // 手动分段时是否留 2 秒重叠供光流平滑剪辑
    var exportCuts: String = ""          // 手动填写的切分时间点（秒，如 "6" 或 "6, 14"）
    var plan: Plan?
    var upscalePlan: UpscalePlan?        // 提升画质：分段、σ、深度环境（引擎 /upscale/plan）
    var upscaleError: String?
    var justUpscaled: [String: Any]?     // 刚出完的提升画质：文件、验收图、报告
    var planError: String?
    var bitrate = "80M"
    var connectPlan: [String: Any] = [:]
    var connectedAgents: [String] = []   // 已配置直连的智能体简称（左下角常驻提示）
    var activeAgents: [String] = []      // 本次引擎会话里实际发过 MCP 请求的智能体
    var currentAgentUsage: (name: String, action: String)? = nil   // 当前正在使用工具的智能体与动作
    var showShortcuts = false            // 快捷键速查弹窗
    var facePeople: [FacePersonSummary] = []
    var facePaths: [FaceTrackPath] = []
    var upscaleBlurMasks: [Int: MaskImage] = [:]
    var lightMode: Bool = UserDefaults.standard.bool(forKey: "外观.亮色模式") {
        didSet {
            UserDefaults.standard.set(lightMode, forKey: "外观.亮色模式")
            applyAppearance()
        }
    }
    func applyAppearance() {
        NSApplication.shared.appearance = NSAppearance(named: lightMode ? .aqua : .darkAqua)
    }
    var keyingStatus: [String: Any] = [:]
    var pickingKeyColor = false          // 抠像模式：正在用吸管点选画面背景色
    var pickedKeyRGB: [Double]? = nil    // 吸管吸取的 BT.709 RGB（0–1）
    var pickedKeyHex: String? = nil      // 吸管颜色的 #RRGGBB 显示
    var keyPreviewImage: NSImage? = nil  // 抠像单帧实时棋盘格预览图
    var keyPreviewBusy = false
    var latestQC: [String: Any]? = nil
    var latestQCSuspects: [QCSuspect] = []
    var frame = 0
    var playing = false
    var blockOpacity = 0.7
    var brushSize = UserDefaults.standard.double(forKey: "brushSize") > 0 ? UserDefaults.standard.double(forKey: "brushSize") : 40 {
        didSet { UserDefaults.standard.set(brushSize, forKey: "brushSize") }
    }                                    // 笔刷直径（原片像素）
    var hover: CGPoint?                  // 鼠标在画面上的位置（原片坐标，笔刷画圆圈光标用）
    var masks: [String: MaskImage] = [:] // "颜色块|帧" → 形状
    /// 每个按遮罩涂 / 手画 / 人脸块的形状依赖的设置的指纹（颜色块本身 + 素材登记 + 人脸设置 + 原片）。
    /// 以前按工程版本号判断，改任何东西（调色、工序、补丁）都让所有块每一帧重取一遍（一帧约 20–70 毫秒引擎时间）；现在只在这些变了才重取
    var maskKeys: [Int: String] = [:]
    var blurMaskKey = ""                  // 转深度手涂模糊跟踪遮罩依赖的设置（提升画质.设置.模糊跟踪）的指纹
    var maskTick = 0                     // 取到新形状就 +1（叠加层重画）
    var lastStroke: (rev: Int, block: Int, stroke: Drag)?   // 刚画的一笔：引擎的新形状取回来之前先照这一笔画
    var drag: Drag?
    var justExported: [String]?          // 刚导出完的文件名：导出区显示「打开导出文件夹」
    var justExportedPaths: [String]?     // 刚导出完的绝对路径：打开访达时高亮选中
    // 补丁与合成（M2）
    var selPatch = 0                     // 选中的补丁（下标）
    var showRegion = true                // 画面上画替换区
    var showConnect = false               // 「连接 Claude Code / Codex」窗
    var ffmpegStatus: [String: Any]? = nil // 不为空 = 缺 ffmpeg，弹代装
    var layer: Layer = .orig
    var samples: SamplesInfo?
    var preview: PreviewInfo?            // 最新预览、审核（引擎 /project/preview）
    var playingPreview = false           // 播放器里放的是预览片
    var regionRange: [Int]? = nil        // 改替换区的范围：nil = 整段，[起, 止] = 只这几帧
    var regionFollow = false             // 整段·跟着人动：笔画交给 SAM 2 跟踪
    var trackModel = "中"                 // 跟着人动用哪档 SAM 2.1 模型
    var outlines: [String: RegionOutline] = [:]   // "补丁|版本|整段或帧号" → 改过的替换区轮廓
    var lastRegionStroke: (rev: Int, stroke: Drag)?   // 刚画的一笔（新轮廓取回来之前先照它画）
    var showRisk = false                 // 画面上叠穿帮风险图
    var showMask = false                 // 看预览时画遮罩（所有补丁的替换区边、羽化带外沿），M 开关
    var fullscreen = false               // 全屏看（F / Esc）：只留画面，时间轴移到底部才出来
    var riskImages: [String: CGImage] = [:]
    var problems: [String] = []          // 出片前还差什么（引擎 status 的「还差」）
    var untrustedOps: [[String: String]] = []   // 启用但尚未在本机确认脚本 sha256 的试验工序
    var missing: [String] = []           // 找不到的文件（工程搬家后）
    var relocated = 0                    // 搬家后按相对路径找回的文件数
    var justRendered: String?            // 刚出完的成片路径
    var fullRes: (frame: Int, rect: CGRect)?   // 盖在画面上的原片全分辨率块（放大超过代理分辨率时向引擎取的）

    // 视图：view 点坐标 = offset + 原片坐标 × zoom
    var zoom: CGFloat = 0.2
    var offset = CGPoint.zero
    var viewSize = CGSize.zero
    var backing: CGFloat = 2
    var needsFit = true
    var userZoomed = false       // 手动缩放、平移过就不再自动适合窗口

    init() {
        player.onFrame = { [weak self] n in self?.frame = n }
        player.onRate = { [weak self] r in self?.playing = r != 0 }
        Task { await connect() }
    }

    var original: Original? { data?.原片 }
    var W: Int { data?.原片.宽 ?? 1920 }
    var H: Int { data?.原片.高 ?? 1080 }
    var N: Int { data?.原片.帧数 ?? 1 }
    var fps: Double { let (a, b) = Geometry.fps(data?.原片.帧率 ?? "24/1"); return Double(a) / Double(b) }
    var box: ExportBox? { data?.box(selBox) }
    var block: Block? { data?.block(selBlock)?.1 }
    var runningUpscale: JobInfo? { jobs.values.first { $0.type == "upscale" && ($0.state == "running" || $0.state == "queued") } }
    var runningExport: JobInfo? { jobs.values.first { $0.type == "export" && ($0.state == "running" || $0.state == "queued") } }
    var runningTrack: JobInfo? { jobs.values.first { $0.type == "track" && ($0.state == "running" || $0.state == "queued") } }
    var runningHand: JobInfo? { jobs.values.first { $0.type == "hand" && $0.dir == dir && ($0.state == "running" || $0.state == "queued") } }
    var runningProxy: JobInfo? { jobs.values.first { $0.type == "proxy" && ($0.state == "running" || $0.state == "queued") } }
    /// 正在跑、排队的任务（所有工程；Claude 通过 MCP 发起的也在里面）
    var activeJobs: [JobInfo] { jobs.values.filter { $0.state == "running" || $0.state == "queued" }.sorted { $0.id < $1.id } }
    func jobName(_ t: String) -> String {
        ["export": "导出", "proxy": "生成代理", "track": "跟踪", "solve": "一键求解", "samples": "渲样张", "full": "出成片", "auto": "自动求解",
         "measure": "测量", "align": "核对对齐", "asset": "做素材", "qc": "审片", "pack": "打包交接", "hand": "手画遮罩跟踪", "preview": "出预览",
         "region_track": "替换区跟踪", "upscale": "转深度素材", "upscale_blur_track": "模糊选区跟踪", "face": "找脸涂绿", "face_render": "绿脸出片"][t] ?? t
    }
    func running(_ type: String) -> JobInfo? {
        jobs.values.first { $0.type == type && $0.dir == dir && ($0.state == "running" || $0.state == "queued") }
    }
    var patches: [Patch] { data?.补丁 ?? [] }
    var patch: Patch? { patches.indices.contains(selPatch) ? patches[selPatch] : nil }
    /// 这一帧有没有样张（当前这批）
    var hasSample: Bool { samples?.帧.contains(frame) == true }
    /// 画面上显示的是样张层（成片样张 / 差分），不是播放器的画面
    var showsSample: Bool { (layer == .sample || layer == .diff) && hasSample && !playing }
    /// 笔刷类工具（手画遮罩的笔刷、改替换区）：画面上画笔刷圆圈、⌘ 滚轮调粗细
    var brushing: Bool { tool == .brush || tool == .region }
    /// 有哪几层可选：原片总有；有预览才有「预览」；有样张才有样张两层
    var layers: [Layer] { [.orig] + (preview?.预览?.存在 == true ? [.preview] : []) + (samples != nil ? [.sample, .diff] : []) }
    /// 样张层的身份：层 + 帧 + 哪一批（画面只画对得上的）
    var layerKey: String { "\(layer.rawValue)|\(frame)|\(samples?.目录 ?? "")" }

    func stopEngine() async {
        engineStatus = "正在关闭后台引擎…"
        await engine.stopAll()
        engineReady = false
        engineStatus = "后台已关闭"
        status = "后台引擎已全部关闭（工程锁已全部释放；点左下角「开后台」可重新启动）"
    }

    func restartEngine() async {
        engineStatus = "正在重启后台引擎…"
        do {
            engineStatus = try await engine.connect(force: true)
            engineReady = true
            engine.listen { [weak self] ev in DispatchQueue.main.async { self?.handle(ev) } }
            await refreshConnectStatus()
            await refreshKeyingStatus()
            if dir != nil { await reload() }
            status = "后台引擎已重启为最新代码（\(engine.version)）"
        } catch {
            engineStatus = "重启引擎失败：\(error.localizedDescription)"
            alert = engineStatus
        }
    }

    func connect() async {
        do {
            engineStatus = try await engine.connect()
            engineReady = true
            engine.installEntry()             // 固定入口（智能体客户端的 MCP 设置指向它）
            await checkFFmpeg()
            await refreshConnectStatus()
            await refreshKeyingStatus()
            engine.listen { [weak self] ev in DispatchQueue.main.async { self?.handle(ev) } }
            if !pendingOpen.isEmpty {
                for u in pendingOpen { await dropped(u) }
                pendingOpen = []
            } else if let d = recent.first, FileManager.default.fileExists(atPath: d + "/project.json") { await open(d) }
        } catch {
            engineStatus = "连不上引擎：\(error.localizedDescription)"
            alert = engineStatus
        }
    }

    private func handle(_ ev: [String: Any]) {
        if let src = ev["source"] as? String, !src.isEmpty, src != "Peter" {
            if !activeAgents.contains(src) { activeAgents.append(src) }
            let act = (ev["action"] as? String) ?? (ev["cmd"] as? String) ?? (ev["job_type"] as? String).map { jobName($0) } ?? "调用中"
            currentAgentUsage = (src, act)
        }
        switch ev["type"] as? String {
        case "project":
            if ev["dir"] as? String == dir, let rev = ev["rev"] as? Int, rev > (data?.版本 ?? -1) {
                let who = ev["source"] as? String ?? ""
                Task {
                    await reload()
                    if who != "Peter" { status = "\(who) 改了工程（\(ev["cmd"] as? String ?? "")），已刷新" }
                }
            }
        case "job":
            guard let id = ev["id"] as? String else { return }
            let st = ev["state"] as? String ?? ""
            var j = jobs[id] ?? JobInfo(id: id, type: ev["job_type"] as? String ?? "", state: st)
            j.state = st; j.error = ev["error"] as? String; j.dir = ev["dir"] as? String ?? j.dir
            if let p = ev["progress"] as? [String: Any] { j.done = p["done"] as? Int ?? j.done; j.total = p["total"] as? Int ?? j.total }
            jobs[id] = j
            guard ev["dir"] as? String == dir else { return }
            let what = jobName(j.type)
            if st == "failed" { alert = "\(what)失败：\(j.error ?? "")" }
            if st == "done" && j.type == "track", let r = ev["result"] as? [String: Any], let t = r["跟踪"] as? [String: Any] {
                let sus = (t["可疑"] as? [[Int]]) ?? []
                status = "跟踪完：\(t["关键帧数"] as? Int ?? 0) 个关键帧" + (sus.isEmpty ? "" : "，\(sus.count) 段没把握（标红）")
            }
            if st == "done" && j.type == "hand", let r = ev["result"] as? [String: Any] {
                let sus = (r["可疑"] as? [[Int]]) ?? []
                status = "跟踪完" + (sus.isEmpty ? "" : "：\(sus.count) 段可疑（标红）")
                Task { await reload() }
            }
            if st == "done" && j.type == "proxy" && !playingOriginal { Task { await loadProxy() } }
            if st == "done" && j.type == "pack" { status = "打包完成：整个工程文件夹拷给同事即可"; Task { await refreshStatus() } }
            if st == "done" && j.type == "asset" { status = "素材做好了（\(ev["source"] as? String ?? "")发起的）"; Task { await reload() } }
            if st == "done" && j.type == "qc" { status = "审片完成"; Task { await reload(); loadLatestQC() } }
            if st == "done" && (j.type == "face" || j.type == "face_render") {
                let r = ev["result"] as? [String: Any]
                let f = (r?["文件"] as? String).map { ($0 as NSString).lastPathComponent }
                let count = ((r?["应用"] as? [String: Any])?["人数"] as? Int) ?? (r?["人"] as? [[String: Any]])?.count
                status = j.type == "face_render"
                    ? "绿脸整幅出片完成：\(f ?? "")"
                    : "自动找脸完成" + (count.map { "：识别到 \($0) 张脸" } ?? "")
                Task {
                    await reload()
                    await refreshFace()
                    if let bid = ((r?["应用"] as? [String: Any])?["颜色块"] as? Int) {
                        selBlock = bid
                    }
                    maskTick += 1
                }
            }
            if st == "done" && j.type == "solve", let r = ev["result"] as? [String: Any], let a = r["应用"] as? [String: Any] {
                let how = a["对齐方式"] as? String ?? ""
                let seam = (a["接缝可见度"] as? Double).map { String(format: "，接缝可见度 %.2f", $0) } ?? ""
                status = "求解完成：\(how)\(seam)"
                if ev["source"] as? String == "Peter" { Task { await renderPreview() } }    // 界面上导入、重新求解的：接着出预览给人看
                warmInstant()
            }
            if st == "done" && j.type == "region_track" {
                let sus = ((ev["result"] as? [String: Any])?["可疑"] as? [[Int]]) ?? []
                status = "跟踪完" + (sus.isEmpty ? "" : "：\(sus.count) 段可疑（标红）")
                Task { await reload(); schedulePreviewRefresh() }
            }
            if st == "done" && j.type == "preview" {
                Task {
                    await loadPreview()
                    if layer == .preview { await showPreview() }
                    else if jumpAfterPreview != nil { layer = .preview }          // 切层时会换片、跳过去
                    else { status = "预览好了" }
                }
            }
            if st == "done" && j.type == "samples" {
                Task {
                    await loadSamples()
                    if let fs = samples?.帧, !fs.isEmpty {
                        layer = .sample
                        if !fs.contains(frame) { seek(fs.min { abs($0 - frame) < abs($1 - frame) }!) }
                        status = "样张好了：\(fs.count) 帧"
                    }
                }
            }
            if st == "done" && j.type == "full", let r = ev["result"] as? [String: Any], let out = r["out"] as? String {
                justRendered = out
                status = "成片已出：\((out as NSString).lastPathComponent)"
            }
            if st == "done" && j.type == "upscale_blur_track", let r = ev["result"] as? [String: Any] {
                let how = r["方法"] as? String ?? "光流跟踪"
                let dt = (r["用时"] as? Double).map { String(format: "，用时 %.1f 秒", $0) } ?? ""
                status = "模糊选区跟踪完成（\(how)\(dt)），可拖动时间轴查看逐帧跟随效果"
                upscaleBlurMasks.removeAll()
                Task { await reload(); await refreshUpscalePlan(); prefetchUpscaleBlurMasks() }
            }
            if st == "done" && j.type == "upscale", let r = ev["result"] as? [String: Any] {
                justUpscaled = r
                let files = (r["文件"] as? [String] ?? []).map { ($0 as NSString).lastPathComponent }
                let rep = r["报告"] as? [String: Any]
                let warn = (rep?["警告"] as? [String] ?? []).joined(separator: "；")
                status = "提升画质完成：\(files.joined(separator: "、"))" + (warn.isEmpty ? "" : "（\(warn)）")
                Task { await reload() }
            }
            if st == "done" && j.type == "export", let r = ev["result"] as? [String: Any] {
                let rawFiles = r["文件"] as? [String] ?? []
                let files = rawFiles.map { ($0 as NSString).lastPathComponent }
                let warn = (r["警告"] as? [String] ?? []).joined(separator: "；")
                status = "导出完成：\(files.joined(separator: "、"))" + (warn.isEmpty ? "" : "（\(warn)）")
                justExported = files
                justExportedPaths = rawFiles
            }
        case "mcp_active":
            if let src = ev["source"] as? String, !src.isEmpty, src != "Peter" {
                if !activeAgents.contains(src) { activeAgents.append(src) }
                let act = ev["action"] as? String ?? "在线"
                currentAgentUsage = (src, act)
            }
        case "connect_changed":
            Task { await refreshConnectStatus() }
        case "preview":           // 别人（Claude 经 MCP）出了新预览
            if ev["dir"] as? String == dir { Task { await loadPreview() } }
        case "progress":
            guard let id = ev["id"] as? String, var j = jobs[id] else { return }
            j.done = ev["done"] as? Int ?? j.done; j.total = ev["total"] as? Int ?? j.total
            jobs[id] = j
        case "disconnected":
            engineStatus = "和引擎的连接断了，正在重连…"
        case "connected":
            engineStatus = "已连上引擎 \(engine.version)（端口 \(engine.port)）"
            Task { await reload() }      // 断开期间可能有人改过工程
        default: break
        }
    }

    // MARK: 工程

    func open(_ d: String, retriedLock: Bool = false) async {
        if !engineReady {
            do {
                engineStatus = try await engine.connect(force: false)
                engineReady = true
                engine.listen { [weak self] ev in DispatchQueue.main.async { self?.handle(ev) } }
            } catch {
                alert = "启动后台引擎失败：\(error.localizedDescription)"
                return
            }
        }
        do {
            let r = engine.json(try await engine.get("/project/get", ["dir": d]))
            let v = try JSONSerialization.data(withJSONObject: r["value"] ?? [:])
            let pd = try JSONDecoder().decode(ProjectData.self, from: v)
            player.unload()
            setMaskKeys(r["value"])
            dir = d; data = pd; selBox = pd.导出框.first?.编号; selBlock = nil; frame = 0; proxy = nil; mediaNote = ""; playingOriginal = false
            justExported = nil; justExportedPaths = nil; justUpscaled = nil; justRendered = nil; samples = nil; layer = .orig; selPatch = 0; untrustedOps = []
            preview = nil; playingPreview = false; outlines = [:]; masks = [:]; lastStroke = nil; lastRegionStroke = nil; regionRange = nil
            pickingKeyColor = false; keyPreviewImage = nil; mediaRecheck = false; mediaRetries = 0
            bitrate = pd.导出设置?["码率"] ?? "80M"
            recent.removeAll { $0 == d }; recent.insert(d, at: 0); recent = Array(recent.prefix(20))
            UserDefaults.standard.set(recent, forKey: "recent")
            needsFit = true
            status = "已打开 \(pd.镜号)：\((pd.原片.文件 as NSString).lastPathComponent)"
            loadLatestQC()
            if pd.出片?.方式 == "透明" { inspectorMode = .keying }
            // 各面板的数据互不依赖：一起去取，不再一个等一个（画面、导出计划、转深度、状态、人脸、样张、预览）
            async let m: () = loadMedia()
            async let p1: () = refreshPlan()
            async let p2: () = refreshUpscalePlan()
            async let p3: () = refreshStatus()
            async let p4: () = refreshFace()
            async let p5: () = loadSamples()
            async let p6: () = loadPreview()
            _ = await (p1, p2, p3, p4, p5, p6)
            guard dir == d else { return }
            prefetchMasks()
            await m
            guard dir == d else { return }
            warmInstant()
        } catch {
            if !retriedLock && error.localizedDescription.contains("工程正被另一个引擎进程") {
                status = "检测到残留后台进程占用工程，正在自动清理并重连…"
                if let msg = try? await engine.connect(force: true) {
                    engineStatus = msg
                    engineReady = true
                    engine.listen { [weak self] ev in DispatchQueue.main.async { self?.handle(ev) } }
                    await open(d, retriedLock: true)
                    return
                }
            }
            alert = "打开工程失败：\(error.localizedDescription)"
        }
    }

    /// 从 /project/get 的原始 JSON 算 maskKeys / blurMaskKey（按键排序序列化，原样比较；解码后的结构会丢字段，不用它）
    func setMaskKeys(_ value: Any?) {
        guard let v = value as? [String: Any] else { maskKeys = [:]; blurMaskKey = ""; return }
        func js(_ x: Any?) -> String {
            guard let x, JSONSerialization.isValidJSONObject([x]),
                  let d = try? JSONSerialization.data(withJSONObject: [x], options: [.sortedKeys]) else { return "-" }
            return String(decoding: d, as: UTF8.self)
        }
        let shared = js(v["素材"]) + js(v["人脸"]) + js(v["原片"])
        var keys: [Int: String] = [:]
        for b in v["导出框"] as? [[String: Any]] ?? [] {
            for c in b["颜色块"] as? [[String: Any]] ?? [] {
                if let id = c["编号"] as? Int { keys[id] = js(c) + shared }
            }
        }
        maskKeys = keys
        blurMaskKey = js(((v["提升画质"] as? [String: Any])?["设置"] as? [String: Any])?["模糊跟踪"])
    }

    func reload() async {
        guard let d = dir else { return }
        do {
            let r = engine.json(try await engine.get("/project/get", ["dir": d]))
            let v = try JSONSerialization.data(withJSONObject: r["value"] ?? [:])
            let pd = try JSONDecoder().decode(ProjectData.self, from: v)
            guard pd.版本 >= (data?.版本 ?? -1) else { return }
            let audioChanged = pd.音频 != data?.音频 || pd.音频起点 != data?.音频起点
            setMaskKeys(r["value"])
            data = pd
            if pd.box(selBox) == nil { selBox = pd.导出框.first?.编号 }
            if pd.block(selBlock) == nil { selBlock = nil }
            if !patches.indices.contains(selPatch) { selPatch = max(0, patches.count - 1) }
            if audioChanged || mediaRecheck { await loadMedia() }
            // 几项刷新互不依赖（open() 里本来就是一起取的）：一起发，改完一下界面等最慢那一项，而不是四项加起来
            async let p1: () = refreshPlan()
            async let p2: () = refreshUpscalePlan()
            async let p3: () = refreshStatus()
            async let p4: () = refreshFace()
            _ = await (p1, p2, p3, p4)
            guard dir == d else { return }
            loadLatestQC()
            if preview != nil { await loadPreview() }        // 合成设置改了：预览、审核标成旧的
            prefetchMasks()
            if showMask { prefetchOutlines() }
        } catch {
            status = "重读工程失败：\(error.localizedDescription)"
        }
    }

    /// 拖进来的原片：在它旁边建「修复工程」（那里已经有别的镜头的工程，就叫「修复工程_原片名」）
    func create(original: String, shot: String? = nil) async {
        let folder = (original as NSString).deletingLastPathComponent
        let stem = ((original as NSString).lastPathComponent as NSString).deletingPathExtension
        for d in [folder + "/修复工程", folder + "/修复工程_\(stem)"] {
            if FileManager.default.fileExists(atPath: d + "/project.json") {
                if let r = try? engine.json(await engine.get("/project/get", ["dir": d, "path": "原片.文件"])),
                   r["value"] as? String == original { await open(d); return }
                continue
            }
            do {
                var body: [String: Any] = ["original": original, "dir": d, "source": "Peter"]
                if let s = shot { body["shot"] = s }
                _ = try await engine.post("/project/create", body)
                await open(d)
            } catch let e as EngineError where e.message.contains("认不出镜号") {
                shotPrompt = original
            } catch {
                alert = "新建工程失败：\(error.localizedDescription)"
            }
            return
        }
        alert = "原片旁边已经有两个别的工程了，请另选位置"
    }

    /// 片源：先试直接播原片（核对帧号），不行再用代理（没有就让引擎做）
    func loadMedia() async {
        guard let d = dir, let pd = data else { return }
        let o = pd.原片
        let (num, den) = Geometry.fps(o.帧率)
        let key = "\(o.文件)|\(o.宽)x\(o.高)|\(o.帧数)"
        let diskKey = MediaCheckCache.fileKey(o.文件, extra: "\(o.宽)x\(o.高)|\(o.帧数)|\(o.帧率)")
        var chk = checks[key] ?? diskKey.flatMap { MediaCheckCache.get($0) }
        if chk == nil {
            mediaChecking = true; player.unload()
            chk = await Media.check(url: URL(fileURLWithPath: o.文件), N: o.帧数, num: num, den: den) { [engine] frames in
                guard let r = try? engine.json(await engine.get("/frame/luma", ["dir": d, "frames": frames.map(String.init).joined(separator: ",")])),
                      let w = r["w"] as? Int, let h = r["h"] as? Int, let f = r["f"] as? Int, let fs = r["frames"] as? [[String: Any]] else { return nil }
                var out: [Int: [Float]] = [:]
                for x in fs {
                    if let n = x["n"] as? Int, let b = x["y"] as? String, let data = Data(base64Encoded: b) {
                        out[n] = data.withUnsafeBytes { Array($0.bindMemory(to: Float.self)) }
                    }
                }
                return (w, h, f, out)
            }
            mediaChecking = false
            if let dk = diskKey, let c = chk { MediaCheckCache.set(dk, c) }
        }
        guard dir == d else { return }
        mediaRecheck = chk!.engineDown == true
        if mediaRecheck {                       // 没核对成：不记结果、不自动做代理（原片多半能直接播），等引擎连上再核
            mediaNote = chk!.reason; status = chk!.reason
            mediaRetries += 1
            if mediaRetries <= 20 {             // 重连事件之外再每 3 秒自己试一次，最多 1 分钟
                Task { [weak self] in
                    try? await Task.sleep(nanoseconds: 3_000_000_000)
                    guard let self, self.mediaRecheck, self.dir == d else { return }
                    await self.loadMedia()
                }
            }
            return
        }
        mediaRetries = 0
        checks[key] = chk
        mediaNote = chk!.reason
        if let off = chk!.offset {
            do {
                let item = try await Media.item(url: URL(fileURLWithPath: o.文件), offset: off, num: num, den: den,
                                                audio: pd.音频.map { URL(fileURLWithPath: $0) }, audioStart: pd.音频起点 ?? 0)
                guard dir == d else { return }
                playingOriginal = true; playingPreview = false
                proxySize = CGSize(width: o.宽, height: o.高)
                let keep = frame
                player.load(item: item, fps: o.帧率, frames: o.帧数)
                frame = 0
                if keep > 0 { seek(keep) }
                return
            } catch {
                mediaNote = "直接播原片失败（\(error.localizedDescription)），改用代理"
            }
        }
        playingOriginal = false
        await loadProxy(build: true)
    }

    func loadProxy(build: Bool = false) async {
        guard let d = dir, let pd = data else { return }
        do {
            let p = try JSONDecoder().decode(ProxyStatus.self, from: try await engine.get("/project/proxy", ["dir": d]))
            proxy = p
            if p.状态 == "有", let f = p.文件 {
                proxySize = CGSize(width: p.宽 ?? pd.原片.宽, height: p.高 ?? pd.原片.高)
                let (num, den) = Geometry.fps(pd.原片.帧率)
                guard let item = try? await Media.item(url: URL(fileURLWithPath: f), offset: 0, num: num, den: den, audio: nil, audioStart: 0) else {
                    alert = "代理文件打不开：\(f)"; return
                }
                player.load(item: item, fps: pd.原片.帧率, frames: pd.原片.帧数)
                frame = 0
                if status.contains("代理") { status = "代理就绪：\(p.宽 ?? 0)×\(p.高 ?? 0) ProRes Proxy" }
            } else if build && runningProxy == nil {
                player.unload()
                status = p.状态 == "过期" ? "原片或音频变了，重新生成代理…" : "正在生成代理…"
                let j = engine.json(try await engine.post("/job", ["dir": d, "type": "proxy", "source": "Peter"]))
                if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "proxy", state: "queued", dir: d) }
            }
        } catch {
            alert = "代理文件：\(error.localizedDescription)"
        }
    }

    /// 发一条修改命令（带版本号，别人刚改过就拒绝，刷新后提示重做）
    @discardableResult
    func cmd(_ name: String, _ args: [String: Any]) async -> [String: Any]? {
        guard let d = dir else { return nil }
        var body: [String: Any] = ["dir": d, "cmd": name, "args": args, "source": "Peter"]
        if let rev = data?.版本 { body["base_rev"] = rev }
        do {
            let r = engine.json(try await engine.post("/cmd", body))
            await reload()
            return r
        } catch let e as EngineError where e.status == 409 {
            await reload()
            status = "工程刚被别人改过，已刷新，请再做一次"
        } catch {
            alert = error.localizedDescription
            await reload()
        }
        return nil
    }

    func undo() async { await cmd("undo", [:]) }
    func redo() async { await cmd("redo", [:]) }

    // MARK: 导出

    func exportQueryParams() -> (platform: String, maxSec: Double?, cuts: String?) {
        switch exportMode {
        case "整条":
            return ("H3", 0, nil)
        case "手动":
            let ct = exportCuts.trimmingCharacters(in: .whitespaces)
            if ct.isEmpty { return ("H3", 0, nil) }
            return (exportOverlap ? "Flow" : "H3", nil, ct)
        default:
            return ("Flow", nil, nil)
        }
    }

    func refreshPlan() async {
        guard let d = dir, let b = selBox, data?.box(b) != nil else { plan = nil; planError = nil; return }
        do {
            let ep = exportQueryParams()
            var q: [String: String] = ["dir": d, "box": "\(b)", "platform": ep.platform]
            if let ct = ep.cuts { q["cuts"] = ct }
            else if let ms = ep.maxSec { q["max_sec"] = String(ms) }
            plan = try JSONDecoder().decode(Plan.self, from: try await engine.get("/export/plan", q))
            planError = nil
        } catch {
            plan = nil; planError = error.localizedDescription
        }
    }

    // MARK: 时间轴拖动：入点出点、补丁时间、提升画质范围

    /// 导出框的入点、出点（时间轴上拖两头）
    func setBoxRange(_ a: Int, _ b: Int) async {
        guard let bx = selBox else { return }
        await cmd("box_set", ["box": bx, "in_frame": a, "out_frame": b])
    }

    /// 补丁只用原片哪几帧（拖两头）/ 整体挪几帧（拖中间）
    func setPatchRange(range: [Int]? = nil, shift: Int = 0) async {
        guard patch != nil else { return }
        var a: [String: Any] = ["patch": selPatch, "shift": shift]
        if let r = range { a["range"] = r }
        await cmd("patch_range", a)
    }

    func setUpscale(_ params: [String: Any]) async { await cmd("upscale_set", ["params": params]) }

    func refreshUpscalePlan() async {
        guard let d = dir else { upscalePlan = nil; return }
        do {
            upscalePlan = try JSONDecoder().decode(UpscalePlan.self, from: try await engine.get("/upscale/plan", ["dir": d]))
            upscaleError = nil
        } catch {
            upscalePlan = nil; upscaleError = error.localizedDescription
        }
    }

    func runUpscale() async {
        guard let d = dir else { return }
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "upscale", "source": "Peter", "args": [:] as [String: Any]]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "upscale", state: "queued", dir: d) }
            status = "提升画质已开始"
            justUpscaled = nil
        } catch {
            alert = "提升画质：\(error.localizedDescription)"
        }
    }

    func export() async {
        guard let d = dir, let b = selBox else { return }
        let ep = exportQueryParams()
        if exportMode == "手动" && ep.cuts == nil {
            status = "请先填写切分时间点（如 6 或 6, 14），或切换到「自动 ≤8s / 整条」"
            return
        }
        do {
            var args: [String: Any] = ["box": b, "platform": ep.platform, "bitrate": bitrate]
            if let ct = ep.cuts { args["cuts"] = ct }
            else if let ms = ep.maxSec { args["max_sec"] = ms }
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "export", "source": "Peter", "args": args]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "export", state: "queued", dir: d) }
            status = "导出已开始"
            justExported = nil; justExportedPaths = nil
        } catch {
            alert = "导出：\(error.localizedDescription)"
        }
    }

    /// 左栏一键清空历史工程列表（若当前正打开工程则只保留当前这一个；若列表只剩当前工程再点则连当前一起关闭清空，不删磁盘文件）
    func clearRecentList() {
        if let cur = dir, recent.count > 1 {
            recent = [cur]
            status = "已清除历史工程列表（保留当前打开镜头）"
        } else {
            player.unload()
            recent = []
            dir = nil; data = nil; plan = nil; upscalePlan = nil
            status = "工程列表已清空"
        }
        UserDefaults.standard.set(recent, forKey: "recent")
    }

    // MARK: MCP 连接状态、人脸涂绿、抠像、审片

    func refreshConnectStatus() async {
        engine.installEntry()
        var r: [String: Any]? = try? engine.json(await engine.get("/connect/plan", ["entry": entryPath]))
        if r == nil {
            let (_, out) = await runProcess(entryPath, ["connect", "--show"])
            if let d = out.data(using: .utf8), let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] { r = j }
        }
        guard let r else { return }
        connectPlan = r
        let sum = r["摘要"] as? [String: Any]
        connectedAgents = sum?["已连简称"] as? [String] ?? []
        if let online = r["在线智能体"] as? [String: Any] {
            var newestTs = -1.0
            for (k, val) in online where k != "Peter" {
                if !activeAgents.contains(k) { activeAgents.append(k) }
                if let info = val as? [String: Any] {
                    let ts = info["时间戳"] as? Double ?? 0
                    let act = info["动作"] as? String ?? "在线"
                    if ts > newestTs {
                        newestTs = ts
                        currentAgentUsage = (k, act)
                    }
                }
            }
        }
    }

    func refreshFace() async {
        guard let d = dir else { facePeople = []; facePaths = []; return }
        guard let r = try? engine.json(await engine.get("/face/paths", ["dir": d])),
              let arr = r["人"] as? [[String: Any]] else { facePeople = []; facePaths = []; return }
        facePeople = arr.compactMap { p in
            guard let id = p["编号"] as? Int else { return nil }
            let paint = p["涂"] as? Bool ?? true
            let rng = (p["帧"] as? [Int]) ?? (p["帧范围"] as? [Int]) ?? [0, max(0, N - 1)]
            return FacePersonSummary(编号: id, 涂: paint, 帧范围: rng, 大小: p["大小"] as? String)
        }
        let pathArr = (r["路径"] as? [[String: Any]]) ?? []
        facePaths = pathArr.compactMap { p in
            guard let id = p["编号"] as? Int, let start = p["起"] as? Int,
                  let rawElls = p["椭圆"] as? [[Any]] else { return nil }
            let ells: [[Double]] = rawElls.map { row in
                row.compactMap { ($0 as? Double) ?? ($0 as? Int).map(Double.init) }
            }
            return FaceTrackPath(编号: id, 涂: p["涂"] as? Bool ?? true, 起: start, 椭圆: ells)
        }
        maskTick += 1
    }

    func runFaceDetect(inBox: Bool, renderFull: Bool = false) async {
        guard let d = dir else { return }
        var args: [String: Any] = ["render": renderFull]
        let useBox = inBox ? selBox : nil
        if let b = useBox { args["box"] = b }
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "face", "source": "Peter", "args": args]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "face", state: "queued", dir: d) }
            status = useBox != nil ? "正在导出框内逐帧找脸（高精度多尺度）…" : "正在全画面逐帧找脸（高精度多尺度）…"
        } catch { alert = "人脸涂绿：\(error.localizedDescription)" }
    }

    func setFacePerson(_ id: Int? = nil, paint: Bool? = nil, size: String? = nil) async {
        var a: [String: Any] = [:]
        if let id { a["person"] = id }
        if let paint { a["paint"] = paint }
        if let size { a["size"] = size }
        await cmd("face_set", a)
        await refreshFace()
    }

    func setAllFacePaint(_ paint: Bool) async {
        for p in facePeople where p.涂 != paint {
            await cmd("face_set", ["person": p.编号, "paint": paint])
        }
        await refreshFace()
    }

    func runFaceRender() async {
        guard let d = dir else { return }
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "face_render", "source": "Peter", "args": [:]]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "face_render", state: "queued", dir: d) }
            status = "正在出整幅绿脸视频（H.265 10 位）…"
        } catch { alert = "绿脸出片：\(error.localizedDescription)" }
    }

    func refreshKeyingStatus() async {
        guard let r = try? engine.json(await engine.get("/keying/status")) else { return }
        keyingStatus = r
    }

    func pickKeyColor(at p: CGPoint) async {
        pickingKeyColor = false
        guard let d = dir else { return }
        do {
            let r = engine.json(try await engine.get("/keying/pick", ["dir": d, "n": "\(frame)", "x": "\(p.x)", "y": "\(p.y)"]))
            if let rgb = r["幕色"] as? [Double], rgb.count == 3 {
                pickedKeyRGB = rgb
                pickedKeyHex = r["hex"] as? String
                status = "已吸取幕色 \(pickedKeyHex ?? "")"
                await refreshKeyPreview(screenMode: "吸管自选", rgb: rgb, low: 0.05, high: 0.96, despill: 0.97)
            }
        } catch {
            alert = "吸管取色：\(error.localizedDescription)"
        }
    }

    func refreshKeyPreview(screenMode: String, rgb: [Double]?, low: Double, high: Double, despill: Double) async {
        guard let d = dir else { return }
        keyPreviewBusy = true; defer { keyPreviewBusy = false }
        let scr: String
        if screenMode == "吸管自选", let c = rgb ?? pickedKeyRGB, c.count == 3 {
            scr = "\(c[0]),\(c[1]),\(c[2])"
        } else if screenMode == "自动蓝幕" {
            scr = "自动蓝幕"
        } else {
            scr = "自动绿幕"
        }
        guard let (png, h) = try? await engine.getWithHeaders("/keying/preview",
                                                              ["dir": d, "n": "\(frame)", "screen": scr,
                                                               "low": "\(low)", "high": "\(high)", "despill": "\(despill)"]),
              let im = NSImage(data: png) else { return }
        keyPreviewImage = im
        if screenMode != "吸管自选", let xs = h["x-screen"]?.split(separator: ",").compactMap({ Double($0) }), xs.count == 3 {
            pickedKeyRGB = xs
        }
    }

    func runKeyBuild(name: String, engineKind: String, screenMode: String, rgb: [Double]?, low: Double, high: Double,
                     protectPerson: Bool, shrink: Int, solidMask: String?) async {
        guard let d = dir else { return }
        let bgParam: Any = (screenMode == "吸管自选") ? (rgb ?? pickedKeyRGB ?? [0.0, 0.75, 0.12]) : screenMode
        var params: [String: Any] = ["种类": "抠像", "引擎": engineKind, "幕色": bgParam,
                                     "低阈": low, "高阈": high, "人物保护": protectPerson, "实心内缩": shrink]
        if let s = solidMask, !s.isEmpty { params["实心遮罩"] = [s] }
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "asset", "source": "Peter",
                                                               "args": ["name": name, "params": params]]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "asset", state: "queued", dir: d) }
            status = "正在运行\(engineKind == "Fusion" ? " Fusion Delta Keyer " : "内置多色发丝")抠像（\(name)）…"
        } catch { alert = "抠像：\(error.localizedDescription)" }
    }

    func renderTransparentKey(keyAsset: String, despill: Double, remap: [Double]?) async {
        guard dir != nil else { return }
        // 透明出片要求停用补丁与工序：自动处理（一步步可撤销）
        for (i, p) in patches.enumerated() where !p.停用 {
            await cmd("param_set", ["path": "补丁.\(i).停用", "value": true])
        }
        for o in data?.工序 ?? [] where !o.停用 {
            await cmd("op_set", ["op": o.编号, "enabled": false])
        }
        var outSpec: [String: Any] = ["方式": "透明", "抠像": keyAsset, "边缘仿色": despill, "ProRes": "4444"]
        if let rm = remap { outSpec["透明度重映射"] = rm }
        guard await cmd("param_set", ["path": "出片", "value": outSpec]) != nil else { return }
        await renderFull()
    }

    func runQC(video: String? = nil) async {
        guard let d = dir else { return }
        var args: [String: Any] = [:]
        if let v = video, !v.isEmpty { args["video"] = v }
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "qc", "source": "Peter", "args": args]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "qc", state: "queued", dir: d) }
            status = "正在审片（量跳变、漂移、接缝、越界改动）…"
        } catch { alert = "审片：\(error.localizedDescription)" }
    }

    func loadLatestQC() {
        latestQC = nil; latestQCSuspects = []
        guard let d = dir, let vs = data?.成片, !vs.isEmpty else { return }
        for v in vs.reversed() {
            let f = d + "/" + (v.文件 as NSString).deletingPathExtension + "_审片.json"
            guard let raw = FileManager.default.contents(atPath: f),
                  let j = try? JSONSerialization.jsonObject(with: raw) as? [String: Any] else { continue }
            latestQC = j
            let arr = j["可疑"] as? [[String: Any]] ?? []
            latestQCSuspects = arr.enumerated().compactMap { idx, it in
                let kind = it["种类"] as? String ?? "可疑"
                let reg = it["区域"] as? String ?? ""
                let peak = it["峰值帧"] as? Int ?? (it["帧"] as? Int ?? ((it["范围"] as? [Int])?.first ?? 0))
                let rng = it["范围"] as? [Int] ?? [peak, peak]
                let note = it["说明"] as? String ?? "\(kind)（\(reg)）"
                return QCSuspect(id: "\(idx)_\(peak)_\(kind)", 种类: kind, 区域: reg, 峰值帧: peak, 范围: rng, 说明: note)
            }
            break
        }
    }

    func installDepthInTerminal() {
        engine.installEntry()
        let quoted = "'" + entryPath.replacingOccurrences(of: "'", with: "'\\''") + "'"
        let src = "tell application \"Terminal\"\nactivate\ndo script \"\(quoted) depth setup\"\nend tell"
        NSAppleScript(source: src)?.executeAndReturnError(nil)
        status = "已在终端启动深度环境安装，装好后回来点「重新检查」即可"
    }

    /// 原片第 n 帧的一块（全分辨率，PNG）
    func fullRes(_ roi: CGRect, frame n: Int) async -> Data? {
        guard let d = dir else { return nil }
        let r = "\(Int(roi.minX)),\(Int(roi.minY)),\(Int(roi.width)),\(Int(roi.height))"
        return try? await engine.get("/frame", ["dir": d, "layer": "orig", "n": "\(n)", "roi": r, "max_side": "0"])
    }

    // MARK: 补丁与合成

    func refreshStatus() async {
        guard let d = dir, let r = try? engine.json(await engine.get("/project/status", ["dir": d])) else { return }
        problems = r["还差"] as? [String] ?? []
        let rawOps = r["待信任工序"] as? [[String: Any]] ?? []
        untrustedOps = rawOps.map { item in
            item.reduce(into: [String: String]()) { $0[$1.key] = "\($1.value)" }
        }
        missing = r["找不到"] as? [String] ?? []
        relocated = (r["搬家找回"] as? [[String: Any]])?.count ?? 0
    }

    func trustOp(_ item: [String: String]) async {
        guard let d = dir, let kind = item["种类"], let sha = item["sha256"] else { return }
        let file = item["文件"] ?? "工序/\(kind.dropFirst(3)).py"
        let al = NSAlert()
        al.alertStyle = .warning
        al.messageText = "确认信任并允许执行试验工序脚本？"
        al.informativeText = "工序：\(kind)\n脚本：\(file)\nSHA-256：\(sha)\n\n该脚本将在渲染样张与成片时作为 Python 代码执行。请先查看代码确认无害；脚本一旦修改，哈希变化后需重新确认。"
        al.addButton(withTitle: "信任并允许执行")
        al.addButton(withTitle: "在访达中查看脚本")
        al.addButton(withTitle: "取消")
        let resp = al.runModal()
        if resp == .alertSecondButtonReturn {
            revealInFinder(file)
            return
        }
        guard resp == .alertFirstButtonReturn else { return }
        do {
            _ = try await engine.post("/ops/trust", ["dir": d, "kind": kind, "sha256": sha, "source": "Peter"])
            status = "已确认信任 \(kind)（\(sha.prefix(12))…）"
            await refreshStatus()
        } catch {
            alert = "确认信任失败：\(error.localizedDescription)"
        }
    }

    /// 打包交接：先列出工程外待拷入的源文件路径请用户确认，再拷进工程文件夹
    func pack() async {
        guard let d = dir else { return }
        do {
            let pr = engine.json(try await engine.get("/project/pack_plan", ["dir": d]))
            let items = pr["计划"] as? [[String: Any]] ?? []
            if items.isEmpty {
                status = "所有文件都已在工程文件夹内，无需打包"
                return
            }
            let lines = items.map { m in
                "• \(m["何处"] ?? "")：\(m["源"] ?? "")\n  → \(m["到"] ?? "")"
            }.joined(separator: "\n")
            let al = NSAlert()
            al.messageText = "确认将以下外部媒体拷入工程文件夹？"
            al.informativeText = "请核对外部路径均属于当前镜头媒体文件：\n\n\(lines)"
            al.addButton(withTitle: "确认打包")
            al.addButton(withTitle: "取消")
            guard al.runModal() == .alertFirstButtonReturn else { return }
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "pack", "source": "Peter", "args": [:]]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "pack", state: "queued", dir: d) }
            status = "正在打包…"
        } catch { alert = "打包交接：\(error.localizedDescription)" }
    }

    /// 导入补丁（Flow 多段一起选，按文件名排；认补丁时按画面再对一遍段），导入后马上一键求解
    func importPatches(_ urls: [URL]) async {
        guard dir != nil else { alert = "先打开或新建一个工程"; return }
        let files = urls.map(\.path).sorted { $0.localizedStandardCompare($1) == .orderedAscending }
        guard !files.isEmpty else { return }
        guard let r = await cmd("patch_import", ["files": files]), let i = r["补丁"] as? Int else { return }
        selPatch = i
        status = "已导入 \(files.count) 个文件，求解中…"
        await solve(i)
    }

    func solve(_ i: Int) async {
        guard let d = dir else { return }
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "solve", "source": "Peter", "args": ["patch": i]]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "solve", state: "queued", dir: d) }
        } catch {
            alert = "一键求解：\(error.localizedDescription)"
        }
    }

    /// 渲样张：开头、四分点、结尾，加上当前这一帧
    func renderSamples() async {
        guard let d = dir else { return }
        let fr = Array(Set([0, N / 4, N / 2, 3 * N / 4, N - 1, frame])).sorted()
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "samples", "source": "Peter", "args": ["frames": fr]]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "samples", state: "queued", dir: d) }
            status = "正在渲样张：第 \(fr.map(String.init).joined(separator: "、")) 帧"
        } catch {
            alert = "渲样张：\(error.localizedDescription)"
        }
    }

    /// 带步骤的样张（当前帧）：每道工序之后的画面和证据图存在 样张/任务号/（f帧_步N.png、f帧_证据N_名字.png）
    func renderSteps() async {
        guard let d = dir else { return }
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "samples", "source": "Peter", "args": ["frames": [frame], "steps": true]]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "samples", state: "queued", dir: d) }
            status = "正在渲第 \(frame) 帧带步骤的样张"
        } catch {
            alert = "渲样张：\(error.localizedDescription)"
        }
    }

    func renderFull() async {
        guard let d = dir else { return }
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "full", "source": "Peter"]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "full", state: "queued", dir: d) }
            justRendered = nil
            status = "正在出成片（H.265 10 位）…"
        } catch {
            alert = "出成片：\(error.localizedDescription)"
        }
    }

    // MARK: 预览、审核（人工审核：软件定替换区，人整段看一遍，不对的地方用笔刷改）

    func loadPreview() async {
        guard let d = dir else { preview = nil; return }
        let data = try? await engine.get("/project/preview", ["dir": d])
        preview = data.flatMap { try? JSONDecoder().decode(PreviewInfo.self, from: $0) }
        if preview?.预览?.存在 != true && layer == .preview { layer = .orig }
    }

    func renderPreview() async {
        guard let d = dir else { return }
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "preview", "source": "Peter", "args": [:]]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "preview", state: "queued", dir: d) }
        } catch {
            alert = "出预览：\(error.localizedDescription)"
        }
    }

    /// 播放器换成预览片（停在现在这一帧）
    func showPreview() async {
        guard let pd = data, let pv = preview?.预览, pv.存在 == true else { layer = .orig; return }
        let (num, den) = Geometry.fps(pd.原片.帧率)
        do {
            let item = try await Media.item(url: URL(fileURLWithPath: pv.文件), offset: 0, num: num, den: den,
                                            audio: pd.音频.map { URL(fileURLWithPath: $0) }, audioStart: pd.音频起点 ?? 0)
            let keep = frame
            player.load(item: item, fps: pd.原片.帧率, frames: pd.原片.帧数)
            playingPreview = true; proxySize = CGSize(width: pd.原片.宽, height: pd.原片.高)
            frame = 0
            if let j = jumpAfterPreview { seek(j); jumpAfterPreview = nil }      // 改完替换区重出的：跳回那一段开头前 1 秒
            else if keep > 0 { seek(keep) }
            status = preview?.fresh == true ? "空格播放；哪里不对按 Q"
                                            : "这条预览是改设置之前出的（旧了）：点「重出预览」"
        } catch {
            alert = "预览打不开：\(error.localizedDescription)"
            layer = .orig
        }
    }

    /// 切层：进出「预览」要换播放器里的片子
    func layerChanged(from old: Layer, to new: Layer) async {
        if new == .preview { await showPreview() }
        else if old == .preview && playingPreview { playingPreview = false; await loadMedia() }
    }

    var jumpAfterPreview: Int?           // 「改完了，重出预览」：新预览出来后跳到这一帧

    /// 「这里有问题」（Q）：停下，切到改替换区，范围设成这一帧前后 1 秒
    func reportProblem() {
        guard let p = patch, !p.替换区.isEmpty else { status = "先导入补丁、一键求解出替换区"; return }
        player.player.pause()
        let s = Int(fps.rounded()), n = frame
        regionRange = [max(0, n - s), min(N - 1, n + s)]; regionFollow = false
        tool = .region
        status = "改第 \(regionRange![0])–\(regionRange![1]) 帧的替换区"
    }

    /// 「改完了，重出预览」：退出改替换区，重出预览，出来后跳到这一段开头前 1 秒
    func finishRegionEdit() async {
        tool = .select
        jumpAfterPreview = max(0, (regionRange?[0] ?? frame) - Int(fps.rounded()))
        await renderPreview()
        status = "重出预览中…"
    }

    func reviewOK() async {
        guard let pv = preview?.预览, preview?.fresh == true else { status = "预览旧了：先重出预览、看一遍"; return }
        await cmd("review_mark", ["preview_job": pv.任务 ?? "", "fingerprint": pv.指纹 ?? ""])
        await loadPreview()
        status = "已审核，可以出成片"
    }

    /// 改替换区画完一笔（松开鼠标）：加（⇧ = 减）到选中补丁的替换区上，范围按卡片上选的
    func addRegionStroke(_ d: Drag) async {
        guard patch != nil, !d.points.isEmpty else { status = "先导入补丁、一键求解出替换区，再用笔刷改"; return }
        var args: [String: Any] = ["patch": selPatch,
                                   "stroke": ["粗": brushSize, "擦": d.erase, "点": d.points.map { [Double($0.x), Double($0.y)] }]]
        if regionFollow {                        // 跟着人动：这一帧画的笔画合成一项，点「开始跟踪」交给 SAM 2
            lastRegionStroke = ((data?.版本 ?? 0) + 1, d)
            if await cmd("region_track_stroke", ["patch": selPatch, "frame": frame, "stroke": args["stroke"]!, "model": trackModel]) == nil { lastRegionStroke = nil; return }
            status = (d.erase ? "擦出" : "圈进") + "一笔（第 \(frame) 帧），画好点「开始跟踪」"
            return
        }
        if let r = regionRange { args["frames"] = r }
        lastRegionStroke = ((data?.版本 ?? 0) + 1, d)
        if await cmd("region_stroke_add", args) == nil { lastRegionStroke = nil; return }
        status = (d.erase ? "替换区减一笔" : "替换区加一笔")
            + (regionRange.map { "，只改第 \($0[0])–\($0[1]) 帧" } ?? "，整段") + "。这一帧马上换成新效果，整段预览在后台重出"
        schedulePreviewRefresh()
    }

    // MARK: 即时画面（画完替换区马上看这一帧；整段预览在后台重出）
    /// 要不要在画面上盖「这一帧按现在设置合成的」：停着、在改替换区或看的预览旧了
    var wantsInstant: Bool {
        !playing && patch != nil && (tool == .region || showRaw || (layer == .preview && preview?.fresh != true))
    }
    var instantKey: String { "\(frame)|\(data?.版本 ?? -1)|\(showRaw)" }
    var showRaw = false                  // 看「处理前」（不调色、不调清晰度）

    func instantImage(frame n: Int) async -> (Data, CGRect)? {
        guard let d = dir else { return nil }
        guard let (png, h) = try? await engine.getWithHeaders("/frame/compose", ["dir": d, "n": "\(n)", "raw": showRaw ? "1" : "0"]),
              let r = h["x-rect"]?.split(separator: ",").compactMap({ Double($0) }), r.count == 4 else { return nil }
        return (png, CGRect(x: r[0], y: r[1], width: r[2], height: r[3]))
    }

    /// 引擎先把即时画面要的预扫做好（第1镜 2560×1440 第一次 14 秒，之后一帧 0.6 秒）：打开工程、求解完就做，第一笔不用等
    func warmInstant() {
        guard patch != nil else { return }
        let n = frame
        Task.detached(priority: .background) { [weak self] in _ = await self?.instantImage(frame: n) }
    }

    private var previewRefresh: Task<Void, Never>?
    /// 停笔 2 秒后整段预览在后台重出（出好了换上，停在原来那一帧）
    func schedulePreviewRefresh() {
        previewRefresh?.cancel()
        previewRefresh = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            guard let self, !Task.isCancelled, self.running("preview") == nil else { return }
            await self.renderPreview()
        }
    }

    /// 改过的替换区第 n 帧的轮廓
    func fetchOutline(patch i: Int, frame n: Int) async {
        guard let d = dir, let rev = data?.版本, patches.indices.contains(i) else { return }
        let key = "\(i)|\(rev)|\(patches[i].editKey(n))"
        if outlines[key] != nil { return }
        guard let r = try? engine.json(await engine.get("/region/outline", ["dir": d, "patch": "\(i)", "n": "\(n)"])), dir == d else { return }
        func pts(_ v: Any?) -> [[CGPoint]] { ((v as? [[[Double]]]) ?? []).map { $0.map { CGPoint(x: $0[0], y: $0[1]) } } }
        if outlines.count > 3000 { outlines = outlines.filter { $0.key.split(separator: "|").dropFirst().first == Substring("\(rev)") } }
        outlines[key] = RegionOutline(inner: pts(r["内"]), outer: pts(r["外"]))
        if let l = lastRegionStroke, rev >= l.rev { lastRegionStroke = nil }
        maskTick += 1
    }

    func outline(for i: Int, frame n: Int) -> RegionOutline? {
        guard let rev = data?.版本, patches.indices.contains(i) else { return nil }
        return outlines["\(i)|\(rev)|\(patches[i].editKey(n))"]
    }

    /// M：看预览时开关遮罩；别的层开关替换区
    func toggleMask() {
        if layer == .preview { showMask.toggle(); if showMask { prefetchOutlines() } } else { showRegion.toggle() }
    }

    /// F：全屏看（隐藏侧栏、卡片、工具条；时间轴移到底部才出来）；Esc 退出
    func toggleFullscreen(_ on: Bool? = nil) {
        fullscreen = on ?? !fullscreen
        if let w = NSApp.windows.first(where: { $0.isVisible && $0.canBecomeMain }), w.styleMask.contains(.fullScreen) != fullscreen { w.toggleFullScreen(nil) }
        needsFit = !userZoomed
    }

    private var outlinePrefetch: Task<Void, Never>?
    /// 改过替换区（尤其跟着人动，每帧形状不一样）的补丁：后台把每一帧的轮廓都取来，播放时遮罩跟着画
    func prefetchOutlines() {
        outlinePrefetch?.cancel()
        guard let rev = data?.版本 else { return }
        let ids = patches.indices.filter { patches[$0].hasEdits && !patches[$0].停用 }
        guard !ids.isEmpty else { return }
        let start = frame, n = N
        outlinePrefetch = Task { [weak self] in
            for k in 0..<n {
                for i in ids {
                    guard let self, !Task.isCancelled, self.data?.版本 == rev else { return }
                    await self.fetchOutline(patch: i, frame: (start + k) % n)
                }
            }
        }
    }

    /// 穿帮风险图（一键求解存的灰度 PNG）
    func riskImage(_ path: String) -> CGImage? {
        if let im = riskImages[path] { return im }
        guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
              let im = CGImageSourceCreateImageAtIndex(src, 0, nil) else { return nil }
        riskImages[path] = im
        return im
    }

    /// 这一帧还没跟踪的「跟着人动」项
    var pendingTrack: RegionTrack? { patch?.跟踪修改.first { $0.帧 == frame && ($0.跟踪 == nil || $0.stale) } }

    func regionTrack(_ item: Int) async {
        guard let d = dir else { return }
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "region_track", "source": "Peter", "args": ["patch": selPatch, "item": item]]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "region_track", state: "queued", dir: d) }
            status = "正在跟踪…"
        } catch { alert = "跟踪：\(error.localizedDescription)" }
    }

    func clearRegionEdits(_ range: [Int]?, all: Bool = false) async {
        await cmd("region_stroke_clear", ["patch": selPatch, "frames": all ? "全部" : (range.map { $0 as Any } ?? NSNull())])
    }

    func loadSamples() async {
        guard let d = dir else { samples = nil; return }
        let data = try? await engine.get("/project/samples", ["dir": d])
        samples = data.flatMap { try? JSONDecoder().decode(SamplesInfo.self, from: $0) }
        if samples == nil && layer != .orig { layer = .orig }
    }

    /// 样张层的图（成片样张 / 差分），工作区那一块，全分辨率 PNG
    func sampleImage(_ l: Layer, frame n: Int) async -> (Data, CGRect)? {
        guard let d = dir, let w = samples?.workRect, l != .orig else { return nil }
        let roi = "\(Int(w.minX)),\(Int(w.minY)),\(Int(w.width)),\(Int(w.height))"
        guard let data = try? await engine.get("/frame", ["dir": d, "layer": l == .sample ? "sample" : "diff", "n": "\(n)",
                                                          "roi": roi, "max_side": "0"]) else { return nil }
        return (data, w)
    }

    func jumpSample(_ dirn: Int) {
        guard let fs = samples?.帧 else { return }
        if let n = (dirn > 0 ? fs.first { $0 > frame } : fs.last { $0 < frame }) { seek(n) }
    }

    func openFolder(_ rel: String) {
        guard let d = dir else { return }
        let u = URL(fileURLWithPath: d + "/" + rel, isDirectory: true)
        try? FileManager.default.createDirectory(at: u, withIntermediateDirectories: true)
        // 自动定位并高亮选中该目录下最新生成的文件，让用户一眼看到是哪几个文件
        var targets: [URL] = []
        if rel == "提升画质" {
            if let fs = justUpscaled?["文件"] as? [String], !fs.isEmpty {
                targets = fs.map { URL(fileURLWithPath: ($0 as NSString).isAbsolutePath ? $0 : d + "/" + $0) }
            } else if let fs = data?.提升画质记录?.last?.文件, !fs.isEmpty {
                targets = fs.map { URL(fileURLWithPath: ($0 as NSString).isAbsolutePath ? $0 : d + "/" + $0) }
            }
        } else if rel == "成片" {
            if let f = justRendered {
                targets = [URL(fileURLWithPath: (f as NSString).isAbsolutePath ? f : d + "/" + f)]
            } else if let f = data?.成片?.last?.文件 {
                targets = [URL(fileURLWithPath: d + "/" + f)]
            }
        } else if rel == "样张", let sdir = samples?.目录 {
            targets = [URL(fileURLWithPath: (sdir as NSString).isAbsolutePath ? sdir : d + "/" + sdir)]
        }
        targets = targets.filter { FileManager.default.fileExists(atPath: $0.path) }
        if !targets.isEmpty {
            NSWorkspace.shared.activateFileViewerSelecting(targets)
        } else {
            NSWorkspace.shared.open(u)
        }
    }

    // MARK: 视图

    func fit() {
        guard viewSize.width > 10, viewSize.height > 10 else { return }
        zoom = min(viewSize.width / CGFloat(W), viewSize.height / CGFloat(H)) * 0.96
        offset = CGPoint(x: (viewSize.width - CGFloat(W) * zoom) / 2, y: (viewSize.height - CGFloat(H) * zoom) / 2)
        needsFit = false; userZoomed = false
    }

    /// 100%：原片一个像素 = 屏幕一个像素，以视图中心为准
    func actualSize() { zoomAround(CGPoint(x: viewSize.width / 2, y: viewSize.height / 2), to: 1 / backing) }

    func zoomAround(_ p: CGPoint, to z: CGFloat) {
        let fitZ = min(viewSize.width / CGFloat(W), viewSize.height / CGFloat(H))
        let nz = max(fitZ * 0.2, min(64, z))
        offset = CGPoint(x: p.x - (p.x - offset.x) * nz / zoom, y: p.y - (p.y - offset.y) * nz / zoom)
        zoom = nz; userZoomed = true
    }

    func toImage(_ p: CGPoint) -> CGPoint { CGPoint(x: (p.x - offset.x) / zoom, y: (p.y - offset.y) / zoom) }
    func toView(_ r: CGRect) -> CGRect {
        CGRect(x: offset.x + r.minX * zoom, y: offset.y + r.minY * zoom, width: r.width * zoom, height: r.height * zoom)
    }

    func seek(_ n: Int) { player.player.pause(); player.seek(n) }

    /// 拖播放头：指针马上跟着鼠标走，画面跳转在后台合并着做
    func scrub(_ n: Int) {
        let n = max(0, min(N - 1, n))
        player.player.pause()
        frame = n
        player.seek(n)
    }

    func timecode(_ n: Int) -> String { Geometry.timecode(n, fps: fps, start: original?.时间码) }

    /// 叠加层要用到的状态（读一遍就登记了观察；任何一个变了就重画）
    func overlayState() -> Int {
        var h = Hasher()
        h.combine(data?.版本); h.combine(frame); h.combine(selBox); h.combine(selBlock); h.combine(drag?.rect.debugDescription)
        h.combine(zoom); h.combine(offset.x); h.combine(offset.y); h.combine(blockOpacity); h.combine(tool.rawValue)
        h.combine(drag?.kind == nil); h.combine(playing)
        h.combine(layer.rawValue); h.combine(showRegion); h.combine(selPatch); h.combine(samples?.目录); h.combine(samples?.帧.count)
        h.combine(maskTick); h.combine(drag?.points.count); h.combine(brushSize); h.combine(tool == .brush || tool == .region ? hover?.debugDescription : nil)
        h.combine(showRisk); h.combine(playingPreview); h.combine(preview?.fresh); h.combine(showRaw)
        h.combine(inspectorMode.rawValue); h.combine(pickingKeyColor); h.combine(data?.upscale.模糊笔画?.count)
        h.combine(data?.upscale.模糊跟踪?.指纹); h.combine(upscaleBlurMasks.count)
        h.combine(facePaths.count); h.combine(facePeople)
        return h.finalize()
    }

    // MARK: 键盘、颜色块

    func setInOut(isIn: Bool, clear: Bool = false) async {
        guard let b = selBox else { status = "先选一个导出框"; return }
        await cmd("box_set", ["box": b, isIn ? "in_frame" : "out_frame": clear ? NSNull() : frame as Any])
    }

    /// 设跟踪点：
    /// - 选中的是手画/点选遮罩，或尚未选颜色块，或选中的是人脸涂绿/外部遮罩块：在当前帧加 SAM 2 + 光流栓绳跟踪锚点（⇧ 点 = 排除点）
    /// - 选中的是普通矩形颜色块：引擎从这一帧往前往后光流跟踪，颜色块跟着平移
    func startTrack(at p: CGPoint, neg: Bool = false) async {
        guard let d = dir, let pd = data else { return }
        // ⇧/右键 = 排除点：不管现在选的是什么块、有没有绿点，都按遮罩跟踪点处理
        let useHandPoint = neg || (block == nil || block?.isHand == true || block?.isFace == true || block?.遮罩 != nil)
        if useHandPoint {
            var args: [String: Any] = ["frame": frame, "point": [Double(p.x), Double(p.y)], "neg": neg]
            if let c = block, c.isHand {
                args["block"] = c.编号
            } else {
                guard let b = pd.导出框.last(where: { $0.rect.contains(p) }) ?? box else {
                    status = "先按 B 画一个导出框，再在框内点选要遮罩跟踪的目标位置"
                    return
                }
                args["box"] = b.编号; args["color"] = newColor; selBox = b.编号
            }
            if let r = await cmd("hand_point_add", args), let id = r["颜色块"] as? Int {
                selBlock = id
                let posN = r["正点数"] as? Int ?? 1
                let negN = r["排除点数"] as? Int ?? 0
                let total = data?.导出框.flatMap(\.颜色块).first { $0.编号 == id }?.手画?.提示帧.values.reduce(0) { $0 + ($1.点?.count ?? 0) } ?? posN
                status = total == 0
                    ? "遮罩 \(id) 已记排除点（红 \(negN)）：再左键在目标上点至少一个绿色跟踪点，才能开始跟踪"
                    : "遮罩 \(id) 已记锚点（正点 \(posN) · 排除点 \(negN)）：可继续点选（⇧/右键=排除背景），点「开始跟踪」即锁定目标防跑偏"
            }
            return
        }
        tool = .select
        guard let c = selBlock else { status = "先选一块颜色块"; return }
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "track", "source": "Peter",
                                                              "args": ["block": c, "frame": frame, "point": [p.x, p.y]]]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "track", state: "queued", dir: d) }
            status = "正在跟踪…"
        } catch {
            alert = "跟踪：\(error.localizedDescription)"
        }
    }

    // MARK: 手画遮罩

    /// 画完一笔（松开鼠标）：
    /// - 若当前在「转深度」模式：加进「手涂模糊保护区」（画过的地方不转深度、只加高斯模糊，⇧ 擦除）
    /// - 否则在「打补丁」模式：选中的是手画遮罩就加到它上面，否则在导出框里新建一块（颜色 = 现在选的颜色）
    func addStroke(_ d: Drag) async {
        guard let pd = data, !d.points.isEmpty else { return }
        if inspectorMode == .depth {
            if (pd.upscale.路线 ?? "人头模糊") != "人头模糊" {
                await setUpscale(["路线": "人头模糊"])
            }
            let st: [String: Any] = ["粗": brushSize, "擦": d.erase, "点": d.points.map { [Double($0.x), Double($0.y)] }]
            if let r = await cmd("upscale_stroke_add", ["stroke": st, "frame": frame]), let n = r["笔数"] as? Int {
                upscaleBlurMasks.removeAll()
                await refreshUpscalePlan()
                status = d.erase ? "第 \(frame) 帧已擦除部分手涂模糊区（共 \(n) 笔），点「跟踪选区」即可更新逐帧跟踪"
                                 : "第 \(frame) 帧已手涂模糊区（共 \(n) 笔），点「跟踪选区」让选区逐帧跟着动"
            }
            return
        }
        var args: [String: Any] = ["frame": frame,
                                   "stroke": ["粗": brushSize, "擦": d.erase, "点": d.points.map { [Double($0.x), Double($0.y)] }]]
        if let c = block, c.isHand { args["block"] = c.编号 }
        else {
            if d.erase { status = "先选一块手画遮罩再擦"; return }
            let p = d.points[0]
            guard let b = pd.导出框.last(where: { $0.rect.contains(p) }) ?? box else { status = "先画导出框，遮罩要画在导出框里"; return }
            args["box"] = b.编号; args["color"] = newColor; selBox = b.编号
        }
        lastStroke = ((data?.版本 ?? 0) + 1, (args["block"] as? Int) ?? -1, d)
        if let r = await cmd("stroke_add", args), let id = r["颜色块"] as? Int {
            selBlock = id
            if lastStroke?.block == -1 { lastStroke?.block = id }
            if r["新建"] as? Bool == true { status = "新建手画遮罩 \(id)，画好点「跟踪」" }
            if let w = r["提醒"] as? String { status = w }
        } else { lastStroke = nil }
    }

    /// 手画遮罩跟踪：每个提示帧画的形状交给 SAM 2，往后往前逐帧跟（可撤销）
    func handTrack() async {
        guard let d = dir, let c = selBlock, block?.isHand == true else { status = "先选一块手画遮罩"; return }
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "hand", "source": "Peter", "args": ["block": c]]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "hand", state: "queued", dir: d) }
            status = "正在跟踪手画遮罩 \(c)…"
        } catch {
            alert = "手画遮罩跟踪：\(error.localizedDescription)"
        }
    }

    func clearStrokesHere() async {
        guard let c = selBlock else { return }
        await cmd("stroke_clear", ["block": c, "frame": frame])
    }

    func setMaskSpec(_ spec: [String: Any]) async {
        guard let c = selBlock else { return }
        await cmd("block_set", ["block": c, "mask": spec])
    }

    /// 后台把所有按遮罩涂 / 手画块每一帧的形状都取来（从当前帧往后绕一圈）：播放时遮罩跟着画（用户 10-21：播放时遮罩没了，只有暂停能看到）
    private var maskPrefetch: Task<Void, Never>?
    func prefetchMasks() {
        maskPrefetch?.cancel()
        guard let pd = data, let d = dir else { return }
        let ids = pd.导出框.flatMap(\.颜色块).filter { $0.遮罩 != nil || $0.isFace }.map(\.编号)
        guard !ids.isEmpty else { return }
        let rev = pd.版本, start = frame, n = N
        maskPrefetch = Task { [weak self] in
            for k in 0..<n {
                for id in ids {
                    guard let self, !Task.isCancelled, self.dir == d, self.data?.版本 == rev else { return }
                    await self.fetchMask(block: id, frame: (start + k) % n)
                }
            }
        }
    }

    private var blurMaskPrefetch: Task<Void, Never>?
    func prefetchUpscaleBlurMasks() {
        blurMaskPrefetch?.cancel()
        guard let pd = data, let d = dir, pd.upscale.模糊跟踪?.文件 != nil else { return }
        let rev = pd.版本, start = frame, n = N
        blurMaskPrefetch = Task { [weak self] in
            for k in 0..<n {
                guard let self, !Task.isCancelled, self.dir == d, self.data?.版本 == rev else { return }
                await self.fetchUpscaleBlurMask(frame: (start + k) % n)
            }
        }
    }

    func fetchUpscaleBlurMask(frame n: Int) async {
        guard let d = dir, let pd = data, pd.upscale.模糊跟踪?.文件 != nil else { return }
        let rev = pd.版本
        let mk = blurMaskKey
        if let m = upscaleBlurMasks[n], m.key == mk { return }
        guard let (png, h) = try? await engine.getWithHeaders("/upscale/blur_mask", ["dir": d, "n": "\(n)"]),
              let src = CGImageSourceCreateWithData(png as CFData, nil), let img = CGImageSourceCreateImageAtIndex(src, 0, nil),
              let cs = h["x-crop"]?.split(separator: ",").compactMap({ Double($0) }), cs.count == 4, dir == d else { return }
        upscaleBlurMasks[n] = MaskImage(rev: rev, key: mk, image: img, rect: CGRect(x: cs[0], y: cs[1], width: cs[2], height: cs[3]))
        if n == frame || playing { maskTick += 1 }
    }

    func runUpscaleBlurTrack() async {
        guard let d = dir else { return }
        do {
            let j = engine.json(try await engine.post("/job", ["dir": d, "type": "upscale_blur_track", "source": "Peter", "args": [String: Any]()]))
            if let id = j["id"] as? String { jobs[id] = JobInfo(id: id, type: "upscale_blur_track", state: "queued", dir: d) }
            status = "正在逐帧跟踪手涂模糊选区…"
        } catch { alert = "模糊选区跟踪：\(error.localizedDescription)" }
    }

    /// 某块第 n 帧的形状（灰度图 + 裁切），存进 masks
    func fetchMask(block id: Int, frame n: Int) async {
        guard let d = dir, let rev = data?.版本 else { return }
        let key = "\(id)|\(n)", mk = maskKeys[id] ?? "rev\(rev)"
        if let m = masks[key], m.key == mk { return }
        guard let (png, h) = try? await engine.getWithHeaders("/block/mask", ["dir": d, "block": "\(id)", "n": "\(n)"]),
              let src = CGImageSourceCreateWithData(png as CFData, nil), let img = CGImageSourceCreateImageAtIndex(src, 0, nil),
              let cs = h["x-crop"]?.split(separator: ",").compactMap({ Double($0) }), cs.count == 4, dir == d else { return }
        if masks.count >= 6000 {                                                         // 播放要每一帧都有：留得多，旧设置的先扔
            masks = masks.filter { k, m in Int(k.split(separator: "|").first ?? "").map { maskKeys[$0] == m.key } ?? false }
        }
        masks[key] = MaskImage(rev: rev, key: mk, image: img, rect: CGRect(x: cs[0], y: cs[1], width: cs[2], height: cs[3]))
        if let l = lastStroke, rev >= l.rev { lastStroke = nil }
        if n == frame || playing { maskTick += 1 }
    }

    func keyframeHere() async {
        guard let c = selBlock else { status = "先选一块颜色块"; return }
        await cmd("key_set", ["block": c, "frame": frame])
    }

    func removeKeyHere() async {
        guard let c = selBlock, block?.hasKey(at: frame) == true else { return }
        await cmd("key_remove", ["block": c, "frame": frame])
    }

    func fixBlock() async {
        guard let c = selBlock, let b = block else { return }
        let r = b.rect(at: frame)
        await cmd("block_set", ["block": c, "rect": [r.minX, r.minY, r.width, r.height]])
    }

    func jumpKey(_ dir: Int) {
        guard let ks = block?.keyFrames else { return }
        if let n = (dir > 0 ? ks.first { $0 > frame } : ks.last { $0 < frame }) { seek(n) }
    }

    func deleteSelected() async {
        if let c = selBlock { await cmd("block_remove", ["block": c]); selBlock = nil }
        else if let b = selBox { await cmd("box_remove", ["box": b]); selBox = data?.导出框.first?.编号 }
    }

    func setColor(_ c: String) async {
        newColor = c
        if let id = selBlock { await cmd("block_set", ["block": id, "color": c]) }
    }

    /// 在访达里打开 工程/导出 文件夹，并自动高亮选中刚导出的文件（或最新一批导出文件）
    func openExportFolder() {
        guard let d = dir else { return }
        let u = URL(fileURLWithPath: d + "/导出", isDirectory: true)
        try? FileManager.default.createDirectory(at: u, withIntermediateDirectories: true)
        var targets: [URL] = []
        if let ps = justExportedPaths, !ps.isEmpty {
            targets = ps.map { URL(fileURLWithPath: ($0 as NSString).isAbsolutePath ? $0 : d + "/" + $0) }
        } else if let fs = justExported, !fs.isEmpty {
            targets = fs.map { URL(fileURLWithPath: d + "/导出/" + $0) }
        } else if let segs = data?.导出档案.last?.段, !segs.isEmpty {
            targets = segs.map { URL(fileURLWithPath: d + "/" + $0.文件) }
        }
        targets = targets.filter { FileManager.default.fileExists(atPath: $0.path) }
        if !targets.isEmpty {
            NSWorkspace.shared.activateFileViewerSelecting(targets)
        } else {
            NSWorkspace.shared.open(u)
        }
    }

    func revealInFinder(_ rel: String) {
        guard let d = dir else { return }
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: d + "/" + rel)])
    }
}
