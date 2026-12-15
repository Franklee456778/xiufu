#!/usr/bin/env swift
// 视频修复工具 macOS 应用图标生成器（纯 CoreGraphics 矢量绘制，无外部素材，原创可商用）。
// 图形：深色底板上一个白色播放三角，右下角一块橙色「补丁框」，框内那部分三角变成橙色 —— 画面里有一块被换掉了。
// 用法：swift app/make_icon.swift [输出.icns路径] [可选1024预览.png路径]
import AppKit
import CoreGraphics
import Foundation

func cg(_ hex: UInt32, _ a: CGFloat = 1) -> CGColor {
    CGColor(srgbRed: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255,
            blue: CGFloat(hex & 0xFF) / 255, alpha: a)
}

/// macOS 图标的连续曲率圆角矩形
func squircle(_ r: CGRect, _ radius: CGFloat) -> CGPath {
    let p = CGMutablePath()
    let c = min(radius, min(r.width, r.height) / 2), k = c * 0.585
    p.move(to: CGPoint(x: r.minX + c, y: r.maxY))
    p.addLine(to: CGPoint(x: r.maxX - c, y: r.maxY))
    p.addCurve(to: CGPoint(x: r.maxX, y: r.maxY - c), control1: CGPoint(x: r.maxX - c + k, y: r.maxY), control2: CGPoint(x: r.maxX, y: r.maxY - c + k))
    p.addLine(to: CGPoint(x: r.maxX, y: r.minY + c))
    p.addCurve(to: CGPoint(x: r.maxX - c, y: r.minY), control1: CGPoint(x: r.maxX, y: r.minY + c - k), control2: CGPoint(x: r.maxX - c + k, y: r.minY))
    p.addLine(to: CGPoint(x: r.minX + c, y: r.minY))
    p.addCurve(to: CGPoint(x: r.minX, y: r.minY + c), control1: CGPoint(x: r.minX + c - k, y: r.minY), control2: CGPoint(x: r.minX, y: r.minY + c - k))
    p.addLine(to: CGPoint(x: r.minX, y: r.maxY - c))
    p.addCurve(to: CGPoint(x: r.minX + c, y: r.maxY), control1: CGPoint(x: r.minX, y: r.maxY - c + k), control2: CGPoint(x: r.minX + c - k, y: r.maxY))
    p.closeSubpath()
    return p
}

/// 圆角三角形（每个角用相切圆弧）
func roundedTriangle(_ pts: [CGPoint], _ r: CGFloat) -> CGPath {
    let p = CGMutablePath()
    let a = pts[2], b = pts[0]
    p.move(to: CGPoint(x: (a.x + b.x) / 2, y: (a.y + b.y) / 2))
    for i in 0..<3 { p.addArc(tangent1End: pts[i], tangent2End: pts[(i + 1) % 3], radius: r) }
    p.closeSubpath()
    return p
}

func gradient(_ ctx: CGContext, _ stops: [(UInt32, CGFloat, CGFloat)], _ p0: CGPoint, _ p1: CGPoint) {
    var locs = stops.map { $0.2 }
    let g = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB),
                       colors: stops.map { cg($0.0, $0.1) } as CFArray, locations: &locs)!
    ctx.drawLinearGradient(g, start: p0, end: p1, options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
}

/// 在 1024×1024 逻辑坐标上绘制，按目标像素光栅化为 PNG
func renderIcon(pixels: Int, points: Int) -> Data {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    rep.size = NSSize(width: points, height: points)
    NSGraphicsContext.saveGraphicsState()
    let g = NSGraphicsContext(bitmapImageRep: rep)!
    NSGraphicsContext.current = g
    let ctx = g.cgContext
    ctx.scaleBy(x: CGFloat(points) / 1024, y: CGFloat(points) / 1024)  // 位图上下文已带 像素/点 的缩放

    // 1. 底板：macOS 标准 824×824 网格，深墨色竖向渐变
    let bodyRect = CGRect(x: 100, y: 100, width: 824, height: 824)
    let body = squircle(bodyRect, 185)
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -10), blur: 24, color: cg(0x000000, 0.35))
    ctx.addPath(body); ctx.setFillColor(cg(0x16181D)); ctx.fillPath()
    ctx.restoreGState()
    ctx.saveGState()
    ctx.addPath(body); ctx.clip()
    gradient(ctx, [(0x2A2D35, 1, 0), (0x121318, 1, 1)], CGPoint(x: 512, y: 924), CGPoint(x: 512, y: 100))

    // 2. 播放三角 + 补丁框
    let cx: CGFloat = 452, cy: CGFloat = 512, h: CGFloat = 220, w = h * 1.5
    let tri = roundedTriangle([CGPoint(x: cx - w * 0.42, y: cy + h),
                               CGPoint(x: cx + w * 0.58, y: cy),
                               CGPoint(x: cx - w * 0.42, y: cy - h)], 40)
    let patchRect = CGRect(x: 446, y: 300, width: 290, height: 250)
    let patch = squircle(patchRect, 50)

    // 框外的三角：白
    ctx.saveGState()
    let outside = CGMutablePath()
    outside.addRect(CGRect(x: 0, y: 0, width: 1024, height: 1024)); outside.addPath(patch)
    ctx.addPath(outside); ctx.clip(using: .evenOdd)
    ctx.addPath(tri); ctx.clip()
    gradient(ctx, [(0xFFFFFF, 1, 0), (0xDCDFE5, 1, 1)], CGPoint(x: cx, y: cy + h), CGPoint(x: cx, y: cy - h))
    ctx.restoreGState()
    // 补丁框底色：淡橙
    ctx.addPath(patch); ctx.setFillColor(cg(0xFF6A3A, 0.12)); ctx.fillPath()
    // 框内的三角：橙
    ctx.saveGState()
    ctx.addPath(patch); ctx.clip(); ctx.addPath(tri); ctx.clip()
    gradient(ctx, [(0xFFA040, 1, 0), (0xFF5533, 1, 1)], CGPoint(x: patchRect.minX, y: patchRect.maxY), CGPoint(x: patchRect.maxX, y: patchRect.minY))
    ctx.restoreGState()
    // 补丁框描边
    ctx.addPath(patch.copy(strokingWithWidth: 12, lineCap: .round, lineJoin: .round, miterLimit: 4))
    ctx.setFillColor(cg(0xFF7A3D, 0.92)); ctx.fillPath()

    // 3. 底板外沿细高光
    ctx.addPath(squircle(bodyRect.insetBy(dx: 1.5, dy: 1.5), 184).copy(strokingWithWidth: 3, lineCap: .round, lineJoin: .round, miterLimit: 4))
    ctx.clip()
    gradient(ctx, [(0xFFFFFF, 0.18, 0), (0xFFFFFF, 0.03, 1)], CGPoint(x: 512, y: 924), CGPoint(x: 512, y: 100))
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
