// 外观：达芬奇那样的深色中性灰，只有暗色（用户 2026-10-21 定）。
// 不用彩色铺底（主按钮、选中、开关、进度条都是灰）：鼠标移到能点的地方，边上出一圈灰白色，就知道这里能点。
// 彩色只留给小标记（播放头、时间轴上的段和可疑帧）和状态文字（绿 / 橙 / 红）。
// 画面区（看片的地方）保持中性深灰，判断颜色不受界面影响。
import SwiftUI
import AppKit

private func rgb(_ v: UInt32) -> Color {
    Color(.sRGB, red: Double((v >> 16) & 0xff) / 255, green: Double((v >> 8) & 0xff) / 255, blue: Double(v & 0xff) / 255)
}

enum Theme {
    // 底 → 面板 → 卡片 → 卡片悬停：中性灰分层（照达芬奇检查器）
    static let base = rgb(0x1A1A1A)        // 窗口最底（侧栏、时间轴）
    static let panel = rgb(0x212121)       // 右栏、工具条
    static let card = rgb(0x282828)        // 卡片
    static let cardHover = rgb(0x2F2F2F)
    static let well = rgb(0x161616)        // 凹进去的地方（输入框、分组背景、分段选择的底）
    static let stroke = rgb(0x363636)      // 卡片边线
    static let hairline = rgb(0x111111)    // 分隔线（达芬奇用更深的缝）
    static let text = rgb(0xD8D8D8)
    static let text2 = rgb(0x9A9A9A)       // 次要文字
    static let text3 = rgb(0x6C6C6C)       // 更淡（说明）
    static let selected = rgb(0x3C3C3C)    // 选中的底（卡片里的一行、分段选择、开着的开关按钮）：只是亮一点的灰
    static let selectedEdge = rgb(0x5A5A5A)
    static let hover = rgb(0xC8C8C8)       // 鼠标移上去那圈边：灰白
    static let button = rgb(0x343434)      // 按钮底
    static let buttonPrimary = rgb(0x444444)   // 主按钮（导出、出成片、跟踪）：再亮一点的灰、字加粗，不铺彩色
    static let buttonDown = rgb(0x1E1E1E)  // 按下
    static let buttonStroke = rgb(0x0E0E0E)
    static let tint = rgb(0xA8A8A8)        // 滑块：浅灰
    static let progress = rgb(0xF0F0F0)    // 进度条走过的部分：接近白，深色槽上一眼看得出走到哪（用户 10-21：灰色太暗）
    static let good = rgb(0x6DB878)
    static let warn = rgb(0xE0A04A)
    static let bad = rgb(0xE0574A)
    static let accent = rgb(0xE64B3C)      // 达芬奇的红橙：只用在播放头、侧栏选中那条细线这种小标记
    static let playhead = accent
    static let canvas = Color(red: 0.11, green: 0.11, blue: 0.12)   // 画面区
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
            case .mini: (6, 2, 10); case .small: (8, 3, 11); case .large, .extraLarge: (14, 7, 13); default: (10, 4, 12) }
        let primary = { if case .primary = kind { return true } else { return false } }()
        let label = configuration.label.font(.system(size: fs, weight: primary || size == .large ? .semibold : .regular))
        Group {
            switch kind {
            case .icon:
                label.padding(.horizontal, 4).padding(.vertical, 2)
                    .opacity(enabled ? 1 : 0.4)
                    .background(RoundedRectangle(cornerRadius: 4, style: .continuous).fill(pressed ? Theme.buttonDown : .clear))
            case .normal, .primary:
                label.padding(.horizontal, h).padding(.vertical, v)
                    .foregroundStyle(enabled ? (primary ? Color.white : Theme.text) : Theme.text3)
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
        Button { configuration.isOn.toggle() } label: { configuration.label.foregroundStyle(configuration.isOn ? Color.white : Theme.text2) }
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
        configuration.label.font(.system(size: 11))
            .padding(.horizontal, 8).padding(.vertical, 3)
            .background(RoundedRectangle(cornerRadius: 4, style: .continuous).fill(configuration.isPressed ? Theme.buttonDown : fill))
            .overlay(RoundedRectangle(cornerRadius: 4, style: .continuous).strokeBorder(Theme.hover.opacity(hover && enabled ? 0.9 : 0), lineWidth: 1))
            .contentShape(Rectangle())
            .onHover { hover = $0 }
    }
}

/// 勾选框：深色方块，勾上是浅灰对勾（不用系统的彩色填充）；悬停灰白边
struct DVCheckboxStyle: ToggleStyle {
    func makeBody(configuration: Configuration) -> some View { DVCheckbox(configuration: configuration) }
}

private struct DVCheckbox: View {
    let configuration: ToggleStyle.Configuration
    @Environment(\.isEnabled) private var enabled
    @ViewState private var hover = false
    var body: some View {
        HStack(spacing: 5) {
            RoundedRectangle(cornerRadius: 3, style: .continuous).fill(Theme.well)
                .frame(width: 13, height: 13)
                .overlay(RoundedRectangle(cornerRadius: 3, style: .continuous)
                    .strokeBorder(hover && enabled ? Theme.hover : Theme.selectedEdge, lineWidth: 1))
                .overlay(Image(systemName: "checkmark").font(.system(size: 8.5, weight: .bold)).foregroundStyle(Theme.text)
                    .opacity(configuration.isOn ? 1 : 0))
            configuration.label.font(.caption).foregroundStyle(enabled ? Theme.text : Theme.text3)
        }
        .opacity(enabled ? 1 : 0.5)
        .contentShape(Rectangle())
        .onTapGesture { if enabled { configuration.isOn.toggle() } }
        .onHover { hover = $0 }
    }
}

/// 分段选择（代替系统的分段控件，系统的会用彩色铺选中那段）：深色槽，选中那段亮一点的灰；每段悬停灰白边
struct DVSegmented<T: Hashable>: View {
    struct Item { let title: String; var icon: String? = nil; let tag: T }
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
            if let i = item.icon { Image(systemName: i).font(.system(size: 10.5)) }
            Text(item.title).font(.system(size: 11, weight: on ? .semibold : .regular)).lineLimit(1)
        }
        .foregroundStyle(on ? Color.white : Theme.text2)
        .padding(.horizontal, 8).padding(.vertical, 3)
        .frame(maxWidth: .infinity)
        .background(RoundedRectangle(cornerRadius: 3.5, style: .continuous).fill(on ? Theme.selected : .clear))
        .overlay(RoundedRectangle(cornerRadius: 3.5, style: .continuous).strokeBorder(Theme.hover.opacity(hover && enabled ? 0.9 : 0), lineWidth: 1))
        .contentShape(Rectangle())
        .onTapGesture { if enabled { action() } }
        .onHover { hover = $0 }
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
            HStack(spacing: 7) {
                HStack(spacing: 7) {
                    Image(systemName: icon).font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.text2).frame(width: 16)
                    Text(title).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                    Image(systemName: "chevron.right").font(.system(size: 9, weight: .semibold)).foregroundStyle(Theme.text3)
                        .rotationEffect(.degrees(folded ? 0 : 90))
                    Spacer(minLength: 4)
                }
                .contentShape(Rectangle())
                .onTapGesture { withAnimation(.easeOut(duration: 0.12)) { folded.toggle() } }
                .help(folded ? "展开" : "收起")
                trailing()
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
    func hint() -> some View { self.font(.caption).foregroundStyle(Theme.text3) }
}

/// 进度条：深色槽、接近白的进度（系统的进度条在暗色里太暗）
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

/// 一个小标签（状态、来源）：深色底、彩色字（不铺彩色底）
func pill(_ s: String, _ c: Color) -> some View {
    Text(s).font(.system(size: 10.5, weight: .medium)).foregroundStyle(c)
        .padding(.horizontal, 6).padding(.vertical, 2)
        .background(Theme.well, in: Capsule())
        .overlay(Capsule().strokeBorder(Theme.stroke, lineWidth: 0.5))
}
