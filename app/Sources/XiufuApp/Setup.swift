// 装机相关（分发版，团队成员各自电脑）：固定入口、连接 Claude Code / Codex、缺 ffmpeg 时代装。
import SwiftUI
import AppKit

/// 固定入口：Claude Code / Codex 的 MCP 设置都指向它，程序挪了位置、升级了也不用重连
let entryPath = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/视频修复工具/bin/xiufu").path

extension EngineClient {
    /// 每次启动写一遍（内容没变就不动）：exec 程序包里（或开发版）的引擎
    func installEntry() {
        let body = "#!/bin/sh\n# 视频修复工具的固定入口（程序启动时自动写；指向程序包里的引擎）\nexec \"\(enginePath)\" \"$@\"\n"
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

// MARK: 连接 Claude Code / Codex

struct ConnectSheet: View {
    @Environment(AppStore.self) var store
    @ViewState var plan: [String: Any] = [:]
    @ViewState var result = ""
    @ViewState var busy = false

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("连接 Claude Code / Codex").font(.title3.bold())
            Text("连好后，它们的智能体就能通过 MCP 操作视频修复工具（看画面、加工序、出片……）。下面是要写的内容和位置，原文件会先备份。")
                .font(.callout).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true)
            ForEach(["Claude Code", "Codex"], id: \.self) { k in
                let p = plan[k] as? [String: Any] ?? [:]
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text(k).font(.headline)
                        if p["已连好"] as? Bool == true { pill("已连好", Theme.good) }
                        Spacer()
                        Button(p["已连好"] as? Bool == true ? "重新连接" : "连接") { Task { await apply(k == "Codex" ? "codex" : "claude") } }
                            .disabled(busy)
                    }
                    Text(p["做法"] as? String ?? "…").font(.system(size: 11, design: .monospaced)).foregroundStyle(Theme.text2)
                        .textSelection(.enabled).padding(8).frame(maxWidth: .infinity, alignment: .leading)
                        .background(Theme.well, in: RoundedRectangle(cornerRadius: 6))
                }
            }
            if !result.isEmpty { Text(result).font(.callout).foregroundStyle(Theme.good).textSelection(.enabled) }
            Text("连好后要新开一个 Claude Code / Codex 窗口才看得到这些工具。").hint()
            HStack { Spacer(); Button("关闭") { store.showConnect = false }.keyboardShortcut(.cancelAction) }
        }
        .padding(22).frame(width: 620)
        .task { await load() }
    }

    func load() async {
        store.engine.installEntry()
        let (_, out) = await runProcess(entryPath, ["connect", "--show"])
        if let d = out.data(using: .utf8), let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] { plan = j }
        else { result = out }
    }

    func apply(_ t: String) async {
        busy = true; defer { busy = false }
        let (code, out) = await runProcess(entryPath, ["connect", t])
        result = code == 0 ? out.trimmingCharacters(in: .whitespacesAndNewlines) : "没连上：\(out)"
        await load()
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
                ScrollView { Text(log).font(.system(size: 10.5, design: .monospaced)).frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled) }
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

    // 锁定已审计的官方 Homebrew 安装脚本提交与 SHA-256，杜绝拉取未固定 HEAD 分支的供应链风险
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
