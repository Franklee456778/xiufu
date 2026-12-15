// 连引擎服务（Python，xiufu serve）：本机 HTTP + WebSocket。
// 引擎地址在 ~/Library/Application Support/视频修复工具/engine.json；没开就启动 .venv/bin/xiufu serve；
// 接口版本对不上且没有任务在跑，就重启它（和命令行、MCP 共用同一个引擎，同一时间只有一个写入者）。
import Foundation
import CryptoKit

let engineAPI = 9   // 和 xiufu/__init__.py 的 API 一致

struct EngineError: LocalizedError {
    let message: String
    var status: Int = 0
    var errorDescription: String? { message }
}

final class EngineClient: @unchecked Sendable {
    let stateDir = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/视频修复工具")
    var port: Int = 0
    var token = ""
    var version = ""
    private let session: URLSession = {
        let c = URLSessionConfiguration.default
        c.timeoutIntervalForRequest = 120
        c.timeoutIntervalForResource = 3600
        c.connectionProxyDictionary = [:]   // 只连本机引擎：不走系统代理（请求里带口令）
        return URLSession(configuration: c)
    }()

    /// 引擎：分发版用包里自带的（Contents/Resources/engine/xiufu，自带 Python）；开发版用打包时写进 Info.plist 的 XiufuEnginePath
    var enginePath: String {
        let bundled = Bundle.main.bundleURL.appendingPathComponent("Contents/Resources/engine/xiufu").path
        if FileManager.default.isExecutableFile(atPath: bundled) { return bundled }
        return (Bundle.main.object(forInfoDictionaryKey: "XiufuEnginePath") as? String) ?? bundled
    }

    private func readState() -> [String: Any]? {
        guard let d = try? Data(contentsOf: stateDir.appendingPathComponent("engine.json")),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else { return nil }
        return j
    }

    private func syncStateFromDisk() -> Bool {
        guard let st = readState(), let p = st["port"] as? Int, let tok = st["token"] as? String, !tok.isEmpty else { return false }
        let changed = (p != port || tok != token)
        port = p; token = tok
        return changed
    }

    private func health(_ port: Int, _ tok: String) async -> [String: Any]? {
        guard let url = URL(string: "http://127.0.0.1:\(port)/health") else { return nil }
        var r = URLRequest(url: url); r.timeoutInterval = 2
        if !tok.isEmpty { r.setValue(tok, forHTTPHeaderField: "X-Xiufu-Token") }
        guard let (d, resp) = try? await session.data(for: r),
              (resp as? HTTPURLResponse)?.statusCode == 200,
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else { return nil }
        return j
    }

    private func hasLatestCommands(_ port: Int, _ tok: String) async -> Bool {
        guard let url = URL(string: "http://127.0.0.1:\(port)/help") else { return false }
        var r = URLRequest(url: url); r.timeoutInterval = 2
        if !tok.isEmpty { r.setValue(tok, forHTTPHeaderField: "X-Xiufu-Token") }
        guard let (d, resp) = try? await session.data(for: r),
              (resp as? HTTPURLResponse)?.statusCode == 200,
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
              let cmds = j["命令"] as? [[String: Any]] else { return false }
        let names = Set(cmds.compactMap { $0["命令"] as? String })
        return names.contains("hand_point_add") && names.contains("upscale_stroke_add")
    }

    /// 计算磁盘上 src/xiufu/*.py 的实时 SHA256 前 12 位（与 Python 侧 __init__.py 的 CODE_HASH 算法逐字节一致）。
    /// 分发版若无源码目录则返回 nil（退回按 API 版本号与命令表核对）。
    func diskCodeHash() -> String? {
        let repoRoot = (((enginePath as NSString).deletingLastPathComponent as NSString)
            .deletingLastPathComponent as NSString).deletingLastPathComponent
        let srcDir = (repoRoot as NSString).appendingPathComponent("src/xiufu")
        guard let files = try? FileManager.default.contentsOfDirectory(atPath: srcDir) else { return nil }
        let pyFiles = files.filter { $0.hasSuffix(".py") }.sorted()
        guard !pyFiles.isEmpty else { return nil }
        var hasher = SHA256()
        for fn in pyFiles {
            hasher.update(data: Data(fn.utf8))
            let p = (srcDir as NSString).appendingPathComponent(fn)
            if let data = try? Data(contentsOf: URL(fileURLWithPath: p)) {
                hasher.update(data: data)
            }
        }
        return String(hasher.finalize().map { String(format: "%02x", $0) }.joined().prefix(12))
    }

    /// 彻底关闭本机所有 xiufu 后台引擎进程（包括脱管孤儿进程），释放全部工程 .lock 锁。
    /// 退出程序时用：引擎开着、而且没有任务在跑才关（有任务就留它在后台跑完）。返回关没关
    func stopIfIdle() async -> Bool {
        guard let st = readState(), let p = st["port"] as? Int,
              let h = await health(p, st["token"] as? String ?? "") else { return false }
        if let running = h["jobs_running"] as? [Any], !running.isEmpty { return false }
        await stopAll()
        return true
    }

    func stopAll() async {
        let oldPid = (readState()?["pid"] as? Int32)
        _ = await runProcess(enginePath, ["engine", "stop"])
        if let pid = oldPid, kill(pid, 0) == 0 {
            kill(pid, SIGTERM)
            for _ in 0..<30 {
                try? await Task.sleep(nanoseconds: 100_000_000)
                if kill(pid, 0) != 0 { break }
            }
            if kill(pid, 0) == 0 { kill(pid, SIGKILL) }
        }
        try? FileManager.default.removeItem(at: stateDir.appendingPathComponent("engine.json"))
        port = 0; token = ""; version = ""
    }

    /// 找到能用的引擎（必要时启动或重启；force=true 时强制杀掉所有旧后台重拉）。返回说明文字。
    func connect(force: Bool = false) async throws -> String {
        let diskHash = diskCodeHash()
        if !force, let st = readState(), let p = st["port"] as? Int {
            let tok = st["token"] as? String ?? ""
            if let h = await health(p, tok) {
                let api = h["api"] as? Int ?? 1
                let remoteHash = h["code_hash"] as? String
                let hashOK = (diskHash == nil) ? (remoteHash != nil) : (remoteHash == diskHash)
                let cmdOK = (api == engineAPI && !tok.isEmpty) ? await hasLatestCommands(p, tok) : false
                if api == engineAPI && !tok.isEmpty && hashOK && cmdOK {
                    port = p; token = tok; version = h["version"] as? String ?? ""
                    return "已连上引擎 \(version)（端口 \(p)）"
                }
                if let running = h["jobs_running"] as? [Any], !running.isEmpty {
                    throw EngineError(message: "引擎是旧版本（接口 \(api)），但有任务在跑。等它跑完再打开程序，或在菜单点「工具 → 重启后台引擎」")
                }
            }
        }
        await stopAll()
        try launch()
        for _ in 0..<200 {
            try await Task.sleep(nanoseconds: 100_000_000)
            if let st = readState(), let p = st["port"] as? Int, let tok = st["token"] as? String, !tok.isEmpty,
               let h = await health(p, tok), (h["api"] as? Int) == engineAPI {
                if let dh = diskHash, (h["code_hash"] as? String) != dh { continue }
                port = p; token = tok; version = h["version"] as? String ?? ""
                return "已启动引擎 \(version)（端口 \(p)）"
            }
        }
        throw EngineError(message: "引擎没起来，看日志 \(stateDir.path)/engine.log")
    }

    private func launch() throws {
        guard FileManager.default.isExecutableFile(atPath: enginePath) else {
            throw EngineError(message: "找不到引擎：\(enginePath)（开发版：移动硬盘插上了吗？分发版：程序包不完整，重新解压一份）")
        }
        try FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        try? FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: stateDir.path)
        let logURL = stateDir.appendingPathComponent("engine.log")
        if !FileManager.default.fileExists(atPath: logURL.path) {
            FileManager.default.createFile(atPath: logURL.path, contents: nil, attributes: [.posixPermissions: 0o600])
        } else {
            try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: logURL.path)
        }
        let log = try FileHandle(forWritingTo: logURL); log.seekToEndOfFile()
        let p = Process()
        p.executableURL = URL(fileURLWithPath: enginePath)
        p.arguments = ["serve"]
        p.standardOutput = log; p.standardError = log
        p.standardInput = FileHandle.nullDevice
        try p.run()       // 程序退出后引擎继续跑（命令行、MCP 也在用它）
        try? log.close()
    }

    // MARK: HTTP

    private func url(_ path: String, _ query: [String: String] = [:]) -> URL {
        var c = URLComponents()
        c.scheme = "http"; c.host = "127.0.0.1"; c.port = port; c.path = path
        if !query.isEmpty { c.queryItems = query.map { URLQueryItem(name: $0.key, value: $0.value) } }
        return c.url!
    }

    private func authedRequest(_ u: URL) -> URLRequest {
        var r = URLRequest(url: u)
        if !token.isEmpty { r.setValue(token, forHTTPHeaderField: "X-Xiufu-Token") }
        return r
    }

    private func check(_ data: Data, _ resp: URLResponse) throws -> Data {
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        if code >= 400 {
            var msg = String(data: data, encoding: .utf8) ?? "HTTP \(code)"
            if let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any], let d = j["detail"] {
                msg = (d as? String) ?? "\(d)"
            }
            throw EngineError(message: msg, status: code)
        }
        return data
    }

    func get(_ path: String, _ query: [String: String] = [:]) async throws -> Data {
        var (d, r) = try await session.data(for: authedRequest(url(path, query)))
        if (r as? HTTPURLResponse)?.statusCode == 403 && syncStateFromDisk() {
            (d, r) = try await session.data(for: authedRequest(url(path, query)))
        }
        return try check(d, r)
    }

    /// 带响应头（/block/mask 的裁切在 X-Crop 里）
    func getWithHeaders(_ path: String, _ query: [String: String] = [:]) async throws -> (Data, [String: String]) {
        var (d, r) = try await session.data(for: authedRequest(url(path, query)))
        if (r as? HTTPURLResponse)?.statusCode == 403 && syncStateFromDisk() {
            (d, r) = try await session.data(for: authedRequest(url(path, query)))
        }
        let h = ((r as? HTTPURLResponse)?.allHeaderFields ?? [:]).reduce(into: [String: String]()) { $0["\($1.key)".lowercased()] = "\($1.value)" }
        return (try check(d, r), h)
    }

    func post(_ path: String, _ body: [String: Any]) async throws -> Data {
        let payload = try JSONSerialization.data(withJSONObject: body)
        func send() async throws -> (Data, URLResponse) {
            var r = authedRequest(url(path))
            r.httpMethod = "POST"
            r.setValue("application/json", forHTTPHeaderField: "Content-Type")
            r.httpBody = payload
            return try await session.data(for: r)
        }
        var (d, resp) = try await send()
        if (resp as? HTTPURLResponse)?.statusCode == 403 && syncStateFromDisk() {
            (d, resp) = try await send()
        }
        return try check(d, resp)
    }

    func json(_ d: Data) -> [String: Any] {
        (try? JSONSerialization.jsonObject(with: d) as? [String: Any]) ?? [:]
    }

    // MARK: WebSocket 事件（工程改动、任务进度）

    func listen(_ onEvent: @escaping @Sendable ([String: Any]) -> Void) {
        _ = syncStateFromDisk()
        let wsReq = authedRequest(URL(string: "ws://127.0.0.1:\(port)/events")!)
        let task = session.webSocketTask(with: wsReq)
        task.resume()
        task.sendPing { err in if err == nil { onEvent(["type": "connected"]) } }
        func next() {
            task.receive { [weak self] result in
                switch result {
                case .success(let m):
                    var data: Data?
                    switch m {
                    case .string(let s): data = s.data(using: .utf8)
                    case .data(let d): data = d
                    @unknown default: break
                    }
                    if let d = data, let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] { onEvent(j) }
                    next()
                case .failure:
                    onEvent(["type": "disconnected"])
                    DispatchQueue.global().asyncAfter(deadline: .now() + 1) { self?.listen(onEvent) }
                }
            }
        }
        next()
    }
}
