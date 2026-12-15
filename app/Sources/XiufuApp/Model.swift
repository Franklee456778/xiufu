// 工程数据（project.json 的一部分，字段名和引擎一致）和几何规则（和 xiufu/boxes.py 同一套，拖动时本地预览用；
// 松手后由引擎规整、保存，界面再以引擎为准刷新）。
import Foundation
import CoreGraphics

struct Original: Codable {
    var 文件: String
    var 宽: Int
    var 高: Int
    var 帧数: Int
    var 帧率: String
    var 时间码: String?
}

struct Key: Codable, Equatable {
    var 帧: Int?
    var 框: [Double]
}

struct TrackInfo: Codable, Equatable {
    var 帧: Int
    var 点: [Double]
    var 偏移: [Double]          // 跟踪点相对颜色块左上角
    var 范围: [Int]
    var 可疑: [[Int]]
}

struct MaskSpec: Codable, Equatable {
    var 引用: [String]
    var 外扩: Int?
    var 补洞: Bool?
    var 羽化: Double?
}

/// 手画遮罩的一笔：粗 = 笔刷直径（原片像素），擦 = 橡皮，点 = 原片坐标
struct Stroke: Codable, Equatable {
    var 粗: Double
    var 擦: Bool
    var 点: [[Double]]
}

struct HandBase: Codable, Equatable {
    var 文件: String
    var 帧: Int
}

struct HandFrame: Codable, Equatable {
    var 底: HandBase?              // 修正帧：从那次跟踪结果的这一帧开始加减
    var 笔画: [Stroke]?
    var 点: [[Double]]?            // 正跟踪锚点（原片坐标）
    var 排除: [[Double]]?          // 负排除点（原片坐标）
}

struct HandTrack: Codable, Equatable {
    var 素材: String
    var 任务: String?
    var 可疑: [[Int]]?
    var 帧数: Int?
    var 模型: String?             // 这次跟踪用的 SAM 2.1 模型（大 / 中 / 小）
    var 用时: Double?             // 秒
}

/// 手画遮罩（handmask.py）：提示帧画的形状交给 SAM 2 逐帧跟踪
struct Hand: Codable, Equatable {
    var 裁切: [Int]
    var 提示帧: [String: HandFrame]
    var 跟踪: HandTrack?
    var 旧了: Bool?                // 跟踪后又改过笔画（引擎算好记在这里）
    var 模型: String?              // 下次跟踪用的 SAM 2.1 模型：大（默认）/ 中 / 小
    var keys: [Int] { 提示帧.keys.compactMap { Int($0) }.sorted() }
}

/// 人脸涂绿标记：project.json 里存 `{}`（空字典），兼容 `{}` 或 `true`
struct FaceFlag: Codable, Equatable {
    var active: Bool = true
    init(active: Bool = true) { self.active = active }
    init(from d: Decoder) throws {
        if let s = try? d.singleValueContainer(), let b = try? s.decode(Bool.self) {
            active = b
            return
        }
        _ = try d.container(keyedBy: AnyKey.self)
        active = true
    }
    func encode(to e: Encoder) throws {
        var c = e.singleValueContainer()
        try c.encode(active)
    }
    private struct AnyKey: CodingKey {
        var stringValue: String
        var intValue: Int? { nil }
        init?(stringValue: String) { self.stringValue = stringValue }
        init?(intValue: Int) { return nil }
    }
}

struct Block: Codable, Identifiable, Equatable {
    var 编号: Int
    var 颜色: String
    var 关键帧: [Key]
    var 跟踪: TrackInfo?
    var 遮罩: MaskSpec?               // 按遮罩涂（0.5）：形状跟着遮罩逐帧变，关键帧只存外接框
    var 手画: Hand?                   // 手画遮罩：用户用笔刷画，SAM 2 跟踪（遮罩.引用 空 = 还没跟踪）
    var 人脸: FaceFlag?               // 人脸涂绿（Vision 自动找脸椭圆；project.json 存 `{}`）
    var isHand: Bool { 手画 != nil }
    var isFace: Bool { 人脸?.active == true }
    var tracked: Bool { !(遮罩?.引用.isEmpty ?? true) }
    /// 时间轴上的菱形：矩形块是关键帧，手画遮罩是提示帧
    var keyFrames: [Int] { 手画?.keys ?? timed.compactMap(\.帧) }
    /// 第 n 帧跟踪点的位置（颜色块位置 + 相对位置）
    func trackPoint(at n: Int) -> CGPoint? {
        guard let t = 跟踪 else { return nil }
        let r = rect(at: n)
        return CGPoint(x: r.minX + t.偏移[0], y: r.minY + t.偏移[1])
    }
    var id: Int { 编号 }
    var timed: [Key] { 关键帧.filter { $0.帧 != nil }.sorted { $0.帧! < $1.帧! } }
    var isKeyed: Bool { !timed.isEmpty }

    /// 第 n 帧的位置 [x, y, 宽, 高]（原片坐标）：关键帧之间直线过渡，第一个之前、最后一个之后不动
    func rect(at n: Int) -> CGRect {
        let ks = timed
        func r(_ a: [Double]) -> CGRect { CGRect(x: a[0], y: a[1], width: a[2], height: a[3]) }
        guard let first = ks.first, let last = ks.last else { return r(关键帧[0].框) }
        if n <= first.帧! { return r(first.框) }
        if n >= last.帧! { return r(last.框) }
        for (k0, k1) in zip(ks, ks.dropFirst()) where k0.帧! <= n && n <= k1.帧! {
            let t = Double(n - k0.帧!) / Double(k1.帧! - k0.帧!)
            return r(zip(k0.框, k1.框).map { $0 + ($1 - $0) * t })
        }
        return r(last.框)
    }
    func hasKey(at n: Int) -> Bool { timed.contains { $0.帧 == n } }
}

struct ExportBox: Codable, Identifiable, Equatable {
    var 编号: Int
    var 名字: String
    var 方向: String
    var 框: [Int]
    var 入点: Int?
    var 出点: Int?
    var 颜色块: [Block]
    var id: Int { 编号 }
    var rect: CGRect { CGRect(x: 框[0], y: 框[1], width: 框[2], height: 框[3]) }
    var zoom: Double { Double(Geometry.out[方向]!.0) / Double(框[2]) }
}

struct ExportSeg: Codable, Equatable {
    var 段: Int
    var 文件: String
    var 起帧: Int
    var 止帧: Int
    var 帧数: Int
    var 时长: Double
}

struct ExportRecord: Codable, Identifiable, Equatable {
    var 编号: Int
    var 时间: String
    var 平台: String
    var 导出框: Int
    var 方向: String
    var 段: [ExportSeg]
    var 警告: [String]?
    var id: Int { 编号 }
}

// MARK: 补丁与合成（M2）
// 补丁的字段比较杂（旧设置单导进来的、自动求解写的），一律宽松解码：认不得的字段当没有，不让整份工程读不出来

struct PatchSeg: Codable, Equatable {
    var 文件: String
    var 原名: String?
    var 起点: Int?
    init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        文件 = (try? c.decode(String.self, forKey: .文件)) ?? ""
        原名 = try? c.decodeIfPresent(String.self, forKey: .原名)
        起点 = (try? c.decodeIfPresent(Int.self, forKey: .起点)) ?? (try? c.decodeIfPresent(Double.self, forKey: .起点)).map { Int($0) }
    }
}

struct SegSource: Codable, Equatable {
    var 段号: Int
    var 差值: Double?
    var 第二像: Double?
    var 时间差分不出: Bool?
    var 漂移: Double?
    var 补丁帧数: Int?
    var 导出帧数: Int?
}

struct ExportSource: Codable, Equatable {
    var 编号: Int
    var 平台: String?
    var 段对应: String?
    var 段: [SegSource]?
}

struct SharpInfo: Codable, Equatable {
    var 比: Double?
    var 处理后: Double?
    var 锐化: Double?
    var 模糊: Double?
}

/// 一键求解的报告（补丁.自动）
struct AutoReport: Codable, Equatable {
    var 对齐方式: String?
    var 核心区来自: String?
    var 台阶: Int?
    var 调色: String?
    var 调色说明: String?
    var 亮度系数: Double?
    var 接缝可见度: Double?
    var 最差一段: Double?
    var 顺带换掉别人: Double?
    var 清晰度: SharpInfo?
    var 证据图: String?
    var 风险图: String?               // 穿帮风险图（灰度 PNG，工作区大小）：人工改替换区时叠在画面上看
    var 风险图框: [Int]?              // 风险图在原片上的位置 [x, y, 宽, 高]
    var 用时: Double?
    var 来源导出: ExportSource?
    var 测量警告: [String]?
}

/// 替换区修改的一笔（人工审核时用笔刷加减）：擦 = 从替换区减掉；范围 nil = 整段，[起, 止] = 只这几帧
struct RegionStroke: Codable, Equatable {
    var 粗: Double
    var 擦: Bool
    var 点: [[Double]]
    var 范围: [Int]?
    var 帧: Int?
}

/// 「整段·跟着人动」的替换区修改：在第 帧 画的笔画交给 SAM 2 跟踪，每一帧按跟出来的形状加进（擦 = 擦出）替换区
struct RegionTrackDone: Codable, Equatable {
    var 素材: String
    var 可疑: [[Int]]?
    var 模型: String?
    var 用时: Double?
    var 笔数: Int?
}

struct RegionTrack: Codable, Equatable {
    var 编号: Int
    var 帧: Int
    var 擦: Bool
    var 笔画: [RegionStroke]
    var 模型: String?
    var 跟踪: RegionTrackDone?
    var stale: Bool { 跟踪 != nil && (跟踪?.笔数 ?? 笔画.count) != 笔画.count }
}

/// 多段补丁怎么接：慢衔接（纹理几帧换、形状颜色慢慢对过去）；没有 = 交叉淡化
struct JoinSpec: Codable, Equatable {
    var 方式: String?
    var 纹理帧: Int?
    var 形状帧: Int?
}

struct Patch: Codable, Equatable {
    var 名字: String
    var 编号: Int
    var 段: [PatchSeg]
    var 有变换: Bool
    var 替换区: [[Double]]
    var 羽化: Double?
    var 核心区: [[Double]]
    var 范围: [Int]?
    var 自动: AutoReport?
    var 停用: Bool
    var 替换区遮罩: String?            // 外部登记的软 Alpha .npy 素材引用（如 素材名#对象）
    var 修改: [RegionStroke]          // 替换区修改（用笔刷加减的笔画）
    var 跟踪修改: [RegionTrack]        // 整段·跟着人动的修改
    var 衔接: JoinSpec?
    enum CodingKeys: String, CodingKey { case 名字, 编号, 段, 变换, 替换区, 替换区遮罩, 羽化, 核心区, 范围, 自动, 停用, 替换区修改, 替换区跟踪, 衔接 }
    init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        名字 = (try? c.decode(String.self, forKey: .名字)) ?? "补丁"
        编号 = (try? c.decode(Int.self, forKey: .编号)) ?? 0
        段 = (try? c.decode([PatchSeg].self, forKey: .段)) ?? []
        有变换 = ((try? c.decodeNil(forKey: .变换)) == false) && c.contains(.变换)
        替换区 = ((try? c.decodeIfPresent([[Double]].self, forKey: .替换区)) ?? nil) ?? []
        替换区遮罩 = try? c.decodeIfPresent(String.self, forKey: .替换区遮罩)
        羽化 = try? c.decodeIfPresent(Double.self, forKey: .羽化)
        核心区 = ((try? c.decodeIfPresent([[Double]].self, forKey: .核心区)) ?? nil) ?? []
        范围 = try? c.decodeIfPresent([Int].self, forKey: .范围)
        自动 = try? c.decodeIfPresent(AutoReport.self, forKey: .自动)
        停用 = ((try? c.decodeIfPresent(Bool.self, forKey: .停用)) ?? nil) ?? false
        修改 = ((try? c.decodeIfPresent([RegionStroke].self, forKey: .替换区修改)) ?? nil) ?? []
        跟踪修改 = ((try? c.decodeIfPresent([RegionTrack].self, forKey: .替换区跟踪)) ?? nil) ?? []
        衔接 = (try? c.decodeIfPresent(JoinSpec.self, forKey: .衔接)) ?? nil
    }
    func encode(to e: Encoder) throws {}       // 界面只读，改都发命令给引擎
    /// 用笔刷改过替换区（含跟着人动、外部软遮罩）：画面上画引擎给的真实轮廓
    var hasEdits: Bool { !修改.isEmpty || !跟踪修改.isEmpty || (替换区遮罩 != nil && !(替换区遮罩?.isEmpty ?? true)) }
    /// 修改按范围分组（整段在前）：每组加几笔、减几笔
    var editGroups: [(range: [Int]?, add: Int, sub: Int)] {
        var out: [(range: [Int]?, add: Int, sub: Int)] = []
        for e in 修改 {
            if let i = out.firstIndex(where: { $0.range == e.范围 }) {
                if e.擦 { out[i].sub += 1 } else { out[i].add += 1 }
            } else { out.append((e.范围, e.擦 ? 0 : 1, e.擦 ? 1 : 0)) }
        }
        return out.sorted { ($0.range?.first ?? -1) < ($1.range?.first ?? -1) }
    }
    /// 第 n 帧受哪些「只改一段」影响（含头尾 4 帧渐变）：画轮廓时的缓存键
    func editKey(_ n: Int) -> String {
        if 替换区遮罩 != nil || 跟踪修改.contains(where: { $0.跟踪 != nil }) { return "\(n)" }      // 跟着人动 / 外部逐帧遮罩：每帧不一样
        let rs = Set(修改.compactMap { $0.范围 }).filter { $0.count == 2 && n >= $0[0] - 4 && n <= $0[1] + 4 }
        return rs.isEmpty ? "整段" : "\(n)"
    }
    /// 替换区（原片坐标，左上 + 右下 → CGRect）
    var regionRects: [CGRect] { 替换区.filter { $0.count == 4 }.map { CGRect(x: $0[0], y: $0[1], width: $0[2] - $0[0], height: $0[3] - $0[1]) } }
    var coreRects: [CGRect] { 核心区.filter { $0.count == 4 }.map { CGRect(x: $0[0], y: $0[1], width: $0[2] - $0[0], height: $0[3] - $0[1]) } }
}

/// 工序（0.5）：界面只显示、开关；参数由智能体通过 MCP 改
struct OpItem: Codable, Equatable {
    var 编号: Int
    var 种类: String
    var 名字: String
    var 停用: Bool
    var 备注: String?
    var 换色对象: [RecolorObj]?          // 只有「换色」工序有：界面「修改衣服颜色」读它改颜色
    enum CodingKeys: String, CodingKey { case 编号, 种类, 名字, 停用, 备注, 参数 }
    struct Params: Decodable { var 对象: [RecolorObj]? }
    init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        编号 = (try? c.decode(Int.self, forKey: .编号)) ?? 0
        种类 = (try? c.decode(String.self, forKey: .种类)) ?? ""
        名字 = ((try? c.decodeIfPresent(String.self, forKey: .名字)) ?? nil) ?? 种类
        停用 = ((try? c.decodeIfPresent(Bool.self, forKey: .停用)) ?? nil) ?? false
        备注 = (try? c.decodeIfPresent(String.self, forKey: .备注)) ?? nil
        换色对象 = 种类 == "换色" ? ((try? c.decodeIfPresent(Params.self, forKey: .参数)) ?? nil)?.对象 : nil
    }
    func encode(to e: Encoder) throws {}
}

/// 换色工序的一个对象：遮罩引用 +「目标」（视频色调下布料的中位颜色，0–255 sRGB）或「系数」（线性 RGB 每通道乘数，智能体量好填的）
struct RecolorObj: Codable, Equatable {
    var 遮罩: String?
    var 目标: [Double]?
    var 系数: [Double]?
    var 扣掉: [String]?
}

struct AssetItem: Codable, Equatable, Identifiable {
    var 名字: String
    var 种类: String?
    var 对象: [String]?
    var 画面: String?
    var 文件: String?
    var id: String { 名字 }
    var label: String { (对象 ?? []).isEmpty ? "\(名字)（\(种类 ?? "素材")）" : "\(名字)（\((对象 ?? []).joined(separator: "、"))）" }
}

struct OutputSpec: Codable, Equatable {
    var 方式: String?
    var 抠像: String?
    var 边缘仿色: Double?
    var 透明度重映射: [Double]?
}

struct Version: Codable, Equatable {
    var V: Int
    var 文件: String
    var 时间: String?
}

/// 最新一批样张（/project/samples）
/// 预览（整段快速出一条给人看）和审核（看过了，没问题）：引擎 /project/preview
struct PreviewRec: Codable, Equatable {
    var 文件: String
    var 任务: String?
    var 指纹: String?
    var 时间: String?
    var 帧数: Int?
    var 用时: Double?
    var 存在: Bool?
    var 设置没变: Bool?
}

struct ReviewRec: Codable, Equatable {
    var 时间: String?
    var 预览任务: String?
    var 设置没变: Bool?
}

struct PreviewInfo: Codable, Equatable {
    var 预览: PreviewRec?
    var 审核: ReviewRec?
    var 指纹: String?
    var fresh: Bool { 预览?.设置没变 == true && 预览?.存在 == true }
    var reviewed: Bool { 审核?.设置没变 == true }
}

/// 用笔刷改过的替换区某一帧的轮廓（原片坐标的折线）：内 = 替换区边，外 = 羽化带外沿
struct RegionOutline {
    var inner: [[CGPoint]]
    var outer: [[CGPoint]]
}

struct SamplesInfo: Codable, Equatable {
    var 目录: String
    var 帧: [Int]
    var 工程版本: Int?
    var 工作区: [Int]?
    var 设置没变: Bool?
    var workRect: CGRect? {
        guard let w = 工作区, w.count == 4 else { return nil }
        return CGRect(x: w[0], y: w[1], width: w[2], height: w[3])
    }
}

struct UndoState: Codable, Equatable {
    var 可撤销: [Int]
    var 可重做: [Int]
}

struct ProjectData: Codable {
    var 版本: Int
    var 镜号: String
    var 原片: Original
    var 音频: String?
    var 音频起点: Double?
    var 导出框: [ExportBox]
    var 导出档案: [ExportRecord]
    var 导出设置: [String: String]?
    var 撤销: UndoState?
    var 补丁: [Patch]?
    var 成片: [Version]?
    var 工序: [OpItem]?
    var 素材: [AssetItem]?
    var 出片: OutputSpec?
    var 提升画质: UpscaleWrap?
    var 提升画质记录: [UpscaleRecord]?
    var upscale: UpscaleSettings { 提升画质?.设置 ?? UpscaleSettings() }
    var isYUV: Bool { 出片?.方式 == "YUV增量" }

    func box(_ id: Int?) -> ExportBox? { 导出框.first { $0.编号 == id } }
    func block(_ id: Int?) -> (ExportBox, Block)? {
        for b in 导出框 { if let c = b.颜色块.first(where: { $0.编号 == id }) { return (b, c) } }
        return nil
    }
}

struct PlanSeg: Codable, Equatable { var 段: Int; var 起帧: Int; var 止帧: Int; var 帧数: Int; var 起秒: Double; var 时长: Double; var 平台时长: Double? }

// 提升画质（upscale.py）：工程里只读界面要的几项，其余原样留在引擎
struct UpscaleHead: Codable, Equatable {
    var 来源: String?
    var 整头: String?
}
struct UpscaleBlurTrack: Codable, Equatable {
    var 文件: String?
    var 裁切: [Int]?
    var 帧数: Int?
    var 方法: String?
    var 指纹: String?
    var 提示帧: [Int]?
    var 用时: Double?
}
struct UpscaleSettings: Codable, Equatable {
    var 路线: String?
    var 模糊档: Double?
    var 模糊σ: Double?
    var 范围: [Int]?
    var 平台: String?
    var 单段秒数: Double?
    var 切分点: [Double]?
    var 自动找脸: Bool?
    var 模糊笔画: [RegionStroke]?
    var 模糊跟踪: UpscaleBlurTrack?
    var 人头: UpscaleHead?
    init() {}
    init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        路线 = try? c.decode(String.self, forKey: .路线); 模糊档 = try? c.decode(Double.self, forKey: .模糊档)
        模糊σ = try? c.decode(Double.self, forKey: .模糊σ); 范围 = try? c.decode([Int].self, forKey: .范围)
        平台 = try? c.decode(String.self, forKey: .平台); 单段秒数 = try? c.decode(Double.self, forKey: .单段秒数)
        切分点 = try? c.decode([Double].self, forKey: .切分点)
        自动找脸 = try? c.decode(Bool.self, forKey: .自动找脸)
        模糊笔画 = try? c.decode([RegionStroke].self, forKey: .模糊笔画)
        模糊跟踪 = try? c.decode(UpscaleBlurTrack.self, forKey: .模糊跟踪)
        人头 = try? c.decode(UpscaleHead.self, forKey: .人头)
    }
}
struct UpscaleWrap: Codable, Equatable { var 设置: UpscaleSettings? }
struct UpscaleRecord: Codable, Equatable, Identifiable {
    var 编号: Int
    var 时间: String?
    var 路线: String?
    var 范围: [Int]?
    var 文件: [String]?
    var 验收图: String?
    var id: Int { 编号 }
}
struct UpscaleSeg: Codable, Equatable { var 段: Int; var 起帧: Int; var 止帧: Int; var 帧数: Int; var 时长: Double; var 平台时长: Double }
struct UpscaleDerived: Codable, Equatable {
    var 模糊σ: Double; var 羽化σ: Double; var 入点: Int; var 出点: Int; var 帧数: Int; var 档位说明: String
    var 手涂指纹: String?
    var 模糊已跟踪: Bool?
}
struct UpscaleEnv: Codable, Equatable { var 可用: Bool; var 问题: String? }
struct UpscalePlan: Codable, Equatable {
    var 派生: UpscaleDerived
    var 段: [UpscaleSeg]
    var 规格: String
    var 深度环境: UpscaleEnv
    var 警告: [String]
}
struct Plan: Codable, Equatable {
    var 平台: String
    var 单段秒数: Double?
    var 切分点: [Double]?
    var 默认秒数: Double?
    var 可选秒数: [Double]?
    var 规格: String?
    var 导出框: Int
    var 放大倍数: Double
    var 段: [PlanSeg]
    var 警告: [String]
}

struct FacePersonSummary: Identifiable, Equatable, Hashable {
    var 编号: Int
    var 涂: Bool
    var 帧范围: [Int]
    var 大小: String?
    var id: Int { 编号 }
}

struct FaceTrackPath: Identifiable, Equatable, Hashable {
    var 编号: Int
    var 涂: Bool
    var 起: Int
    var 椭圆: [[Double]]   // 每帧 [cx, cy, a, b]（原片像素）
    var id: Int { 编号 }
    func ellipse(at frame: Int) -> (cx: Double, cy: Double, a: Double, b: Double)? {
        let idx = frame - 起
        guard idx >= 0, idx < 椭圆.count, 椭圆[idx].count == 4 else { return nil }
        let e = 椭圆[idx]
        return (e[0], e[1], e[2], e[3])
    }
}

struct QCSuspect: Identifiable, Equatable {
    var id: String
    var 种类: String
    var 区域: String
    var 峰值帧: Int
    var 范围: [Int]
    var 说明: String
}

struct ProxyStatus: Codable, Equatable {
    var 状态: String
    var 文件: String?
    var 宽: Int?
    var 高: Int?
    var 帧数: Int?
}

enum Geometry {
    static let ratio: [String: (Int, Int)] = ["竖": (9, 16), "横": (16, 9)]
    static let out: [String: (Int, Int)] = ["竖": (1080, 1920), "横": (1920, 1080)]
    static let colors: [String: (Double, Double, Double)] = ["红": (1, 0, 0), "黑": (0, 0, 0), "绿": (0, 1, 0)]

    /// 规整导出框：宽取比例单位的整数倍（四舍五入），放不下就缩小，超出画面推回来（和 boxes.norm_box 一样）
    static func normBox(_ orient: String, x: Double, y: Double, w: Double, W: Int, H: Int) -> CGRect {
        let (a, b) = ratio[orient]!
        let kmax = min(W / a, H / b)
        let k = min(max(2, Int((w / Double(a)).rounded(.toNearestOrEven))), kmax)
        let bw = a * k, bh = b * k
        let bx = min(max(0, Int(x.rounded(.toNearestOrEven))), W - bw)
        let by = min(max(0, Int(y.rounded(.toNearestOrEven))), H - bh)
        return CGRect(x: bx, y: by, width: bw, height: bh)
    }

    /// 帧号 → 时间码（非丢帧；原片有起始时间码就加上）
    static func timecode(_ n: Int, fps: Double, start: String?) -> String {
        let r = max(1, Int(fps.rounded()))
        var base = 0
        if let s = start {
            let p = s.split(whereSeparator: { $0 == ":" || $0 == ";" }).compactMap { Int($0) }
            if p.count == 4 { base = ((p[0] * 60 + p[1]) * 60 + p[2]) * r + p[3] }
        }
        let t = base + n
        return String(format: "%02d:%02d:%02d:%02d", t / (3600 * r), (t / (60 * r)) % 60, (t / r) % 60, t % r)
    }

    static func fps(_ s: String) -> (Int64, Int32) {
        let p = s.split(separator: "/")
        if p.count == 2, let a = Int64(p[0]), let b = Int32(p[1]) { return (a, b) }
        return (Int64(Double(s) ?? 24), 1)
    }
}
