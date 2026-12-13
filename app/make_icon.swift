#!/usr/bin/env swift
// 视频修复工具 macOS 应用图标生成器（100% 纯原生 CoreGraphics / AppKit 矢量几何绘制，无任何外部素材依赖，完全原创可商用）。
// 用法：swift app/make_icon.swift [输出.icns路径] [可选1024预览.png路径]
import AppKit
import CoreGraphics
import Foundation

func srgb(_ hex: UInt32, _ alpha: CGFloat = 1.0) -> NSColor {
    NSColor(
        srgbRed: CGFloat((hex >> 16) & 0xFF) / 255.0,
        green: CGFloat((hex >> 8) & 0xFF) / 255.0,
        blue: CGFloat(hex & 0xFF) / 255.0,
        alpha: alpha
    )
}

func cgColor(_ hex: UInt32, _ alpha: CGFloat = 1.0) -> CGColor {
    srgb(hex, alpha).cgColor
}

/// Apple macOS 原生图标连续曲率圆角矩形（直边与圆角平滑衔接，符合 Big Sur / Sequoia 网格比例）
func squirclePath(in rect: CGRect, radius r: CGFloat) -> NSBezierPath {
    let path = NSBezierPath()
    let minX = rect.minX, maxX = rect.maxX, minY = rect.minY, maxY = rect.maxY
    let c = min(r, min(rect.width, rect.height) * 0.5)
    let k = c * 0.585

    path.move(to: CGPoint(x: minX + c, y: maxY))
    path.line(to: CGPoint(x: maxX - c, y: maxY))
    path.curve(to: CGPoint(x: maxX, y: maxY - c),
               controlPoint1: CGPoint(x: maxX - c + k, y: maxY),
               controlPoint2: CGPoint(x: maxX, y: maxY - c + k))
    path.line(to: CGPoint(x: maxX, y: minY + c))
    path.curve(to: CGPoint(x: maxX - c, y: minY),
               controlPoint1: CGPoint(x: maxX, y: minY + c - k),
               controlPoint2: CGPoint(x: maxX - c + k, y: minY))
    path.line(to: CGPoint(x: minX + c, y: minY))
    path.curve(to: CGPoint(x: minX, y: minY + c),
               controlPoint1: CGPoint(x: minX + c - k, y: minY),
               controlPoint2: CGPoint(x: minX, y: minY + c - k))
    path.line(to: CGPoint(x: minX, y: maxY - c))
    path.curve(to: CGPoint(x: minX + c, y: maxY),
               controlPoint1: CGPoint(x: minX, y: maxY - c + k),
               controlPoint2: CGPoint(x: minX + c - k, y: maxY))
    path.close()
    return path
}

func drawLinearGradient(_ ctx: CGContext, colors: [(UInt32, CGFloat, CGFloat)], from p0: CGPoint, to p1: CGPoint) {
    let space = CGColorSpace(name: CGColorSpace.sRGB)!
    let cgCols = colors.map { cgColor($0.0, $0.1) } as CFArray
    var locs = colors.map { $0.2 }
    if let grad = CGGradient(colorsSpace: space, colors: cgCols, locations: &locs) {
        ctx.drawLinearGradient(grad, start: p0, end: p1, options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
    }
}

func drawRadialGlow(_ ctx: CGContext, center: CGPoint, radius: CGFloat, color: UInt32, alpha: CGFloat) {
    let space = CGColorSpace(name: CGColorSpace.sRGB)!
    let cols = [cgColor(color, alpha), cgColor(color, alpha * 0.32), cgColor(color, 0.0)] as CFArray
    var locs: [CGFloat] = [0.0, 0.45, 1.0]
    if let grad = CGGradient(colorsSpace: space, colors: cols, locations: &locs) {
        ctx.drawRadialGradient(grad, startCenter: center, startRadius: 0, endCenter: center, endRadius: radius, options: [])
    }
}

/// 在 1024×1024 逻辑坐标系上绘制完整图标，并按目标物理像素与逻辑点数无损光栅化为 PNG
func renderIcon(pixels: Int, points: Int) -> Data {
    let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: pixels,
        pixelsHigh: pixels,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    )!
    rep.size = NSSize(width: points, height: points)

    NSGraphicsContext.saveGraphicsState()
    let gctx = NSGraphicsContext(bitmapImageRep: rep)!
    gctx.imageInterpolation = .high
    NSGraphicsContext.current = gctx
    let ctx = gctx.cgContext

    let scale = CGFloat(points) / 1024.0
    ctx.scaleBy(x: scale, y: scale)

    // 1. Apple macOS 标准图标外框（1024 画布内居中 824×824，圆角半径 185）
    let bodyRect = CGRect(x: 100, y: 100, width: 824, height: 824)
    let bodyPath = squirclePath(in: bodyRect, radius: 185.0)

    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -14), blur: 28, color: cgColor(0x000000, 0.48))
    srgb(0x16181D).setFill()
    bodyPath.fill()
    ctx.restoreGState()

    // 2. 深色阳极氧化钛灰底板（对齐 Theme.swift 达芬奇深色中性调色台分层）
    ctx.saveGState()
    bodyPath.addClip()
    drawLinearGradient(
        ctx,
        colors: [
            (0x2D313A, 1.0, 0.0),
            (0x1D2027, 1.0, 0.50),
            (0x121419, 1.0, 1.0)
        ],
        from: CGPoint(x: 240, y: 924),
        to: CGPoint(x: 780, y: 100)
    )
    drawRadialGlow(ctx, center: CGPoint(x: 320, y: 850), radius: 500, color: 0x6A7894, alpha: 0.16)
    drawRadialGlow(ctx, center: CGPoint(x: 640, y: 520), radius: 380, color: 0x3ECF8E, alpha: 0.09)

    // 细微精密像素对齐参考网格
    ctx.setStrokeColor(cgColor(0xFFFFFF, 0.024))
    ctx.setLineWidth(1.5)
    for step in stride(from: 180, through: 840, by: 66) {
        let p = CGFloat(step)
        ctx.move(to: CGPoint(x: p, y: 100)); ctx.addLine(to: CGPoint(x: p, y: 924))
        ctx.move(to: CGPoint(x: 100, y: p)); ctx.addLine(to: CGPoint(x: 924, y: p))
    }
    ctx.strokePath()

    // 3. 电影胶片 / 调色监视器主画幅框
    let frameOuter = CGRect(x: 170, y: 312, width: 684, height: 472)
    let framePath = NSBezierPath(roundedRect: frameOuter, xRadius: 44, yRadius: 44)
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -10), blur: 24, color: cgColor(0x000000, 0.55))
    srgb(0x111318).setFill()
    framePath.fill()
    ctx.restoreGState()

    ctx.saveGState()
    framePath.addClip()
    drawLinearGradient(
        ctx,
        colors: [(0x292D36, 1.0, 0.0), (0x1A1D23, 1.0, 1.0)],
        from: CGPoint(x: 512, y: frameOuter.maxY),
        to: CGPoint(x: 512, y: frameOuter.minY)
    )

    // 左右电影胶片齿孔导轨
    for sideX in [CGFloat(192), CGFloat(804)] {
        for idx in 0..<5 {
            let hy = frameOuter.minY + 46 + CGFloat(idx) * 86
            let hole = NSBezierPath(roundedRect: CGRect(x: sideX, y: hy, width: 28, height: 46), xRadius: 8, yRadius: 8)
            srgb(0x0D0F13).setFill()
            hole.fill()
            srgb(0xFFFFFF, 0.10).setStroke()
            hole.lineWidth = 1.5
            hole.stroke()
        }
    }
    ctx.restoreGState()

    srgb(0xFFFFFF, 0.14).setStroke()
    framePath.lineWidth = 3.0
    framePath.stroke()

    // 4. 内部 16:9 画面视口与核心补丁替换框定义
    let screenRect = CGRect(x: 242, y: 344, width: 540, height: 408)
    let screenPath = NSBezierPath(roundedRect: screenRect, xRadius: 24, yRadius: 24)
    let patchRect = CGRect(x: 428, y: 396, width: 318, height: 302)
    let patchInnerClip = NSBezierPath(roundedRect: patchRect.insetBy(dx: 4, dy: 4), xRadius: 16, yRadius: 16)
    let splitX: CGFloat = 492

    ctx.saveGState()
    screenPath.addClip()

    drawLinearGradient(
        ctx,
        colors: [(0x121A28, 1.0, 0.0), (0x0B0E14, 1.0, 1.0)],
        from: CGPoint(x: 512, y: screenRect.maxY),
        to: CGPoint(x: 512, y: screenRect.minY)
    )

    // 左半侧（修复前）：冷灰蓝底 + 错位残差色块 + 断裂抖动曲线
    ctx.saveGState()
    ctx.clip(to: CGRect(x: screenRect.minX, y: screenRect.minY, width: splitX - screenRect.minX, height: screenRect.height))
    drawRadialGlow(ctx, center: CGPoint(x: 356, y: 530), radius: 240, color: 0x3B6AA0, alpha: 0.28)

    let glitchBars: [(CGFloat, CGFloat, CGFloat, CGFloat, UInt32, CGFloat)] = [
        (272, 594, 146, 20, 0x4E6A8F, 0.40),
        (306, 554, 168, 24, 0x6783A8, 0.48),
        (264, 512, 196, 22, 0x3E5778, 0.44),
        (328, 472, 146, 20, 0xE0574A, 0.44),
        (288, 434, 162, 18, 0x4E6A8F, 0.34)
    ]
    for (gx, gy, gw, gh, col, al) in glitchBars {
        let gp = NSBezierPath(roundedRect: CGRect(x: gx, y: gy, width: gw, height: gh), xRadius: 6, yRadius: 6)
        srgb(col, al).setFill()
        gp.fill()
    }

    // 左侧同一走向的断续抖动折线，在分界线处正好汇入右侧平滑修复曲线
    let brokenWave = NSBezierPath()
    brokenWave.move(to: CGPoint(x: 262, y: 454))
    brokenWave.line(to: CGPoint(x: 322, y: 492))
    brokenWave.move(to: CGPoint(x: 342, y: 478))
    brokenWave.line(to: CGPoint(x: 408, y: 528))
    brokenWave.move(to: CGPoint(x: 428, y: 518))
    brokenWave.line(to: CGPoint(x: splitX, y: 552))
    srgb(0x8CAACE, 0.72).setStroke()
    brokenWave.lineWidth = 9.5
    brokenWave.lineCapStyle = .round
    brokenWave.stroke()
    ctx.restoreGState()

    // 右半侧（修复后，严格收纳在补丁替换区框内）：无缝调色光晕 + 丝滑连续电影曲线
    ctx.saveGState()
    patchInnerClip.addClip()
    ctx.clip(to: CGRect(x: splitX, y: patchRect.minY, width: patchRect.maxX - splitX, height: patchRect.height))

    drawRadialGlow(ctx, center: CGPoint(x: 626, y: 558), radius: 240, color: 0xF09B43, alpha: 0.45)
    drawRadialGlow(ctx, center: CGPoint(x: 548, y: 470), radius: 210, color: 0x3ECF8E, alpha: 0.36)

    let ribbon = NSBezierPath()
    ribbon.move(to: CGPoint(x: splitX - 8, y: 552))
    ribbon.curve(
        to: CGPoint(x: patchRect.maxX + 6, y: 608),
        controlPoint1: CGPoint(x: 568, y: 598),
        controlPoint2: CGPoint(x: 658, y: 516)
    )
    ribbon.line(to: CGPoint(x: patchRect.maxX + 6, y: 392))
    ribbon.line(to: CGPoint(x: splitX - 8, y: 392))
    ribbon.close()

    ctx.saveGState()
    ribbon.addClip()
    drawLinearGradient(
        ctx,
        colors: [(0x3ECF8E, 0.62, 0.0), (0xF3A953, 0.76, 0.56), (0xFF6E54, 0.70, 1.0)],
        from: CGPoint(x: splitX, y: 460),
        to: CGPoint(x: patchRect.maxX, y: 580)
    )
    ctx.restoreGState()

    let smoothCurve = NSBezierPath()
    smoothCurve.move(to: CGPoint(x: splitX, y: 552))
    smoothCurve.curve(
        to: CGPoint(x: patchRect.maxX - 14, y: 604),
        controlPoint1: CGPoint(x: 568, y: 598),
        controlPoint2: CGPoint(x: 656, y: 518)
    )
    ctx.saveGState()
    ctx.setShadow(offset: .zero, blur: 15, color: cgColor(0xFFD089, 0.80))
    srgb(0xFFF5E4, 0.98).setStroke()
    smoothCurve.lineWidth = 11
    smoothCurve.lineCapStyle = .round
    smoothCurve.stroke()
    ctx.restoreGState()
    ctx.restoreGState() // end patchInnerClip

    // 5. 补丁替换区外围羽化晕环、虚线边与四个 L 形精密对位角标
    let featherHalo = NSBezierPath(roundedRect: patchRect.insetBy(dx: -9, dy: -9), xRadius: 24, yRadius: 24)
    srgb(0x52E0A0, 0.22).setStroke()
    featherHalo.lineWidth = 13
    featherHalo.stroke()

    let patchBorder = NSBezierPath(roundedRect: patchRect, xRadius: 18, yRadius: 18)
    let dashPattern: [CGFloat] = [16, 11]
    patchBorder.setLineDash(dashPattern, count: 2, phase: 0)
    srgb(0x6EE7B7, 0.86).setStroke()
    patchBorder.lineWidth = 4.5
    patchBorder.stroke()

    let arm: CGFloat = 34
    let cr: CGFloat = 14
    let corners: [(CGPoint, CGFloat, CGFloat)] = [
        (CGPoint(x: patchRect.minX, y: patchRect.maxY), 1, -1),
        (CGPoint(x: patchRect.maxX, y: patchRect.maxY), -1, -1),
        (CGPoint(x: patchRect.minX, y: patchRect.minY), 1, 1),
        (CGPoint(x: patchRect.maxX, y: patchRect.minY), -1, 1)
    ]
    ctx.saveGState()
    ctx.setShadow(offset: .zero, blur: 10, color: cgColor(0x52E0A0, 0.55))
    for (pt, dx, dy) in corners {
        let cp = NSBezierPath()
        cp.move(to: CGPoint(x: pt.x, y: pt.y + dy * arm))
        cp.line(to: CGPoint(x: pt.x, y: pt.y + dy * cr))
        cp.curve(to: CGPoint(x: pt.x + dx * cr, y: pt.y),
                 controlPoint1: CGPoint(x: pt.x, y: pt.y + dy * 4),
                 controlPoint2: CGPoint(x: pt.x + dx * 4, y: pt.y))
        cp.line(to: CGPoint(x: pt.x + dx * arm, y: pt.y))
        srgb(0xF5F7FA).setStroke()
        cp.lineWidth = 8.5
        cp.lineCapStyle = .round
        cp.stroke()
    }
    ctx.restoreGState()

    // 补丁右上洁净四角星光点
    let starCenter = CGPoint(x: 680, y: 638)
    let starR: CGFloat = 27
    let star = NSBezierPath()
    star.move(to: CGPoint(x: starCenter.x, y: starCenter.y + starR))
    star.curve(to: CGPoint(x: starCenter.x + starR, y: starCenter.y),
               controlPoint1: CGPoint(x: starCenter.x + 3, y: starCenter.y + 7),
               controlPoint2: CGPoint(x: starCenter.x + 7, y: starCenter.y + 3))
    star.curve(to: CGPoint(x: starCenter.x, y: starCenter.y - starR),
               controlPoint1: CGPoint(x: starCenter.x + 7, y: starCenter.y - 3),
               controlPoint2: CGPoint(x: starCenter.x + 3, y: starCenter.y - 7))
    star.curve(to: CGPoint(x: starCenter.x - starR, y: starCenter.y),
               controlPoint1: CGPoint(x: starCenter.x - 3, y: starCenter.y - 7),
               controlPoint2: CGPoint(x: starCenter.x - 7, y: starCenter.y - 3))
    star.curve(to: CGPoint(x: starCenter.x, y: starCenter.y + starR),
               controlPoint1: CGPoint(x: starCenter.x - 7, y: starCenter.y + 3),
               controlPoint2: CGPoint(x: starCenter.x - 3, y: starCenter.y + 7))
    star.close()
    ctx.saveGState()
    ctx.setShadow(offset: .zero, blur: 14, color: cgColor(0xFFE2A8, 0.9))
    srgb(0xFFF9EE).setFill()
    star.fill()
    ctx.restoreGState()

    ctx.restoreGState() // end screenPath clip

    srgb(0xFFFFFF, 0.16).setStroke()
    screenPath.lineWidth = 2.5
    screenPath.stroke()

    // 6. 底部多段补丁时间轴（翡翠绿段 1 + 琥珀橙段 2 重叠慢衔接）
    let tlRect = CGRect(x: 196, y: 174, width: 632, height: 92)
    let tlPath = NSBezierPath(roundedRect: tlRect, xRadius: 24, yRadius: 24)
    srgb(0x101217, 0.92).setFill()
    tlPath.fill()
    srgb(0xFFFFFF, 0.10).setStroke()
    tlPath.lineWidth = 2.0
    tlPath.stroke()

    let seg1 = NSBezierPath(roundedRect: CGRect(x: 232, y: 224, width: 292, height: 20), xRadius: 10, yRadius: 10)
    srgb(0x6DB878, 0.92).setFill()
    seg1.fill()

    let seg2 = NSBezierPath(roundedRect: CGRect(x: 462, y: 194, width: 326, height: 20), xRadius: 10, yRadius: 10)
    srgb(0xE0A04A, 0.94).setFill()
    seg2.fill()

    // 7. 标志性达芬奇红橙播放头（#F05646）
    ctx.saveGState()
    ctx.setShadow(offset: .zero, blur: 16, color: cgColor(0xE64B3C, 0.65))
    let phLine = NSBezierPath()
    phLine.move(to: CGPoint(x: splitX, y: 178))
    phLine.line(to: CGPoint(x: splitX, y: 762))
    srgb(0xF05646).setStroke()
    phLine.lineWidth = 8.0
    phLine.lineCapStyle = .round
    phLine.stroke()

    let cap = NSBezierPath()
    cap.move(to: CGPoint(x: splitX - 22, y: 786))
    cap.line(to: CGPoint(x: splitX + 22, y: 786))
    cap.line(to: CGPoint(x: splitX + 22, y: 768))
    cap.line(to: CGPoint(x: splitX, y: 746))
    cap.line(to: CGPoint(x: splitX - 22, y: 768))
    cap.close()
    srgb(0xF05646).setFill()
    cap.fill()
    ctx.restoreGState()

    // 8. 外框高光倒角内边
    let bevelPath = squirclePath(in: bodyRect.insetBy(dx: 2.0, dy: 2.0), radius: 183.0)
    srgb(0xFFFFFF, 0.17).setStroke()
    bevelPath.lineWidth = 3.5
    bevelPath.stroke()

    ctx.restoreGState()
    NSGraphicsContext.restoreGraphicsState()

    return rep.representation(using: .png, properties: [:])!
}

/// 按 Apple ICNS 二进制规范封装全套 1x / 2x Retina PNG 图标块（零外部进程依赖）
func buildICNS(chunks: [(String, Data)]) -> Data {
    var body = Data()
    for (osType, png) in chunks {
        var entry = Data()
        entry.append(osType.data(using: .ascii)!)
        var chunkLen = UInt32(8 + png.count).bigEndian
        entry.append(Data(bytes: &chunkLen, count: 4))
        entry.append(png)
        body.append(entry)
    }
    var icns = Data()
    icns.append("icns".data(using: .ascii)!)
    var totalLen = UInt32(8 + body.count).bigEndian
    icns.append(Data(bytes: &totalLen, count: 4))
    icns.append(body)
    return icns
}

let args = CommandLine.arguments
let outIcns = args.count > 1 ? args[1] : "app/AppIcon.icns"
let outPreview = args.count > 2 ? args[2] : nil

let specs: [(String, Int, Int)] = [
    ("icp4", 16, 16),
    ("ic11", 32, 16),
    ("icp5", 32, 32),
    ("ic12", 64, 32),
    ("ic07", 128, 128),
    ("ic13", 256, 128),
    ("ic08", 256, 256),
    ("ic14", 512, 256),
    ("ic09", 512, 512),
    ("ic10", 1024, 512)
]

var chunks: [(String, Data)] = []
var masterPNG = Data()
for (code, px, pts) in specs {
    let png = renderIcon(pixels: px, points: pts)
    chunks.append((code, png))
    if px == 1024 { masterPNG = png }
}

if let p = outPreview {
    try masterPNG.write(to: URL(fileURLWithPath: p))
}

let outURL = URL(fileURLWithPath: outIcns)
try FileManager.default.createDirectory(at: outURL.deletingLastPathComponent(), withIntermediateDirectories: true)
try buildICNS(chunks: chunks).write(to: outURL)
print("已生成图标：\(outURL.path)（含 16px–1024px 共 10 档 Retina 尺寸）")
