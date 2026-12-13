// 播放器：AVPlayer 直接放原片（或系统解不了时放代理），带声音；每帧从解码器拿 YUV 交给显卡（MetalView）按 BT.709 转颜色。
// 引擎第 n 帧 = 播放时间 n / 帧率（片源由 Media.item 组装好，偏差已对齐）；跳转一律精确到帧（容差 0），连续拖动时合并请求。
import AVFoundation
import QuartzCore

@MainActor
final class Player {
    private(set) var player = AVPlayer()
    private(set) var generation = 0          // 每换一次片加 1：画面层据此丢掉旧片的最后一帧
    private(set) var output: AVPlayerItemVideoOutput?
    private(set) var num: Int64 = 24
    private(set) var den: Int32 = 1
    private(set) var frameCount = 0
    private(set) var current = 0
    var onFrame: ((Int) -> Void)?
    var onRate: ((Float) -> Void)?
    private var timeObs: Any?
    private var rateObs: NSKeyValueObservation?
    private var seeking = false
    private var pending: Int?

    var fps: Double { Double(num) / Double(den) }
    var isPlaying: Bool { player.rate != 0 }

    func time(_ n: Int) -> CMTime { CMTime(value: Int64(n) * Int64(den), timescale: CMTimeScale(num)) }
    func frame(_ t: CMTime) -> Int {
        guard t.isNumeric else { return current }
        return max(0, min(frameCount - 1, Int((t.seconds * fps + 0.001).rounded(.down))))
    }

    func load(item: AVPlayerItem, fps: String, frames: Int) {
        unload()
        let (a, b) = Geometry.fps(fps); num = a; den = b; frameCount = frames
        // 每次换片都用新的 AVPlayer：重用旧的（先清空再隔几秒换上新片）时，新片的解码器一直不交出画面
        player = AVPlayer()
        generation += 1
        let out = AVPlayerItemVideoOutput(pixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: Media.pixelFormats,
            kCVPixelBufferMetalCompatibilityKey as String: true])
        item.add(out)
        output = out
        player.replaceCurrentItem(with: item)
        player.actionAtItemEnd = .pause
        timeObs = player.addPeriodicTimeObserver(forInterval: CMTime(value: Int64(den), timescale: CMTimeScale(num)), queue: .main) { [weak self] t in
            MainActor.assumeIsolated {
                guard let self, self.player.rate != 0 else { return }
                let n = self.frame(t)
                if n != self.current { self.current = n; self.onFrame?(n) }
            }
        }
        rateObs = player.observe(\.rate, options: [.new]) { [weak self] p, _ in
            DispatchQueue.main.async {
                guard let self else { return }
                self.onRate?(p.rate)
                // 停下后对齐到整帧（取原片全分辨率帧要用帧号）；逐帧、拖播放头时已经在跳了，不抢
                if p.rate == 0 && !self.seeking && self.pending == nil { self.seek(self.frame(p.currentTime())) }
            }
        }
        current = -1
        seek(0)
    }

    func unload() {
        rateObs = nil
        player.pause()
        if let o = timeObs { player.removeTimeObserver(o); timeObs = nil }
        player.replaceCurrentItem(with: nil)
        output = nil; frameCount = 0
        seeking = false; pending = nil
        generation += 1
    }

    /// 精确跳到第 n 帧；上一次跳转没完成时只记住最后一个目标（拖播放头时不排长队）
    func seek(_ n: Int) {
        guard player.currentItem != nil, frameCount > 0 else { return }
        let n = max(0, min(frameCount - 1, n))
        if seeking { pending = n; return }
        seeking = true
        player.seek(to: time(n), toleranceBefore: .zero, toleranceAfter: .zero) { [weak self] _ in
            DispatchQueue.main.async {
                guard let self else { return }
                self.seeking = false
                if let p = self.pending { self.pending = nil; self.seek(p); return }
                self.needsFrame = true
                if self.current != n { self.current = n; self.onFrame?(n) }
            }
        }
    }

    func step(_ d: Int) { player.pause(); seek(current + d) }

    func togglePlay() {
        if player.rate != 0 { player.pause(); return }
        if current >= frameCount - 1 { seek(0) }
        player.rate = 1
    }

    /// J/K/L：L 正放（再按加速到 2、4、8 倍），J 倒放（同样加速），K 停
    func jkl(_ k: Character) {
        let r = player.rate
        switch k {
        case "k": player.pause()
        case "l": player.rate = r <= 0 ? 1 : min(8, r * 2)
        case "j":
            guard player.currentItem?.canPlayReverse ?? false else { return }
            player.rate = r >= 0 ? -1 : max(-8, r * 2)
        default: break
        }
    }

    /// 给显卡用：有新的一帧就取出来。暂停时跳到相邻帧，解码器有时不报「有新画面」（第14镜第 0→1 帧实测），跳完后直接取一次
    var needsFrame = false
    func nextPixelBuffer() -> CVPixelBuffer? {
        guard let out = output else { return nil }
        let t = out.itemTime(forHostTime: CACurrentMediaTime())
        if out.hasNewPixelBuffer(forItemTime: t) { needsFrame = false; return out.copyPixelBuffer(forItemTime: t, itemTimeForDisplay: nil) }
        if needsFrame && player.rate == 0, let pb = out.copyPixelBuffer(forItemTime: time(current), itemTimeForDisplay: nil) {
            needsFrame = false; return pb
        }
        return nil
    }
}
