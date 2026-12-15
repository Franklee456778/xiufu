// 装机相关（分发版，团队成员各自电脑）：固定入口、连接智能体（Claude Code / Codex / Gemini CLI / Cursor / Claude Desktop）、缺 ffmpeg 时代装。
import SwiftUI
import AppKit

/// 固定入口：智能体客户端的 MCP 设置都指向它，程序挪了位置、升级了也不用重连
let entryPath = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/视频修复工具/bin/xiufu").path

extension EngineClient {
    /// 每次启动写一遍（内容没变就不动）：exec 程序包里（或开发版）的引擎
    func installEntry() {
        // 路径用单引号包（里面的单引号转成 '\''）：程序放在名字带 $( ) 或反引号的文件夹里时，双引号会把它当命令执行
        let quoted = "'" + enginePath.replacingOccurrences(of: "'", with: "'\\''") + "'"
        let body = "#!/bin/sh\n# 视频修复工具的固定入口（程序启动时自动写；指向程序包里的引擎）\nexec \(quoted) \"$@\"\n"
        let fm = FileManager.default
        if (try? String(contentsOfFile: entryPath, encoding: .utf8)) == body { return }
        try? fm.createDirectory(atPath: (entryPath as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
        try? body.write(toFile: entryPath, atomically: true, encoding: .utf8)
        try? fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: entryPath)
    }
}

/// 跑一个命令，返回（退出码，输出）；输出一行一行回调（装 ffmpeg 时给界面看进度）
func runProcess(_ path: String, _ args: [String], line: (@Sendable (String) -> Void)? = nil) async -> (Int32, String) {
    await withCheckedContinuation { k in
        let p = Process(); p.executableURL = URL(fileURLWithPath: path); p.arguments = args
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + (env["PATH"] ?? "/usr/bin:/bin")
        p.environment = env
        let pipe = Pipe(); p.standardOutput = pipe; p.standardError = pipe
        let buf = LockedBuffer()
        pipe.fileHandleForReading.readabilityHandler = { h in
            let d = h.availableData
            guard !d.isEmpty, let s = String(data: d, encoding: .utf8) else { return }
            buf.append(s)
            for l in s.split(separator: "\n") { line?(String(l)) }
        }
        p.terminationHandler = { p in
            pipe.fileHandleForReading.readabilityHandler = nil
            k.resume(returning: (p.terminationStatus, buf.text))
        }
        do { try p.run() } catch { k.resume(returning: (-1, "运行不了 \(path)：\(error.localizedDescription)")) }
    }
}

final class LockedBuffer: @unchecked Sendable {
    private var s = ""; private let l = NSLock()
    func append(_ t: String) { l.lock(); s += t; l.unlock() }
    var text: String { l.lock(); defer { l.unlock() }; return s }
}

// MARK: 连接智能体（MCP 直连）

struct ConnectSheet: View {
    @Environment(AppStore.self) var store
    @ViewState var plan: [String: Any] = [:]
    @ViewState var result = ""
    @ViewState var failedTarget: String? = nil
    @ViewState var expandedManual: Set<String> = []
    @ViewState var showGeneric = false
    @ViewState var busy = false

    static let targets: [(name: String, key: String, desc: String)] = [
        ("Claude Code", "claude", "终端 / IDE 里的 Claude Code 智能体"),
        ("Codex", "codex", "OpenAI Codex CLI / 编辑器智能体"),
        ("Gemini CLI", "gemini", "Google Gemini 终端智能体（~/.gemini/settings.json）"),
        ("Cursor", "cursor", "Cursor 编辑器内置 Agent（~/.cursor/mcp.json）"),
        ("Claude Desktop", "claude_desktop", "Claude 桌面客户端"),
    ]

    var body: some View {
        let summary = plan["摘要"] as? [String: Any] ?? [:]
        let connectedCount = summary["已连数量"] as? Int ?? 0
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                VStack(alignment: .leading, spacing: 3) {
                    Text("连接智能体（MCP 直连）").font(.title3.bold())
                    Text("点击「一键直连」自动写入对应客户端配置（原文件自动备份）。连接后左下角会实时显示连接与调用状态。")
                        .font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                }
                Spacer()
                Button {
                    Task { await apply("all", label: "全部常用客户端") }
                } label: {
                    Label("一键连接全部", systemImage: "bolt.horizontal.circle.fill")
                }
                .buttonStyle(DVButtonStyle(kind: .primary))
                .disabled(busy)
            }

            if !store.activeAgents.isEmpty {
                HStack(spacing: 6) {
                    Circle().fill(Theme.good).frame(width: 7, height: 7)
                    Text("当前会话活跃调用：" + store.activeAgents.joined(separator: " · "))
                        .font(.system(size: 12.5)).foregroundStyle(Theme.good)
                }
                .padding(.horizontal, 10).padding(.vertical, 6)
                .background(Theme.well, in: RoundedRectangle(cornerRadius: 6))
            }

            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    // T3 Code 专属直连卡片（底层三引擎一键同步 + T3 全局 MCP 一句话口令 / 设置指引，不直接改 ~/.t3/settings.json）
                    let ccOk = (plan["Claude Code"] as? [String: Any])?["已连好"] as? Bool == true
                    let cxOk = (plan["Codex"] as? [String: Any])?["已连好"] as? Bool == true
                    let gmOk = (plan["Gemini CLI"] as? [String: Any])?["已连好"] as? Bool == true
                    let t3Ready = ccOk && cxOk && gmOk
                    let showT3Manual = expandedManual.contains("t3")
                    let t3Prompt = "请调用 t3_mcp_server_update 把 xiufu 注册到 T3 Code 全局 MCP：name=\"xiufu\", command=\"\(entryPath)\", args=[\"mcp\"], env={\"XIUFU_SOURCE\":\"T3Code\"}, enabled=true"
                    VStack(alignment: .leading, spacing: 6) {
                        HStack(spacing: 8) {
                            Circle().fill(t3Ready ? Theme.good : Theme.warn).frame(width: 7, height: 7)
                            Text("T3 Code").font(.system(size: 14.5, weight: .semibold)).foregroundStyle(Theme.text)
                            if t3Ready { pill("三引擎已就绪", Theme.good) }
                            else { pill("推荐连接", Theme.warn) }
                            Text("Claude / Codex / Gemini 自动继承 + T3 全局 MCP").font(.system(size: 11.5)).foregroundStyle(Theme.text3).lineLimit(1)
                            Spacer()
                            Button(showT3Manual ? "收起指引" : "连接说明") {
                                if showT3Manual { expandedManual.remove("t3") } else { expandedManual.insert("t3") }
                            }.controlSize(.small).fixedSize()
                            Button("复制 T3 全局口令") {
                                NSPasteboard.general.clearContents()
                                NSPasteboard.general.setString(t3Prompt, forType: .string)
                                expandedManual.insert("t3")
                                result = "✓ 已复制 T3 全局注册口令：粘贴到任意 Full-Access 的 T3 Code 对话框发送即可全局注册"
                            }.controlSize(.small).fixedSize()
                            Button(t3Ready ? "重新同步" : "一键连 T3 三引擎") {
                                Task { await apply("all", label: "T3 Code（Claude / Codex / Gemini 三引擎）") }
                            }
                            .buttonStyle(DVButtonStyle(kind: t3Ready ? .normal : .primary))
                            .controlSize(.small).fixedSize()
                            .disabled(busy)
                        }
                        if showT3Manual {
                            let t3Manual = """
                            方式 1（最省事 · 底层自动继承）：点击右侧「一键连 T3 三引擎」，T3 Code 里的 Claude、Codex、Gemini 模型新开对话即自动挂载 xiufu。
                            方式 2（T3 全局 MCP 一句话注册）：点「复制 T3 全局口令」，粘贴到任意新建的 Full-Access T3 Code 对话窗口发送，智能体会自动调用 t3_mcp_server_update 注册（切勿手动改 ~/.t3 的 settings.json）。
                            方式 3（T3 Code 设置界面手动添加）：打开 T3 Code Settings → MCP Servers → Add Server：
                              Name:    xiufu
                              Command: \(entryPath)
                              Args:    mcp
                              Env:     XIUFU_SOURCE=T3Code
                            """
                            VStack(alignment: .leading, spacing: 5) {
                                Text(t3Manual)
                                    .font(.system(size: 12.5, design: .monospaced))
                                    .foregroundStyle(Theme.text2)
                                    .textSelection(.enabled)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                HStack {
                                    Button("复制 Command 路径") {
                                        NSPasteboard.general.clearContents()
                                        NSPasteboard.general.setString(entryPath, forType: .string)
                                        result = "已复制固定入口路径：\(entryPath)"
                                    }.controlSize(.mini)
                                    Button("复制 T3 全局口令") {
                                        NSPasteboard.general.clearContents()
                                        NSPasteboard.general.setString(t3Prompt, forType: .string)
                                        result = "已复制 T3 全局注册口令到剪贴板"
                                    }.controlSize(.mini)
                                }
                            }
                            .padding(8)
                            .background(Theme.well, in: RoundedRectangle(cornerRadius: 5))
                        }
                    }
                    .padding(10)
                    .background(Theme.card, in: RoundedRectangle(cornerRadius: 6))
                    .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(t3Ready ? Theme.good.opacity(0.45) : Theme.accent.opacity(0.45), lineWidth: 0.9))

                    ForEach(Self.targets, id: \.key) { item in
                        let p = plan[item.name] as? [String: Any] ?? [:]
                        let ok = p["已连好"] as? Bool == true
                        let installed = p["已安装"] as? Bool == true
                        let showManual = expandedManual.contains(item.key) || failedTarget == item.key
                        VStack(alignment: .leading, spacing: 6) {
                            HStack(spacing: 8) {
                                Circle().fill(ok ? Theme.good : (installed ? Theme.warn : Theme.text3)).frame(width: 7, height: 7)
                                Text(item.name).font(.system(size: 14.5, weight: .semibold)).foregroundStyle(Theme.text)
                                if ok { pill("已连好", Theme.good) }
                                else if installed { pill("本机已装 · 待连接", Theme.warn) }
                                Text(item.desc).font(.system(size: 11.5)).foregroundStyle(Theme.text3).lineLimit(1)
                                Spacer()
                                Button(showManual ? "收起指引" : "手动步骤") {
                                    if expandedManual.contains(item.key) { expandedManual.remove(item.key) }
                                    else { expandedManual.insert(item.key) }
                                }.controlSize(.small).fixedSize()
                                Button(ok ? "重新直连" : "一键直连") {
                                    Task { await apply(item.key, label: item.name) }
                                }
                                .buttonStyle(DVButtonStyle(kind: ok ? .normal : .primary))
                                .controlSize(.small).fixedSize()
                                .disabled(busy)
                            }
                            if let cfgPath = p["配置文件"] as? String {
                                Text("配置路径：\(cfgPath)").font(.system(size: 12, design: .monospaced)).foregroundStyle(Theme.text3)
                            }
                            if showManual {
                                VStack(alignment: .leading, spacing: 5) {
                                    if failedTarget == item.key {
                                        Label("自动写入未成功，请按以下清晰步骤手动完成：", systemImage: "exclamationmark.triangle.fill")
                                            .font(.system(size: 12.5, weight: .semibold)).foregroundStyle(Theme.warn)
                                    }
                                    let manual = p["手动步骤"] as? String ?? (p["做法"] as? String ?? "")
                                    Text(manual)
                                        .font(.system(size: 12.5, design: .monospaced))
                                        .foregroundStyle(Theme.text2)
                                        .textSelection(.enabled)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                    HStack {
                                        Button("复制手动配置内容") {
                                            NSPasteboard.general.clearContents()
                                            NSPasteboard.general.setString(manual, forType: .string)
                                            result = "已复制 \(item.name) 配置步骤到剪贴板"
                                        }.controlSize(.mini)
                                        if let cfgPath = p["配置文件"] as? String {
                                            Button("在访达中定位配置文件目录") {
                                                let dir = (cfgPath as NSString).deletingLastPathComponent
                                                try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
                                                NSWorkspace.shared.open(URL(fileURLWithPath: dir))
                                            }.controlSize(.mini)
                                        }
                                    }
                                }
                                .padding(8)
                                .background(Theme.well, in: RoundedRectangle(cornerRadius: 5))
                            }
                        }
                        .padding(10)
                        .background(Theme.card, in: RoundedRectangle(cornerRadius: 6))
                        .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(ok ? Theme.good.opacity(0.45) : Theme.stroke, lineWidth: 0.8))
                    }

                    // 通用客户端（Windsurf / 其他 MCP 客户端）
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text("其他客户端（Windsurf / 自定义 MCP）").font(.system(size: 14, weight: .semibold))
                            Spacer()
                            Button("复制命令") {
                                let cmd = summary["通用命令"] as? String ?? "\"\(entryPath)\" mcp"
                                NSPasteboard.general.clearContents(); NSPasteboard.general.setString(cmd, forType: .string)
                                result = "已复制 MCP 启动命令：\(cmd)"
                            }.controlSize(.mini)
                            Button("复制通用 JSON") {
                                let js = summary["通用JSON"] as? String ?? ""
                                NSPasteboard.general.clearContents(); NSPasteboard.general.setString(js, forType: .string)
                                result = "已复制通用 mcpServers JSON 到剪贴板"
                            }.controlSize(.mini)
                            Button(showGeneric ? "收起" : "展开查看") { showGeneric.toggle() }.controlSize(.mini)
                        }
                        if showGeneric, let js = summary["通用JSON"] as? String {
                            Text(js).font(.system(size: 12, design: .monospaced)).foregroundStyle(Theme.text2)
                                .textSelection(.enabled).padding(8).frame(maxWidth: .infinity, alignment: .leading)
                                .background(Theme.well, in: RoundedRectangle(cornerRadius: 5))
                        }
                    }
                    .padding(10)
                    .background(Theme.card, in: RoundedRectangle(cornerRadius: 6))
                    .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(Theme.stroke, lineWidth: 0.5))
                }
            }
            .frame(maxHeight: 390)

            if !result.isEmpty {
                Text(result).font(.callout).foregroundStyle(failedTarget == nil ? Theme.good : Theme.warn).textSelection(.enabled)
            }
            HStack {
                Text(connectedCount > 0 ? "已连接 \(connectedCount) 个客户端。新开智能体对话窗口即可直接操作视频修复工具。" : "尚未连接客户端，点击上方「一键直连」即可自动配置。")
                    .hint()
                Spacer()
                Button("关闭") { store.showConnect = false }.keyboardShortcut(.cancelAction)
            }
        }
        .padding(20).frame(width: 680)
        .task { await load() }
    }

    func load() async {
        store.engine.installEntry()
        await store.refreshConnectStatus()
        if !store.connectPlan.isEmpty {
            plan = store.connectPlan
        } else {
            let (_, out) = await runProcess(entryPath, ["connect", "--show"])
            if let d = out.data(using: .utf8), let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] { plan = j }
        }
    }

    func apply(_ t: String, label: String) async {
        busy = true; defer { busy = false }
        failedTarget = nil
        store.engine.installEntry()
        if let r = try? store.engine.json(await store.engine.post("/connect/apply", ["target": t, "entry": entryPath])),
           let p = r["计划"] as? [String: Any] {
            plan = p
            await store.refreshConnectStatus()
            result = "✓ \(label) 已成功连接（左下角状态已更新）"
            return
        }
        let (code, out) = await runProcess(entryPath, ["connect", t])
        if code == 0 {
            result = "✓ \(label) 已成功连接"
            await load()
        } else {
            failedTarget = t
            expandedManual.insert(t)
            result = "自动连接 \(label) 未成功：\(out.trimmingCharacters(in: .whitespacesAndNewlines))。已自动展开下方手动连接步骤。"
        }
    }
}

// MARK: 快捷键速查

struct ShortcutsSheet: View {
    @Environment(AppStore.self) var store
    static let groups: [(String, [(String, String)])] = [
        ("工具与画框", [
            ("V", "选择 / 移动框与颜色块"),
            ("B", "画导出框（像素级四角锁定）"),
            ("C", "画矩形颜色块"),
            ("T", "设跟踪点（左键点目标绿点，⇧/右键点排除背景红点）"),
            ("P", "手画遮罩 / 模糊区笔刷（⇧ 拖 = 橡皮，⌘ 滚轮 = 调粗细）"),
            ("R", "改替换区笔刷（涂 = 用补丁，⇧ 拖 = 留原片）"),
            ("Q", "这里有问题（停下并改当前帧前后 1 秒替换区）"),
        ]),
        ("播放与时间轴", [
            ("空格", "播放 / 暂停（按住空格拖画面 = 平移）"),
            ("J / K / L", "倒放 / 暂停 / 倍速快放"),
            ("← / →", "逐帧进退（按住 ⇧ = 跳 10 帧）"),
            ("Home / End", "跳到第一帧 / 最后一帧"),
            ("I / O", "设选中导出框入点 / 出点（⌥I / ⌥O 清掉）"),
        ]),
        ("关键帧、样张与视图", [
            ("⇧K", "给选中颜色块打关键帧"),
            ("[ / ]", "跳到上 / 下一个关键帧或提示帧"),
            (", / .", "跳到上 / 下一张样张帧"),
            ("M", "开关遮罩 / 替换区边线"),
            ("F / Esc", "全屏看片 / 退出全屏或取消当前工具"),
            ("⌘0 / ⌘1", "适合窗口 / 100% 原片像素 1:1"),
            ("⌘Z / ⇧⌘Z", "多级撤销 / 重做"),
            ("⌫ / ⌘⌫", "删除选中的颜色块或导出框"),
        ]),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("快捷键一览").font(.title3.bold())
                Spacer()
                Button("关闭") { store.showShortcuts = false }.keyboardShortcut(.cancelAction)
            }
            HStack(alignment: .top, spacing: 16) {
                ForEach(Self.groups, id: \.0) { title, items in
                    VStack(alignment: .leading, spacing: 7) {
                        Text(title).font(.system(size: 14, weight: .semibold)).foregroundStyle(Theme.text)
                        ForEach(items, id: \.0) { k, desc in
                            HStack(alignment: .top, spacing: 6) {
                                KeyBadge(k).frame(minWidth: 58, alignment: .trailing)
                                Text(desc).font(.system(size: 13)).foregroundStyle(Theme.text2)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
                    .background(Theme.card, in: RoundedRectangle(cornerRadius: 6))
                    .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(Theme.stroke, lineWidth: 0.5))
                }
            }
        }
        .padding(20).frame(width: 780)
    }
}

// MARK: 缺 ffmpeg 时代装

struct FFmpegSheet: View {
    @Environment(AppStore.self) var store
    @ViewState var log = ""
    @ViewState var busy = false

    var body: some View {
        let st = store.ffmpegStatus ?? [:]
        let brew = st["brew"] as? String
        VStack(alignment: .leading, spacing: 12) {
            Label("需要 ffmpeg", systemImage: "exclamationmark.triangle.fill").font(.title3.bold()).foregroundStyle(Theme.warn)
            Text("视频修复工具解码、导出、出片都用 ffmpeg（要带 H.265 编码器 libx265）。\(st["问题"] as? String ?? "")")
                .foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true)
            if brew != nil {
                Text("这台电脑有 Homebrew，可以替你装：brew install ffmpeg（几分钟）").font(.callout)
            } else {
                Text("这台电脑还没有 Homebrew：点「打开终端安装」，按提示输入开机密码，装完 Homebrew 会接着装 ffmpeg。装好后回来点「再检查」。").font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if !log.isEmpty {
                ScrollView { Text(log).font(.system(size: 12, design: .monospaced)).frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled) }
                    .frame(height: 140).padding(6).background(Theme.well, in: RoundedRectangle(cornerRadius: 6))
            }
            HStack {
                if busy { ProgressView().controlSize(.small) }
                Spacer()
                Button("以后再说") { store.ffmpegStatus = nil }
                Button("再检查") { Task { await store.checkFFmpeg(refresh: true) } }.disabled(busy)
                if let b = brew {
                    Button("替我安装") { Task { await install(b) } }.keyboardShortcut(.defaultAction).disabled(busy)
                } else {
                    Button("打开终端安装") { openTerminal() }.keyboardShortcut(.defaultAction)
                }
            }
        }
        .padding(22).frame(width: 560)
    }

    func install(_ brew: String) async {
        busy = true; log = "brew install ffmpeg\n"
        let (code, _) = await runProcess(brew, ["install", "ffmpeg"]) { l in DispatchQueue.main.async { log += l + "\n" } }
        busy = false
        log += code == 0 ? "\n装好了。" : "\n没装成（退出码 \(code)）：看上面的输出"
        await store.checkFFmpeg(refresh: true)
    }

    private static let brewCommit = "6096e4c85b4908be92dafd6e9a49633622a0003e"
    private static let brewSHA256 = "1a3e980f037257256f665a6dd3a67091d6f760e62459ea73c1bbd2e454c6530b"

    func openTerminal() {
        let dir = store.engine.stateDir
        let scriptURL = dir.appendingPathComponent("install_ffmpeg.sh")
        let script = """
        #!/bin/bash
        set -euo pipefail
        TMP="$(mktemp /tmp/homebrew_install.XXXXXX)"
        trap 'rm -f "$TMP"' EXIT
        echo "正在下载官方 Homebrew 安装脚本（固定提交 \(Self.brewCommit.prefix(12))）…"
        curl -fsSL "https://raw.githubusercontent.com/Homebrew/install/\(Self.brewCommit)/install.sh" -o "$TMP"
        echo "正在校验安装脚本 SHA-256…"
        echo "\(Self.brewSHA256)  $TMP" | /usr/bin/shasum -a 256 -c -
        /bin/bash "$TMP"
        eval "$(/opt/homebrew/bin/brew shellenv 2>/dev/null || /usr/local/bin/brew shellenv)"
        brew install ffmpeg
        echo "✓ Homebrew 与 ffmpeg 安装完成，请回到视频修复工具点击「再检查」。"
        """
        let fm = FileManager.default
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        try? script.write(to: scriptURL, atomically: true, encoding: .utf8)
        try? fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: scriptURL.path)
        let quoted = "'" + scriptURL.path.replacingOccurrences(of: "'", with: "'\\''") + "'"
        let src = "tell application \"Terminal\"\nactivate\ndo script \"/bin/bash \(quoted)\"\nend tell"
        NSAppleScript(source: src)?.executeAndReturnError(nil)
    }
}

extension AppStore {
    /// 引擎报的 ffmpeg 状态；不可用就弹代装（ffmpegStatus 非空）
    func checkFFmpeg(refresh: Bool = false) async {
        guard let r = try? engine.json(await engine.get("/tools/ffmpeg", refresh ? ["refresh": "true"] : [:])) else { return }
        ffmpegStatus = (r["可用"] as? Bool == true) ? nil : r
        if r["可用"] as? Bool == true && refresh { status = "ffmpeg 好了：\(r["版本"] as? String ?? "")" }
    }
}
