// 播放用的片源：默认直接播原片（全分辨率、原画质，系统硬件解码）；帧号先和引擎核对一致。
// 系统解不了（比如有的 8K）、或者原片画面和引擎解出的对不上，才用代理（引擎用 ffmpeg 做的 ProRes Proxy，帧号天然一致）。
//
// 为什么要核对：极少数文件（第14镜达芬奇导出的 .mov）系统和 ffmpeg 解出来差 1 帧——系统认为开头两帧一样、共 553 帧，
// ffmpeg 认为 552 帧。引擎（导出、跟踪）按 ffmpeg 数帧，播放器必须和它一致，所以打开时取几帧小图比一下，算出偏差。
import AVFoundation
import CoreGraphics

struct MediaCheck: Codable {
    var offset: Int?          // 引擎第 n 帧 = 系统时间轴上第 n + offset 帧；nil = 不能直接播原片
    var reason: String
    var engineDown: Bool? = nil   // 引擎一帧都没给（连不上 / 正在重启）：没核对成，不是「对不上」；不记、连上后重核
}

/// 核对过的原片记在本机（按 路径 + 大小 + 修改时间）：同一个文件下次打开不用再核对帧号（要解十几帧，1–3 秒）
enum MediaCheckCache {
    private static let key = "mediaChecks"
    static func fileKey(_ path: String, extra: String) -> String? {
        guard let a = try? FileManager.default.attributesOfItem(atPath: path),
              let size = a[.size] as? NSNumber, let m = a[.modificationDate] as? Date else { return nil }
        return "\(path)|\(size.int64Value)|\(Int64(m.timeIntervalSince1970 * 1000))|\(extra)"
    }
    static func get(_ k: String) -> MediaCheck? {
        guard let d = UserDefaults.standard.dictionary(forKey: key)?[k] as? Data else { return nil }
        return try? JSONDecoder().decode(MediaCheck.self, from: d)
    }
    static func set(_ k: String, _ c: MediaCheck) {
        guard c.offset != nil, let d = try? JSONEncoder().encode(c) else { return }   // 只记「能直接播」的结果；失败的下次再核
        var all = UserDefaults.standard.dictionary(forKey: key) ?? [:]
        if all.count > 300 { all.removeAll() }
        all[k] = d
        UserDefaults.standard.set(all, forKey: key)
    }
}

@MainActor
enum Media {
    /// 解码器原样输出就行（H.264 8 位 → 420v，HEVC 10 位 → x420，ProRes → x422），画面层两种位深都认
    static let pixelFormats: [OSType] = [kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
                                         kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange,
                                         kCVPixelFormatType_422YpCbCr10BiPlanarVideoRange]

    static func frameTime(_ n: Int, _ num: Int64, _ den: Int32) -> CMTime {
        CMTime(value: Int64(n) * Int64(den), timescale: CMTimeScale(num))
    }

    /// 组装播放用的 item：视频从系统时间轴第 offset 帧起放到 0（引擎第 n 帧 = 播放时间 n / 帧率）；
    /// 音频按引擎导出时的对齐：原片自己的音轨时间不动，外部音频从「音频起点」秒起
    static func item(url: URL, offset: Int, num: Int64, den: Int32, audio: URL?, audioStart: Double) async throws -> AVPlayerItem {
        let asset = AVURLAsset(url: url)
        let comp = AVMutableComposition()
        guard let vt = try await asset.loadTracks(withMediaType: .video).first else { throw EngineError(message: "片子里没有视频轨") }
        let tr = try await vt.load(.timeRange)
        let start = CMTimeAdd(tr.start, frameTime(offset, num, den))
        let cv = comp.addMutableTrack(withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid)!
        try cv.insertTimeRange(CMTimeRange(start: start, end: tr.end), of: vt, at: .zero)
        if let au = audio {
            let aa = AVURLAsset(url: au)
            if let at = try await aa.loadTracks(withMediaType: .audio).first {
                let atr = try await at.load(.timeRange)
                let s = CMTimeMaximum(atr.start, CMTime(seconds: audioStart, preferredTimescale: 48000))
                if CMTimeCompare(s, atr.end) < 0 {
                    let ca = comp.addMutableTrack(withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid)!
                    try ca.insertTimeRange(CMTimeRange(start: s, end: atr.end), of: at, at: .zero)
                }
            }
        } else if let at = try await asset.loadTracks(withMediaType: .audio).first {
            let atr = try await at.load(.timeRange)
            let ca = comp.addMutableTrack(withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid)!
            try ca.insertTimeRange(atr, of: at, at: atr.start)
        }
        return AVPlayerItem(asset: comp)
    }

    /// 系统解出的、时间 t 那一帧的亮度平面（解码器原样，10 位码值），按 f×f 整块求平均成 w×h（和引擎 luma_blocks 同一算法）
    static func lumaBlocks(_ asset: AVURLAsset, track: AVAssetTrack, at t: CMTime, frameDur: CMTime, w: Int, h: Int, f: Int) async -> [Float]? {
        guard let reader = try? AVAssetReader(asset: asset) else { return nil }
        let out = AVAssetReaderTrackOutput(track: track, outputSettings: [kCVPixelBufferPixelFormatTypeKey as String: pixelFormats])
        out.alwaysCopiesSampleData = false
        reader.add(out)
        reader.timeRange = CMTimeRange(start: CMTimeSubtract(t, frameDur), duration: CMTimeMultiply(frameDur, multiplier: 3))
        guard reader.startReading() else { return nil }
        defer { reader.cancelReading() }
        while let sb = out.copyNextSampleBuffer() {
            let pts = CMSampleBufferGetPresentationTimeStamp(sb)
            guard abs(CMTimeGetSeconds(CMTimeSubtract(pts, t))) < CMTimeGetSeconds(frameDur) / 2,
                  let pb = CMSampleBufferGetImageBuffer(sb) else { continue }
            CVPixelBufferLockBaseAddress(pb, .readOnly); defer { CVPixelBufferUnlockBaseAddress(pb, .readOnly) }
            guard CVPixelBufferGetWidthOfPlane(pb, 0) >= w * f, CVPixelBufferGetHeightOfPlane(pb, 0) >= h * f,
                  let base = CVPixelBufferGetBaseAddressOfPlane(pb, 0) else { return nil }
            let bpr = CVPixelBufferGetBytesPerRowOfPlane(pb, 0)
            let eight = CVPixelBufferGetPixelFormatType(pb) == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
            var acc = [Double](repeating: 0, count: w * h)
            for y in 0..<(h * f) {
                let row = base + y * bpr, by = y / f
                if eight {
                    let p = row.assumingMemoryBound(to: UInt8.self)
                    for x in 0..<(w * f) { acc[by * w + x / f] += Double(p[x]) * 4 }
                } else {
                    let p = row.assumingMemoryBound(to: UInt16.self)
                    for x in 0..<(w * f) { acc[by * w + x / f] += Double(p[x] >> 6) }
                }
            }
            let k = Double(f * f)
            return acc.map { Float($0 / k) }
        }
        return nil
    }

    static func mad(_ a: [Float], _ b: [Float]) -> Float {
        zip(a, b).map { abs($0 - $1) }.reduce(0, +) / Float(max(1, a.count))
    }

    /// 能不能直接播原片、和引擎差几帧。blocks = 向引擎要这几帧的分块亮度（w, h, f, [帧: 数据]）
    static func check(url: URL, N: Int, num: Int64, den: Int32,
                      blocks: ([Int]) async -> (Int, Int, Int, [Int: [Float]])?) async -> MediaCheck {
        let asset = AVURLAsset(url: url)
        guard (try? await asset.load(.isPlayable)) == true,
              let vt = try? await asset.loadTracks(withMediaType: .video).first,
              (try? await vt.load(.isDecodable)) == true,
              let tr = try? await vt.load(.timeRange) else {
            return MediaCheck(offset: nil, reason: "系统解不了这个原片，改用代理")
        }
        guard N >= 6 else { return MediaCheck(offset: 0, reason: "片子太短，不核对") }
        let fd = frameTime(1, num, den)
        var zeroGood = false, engineAnswered = false
        for k in [N / 2, N / 4, 3 * N / 4].map({ min(max(2, $0), N - 3) }) {
            guard let (w, h, f, th) = await blocks(Array(k - 2...k + 2)) else { continue }
            engineAnswered = true
            guard let av = await lumaBlocks(asset, track: vt, at: CMTimeAdd(tr.start, frameTime(k, num, den)), frameDur: fd, w: w, h: h, f: f)
            else { continue }
            let scores = th.compactMap { j, y -> (Int, Float)? in y.count == av.count ? (j, mad(av, y)) : nil }.sorted { $0.1 < $1.1 }
            guard scores.count >= 2 else { continue }
            let (bj, bm) = scores[0], sm = scores[1].1
            if let z = scores.first(where: { $0.0 == k }), z.1 < 0.5 { zeroGood = true }
            if bm < 0.5 && sm > 1.0 {                  // 同一帧两边分块平均几乎相等（解码一致时就是 0），前后帧明显不同
                let off = k - bj
                return MediaCheck(offset: off, reason: off == 0 ? "直接播原片（帧号已核对）" : "直接播原片（这个文件系统和引擎差 \(off) 帧，已对齐）")
            }
        }
        if zeroGood { return MediaCheck(offset: 0, reason: "直接播原片（画面几乎不动，按帧号对齐）") }
        if !engineAnswered { return MediaCheck(offset: nil, reason: "引擎暂时连不上，没核对成帧号；连上后自动重新核对", engineDown: true) }
        return MediaCheck(offset: nil, reason: "原片画面和引擎解出的对不上，改用代理")
    }
}
