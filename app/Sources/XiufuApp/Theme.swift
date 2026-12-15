// 外观：支持暗色（达芬奇中性深灰）与亮色（中性工作室浅灰）双模式，按 NSAppearance 动态切换。
// 不用大面积彩色铺底：鼠标移到能点的地方，边上出一圈高对比描边。
// 彩色只留给小标记（播放头、时间轴上的段和可疑帧）和状态文字（绿 / 橙 / 红）。
// 画面区（看片的地方）始终保持中性深灰，判断颜色不受界面亮暗影响。
import SwiftUI
import AppKit

private func nsRGB(_ v: UInt32) -> NSColor {
    NSColor(srgbRed: CGFloat((v >> 16) & 0xff) / 255, green: CGFloat((v >> 8) & 0xff) / 255, blue: CGFloat(v & 0xff) / 255, alpha: 1)
}

private func dyn(_ dark: UInt32, _ light: UInt32) -> Color {
    let d = nsRGB(dark), l = nsRGB(light)
    return Color(nsColor: NSColor(name: nil) { ap in
        ap.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? d : l
    })
}

enum Theme {
    // 底 → 面板 → 卡片 → 卡片悬停：中性灰分层（暗色达芬奇灰 / 亮色工作室浅灰）
    static let base = dyn(0x1A1A1A, 0xE8E8EC)          // 窗口最底（侧栏、时间轴）
    static let panel = dyn(0x212121, 0xF2F2F5)         // 右栏、工具条
    static let card = dyn(0x282828, 0xFFFFFF)          // 卡片
    static let cardHover = dyn(0x2F2F2F, 0xF6F6FA)
    static let well = dyn(0x161616, 0xE4E4EA)          // 凹进去的地方（输入框、分组背景、分段选择的底）
    static let stroke = dyn(0x363636, 0xCFCFD6)        // 卡片边线
    static let hairline = dyn(0x111111, 0xC6C6CE)      // 分隔线
    static let text = dyn(0xDCDCDC, 0x1D1D1F)          // 主文字
    static let text2 = dyn(0xA0A0A0, 0x4A4A52)         // 次要文字
    static let text3 = dyn(0x747474, 0x72727B)         // 更淡（说明）
    static let selected = dyn(0x3C3C3C, 0xD2D5DD)      // 选中的底（卡片里的一行、分段选择、开着的开关按钮）
    static let selectedText = dyn(0xFFFFFF, 0x141418)  // 选中态上的文字
    static let selectedEdge = dyn(0x5A5A5A, 0x8E929E)
    static let hover = dyn(0xC8C8C8, 0x3A3A44)         // 鼠标移上去那圈边
    static let button = dyn(0x343434, 0xFFFFFF)        // 普通按钮底
    static let buttonPrimary = dyn(0x464646, 0x2C2C32) // 主按钮（导出、出成片、跟踪）：高对比中性深灰 + 白字
    static let primaryText = dyn(0xFFFFFF, 0xFFFFFF)   // 主按钮文字
    static let buttonDown = dyn(0x1E1E1E, 0xDCDCE3)    // 按下
    static let buttonStroke = dyn(0x0E0E0E, 0xC2C2CA)
    static let tint = dyn(0xA8A8A8, 0x4A4A52)          // 滑块
    static let progress = dyn(0xF0F0F0, 0x2C2C32)      // 进度条走过的部分
    static let good = dyn(0x6DB878, 0x1F8435)
    static let warn = dyn(0xE0A04A, 0xB5680A)
    static let bad = dyn(0xE0574A, 0xC9342B)
    static let accent = dyn(0xE64B3C, 0xD93B2C)        // 播放头、侧栏选中细线
    static let playhead = accent
    static let canvas = dyn(0x1C1C1F, 0x2A2A2E)        // 画面区始终中性深灰，避免亮边影响调色判断
}

/// 达芬奇式按钮：普通（深灰底）/ 主按钮（亮一点的灰、字加粗）/ 图标（平时没底，像工具条上的播放键）。
/// 鼠标移上去：一圈灰白边；按下：底色变暗；不能点：字变淡、不出边。
struct DVButtonStyle: ButtonStyle {
    enum Kind { case normal, icon, primary }
    var kind: Kind = .normal
    func makeBody(configuration: Configuration) -> some View { DVButton(configuration: configuration, kind: kind) }
}

private struct DVButton: View {
    let configuration: ButtonStyle.Configuration
    let kind: DVButtonStyle.Kind
    @Environment(\.isEnabled) private var enabled
    @Environment(\.controlSize) private var size
    @ViewState private var hover = false

    var body: some View {
        let pressed = configuration.isPressed
        let (h, v, fs): (CGFloat, CGFloat, CGFloat) = switch size {
            case .mini: (7, 2.5, 11.5); case .small: (9, 3.5, 12.5); case .large, .extraLarge: (15, 8, 14.5); default: (11, 5, 13.5) }
        let primary = { if case .primary = kind { return true } else { return false } }()
        let label = configuration.label.font(.system(size: fs, weight: primary || size == .large ? .semibold : .regular)).lineLimit(1)
        Group {
            switch kind {
            case .icon:
                label.padding(.horizontal, 4).padding(.vertical, 2)
                    .opacity(enabled ? 1 : 0.4)
                    .background(RoundedRectangle(cornerRadius: 4, style: .continuous).fill(pressed ? Theme.buttonDown : .clear))
            case .normal, .primary:
                label.padding(.horizontal, h).padding(.vertical, v)
                    .foregroundStyle(enabled ? (primary ? Theme.primaryText : Theme.text) : Theme.text3)
                    .background(RoundedRectangle(cornerRadius: 4, style: .continuous)
                        .fill(pressed ? Theme.buttonDown : primary && enabled ? Theme.buttonPrimary : Theme.button))
                    .overlay(RoundedRectangle(cornerRadius: 4, style: .continuous).strokeBorder(Theme.buttonStroke, lineWidth: 1))
            }
        }
        .overlay(RoundedRectangle(cornerRadius: 4, style: .continuous)
            .strokeBorder(Theme.hover.opacity(hover && enabled ? 0.9 : 0), lineWidth: 1))
        .contentShape(Rectangle())
        .onHover { hover = $0 }
        .animation(.easeOut(duration: 0.08), value: hover)
    }
}

/// 开关做成按钮的样子（画面右上角「替换区」这种）：开 = 亮一点的灰底、白字；关 = 普通按钮；悬停灰白边
struct DVToggleButtonStyle: ToggleStyle {
    func makeBody(configuration: Configuration) -> some View {
        Button { configuration.isOn.toggle() } label: { configuration.label.foregroundStyle(configuration.isOn ? Theme.selectedText : Theme.text2) }
            .buttonStyle(DVFillButtonStyle(fill: configuration.isOn ? Theme.selected : Theme.button))
    }
}

private struct DVFillButtonStyle: ButtonStyle {
    let fill: Color
    func makeBody(configuration: Configuration) -> some View { DVFill(configuration: configuration, fill: fill) }
}

private struct DVFill: View {
    let configuration: ButtonStyle.Configuration
    let fill: Color
    @Environment(\.isEnabled) private var enabled
    @ViewState private var hover = false
    var body: some View {
        configuration.label.font(.system(size: 12.5)).lineLimit(1)
            .padding(.horizontal, 9).padding(.vertical, 3.5)
            .background(RoundedRectangle(cornerRadius: 4, style: .continuous).fill(configuration.isPressed ? Theme.buttonDown : fill))
            .overlay(RoundedRectangle(cornerRadius: 4, style: .continuous).strokeBorder(Theme.hover.opacity(hover && enabled ? 0.9 : 0), lineWidth: 1))
            .contentShape(Rectangle())
            .onHover { hover = $0 }
    }
}

/// 勾选框：槽底对勾（暗色/亮色自适应）；悬停描边
struct DVCheckboxStyle: ToggleStyle {
    func makeBody(configuration: Configuration) -> some View { DVCheckbox(configuration: configuration) }
}

private struct DVCheckbox: View {
    let configuration: ToggleStyle.Configuration
    @Environment(\.isEnabled) private var enabled
    @ViewState private var hover = false
    var body: some View {
        HStack(spacing: 6) {
            RoundedRectangle(cornerRadius: 3, style: .continuous).fill(Theme.well)
                .frame(width: 14, height: 14)
                .overlay(RoundedRectangle(cornerRadius: 3, style: .continuous)
                    .strokeBorder(hover && enabled ? Theme.hover : Theme.selectedEdge, lineWidth: 1))
                .overlay(Image(systemName: "checkmark").font(.system(size: 9.5, weight: .bold)).foregroundStyle(Theme.text)
                    .opacity(configuration.isOn ? 1 : 0))
            configuration.label.font(.system(size: 12.5)).foregroundStyle(enabled ? Theme.text : Theme.text3)
        }
        .opacity(enabled ? 1 : 0.5)
        .contentShape(Rectangle())
        .onTapGesture { if enabled { configuration.isOn.toggle() } }
        .onHover { hover = $0 }
    }
}

/// 分段选择（代替系统的分段控件，系统的会用彩色铺选中那段）：深色槽，选中那段亮一点的灰；每段悬停灰白边
struct DVSegmented<T: Hashable>: View {
    struct Item { let title: String; var icon: String? = nil; var key: String? = nil; let tag: T }
    @Binding var selection: T
    let items: [Item]
    var help: String? = nil
    @Environment(\.isEnabled) private var enabled

    var body: some View {
        HStack(spacing: 2) {
            ForEach(Array(items.enumerated()), id: \.offset) { _, it in
                DVSegment(item: it, on: it.tag == selection) { selection = it.tag }
            }
        }
        .padding(2)
        .background(RoundedRectangle(cornerRadius: 5, style: .continuous).fill(Theme.well))
        .overlay(RoundedRectangle(cornerRadius: 5, style: .continuous).strokeBorder(Theme.buttonStroke, lineWidth: 1))
        .opacity(enabled ? 1 : 0.5)
        .help(help ?? "")
    }
}

private struct DVSegment<T: Hashable>: View {
    let item: DVSegmented<T>.Item
    let on: Bool
    let action: () -> Void
    @Environment(\.isEnabled) private var enabled
    @ViewState private var hover = false
    var body: some View {
        HStack(spacing: 4) {
            if let i = item.icon { Image(systemName: i).font(.system(size: 12)) }
            Text(item.title).font(.system(size: 12.5, weight: on ? .semibold : .regular)).lineLimit(1)
            if let k = item.key {
                Text(k).font(.system(size: 10.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(on ? Theme.selectedText.opacity(0.75) : Theme.text3)
            }
        }
        .foregroundStyle(on ? Theme.selectedText : Theme.text2)
        .padding(.horizontal, 8).padding(.vertical, 3.5)
        .frame(maxWidth: .infinity)
        .background(RoundedRectangle(cornerRadius: 3.5, style: .continuous).fill(on ? Theme.selected : .clear))
        .overlay(RoundedRectangle(cornerRadius: 3.5, style: .continuous).strokeBorder(Theme.hover.opacity(hover && enabled ? 0.9 : 0), lineWidth: 1))
        .contentShape(Rectangle())
        .onTapGesture { if enabled { action() } }
        .onHover { hover = $0 }
    }
}

/// 按钮内的快捷键角标：克制的等宽小字，直接印在功能按钮文字旁
struct KeyBadge: View {
    let key: String
    init(_ key: String) { self.key = key }
    var body: some View {
        Text(key)
            .font(.system(size: 10.5, weight: .medium, design: .monospaced))
            .foregroundStyle(Theme.text3)
            .padding(.horizontal, 4).padding(.vertical, 1)
            .background(Theme.well.opacity(0.85), in: RoundedRectangle(cornerRadius: 3, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 3, style: .continuous).strokeBorder(Theme.stroke.opacity(0.8), lineWidth: 0.5))
    }
}

/// 右栏的一张卡片：图标 + 标题 + 右上角操作，内容在下面；点标题收起 / 展开（按图标记住，每种卡片一个开关）
struct Card<Content: View, Trailing: View>: View {
    let icon: String
    let title: String
    @ViewBuilder var trailing: () -> Trailing
    @ViewBuilder var content: () -> Content
    @AppStorage private var folded: Bool

    init(icon: String, title: String, @ViewBuilder trailing: @escaping () -> Trailing, @ViewBuilder content: @escaping () -> Content) {
        self.icon = icon; self.title = title; self.trailing = trailing; self.content = content
        _folded = AppStorage(wrappedValue: false, "卡片收起." + icon)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                HStack(spacing: 6) {
                    Image(systemName: icon).font(.system(size: 13.5, weight: .semibold)).foregroundStyle(Theme.text2).frame(width: 18)
                    Text(title).font(.system(size: 14.5, weight: .semibold)).foregroundStyle(Theme.text).lineLimit(1).layoutPriority(1)
                    Image(systemName: "chevron.right").font(.system(size: 10, weight: .semibold)).foregroundStyle(Theme.text3)
                        .rotationEffect(.degrees(folded ? 0 : 90))
                    Spacer(minLength: 4)
                }
                .contentShape(Rectangle())
                .onTapGesture { withAnimation(.easeOut(duration: 0.12)) { folded.toggle() } }
                .help(folded ? "展开" : "收起")
                trailing().fixedSize()
            }
            if !folded { content() }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.card, in: RoundedRectangle(cornerRadius: 5, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 5, style: .continuous).strokeBorder(Theme.stroke, lineWidth: 0.5))
    }
}

extension Card where Trailing == EmptyView {
    init(icon: String, title: String, @ViewBuilder content: @escaping () -> Content) {
        self.init(icon: icon, title: title, trailing: { EmptyView() }, content: content)
    }
}

/// 卡片里可选中的一行（导出框、颜色块、补丁）：选中 = 亮一点的灰底、细边；鼠标移上去边变灰白
struct RowTile: ViewModifier {
    let selected: Bool
    @ViewState private var hover = false
    func body(content: Content) -> some View {
        content
            .padding(9)
            .background(selected ? Theme.selected : Theme.well.opacity(0.6), in: RoundedRectangle(cornerRadius: 4, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 4, style: .continuous)
                .strokeBorder(hover && !selected ? Theme.hover.opacity(0.5) : selected ? Theme.selectedEdge : .clear, lineWidth: 1))
            .contentShape(Rectangle())
            .onHover { hover = $0 }
    }
}

extension View {
    func rowTile(_ selected: Bool) -> some View { modifier(RowTile(selected: selected)) }
    /// 说明文字
    func hint() -> some View { self.font(.system(size: 12)).foregroundStyle(Theme.text3) }
}

/// 进度条：槽底 + 高对比进度（暗色浅白 / 亮色深灰）
struct DVProgress: View {
    var value: Double                      // 0–1
    init(value: Double) { self.value = value }
    init(done: Int, total: Int) { value = total > 0 ? Double(done) / Double(total) : 0 }
    var body: some View {
        GeometryReader { g in
            ZStack(alignment: .leading) {
                Capsule().fill(Theme.well)
                Capsule().fill(Theme.progress).frame(width: max(value > 0 ? 6 : 0, min(1, value) * g.size.width))
            }
        }
        .frame(height: 6)
        .overlay(Capsule().strokeBorder(Theme.selectedEdge, lineWidth: 0.5))
    }
}

/// 一个小标签（状态、来源）：槽底、彩色字（不铺彩色底）
func pill(_ s: String, _ c: Color) -> some View {
    Text(s).font(.system(size: 11.5, weight: .medium)).lineLimit(1).foregroundStyle(c)
        .padding(.horizontal, 7).padding(.vertical, 2.5)
        .background(Theme.well, in: Capsule())
        .overlay(Capsule().strokeBorder(Theme.stroke, lineWidth: 0.5))
}
