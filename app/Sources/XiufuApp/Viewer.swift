// 播放器画面：Metal 显示代理（10 位 YUV → 按片子标的矩阵（709 / 601）→ R'G'B'，交给系统按片子的传输标签做色彩管理，和 QuickTime 看到的一致），
// 上面一层画导出框、颜色块，处理鼠标（画框、拖动、缩放平移）和键盘（J/K/L、逐帧、入出点……）。
// 暂停时放大超过代理分辨率，就向引擎要原片这一块的全分辨率画面盖上去。
import AppKit
import MetalKit
import SwiftUI

private let shaderSource = """
#include <metal_stdlib>
using namespace metal;
struct VOut { float4 pos [[position]]; float2 uv; };
vertex VOut vquad(uint vid [[vertex_id]], constant float4 &r [[buffer(0)]]) {
    float2 p[4] = { float2(r.x, r.y), float2(r.z, r.y), float2(r.x, r.w), float2(r.z, r.w) };
    float2 t[4] = { float2(0, 0), float2(1, 0), float2(0, 1), float2(1, 1) };
    VOut o; o.pos = float4(p[vid], 0, 1); o.uv = t[vid]; return o;
}
// 解码器输出 tv range YUV：8 位（420v）或 10 位放在 16 位高位（x420 / x422）。mul 把采样值还原成 10 位码值，
// 按片子标的矩阵转 R'G'B'：709（默认），或 601（Flow 出的片子标 smpte170m；m601 = 1）
fragment float4 fyuv(VOut in [[stage_in]], texture2d<float> ty [[texture(0)]], texture2d<float> tc [[texture(1)]],
                     constant int &nearest [[buffer(0)]], constant float &mul [[buffer(1)]], constant int &m601 [[buffer(2)]]) {
    constexpr sampler sl(filter::linear, address::clamp_to_edge);
    constexpr sampler sn(filter::nearest, address::clamp_to_edge);
    float y = nearest ? ty.sample(sn, in.uv).r : ty.sample(sl, in.uv).r;
    float2 c = nearest ? tc.sample(sn, in.uv).rg : tc.sample(sl, in.uv).rg;
    float Y = (y * mul - 64.0) / 876.0;
    float Cb = (c.x * mul - 512.0) / 896.0;
    float Cr = (c.y * mul - 512.0) / 896.0;
    float3 rgb = m601 ? float3(Y + 1.402 * Cr, Y - 0.344136 * Cb - 0.714136 * Cr, Y + 1.772 * Cb)
                      : float3(Y + 1.5748 * Cr, Y - 0.187324 * Cb - 0.468124 * Cr, Y + 1.8556 * Cb);
    return float4(saturate(rgb), 1);
}
// 引擎给的原片全分辨率块：已经是 BT.709 R'G'B'（8 位 PNG），原样显示
fragment float4 frgb(VOut in [[stage_in]], texture2d<float> t [[texture(0)]], constant int &nearest [[buffer(0)]]) {
    constexpr sampler sl(filter::linear, address::clamp_to_edge);
    constexpr sampler sn(filter::nearest, address::clamp_to_edge);
    return float4((nearest ? t.sample(sn, in.uv) : t.sample(sl, in.uv)).rgb, 1);
}
"""

@MainActor
final class Renderer: NSObject, MTKViewDelegate {
    let device: MTLDevice
    let queue: MTLCommandQueue
    var yuvPipe: MTLRenderPipelineState!
    var rgbPipe: MTLRenderPipelineState!
    var cache: CVMetalTextureCache?
    var cvY: CVMetalTexture?, cvC: CVMetalTexture?
    var hasFrame = false
    var mul: Float = 65535.0 / 64.0      // 8 位片源是 255×4
    var m601: Int32 = 0                  // 片子标的是 BT.601 矩阵（解码器在每帧上带着）
    var srgb = false                     // 片子标的是 sRGB 传输：画面按 sRGB 做色彩管理（和 QuickTime 一样）
    var generation = -1
    var overlay: MTLTexture?
    var overlayRect = CGRect.zero         // 原片坐标
    var overlayFrame = -1
    var layerTex: MTLTexture?             // 成片样张 / 差分（工作区那一块）
    var layerRect = CGRect.zero           // 原片坐标
    var layerKey = ""                     // 层 + 帧 + 样张目录：对不上就不画
    var instantTex: MTLTexture?           // 即时画面：这一帧按现在的设置合成的（工作区那一块）
    var instantRect = CGRect.zero
    var instantKey = ""
    weak var store: AppStore?

    init(device: MTLDevice, format: MTLPixelFormat) {
        self.device = device
        queue = device.makeCommandQueue()!
        super.init()
        CVMetalTextureCacheCreate(nil, nil, device, nil, &cache)
        do {
            let lib = try device.makeLibrary(source: shaderSource, options: nil)   // 没有 Xcode 的 metal 编译器：运行时编译
            let d = MTLRenderPipelineDescriptor()
            d.vertexFunction = lib.makeFunction(name: "vquad")
            d.colorAttachments[0].pixelFormat = format
            d.fragmentFunction = lib.makeFunction(name: "fyuv"); yuvPipe = try device.makeRenderPipelineState(descriptor: d)
            d.fragmentFunction = lib.makeFunction(name: "frgb"); rgbPipe = try device.makeRenderPipelineState(descriptor: d)
        } catch {
            fatalError("Metal 着色器编译失败：\(error)")
        }
    }

    func mtkView(_ view: MTKView, drawableSizeWillChange size: CGSize) {}

    private func upload(_ pb: CVPixelBuffer) {
        guard let cache else { return }
        var y: CVMetalTexture?, c: CVMetalTexture?
        let w = CVPixelBufferGetWidthOfPlane(pb, 0), h = CVPixelBufferGetHeightOfPlane(pb, 0)
        let cw = CVPixelBufferGetWidthOfPlane(pb, 1), ch = CVPixelBufferGetHeightOfPlane(pb, 1)
        let eight = CVPixelBufferGetPixelFormatType(pb) == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
        CVMetalTextureCacheCreateTextureFromImage(nil, cache, pb, nil, eight ? .r8Unorm : .r16Unorm, w, h, 0, &y)
        CVMetalTextureCacheCreateTextureFromImage(nil, cache, pb, nil, eight ? .rg8Unorm : .rg16Unorm, cw, ch, 1, &c)
        if y != nil && c != nil { cvY = y; cvC = c; hasFrame = true; mul = eight ? 1020 : 65535.0 / 64.0 }
        let mat = CVBufferCopyAttachment(pb, kCVImageBufferYCbCrMatrixKey, nil) as? String
        m601 = mat == (kCVImageBufferYCbCrMatrix_ITU_R_601_4 as String) ? 1 : 0
        srgb = (CVBufferCopyAttachment(pb, kCVImageBufferTransferFunctionKey, nil) as? String) == (kCVImageBufferTransferFunction_sRGB as String)
    }

    func draw(in view: MTKView) {
        guard let store else { return }
        if generation != store.player.generation {      // 换片了：旧片的画面不再显示
            generation = store.player.generation; hasFrame = false; cvY = nil; cvC = nil; overlay = nil
            if let cache { CVMetalTextureCacheFlush(cache, 0) }
        }
        if let pb = store.player.nextPixelBuffer() { upload(pb) }
        if let layer = view.layer as? CAMetalLayer {           // 色彩管理跟着片子的传输标签走
            let want = srgb ? CGColorSpace.sRGB : CGColorSpace.itur_709
            if layer.colorspace?.name != want { layer.colorspace = CGColorSpace(name: want) }
        }
        guard let rpd = view.currentRenderPassDescriptor, let drawable = view.currentDrawable,
              let cb = queue.makeCommandBuffer() else { return }
        rpd.colorAttachments[0].clearColor = MTLClearColor(red: 0.11, green: 0.11, blue: 0.12, alpha: 1)
        rpd.colorAttachments[0].loadAction = .clear
        guard let enc = cb.makeRenderCommandEncoder(descriptor: rpd) else { return }
        let bw = max(1, view.bounds.width), bh = max(1, view.bounds.height)
        func ndc(_ r: CGRect) -> [Float] {
            [Float(r.minX / bw * 2 - 1), Float(1 - r.minY / bh * 2), Float(r.maxX / bw * 2 - 1), Float(1 - r.maxY / bh * 2)]
        }
        let full = store.toView(CGRect(x: 0, y: 0, width: store.W, height: store.H))
        // 屏幕像素 / 代理像素 ≥ 2 时按最近邻显示，能看清每个像素
        let devPerProxy = store.zoom * store.backing * CGFloat(store.W) / max(1, store.proxySize.width)
        var nearest: Int32 = devPerProxy >= 2 ? 1 : 0
        if hasFrame, let ty = cvY.flatMap(CVMetalTextureGetTexture), let tc = cvC.flatMap(CVMetalTextureGetTexture) {
            var r = ndc(full)
            enc.setRenderPipelineState(yuvPipe)
            enc.setVertexBytes(&r, length: 16, index: 0)
            enc.setFragmentTexture(ty, index: 0); enc.setFragmentTexture(tc, index: 1)
            enc.setFragmentBytes(&nearest, length: 4, index: 0)
            enc.setFragmentBytes(&mul, length: 4, index: 1)
            enc.setFragmentBytes(&m601, length: 4, index: 2)
            enc.drawPrimitives(type: .triangleStrip, vertexStart: 0, vertexCount: 4)
        }
        if let it = instantTex, instantKey == store.instantKey, store.wantsInstant {
            var r = ndc(store.toView(instantRect))
            var nn: Int32 = store.zoom * store.backing >= 2 ? 1 : 0
            enc.setRenderPipelineState(rgbPipe)
            enc.setVertexBytes(&r, length: 16, index: 0)
            enc.setFragmentTexture(it, index: 0)
            enc.setFragmentBytes(&nn, length: 4, index: 0)
            enc.drawPrimitives(type: .triangleStrip, vertexStart: 0, vertexCount: 4)
        } else if let lt = layerTex, layerKey == store.layerKey, !store.playing {
            var r = ndc(store.toView(layerRect))
            var nn: Int32 = store.zoom * store.backing >= 2 ? 1 : 0
            enc.setRenderPipelineState(rgbPipe)
            enc.setVertexBytes(&r, length: 16, index: 0)
            enc.setFragmentTexture(lt, index: 0)
            enc.setFragmentBytes(&nn, length: 4, index: 0)
            enc.drawPrimitives(type: .triangleStrip, vertexStart: 0, vertexCount: 4)
        } else if let ov = overlay, overlayFrame == store.frame, !store.playing {
            var r = ndc(store.toView(overlayRect))
            var nn: Int32 = store.zoom * store.backing >= 2 ? 1 : 0
            enc.setRenderPipelineState(rgbPipe)
            enc.setVertexBytes(&r, length: 16, index: 0)
            enc.setFragmentTexture(ov, index: 0)
            enc.setFragmentBytes(&nn, length: 4, index: 0)
            enc.drawPrimitives(type: .triangleStrip, vertexStart: 0, vertexCount: 4)
        }
        enc.endEncoding()
        cb.present(drawable)
        cb.commit()
    }
}

/// 叠加层：画导出框、颜色块，处理鼠标和键盘
@MainActor
final class OverlayView: NSView {
    weak var store: AppStore?
    var spaceDown = false
    var spaceDragged = false              // 按住空格时真的拖了鼠标（平移）：松开不切播放
    var fetchWork: DispatchWorkItem?
    weak var renderer: Renderer?
    override var isFlipped: Bool { true }
    override var acceptsFirstResponder: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    func observe() {
        guard let store else { return }
        withObservationTracking { _ = store.overlayState() } onChange: { [weak self] in
            DispatchQueue.main.async {
                self?.needsDisplay = true; self?.scheduleFullRes(); self?.scheduleLayer(); self?.scheduleMasks(); self?.scheduleOutline(); self?.scheduleInstant(); self?.observe()
                if let s = self { s.window?.invalidateCursorRects(for: s) }
            }
        }
    }

    override func resetCursorRects() {
        if store?.brushing == true { addCursorRect(bounds, cursor: NSEvent.modifierFlags.contains(.shift) ? Self.minusCursor : Self.plusCursor) }
        else if store?.pickingKeyColor == true || store?.tool == .track || store?.tool == .box || store?.tool == .block { addCursorRect(bounds, cursor: .crosshair) }
    }

    /// 笔刷光标：加号 = 画（加），按住 ⇧ 变减号 = 擦（减）
    private static func brushCursor(minus: Bool) -> NSCursor {
        let s: CGFloat = 17, c = s / 2
        let img = NSImage(size: NSSize(width: s, height: s), flipped: false) { _ in
            for (w, col) in [(CGFloat(3.5), NSColor.black), (CGFloat(1.5), NSColor.white)] {
                let p = NSBezierPath(); p.lineWidth = w; p.lineCapStyle = .round
                p.move(to: NSPoint(x: 3, y: c)); p.line(to: NSPoint(x: s - 3, y: c))
                if !minus { p.move(to: NSPoint(x: c, y: 3)); p.line(to: NSPoint(x: c, y: s - 3)) }
                col.setStroke(); p.stroke()
            }
            return true
        }
        return NSCursor(image: img, hotSpot: NSPoint(x: c, y: c))
    }
    static let plusCursor = brushCursor(minus: false)
    static let minusCursor = brushCursor(minus: true)

    // 笔刷：鼠标在画面上移动时画一个笔刷大小的圆圈
    private var tracking: NSTrackingArea?
    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let t = tracking { removeTrackingArea(t) }
        let t = NSTrackingArea(rect: bounds, options: [.mouseMoved, .mouseEnteredAndExited, .activeInKeyWindow, .inVisibleRect], owner: self)
        addTrackingArea(t); tracking = t
    }
    override func mouseMoved(with e: NSEvent) {
        guard let store, store.brushing else { if store?.hover != nil { store?.hover = nil }; return }
        store.hover = store.toImage(convert(e.locationInWindow, from: nil))
    }
    override func mouseExited(with e: NSEvent) { store?.hover = nil }
    override func flagsChanged(with e: NSEvent) {          // 按下 / 松开 ⇧：笔刷光标加号换成减号（橡皮），圆圈变虚线
        if store?.brushing == true {
            needsDisplay = true
            window?.invalidateCursorRects(for: self)
            if let w = window, bounds.contains(convert(w.mouseLocationOutsideOfEventStream, from: nil)) {
                (e.modifierFlags.contains(.shift) ? Self.minusCursor : Self.plusCursor).set()
            }
        }
        super.flagsChanged(with: e)
    }

    // MARK: 按遮罩涂 / 手画遮罩的形状：停下来时向引擎取这一帧的形状
    var maskWork: DispatchWorkItem?
    func scheduleMasks() {
        maskWork?.cancel()
        guard let store, let data = store.data, !store.playing, store.drag == nil else { return }
        let n = store.frame, rev = data.版本
        let ids = data.导出框.flatMap(\.颜色块).filter { $0.遮罩 != nil || $0.isFace }.map(\.编号)
            .filter { store.masks["\($0)|\(n)"]?.key != (store.maskKeys[$0] ?? "rev\(rev)") }
        let needBlurTrack = store.inspectorMode == .depth && data.upscale.模糊跟踪?.文件 != nil && store.upscaleBlurMasks[n]?.key != store.blurMaskKey
        guard !ids.isEmpty || needBlurTrack else { return }
        let w = DispatchWorkItem { [weak self] in
            Task { @MainActor in
                guard let store = self?.store, store.frame == n else { return }
                for id in ids { await store.fetchMask(block: id, frame: n) }
                if needBlurTrack { await store.fetchUpscaleBlurMask(frame: n) }
            }
        }
        maskWork = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.05, execute: w)
    }

    /// 画遮罩形状：灰度图当蒙版，填颜色块的颜色（叠加层是翻转坐标，图要倒过来）
    private func drawMask(_ m: MaskImage, color: NSColor, ctx: CGContext) {
        guard let store else { return }
        let r = store.toView(m.rect)
        ctx.saveGState()
        ctx.translateBy(x: r.minX, y: r.maxY); ctx.scaleBy(x: 1, y: -1)
        let local = CGRect(x: 0, y: 0, width: r.width, height: r.height)
        ctx.interpolationQuality = store.zoom * store.backing >= 2 ? .none : .medium
        ctx.clip(to: local, mask: m.image)
        ctx.setFillColor(color.cgColor); ctx.fill(local)
        ctx.restoreGState()
    }

    /// 还没交给引擎（或引擎的新形状还没取回来）的一笔：画笔填颜色，橡皮把叠加层上的颜色擦掉（露出画面）
    private func drawStroke(_ d: Drag, size: Double, color: NSColor, ctx: CGContext) {
        guard let store, let p0 = d.points.first else { return }
        let v = { (p: CGPoint) in CGPoint(x: store.offset.x + p.x * store.zoom, y: store.offset.y + p.y * store.zoom) }
        let path = CGMutablePath()
        path.move(to: v(p0))
        if d.points.count == 1 { path.addLine(to: v(p0)) } else { path.addLines(between: d.points.map(v)) }
        ctx.saveGState()
        ctx.setLineCap(.round); ctx.setLineJoin(.round); ctx.setLineWidth(max(1, size * store.zoom))
        ctx.addPath(path)
        if d.erase { ctx.setBlendMode(.clear); ctx.setStrokeColor(NSColor.black.cgColor) } else { ctx.setStrokeColor(color.cgColor) }
        ctx.strokePath()
        ctx.restoreGState()
    }

    // MARK: 改过的替换区：停下来时向引擎取这一帧的轮廓（播放时只用「整段」那一份）
    var outlineWork: DispatchWorkItem?
    func scheduleOutline() {
        outlineWork?.cancel()
        guard let store, store.drag == nil else { return }
        let n = store.frame
        let maskOn = store.layer == .preview && store.showMask && store.tool != .region
        let ids: [Int] = maskOn ? Array(store.patches.indices) : (store.showRegion || store.tool == .region) ? [store.selPatch] : []
        let need = ids.filter { store.patches.indices.contains($0) && store.patches[$0].hasEdits && store.outline(for: $0, frame: n) == nil
                                && !(store.playing && store.patches[$0].editKey(n) != "整段") }
        guard !need.isEmpty else { return }
        let w = DispatchWorkItem { [weak self] in
            Task { @MainActor in
                guard let store = self?.store, store.frame == n || store.playing else { return }
                for i in need { await store.fetchOutline(patch: i, frame: n) }
            }
        }
        outlineWork = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.05, execute: w)
    }

    // MARK: 即时画面
    var instantWork: DispatchWorkItem?
    func scheduleInstant() {
        instantWork?.cancel()
        guard let store, let r = renderer, store.wantsInstant, store.drag == nil else { return }
        let key = store.instantKey, n = store.frame
        if r.instantKey == key && r.instantTex != nil { return }
        let w = DispatchWorkItem { [weak self] in
            Task { @MainActor in
                guard let self, let store = self.store, store.instantKey == key, let (data, rect) = await store.instantImage(frame: n),
                      store.instantKey == key,
                      let tex = try? await MTKTextureLoader(device: r.device).newTexture(data: data, options: [.SRGB: false]) else { return }
                r.instantTex = tex; r.instantRect = rect; r.instantKey = key
            }
        }
        instantWork = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.08, execute: w)
    }

    // MARK: 原片全分辨率
    func scheduleFullRes() {
        fetchWork?.cancel()
        guard let store, let r = renderer, !store.playing, store.drag == nil, store.proxySize.width > 0 else { return }
        if store.playingOriginal || store.playingPreview { r.overlay = nil; store.fullRes = nil; return }    // 播的就是原片（或预览）：不用另取
        let devPerProxy = store.zoom * store.backing * CGFloat(store.W) / store.proxySize.width
        guard devPerProxy > 1.01 else { r.overlay = nil; store.fullRes = nil; return }
        let n = store.frame
        let vis = CGRect(origin: store.toImage(.zero), size: CGSize(width: bounds.width / store.zoom, height: bounds.height / store.zoom))
            .insetBy(dx: -16, dy: -16).intersection(CGRect(x: 0, y: 0, width: store.W, height: store.H))
        guard !vis.isNull, vis.width > 2, vis.height > 2 else { return }
        let x0 = Int(vis.minX) / 2 * 2, y0 = Int(vis.minY) / 2 * 2
        let roi = CGRect(x: x0, y: y0, width: (Int(vis.maxX.rounded(.up)) - x0) / 2 * 2, height: (Int(vis.maxY.rounded(.up)) - y0) / 2 * 2)
        if r.overlayFrame == n && r.overlay != nil && r.overlayRect.contains(roi) { return }
        let w = DispatchWorkItem { [weak self] in
            Task { @MainActor in
                guard let self, let store = self.store, let data = await store.fullRes(roi, frame: n),
                      store.frame == n, !store.playing,
                      let tex = try? await MTKTextureLoader(device: r.device).newTexture(data: data, options: [.SRGB: false]) else { return }
                r.overlay = tex; r.overlayRect = roi; r.overlayFrame = n
                store.fullRes = (n, roi)
            }
        }
        fetchWork = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25, execute: w)
    }

    // MARK: 样张层
    var layerWork: DispatchWorkItem?
    func scheduleLayer() {
        layerWork?.cancel()
        guard let store, let r = renderer, store.layer == .sample || store.layer == .diff, store.hasSample, !store.playing else { return }
        let key = store.layerKey, l = store.layer, n = store.frame
        if r.layerKey == key && r.layerTex != nil { return }
        let w = DispatchWorkItem { [weak self] in
            Task { @MainActor in
                guard let self, let store = self.store, let (data, rect) = await store.sampleImage(l, frame: n), store.layerKey == key,
                      let tex = try? await MTKTextureLoader(device: r.device).newTexture(data: data, options: [.SRGB: false]) else { return }
                r.layerTex = tex; r.layerRect = rect; r.layerKey = key
            }
        }
        layerWork = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.08, execute: w)
    }

    // MARK: 画
    /// 替换区（紫，实线）、羽化带外沿（紫，虚线）、颜色块走过的范围（青，虚线）
    static let patchColors: [NSColor] = [.systemPurple, .systemTeal, .systemOrange, .systemGreen, .systemPink, .systemYellow]

    /// light = 看预览时的遮罩：1 像素线、铺色很淡、不画核心区（不挡画面）
    private func drawRegion(_ p: Patch, _ i: Int, ctx: CGContext, light: Bool = false) {
        guard let store else { return }
        let col = light ? Self.patchColors[i % Self.patchColors.count] : NSColor.systemPurple
        let fillA: CGFloat = light ? 0.06 : store.tool == .region ? 0.3 : 0.12, lw: CGFloat = light ? 1 : 2
        if p.hasEdits, let o = store.outline(for: i, frame: store.frame) {    // 用笔刷改过或外部软遮罩：画引擎给的真实轮廓
            drawOutline(o, p, col, fillA, lw, ctx: ctx); return
        }
        let rects = p.regionRects
        guard !rects.isEmpty else { return }
        func union(_ rs: [CGRect]) -> CGPath {
            rs.dropFirst().reduce(CGPath(rect: store.toView(rs[0]), transform: nil)) { $0.union(CGPath(rect: store.toView($1), transform: nil)) }
        }
        let f = CGFloat(p.羽化 ?? 0)
        ctx.saveGState()
        ctx.addPath(union(rects)); ctx.setFillColor(col.withAlphaComponent(fillA).cgColor); ctx.fillPath()
        ctx.addPath(union(rects)); ctx.setStrokeColor(col.cgColor); ctx.setLineWidth(lw); ctx.strokePath()
        if f > 0 {
            ctx.addPath(union(rects.map { $0.insetBy(dx: -f, dy: -f) }))
            ctx.setLineDash(phase: 0, lengths: [5, 4]); ctx.setLineWidth(1); ctx.strokePath()
        }
        for c in p.coreRects where !light {
            ctx.setStrokeColor(NSColor.systemTeal.cgColor); ctx.setLineDash(phase: 0, lengths: [3, 3]); ctx.stroke(store.toView(c))
        }
        ctx.restoreGState()
        let bottom = rects.max { $0.maxY < $1.maxY }!          // 标在下边：上边是导出框的标签
        label("\(p.名字) 替换区" + (p.自动?.接缝可见度.map { String(format: "  接缝 %.2f", $0) } ?? ""),
              at: CGPoint(x: store.toView(bottom).minX, y: store.toView(bottom).maxY + f * store.zoom + 3), color: col)
    }

    /// 改过的替换区：内（紫实线、淡紫填充）、羽化带外沿（紫虚线）
    private func drawOutline(_ o: RegionOutline, _ p: Patch, _ col: NSColor, _ fillA: CGFloat, _ lw: CGFloat, ctx: CGContext) {
        guard let store, !o.inner.isEmpty else { return }
        func path(_ ps: [[CGPoint]]) -> CGPath {
            let m = CGMutablePath()
            for poly in ps where poly.count > 2 {
                m.addLines(between: poly.map { CGPoint(x: store.offset.x + $0.x * store.zoom, y: store.offset.y + $0.y * store.zoom) }); m.closeSubpath()
            }
            return m
        }
        ctx.saveGState()
        ctx.addPath(path(o.inner)); ctx.setFillColor(col.withAlphaComponent(fillA).cgColor); ctx.fillPath(using: .evenOdd)
        ctx.addPath(path(o.inner)); ctx.setStrokeColor(col.cgColor); ctx.setLineWidth(lw); ctx.strokePath()
        ctx.addPath(path(o.outer)); ctx.setLineDash(phase: 0, lengths: [5, 4]); ctx.setLineWidth(1); ctx.strokePath()
        ctx.restoreGState()
        let ys = o.inner.flatMap { $0 }
        if let b = ys.max(by: { $0.y < $1.y }), let x = ys.map(\.x).min() {
            label("\(p.名字) 替换区（改过）", at: CGPoint(x: store.offset.x + x * store.zoom, y: store.offset.y + b.y * store.zoom + CGFloat(p.羽化 ?? 0) * store.zoom + 3), color: col)
        }
    }

    /// 穿帮风险图：一键求解量出来的「补丁和原片在哪儿不一致」（全段 95% 分位差和短暂大动作），越红越不能压接缝
    private func drawRisk(_ p: Patch, ctx: CGContext) {
        guard let store, let a = p.自动, let f = a.风险图, let b = a.风险图框, b.count == 4, let im = store.riskImage(f) else { return }
        drawMask(MaskImage(rev: 0, image: im, rect: CGRect(x: b[0], y: b[1], width: b[2], height: b[3])),
                 color: NSColor.systemRed.withAlphaComponent(0.65), ctx: ctx)
    }

    /// 实时绘制人脸涂绿椭圆（60fps 直接由 facePaths 绘制，无需等待网络拉遮罩，且无导出框时也能全画显示）
    private func drawFaceEllipses(in clipRect: CGRect?, color: NSColor, showUnchecked: Bool, ctx: CGContext) {
        guard let store, !store.facePaths.isEmpty else { return }
        let n = store.frame
        ctx.saveGState()
        if let clipRect { ctx.clip(to: clipRect) }
        for fp in store.facePaths {
            guard let e = fp.ellipse(at: n) else { continue }
            let er = store.toView(CGRect(x: e.cx - e.a, y: e.cy - e.b, width: e.a * 2, height: e.b * 2))
            if fp.涂 {
                ctx.setFillColor(color.cgColor)
                ctx.fillEllipse(in: er)
                ctx.setStrokeColor(NSColor.white.withAlphaComponent(0.75).cgColor)
                ctx.setLineWidth(1.2)
                ctx.strokeEllipse(in: er)
                label("#\(fp.编号)", at: CGPoint(x: er.midX - 8, y: max(er.minY - 14, 2)), color: .white)
            } else if showUnchecked {
                ctx.setStrokeColor(NSColor.white.withAlphaComponent(0.45).cgColor)
                ctx.setLineWidth(1.0)
                ctx.setLineDash(phase: 0, lengths: [4, 3])
                ctx.strokeEllipse(in: er)
                ctx.setLineDash(phase: 0, lengths: [])
                label("#\(fp.编号)(关)", at: CGPoint(x: er.midX - 16, y: max(er.minY - 14, 2)), color: NSColor.white.withAlphaComponent(0.65))
            }
        }
        ctx.restoreGState()
    }

    override func draw(_ dirtyRect: NSRect) {
        guard let store, let data = store.data, let ctx = NSGraphicsContext.current?.cgContext else { return }
        let img = store.toView(CGRect(x: 0, y: 0, width: store.W, height: store.H))
        let n = store.frame
        let sampleShown = store.showsSample || store.layer == .preview        // 看样张、预览时颜色块只画框，不挡画面
        let clean = store.layer == .preview                                  // 看预览：导出框、颜色块全不画，只看合成效果（用户 10-21）
        if !clean && store.inspectorMode == .patch {
        if let b = store.box {   // 选中的导出框外面压暗
            let br = store.toView(rectFor(box: b))
            ctx.saveGState()
            ctx.addRect(img); ctx.addRect(br)
            ctx.setFillColor(NSColor.black.withAlphaComponent(0.45).cgColor)
            ctx.fillPath(using: .evenOdd)
            ctx.restoreGState()
        }
        for b in data.导出框 {
            let r = store.toView(rectFor(box: b))
            let sel = b.编号 == store.selBox
            let lw: CGFloat = sel ? 2 : 1
            ctx.setStrokeColor((sel ? NSColor.systemYellow : NSColor.white.withAlphaComponent(0.8)).cgColor)
            ctx.setLineWidth(lw)
            ctx.setLineDash(phase: 0, lengths: sel ? [] : [6, 4])
            // 框线紧贴在导出像素外沿：放大到像素级时内沿严格对齐导出框像素边界，不遮挡最边上那一排像素
            ctx.stroke(r.insetBy(dx: -lw / 2, dy: -lw / 2))
            ctx.setLineDash(phase: 0, lengths: [])
            label("\(b.名字)  \(b.方向) 放大 \(String(format: "%.2f", rectFor(box: b).width > 0 ? Double(Geometry.out[b.方向]!.0) / rectFor(box: b).width : 0)) 倍",
                  at: CGPoint(x: r.minX, y: r.minY - 18), color: sel ? .systemYellow : .white)
            for c in b.颜色块 {
                let rr = store.toView(rectFor(block: c, frame: n))
                let (cr, cg, cbl) = Geometry.colors[c.颜色] ?? (1, 0, 0)
                let fill = NSColor(srgbRed: cr, green: cg, blue: cbl, alpha: store.blockOpacity)
                if c.isFace {                                        // 人脸涂绿：实时绘制裁剪在导出框内的椭圆（不依赖网络拉 PNG）
                    if !sampleShown {
                        if !store.facePaths.isEmpty {
                            drawFaceEllipses(in: r, color: fill, showUnchecked: c.编号 == store.selBlock, ctx: ctx)
                        } else if let m = store.masks["\(c.编号)|\(n)"] {
                            drawMask(m, color: fill, ctx: ctx)
                        }
                    }
                    if c.编号 == store.selBlock {
                        ctx.setStrokeColor(NSColor.white.withAlphaComponent(0.7).cgColor); ctx.setLineWidth(1)
                        ctx.setLineDash(phase: 0, lengths: [3, 3]); ctx.stroke(rr); ctx.setLineDash(phase: 0, lengths: [])
                    }
                    continue
                }
                if c.遮罩 != nil {                                   // 按遮罩涂 / 手画：画这一帧的真实形状，只在选中时画外接框
                    if !sampleShown {
                        if let m = store.masks["\(c.编号)|\(n)"] { drawMask(m, color: fill, ctx: ctx) }
                        else if !c.isHand { ctx.setFillColor(fill.cgColor); ctx.fill(rr) }     // 形状还没取到：SAM 块先填外接框（和以前一样）
                        if let l = store.lastStroke, l.block == c.编号 { drawStroke(l.stroke, size: store.brushSize, color: fill, ctx: ctx) }
                    }
                    if c.编号 == store.selBlock {
                        ctx.setStrokeColor(NSColor.white.withAlphaComponent(0.7).cgColor); ctx.setLineWidth(1)
                        ctx.setLineDash(phase: 0, lengths: [3, 3]); ctx.stroke(rr); ctx.setLineDash(phase: 0, lengths: [])
                    }
                    if c.isHand, c.手画?.提示帧["\(n)"] != nil { label("◆", at: CGPoint(x: rr.maxX + 3, y: rr.minY - 2), color: .white) }
                    if let hf = c.手画?.提示帧["\(n)"] {                   // 遮罩手动跟踪锚点：绿圆=正点，红圆=排除点
                        for pt in hf.点 ?? [] where pt.count == 2 {
                            let v = CGPoint(x: store.offset.x + pt[0] * store.zoom, y: store.offset.y + pt[1] * store.zoom)
                            let cr = CGRect(x: v.x - 6, y: v.y - 6, width: 12, height: 12)
                            ctx.setFillColor(NSColor.systemGreen.cgColor); ctx.fillEllipse(in: cr)
                            ctx.setStrokeColor(NSColor.white.cgColor); ctx.setLineWidth(1.8); ctx.strokeEllipse(in: cr)
                        }
                        for pt in hf.排除 ?? [] where pt.count == 2 {
                            let v = CGPoint(x: store.offset.x + pt[0] * store.zoom, y: store.offset.y + pt[1] * store.zoom)
                            let cr = CGRect(x: v.x - 6, y: v.y - 6, width: 12, height: 12)
                            ctx.setFillColor(NSColor.systemRed.cgColor); ctx.fillEllipse(in: cr)
                            ctx.setStrokeColor(NSColor.white.cgColor); ctx.setLineWidth(1.8); ctx.strokeEllipse(in: cr)
                            ctx.strokeLineSegments(between: [CGPoint(x: v.x - 3, y: v.y), CGPoint(x: v.x + 3, y: v.y)])
                        }
                    }
                    continue
                }
                if !sampleShown {                                  // 看样张时颜色块只画框，不挡成片
                    ctx.setFillColor(fill.cgColor)
                    ctx.fill(rr)
                }
                let csel = c.编号 == store.selBlock
                ctx.setStrokeColor((csel ? NSColor.white : NSColor.white.withAlphaComponent(0.6)).cgColor)
                ctx.setLineWidth(csel ? 2 : 1)
                ctx.setLineDash(phase: 0, lengths: c.isKeyed ? [4, 3] : [])
                ctx.stroke(rr)
                ctx.setLineDash(phase: 0, lengths: [])
                if c.isKeyed { label(c.hasKey(at: n) ? "◆" : "◇", at: CGPoint(x: rr.maxX + 3, y: rr.minY - 2), color: .white) }
                if let tp = c.trackPoint(at: n) {                      // 跟踪点：绿色十字
                    let v = CGPoint(x: store.offset.x + tp.x * store.zoom, y: store.offset.y + tp.y * store.zoom)
                    ctx.setStrokeColor(NSColor.systemGreen.cgColor); ctx.setLineWidth(2)
                    ctx.strokeLineSegments(between: [CGPoint(x: v.x - 9, y: v.y), CGPoint(x: v.x + 9, y: v.y), CGPoint(x: v.x, y: v.y - 9), CGPoint(x: v.x, y: v.y + 9)])
                }
                if csel && c.遮罩 == nil && !c.isFace { handles(rr, edges: true, ctx: ctx) }
            }
            if sel && store.selBlock == nil { handles(r, edges: false, ctx: ctx) }
        }
        // 没有导出框（或尚未挂到任何导出框的整画找脸）：直接全画面实时显示绿脸椭圆
        let hasFaceBlock = data.导出框.contains { $0.颜色块.contains(where: \.isFace) }
        if !hasFaceBlock && !sampleShown && !store.facePaths.isEmpty {
            let fill = NSColor(srgbRed: 0, green: 1, blue: 0, alpha: store.blockOpacity)
            drawFaceEllipses(in: nil, color: fill, showUnchecked: true, ctx: ctx)
        }
        }
        // 转深度模式：画笔手涂的「模糊保护区（不转深度、只做高斯模糊）」在画布上以半透明青色实时预览
        if store.inspectorMode == .depth, (data.upscale.路线 ?? "人头模糊") == "人头模糊" {
            let cyan = NSColor.systemCyan.withAlphaComponent(0.40)
            if let tm = store.upscaleBlurMasks[n], data.upscale.模糊跟踪?.文件 != nil {
                drawMask(tm, color: cyan, ctx: ctx)
            } else if let blurStrokes = data.upscale.模糊笔画, !blurStrokes.isEmpty {
                ctx.saveGState()
                ctx.beginTransparencyLayer(auxiliaryInfo: nil)
                for st in blurStrokes {
                    if let rng = st.范围, rng.count == 2, (n < rng[0] || n > rng[1]) { continue }
                    let pts = st.点.compactMap { $0.count == 2 ? CGPoint(x: $0[0], y: $0[1]) : nil }
                    guard !pts.isEmpty else { continue }
                    let fake = Drag(kind: .stroke, start: pts[0], points: pts, erase: st.擦)
                    if st.擦 { ctx.setBlendMode(.clear) } else { ctx.setBlendMode(.normal) }
                    drawStroke(fake, size: st.粗, color: cyan, ctx: ctx)
                }
                ctx.setBlendMode(.normal)
                ctx.endTransparencyLayer()
                ctx.restoreGState()
            }
        }
        if let d = store.drag, d.kind == .stroke, store.tool == .region {}   // 改替换区的笔画在替换区上面画（见下）
        else if let d = store.drag, d.kind == .stroke, store.inspectorMode == .depth {
            drawStroke(d, size: store.brushSize, color: NSColor.systemCyan.withAlphaComponent(0.45), ctx: ctx)
        }
        else if let d = store.drag, d.kind == .stroke {               // 正在画的这一笔
            let col = (store.block?.isHand == true ? store.block?.颜色 : nil) ?? store.newColor
            let (cr, cg, cbl) = Geometry.colors[col] ?? (1, 0, 0)
            drawStroke(d, size: store.brushSize, color: NSColor(srgbRed: cr, green: cg, blue: cbl, alpha: store.blockOpacity), ctx: ctx)
        } else if let l = store.lastStroke, l.block == -1 {
            let (cr, cg, cbl) = Geometry.colors[store.newColor] ?? (1, 0, 0)
            drawStroke(l.stroke, size: store.brushSize, color: NSColor(srgbRed: cr, green: cg, blue: cbl, alpha: store.blockOpacity), ctx: ctx)
        }
        if store.brushing, let h = store.hover {                 // 笔刷光标：笔刷大小的圆圈（⇧ = 橡皮，虚线）
            let r = store.brushSize * store.zoom / 2
            let c = CGPoint(x: store.offset.x + h.x * store.zoom, y: store.offset.y + h.y * store.zoom)
            let circle = CGRect(x: c.x - r, y: c.y - r, width: 2 * r, height: 2 * r)
            let erasing = NSEvent.modifierFlags.contains(.shift)
            ctx.saveGState()
            ctx.setLineWidth(1)
            if erasing { ctx.setLineDash(phase: 0, lengths: [3, 3]) }
            ctx.setStrokeColor(NSColor.black.withAlphaComponent(0.6).cgColor); ctx.strokeEllipse(in: circle.insetBy(dx: -1, dy: -1))
            ctx.setStrokeColor(NSColor.white.cgColor); ctx.strokeEllipse(in: circle)
            ctx.restoreGState()
        }
        let diffShown = store.showsSample && store.layer == .diff                            // 看差分时不挡
        if store.showRisk, let p = store.patch { drawRisk(p, ctx: ctx) }
        // 替换区：改替换区时总画；看预览时不画（要看就切到「改替换区」）
        if clean && store.showMask && store.tool != .region, !diffShown {          // 看预览时的遮罩（M）：所有补丁一起画，每个补丁一种颜色
            for (i, p) in store.patches.enumerated() where !p.停用 { drawRegion(p, i, ctx: ctx, light: true) }
        } else if (store.showRegion && store.tool == .select && !clean) || store.tool == .region, !diffShown, let p = store.patch {
            drawRegion(p, store.selPatch, ctx: ctx)
        }
        if store.tool == .region {                                // 改替换区：正在画的、刚画完还没取回新轮廓的一笔（加 = 紫，减 = 擦出画面）
            let purple = NSColor.systemPurple.withAlphaComponent(0.45)
            if let d = store.drag, d.kind == .stroke { drawStroke(d, size: store.brushSize, color: purple, ctx: ctx) }
            else if let l = store.lastRegionStroke { drawStroke(l.stroke, size: store.brushSize, color: purple, ctx: ctx) }
        }
        if let d = store.drag, d.kind == .newBox || d.kind == .newBlock {
            let r = store.toView(d.rect)
            ctx.setStrokeColor(NSColor.systemYellow.cgColor); ctx.setLineWidth(1.5)
            ctx.stroke(d.kind == .newBox ? r.insetBy(dx: -0.75, dy: -0.75) : r)
            if d.kind == .newBlock, let (cr, cg, cbl) = Geometry.colors[store.newColor] {
                ctx.setFillColor(NSColor(srgbRed: cr, green: cg, blue: cbl, alpha: store.blockOpacity).cgColor); ctx.fill(r)
            }
        }
        if let d = store.drag, d.kind != .pan, d.moved {
            let r = d.rect
            var s = "\(Int(r.minX)), \(Int(r.minY))  \(Int(r.width))×\(Int(r.height))"
            if [.newBox, .moveBox, .resizeBox].contains(d.kind) {
                let o = d.kind == .newBox ? store.newOrient : (data.box(d.id)?.方向 ?? "竖")
                s += "  放大 \(String(format: "%.2f", Double(Geometry.out[o]!.0) / r.width)) 倍"
            }
            let v = store.toView(r)
            label(s, at: CGPoint(x: v.minX, y: v.maxY + 4), color: .systemYellow)
        }
    }

    private func label(_ s: String, at p: CGPoint, color: NSColor) {
        let a: [NSAttributedString.Key: Any] = [.font: NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium),
                                                .foregroundColor: color, .backgroundColor: NSColor.black.withAlphaComponent(0.55)]
        (s as NSString).draw(at: p, withAttributes: a)
    }

    private func handlePoints(_ r: CGRect, edges: Bool) -> [CGPoint] {
        var p = [CGPoint(x: r.minX, y: r.minY), CGPoint(x: r.maxX, y: r.minY), CGPoint(x: r.maxX, y: r.maxY), CGPoint(x: r.minX, y: r.maxY)]
        if edges { p += [CGPoint(x: r.midX, y: r.minY), CGPoint(x: r.maxX, y: r.midY), CGPoint(x: r.midX, y: r.maxY), CGPoint(x: r.minX, y: r.midY)] }
        return p
    }

    private func handles(_ r: CGRect, edges: Bool, ctx: CGContext) {
        for p in handlePoints(r, edges: edges) {
            let h = CGRect(x: p.x - 4, y: p.y - 4, width: 8, height: 8)
            ctx.setFillColor(NSColor.white.cgColor); ctx.fill(h)
            ctx.setStrokeColor(NSColor.black.cgColor); ctx.setLineWidth(1); ctx.stroke(h)
        }
    }

    /// 拖动中就用预览位置
    func rectFor(box b: ExportBox) -> CGRect {
        if let d = store?.drag, d.id == b.编号, [.moveBox, .resizeBox].contains(d.kind) { return d.rect }
        return b.rect
    }
    func rectFor(block c: Block, frame n: Int) -> CGRect {
        if let d = store?.drag, d.id == c.编号, [.moveBlock, .resizeBlock].contains(d.kind) { return d.rect }
        return c.rect(at: n)
    }

    // MARK: 鼠标
    override func mouseDown(with e: NSEvent) {
        window?.makeFirstResponder(self)
        guard let store, let data = store.data else { return }
        let vp = convert(e.locationInWindow, from: nil)
        guard bounds.contains(vp) else { return }      // 落在画面外的按下（被手势识别延迟转来的）不算
        let p = store.toImage(vp)
        if store.pickingKeyColor {
            Task { await store.pickKeyColor(at: p) }
            return
        }
        if spaceDown || e.modifierFlags.contains(.option) {
            store.drag = Drag(kind: .pan, start: vp, startOffset: store.offset); return
        }
        switch store.tool {
        case .box:
            store.drag = Drag(kind: .newBox, start: p, rect: CGRect(origin: p, size: .zero))
        case .block:
            let inside = data.导出框.last { $0.rect.contains(p) }
            guard let b = inside ?? store.box else { store.status = "先画导出框，颜色块要画在导出框里"; return }
            store.selBox = b.编号
            store.drag = Drag(kind: .newBlock, id: b.编号, start: p, rect: CGRect(origin: p, size: .zero))
        case .track:
            let neg = e.modifierFlags.contains(.shift) || e.type == .rightMouseDown
            Task { await store.startTrack(at: p, neg: neg) }
        case .brush, .region:
            let erase = e.modifierFlags.contains(.shift)
            store.drag = Drag(kind: .stroke, start: p, points: [p], erase: erase)
        case .select:
            // 1 选中颜色块的把手 2 选中导出框的四角 3 颜色块 4 导出框 5 空白处拖动 = 平移
            if let c = store.block, c.遮罩 == nil && !c.isFace {
                let r = c.rect(at: store.frame)
                if let h = hit(handlePoints(store.toView(r), edges: true), vp) {
                    store.drag = Drag(kind: .resizeBlock, id: c.编号, handle: h, start: p, startRect: r, rect: r); return
                }
            }
            if let b = store.box, store.selBlock == nil, let h = hit(handlePoints(store.toView(b.rect), edges: false), vp) {
                store.drag = Drag(kind: .resizeBox, id: b.编号, handle: h, start: p, startRect: b.rect, rect: b.rect); return
            }
            for b in data.导出框.reversed() {
                for c in b.颜色块.reversed() where c.rect(at: store.frame).contains(p) {
                    store.selBox = b.编号; store.selBlock = c.编号
                    if c.遮罩 != nil || c.isFace {             // 按遮罩涂 / 手画 / 人脸涂绿：形状跟着遮罩，只选中、不拖（拖空白 = 平移）
                        store.drag = Drag(kind: .pan, start: vp, startOffset: store.offset)
                        Task { await store.refreshPlan() }
                        return
                    }
                    let r = c.rect(at: store.frame)
                    store.drag = Drag(kind: .moveBlock, id: c.编号, start: p, startRect: r, rect: r)
                    Task { await store.refreshPlan() }
                    return
                }
            }
            if let b = data.导出框.reversed().first(where: { $0.rect.contains(p) }) {
                store.selBox = b.编号; store.selBlock = nil
                store.drag = Drag(kind: .moveBox, id: b.编号, start: p, startRect: b.rect, rect: b.rect)
                Task { await store.refreshPlan() }
                return
            }
            store.selBlock = nil
            store.drag = Drag(kind: .pan, start: vp, startOffset: store.offset)
        }
    }

    private func hit(_ pts: [CGPoint], _ p: CGPoint) -> Int? {
        pts.firstIndex { abs($0.x - p.x) <= 6 && abs($0.y - p.y) <= 6 }
    }

    override func mouseDragged(with e: NSEvent) {
        guard let store, var d = store.drag else { return }
        let vp = convert(e.locationInWindow, from: nil)
        let p = store.toImage(vp)
        let W = store.W, H = store.H
        if d.kind == .pan {
            if spaceDown { spaceDragged = true }
            store.offset = CGPoint(x: d.startOffset.x + vp.x - d.start.x, y: d.startOffset.y + vp.y - d.start.y)
            store.userZoomed = true
            return
        }
        if d.kind == .stroke {                   // 笔刷：点隔开一点再记（屏幕上 2 点、原片上笔刷直径的 1/10，取大的）
            let gap = max(2 / store.zoom, store.brushSize / 10)
            if let q = d.points.last, hypot(p.x - q.x, p.y - q.y) >= gap { d.points.append(p); d.moved = true }
            store.hover = p
            store.drag = d
            return
        }
        let dx = p.x - d.start.x, dy = p.y - d.start.y
        if abs(dx) * store.zoom > 4 || abs(dy) * store.zoom > 4 { d.moved = true }   // 点一下时手会抖 1–3 个点：不算挪动
        switch d.kind {
        case .newBox:
            d.rect = lockedBox(anchor: d.start, to: p, orient: store.newOrient)
        case .moveBox:
            let o = store.data?.box(d.id)?.方向 ?? "竖"
            d.rect = Geometry.normBox(o, x: d.startRect.minX + dx, y: d.startRect.minY + dy, w: d.startRect.width, W: W, H: H)
        case .resizeBox:
            let o = store.data?.box(d.id)?.方向 ?? "竖"
            let r = d.startRect
            let anchor = [CGPoint(x: r.maxX, y: r.maxY), CGPoint(x: r.minX, y: r.maxY), CGPoint(x: r.minX, y: r.minY), CGPoint(x: r.maxX, y: r.minY)][d.handle]
            d.rect = lockedBox(anchor: anchor, to: p, orient: o)
        case .newBlock:
            d.rect = CGRect(x: min(d.start.x, p.x), y: min(d.start.y, p.y), width: abs(dx), height: abs(dy))
        case .moveBlock:
            d.rect = d.startRect.offsetBy(dx: dx, dy: dy)
        case .resizeBlock:
            var x0 = d.startRect.minX, y0 = d.startRect.minY, x1 = d.startRect.maxX, y1 = d.startRect.maxY
            switch d.handle {
            case 0: x0 += dx; y0 += dy
            case 1: x1 += dx; y0 += dy
            case 2: x1 += dx; y1 += dy
            case 3: x0 += dx; y1 += dy
            case 4: y0 += dy
            case 5: x1 += dx
            case 6: y1 += dy
            default: x0 += dx
            }
            d.rect = CGRect(x: min(x0, x1), y: min(y0, y1), width: max(1, abs(x1 - x0)), height: max(1, abs(y1 - y0)))
        case .pan, .stroke: break
        }
        store.drag = d
    }

    /// 锁定比例的像素级对齐导出框：锚点先落到原片整数像素边界，先量化宽高为严格比例整数倍，再从锚点往拖动方向展开，防止往左/上拖时锚点角跳动偏移
    private func lockedBox(anchor a: CGPoint, to p: CGPoint, orient: String) -> CGRect {
        guard let store else { return .zero }
        let (ra, rb) = Geometry.ratio[orient]!
        let W = store.W, H = store.H
        let ax = min(max(0, Int(a.x.rounded(.toNearestOrEven))), W)
        let ay = min(max(0, Int(a.y.rounded(.toNearestOrEven))), H)
        let goRight = p.x >= Double(ax), goDown = p.y >= Double(ay)
        let maxWAvail = goRight ? (W - ax) : ax
        let maxHAvail = goDown ? (H - ay) : ay
        let kBound = max(2, min(min(W / ra, H / rb), min(max(2 * ra, maxWAvail) / ra, max(2 * rb, maxHAvail) / rb)))
        let rawW = max(abs(p.x - Double(ax)), abs(p.y - Double(ay)) * Double(ra) / Double(rb))
        let k = min(max(2, Int((rawW / Double(ra)).rounded(.toNearestOrEven))), kBound)
        let bw = ra * k, bh = rb * k
        let bx = min(max(0, goRight ? ax : ax - bw), W - bw)
        let by = min(max(0, goDown ? ay : ay - bh), H - bh)
        return CGRect(x: bx, y: by, width: bw, height: bh)
    }

    override func mouseUp(with e: NSEvent) {
        guard let store, let d = store.drag else { return }
        let r = d.rect
        if d.kind == .stroke {                   // 一笔画完（点一下也算一个圆点）
            var last = d
            let p = store.toImage(convert(e.locationInWindow, from: nil))
            if let q = last.points.last, q != p { last.points.append(p) }
            store.drag = nil
            if store.tool == .region { Task { @MainActor in await store.addRegionStroke(last) } }
            else { Task { @MainActor in await store.addStroke(last) } }
            return
        }
        Task { @MainActor in
            defer { store.drag = nil }
            guard d.kind != .pan, d.moved else { return }
            switch d.kind {
            case .newBox:
                if let res = await store.cmd("box_add", ["orient": store.newOrient, "rect": [r.minX, r.minY, r.width]]),
                   let id = res["导出框"] as? Int {
                    store.selBox = id; store.selBlock = nil; store.tool = .select; await store.refreshPlan()
                }
            case .moveBox, .resizeBox:
                await store.cmd("box_set", ["box": d.id, "rect": [r.minX, r.minY, r.width]])
            case .newBlock:
                if r.width * store.zoom < 3 || r.height * store.zoom < 3 { return }
                if let res = await store.cmd("block_add", ["box": d.id, "color": store.newColor,
                                                          "rect": [r.minX, r.minY, r.width, r.height]]),
                   let id = res["颜色块"] as? Int { store.selBlock = id; store.tool = .select }
            case .moveBlock, .resizeBlock:
                let rect = [r.minX, r.minY, r.width, r.height]
                if store.data?.block(d.id)?.1.isKeyed == true {   // 打过关键帧的块：在当前帧记关键帧
                    await store.cmd("key_set", ["block": d.id, "frame": store.frame, "rect": rect])
                } else {
                    await store.cmd("block_set", ["block": d.id, "rect": rect])
                }
            case .pan, .stroke: break
            }
        }
    }

    override func rightMouseDown(with e: NSEvent) { mouseDown(with: e) }
    override func otherMouseDown(with e: NSEvent) {
        guard let store else { return }
        store.drag = Drag(kind: .pan, start: convert(e.locationInWindow, from: nil), startOffset: store.offset)
    }
    override func otherMouseDragged(with e: NSEvent) { mouseDragged(with: e) }
    override func otherMouseUp(with e: NSEvent) { store?.drag = nil }

    // MARK: 缩放平移
    override func scrollWheel(with e: NSEvent) {
        guard let store else { return }
        let vp = convert(e.locationInWindow, from: nil)
        if store.brushing && e.modifierFlags.contains(.command) {     // 笔刷：⌘ 滚轮调粗细
            var dy = e.hasPreciseScrollingDeltas ? e.scrollingDeltaY / 60 : e.scrollingDeltaY / 4
            if e.isDirectionInvertedFromDevice { dy = -dy }
            store.brushSize = max(1, min(2000, (store.brushSize * exp(dy * 0.5)).rounded()))
            return
        }
        // 鼠标在画面上滚轮 = 以鼠标处为中心缩放（往上滚放大）；平移用拖空白处、按住空格或 ⌥ 拖、中键拖
        var dy = e.hasPreciseScrollingDeltas ? e.scrollingDeltaY / 120 : e.scrollingDeltaY / 8
        if e.isDirectionInvertedFromDevice { dy = -dy }      // 系统开了「自然滚动」时方向是反的
        if dy != 0 { store.zoomAround(vp, to: store.zoom * exp(dy)) }
    }

    override func magnify(with e: NSEvent) {
        guard let store else { return }
        store.zoomAround(convert(e.locationInWindow, from: nil), to: store.zoom * (1 + e.magnification))
    }

    // MARK: 键盘
    override func keyDown(with e: NSEvent) {
        guard let store else { return }
        let ch = e.charactersIgnoringModifiers?.lowercased() ?? ""
        let shift = e.modifierFlags.contains(.shift), opt = e.modifierFlags.contains(.option)
        switch (e.keyCode, ch) {
        case (123, _): store.player.step(shift ? -10 : -1)
        case (124, _): store.player.step(shift ? 10 : 1)
        case (115, _): store.seek(0)
        case (119, _): store.seek(store.N - 1)
        case (51, _), (117, _): Task { await store.deleteSelected() }
        case (53, _): if store.tool == .track || store.tool == .region { store.tool = .select } else { store.selBlock = nil; store.drag = nil }   // 笔刷时 Esc = 取消选中，下一笔新建一块
        case (_, "j"), (_, "l"): store.player.jkl(Character(ch))
        case (_, "k"): if shift { Task { await store.keyframeHere() } } else { store.player.jkl("k") }
        case (_, "i"): Task { await store.setInOut(isIn: true, clear: opt) }
        case (_, "o"): Task { await store.setInOut(isIn: false, clear: opt) }
        case (_, "v"): store.tool = .select
        case (_, "b"): store.tool = .box
        case (_, "c"): store.tool = .block
        case (_, "t"): store.tool = .track
        case (_, "p"): store.tool = .brush
        case (_, "r"): store.tool = .region
        case (_, "q"): store.reportProblem()
        case (_, ","): store.jumpSample(-1)
        case (_, "."): store.jumpSample(1)
        case (_, "["): store.jumpKey(-1)
        case (_, "]"): store.jumpKey(1)
        case (_, "?"), (_, "/"): if shift || ch == "?" { store.showShortcuts.toggle() } else { super.keyDown(with: e) }
        default: super.keyDown(with: e)
        }
    }

    /// 整个窗口的按键（用户 10-21：点过别的按钮后空格就不灵）：空格、M、F、Esc（全屏时）不管焦点在哪都管用，正在文字框里打字除外；
    /// 空格松开时切播放 / 暂停，按住空格拖了鼠标（平移）就不切；← → 焦点不在画面上时也逐帧
    func windowKey(_ e: NSEvent) -> NSEvent? {
        guard let store, e.window === window else { return e }
        if let t = window?.firstResponder as? NSText, t.isEditable { return e }
        if !e.modifierFlags.intersection([.command, .control]).isEmpty { return e }
        let down = e.type == .keyDown
        if e.keyCode == 49 {
            if down { if !e.isARepeat { spaceDown = true; spaceDragged = false } }
            else { spaceDown = false; if !spaceDragged { store.player.togglePlay() } }
            return nil
        }
        guard down else { return e }
        let ch = e.charactersIgnoringModifiers?.lowercased() ?? ""
        if ch == "m" { store.toggleMask(); return nil }
        if ch == "f" { store.toggleFullscreen(); return nil }
        if e.keyCode == 53 && store.fullscreen { store.toggleFullscreen(false); return nil }
        if window?.firstResponder !== self, e.keyCode == 123 || e.keyCode == 124 {
            store.player.step((e.keyCode == 123 ? -1 : 1) * (e.modifierFlags.contains(.shift) ? 10 : 1)); return nil
        }
        return e
    }
}

/// Metal 画面 + 叠加层
final class ViewerContainer: NSView {
    let mtk: MTKView
    let overlay = OverlayView()
    let renderer: Renderer

    @MainActor init(store: AppStore) {
        let dev = MTLCreateSystemDefaultDevice()!
        mtk = MTKView(frame: .zero, device: dev)
        mtk.colorPixelFormat = .bgr10a2Unorm
        mtk.framebufferOnly = true
        // 自己用定时器驱动刷新：窗口被别的程序完全挡住时，系统会停掉 MTKView 自带的刷新（后台也要能出画面）
        mtk.isPaused = true
        mtk.enableSetNeedsDisplay = false
        renderer = Renderer(device: dev, format: mtk.colorPixelFormat)
        super.init(frame: .zero)
        renderer.store = store
        mtk.delegate = renderer
        (mtk.layer as? CAMetalLayer)?.colorspace = CGColorSpace(name: CGColorSpace.itur_709)   // 视频 709：交给系统色彩管理
        overlay.store = store
        overlay.renderer = renderer
        for v in [mtk, overlay] as [NSView] { v.translatesAutoresizingMaskIntoConstraints = true; v.autoresizingMask = [.width, .height]; addSubview(v) }
        overlay.observe()
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .keyUp]) { [weak self] e in
            MainActor.assumeIsolated { self?.overlay.windowKey(e) ?? e }
        }
        NotificationCenter.default.addObserver(forName: NSWindow.didExitFullScreenNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { if self?.overlay.store?.fullscreen == true { self?.overlay.store?.fullscreen = false } }   // 点绿灯退出全屏
        }
        let t = Timer(timeInterval: 1.0 / 60, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { if let v = self?.mtk, v.window != nil { v.draw() } }
        }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }
    var timer: Timer?
    var keyMonitor: Any?
    deinit { timer?.invalidate(); if let m = keyMonitor { NSEvent.removeMonitor(m) } }
    required init?(coder: NSCoder) { fatalError() }

    override func layout() {
        super.layout()
        mtk.frame = bounds; overlay.frame = bounds
        guard let store = overlay.store else { return }
        Task { @MainActor in
            let changed = store.viewSize != bounds.size
            store.viewSize = bounds.size
            store.backing = window?.backingScaleFactor ?? 2
            // 没手动缩放、平移过：窗口变大小时跟着重新适合
            if store.data != nil && (store.needsFit || (changed && !store.userZoomed)) { store.fit() }
        }
    }
}

struct ViewerRepresentable: NSViewRepresentable {
    let store: AppStore
    func makeNSView(context: Context) -> ViewerContainer { ViewerContainer(store: store) }
    func updateNSView(_ v: ViewerContainer, context: Context) {
        if store.needsFit && store.data != nil && v.bounds.width > 10 {
            DispatchQueue.main.async { store.viewSize = v.bounds.size; store.fit() }
        }
    }
}
