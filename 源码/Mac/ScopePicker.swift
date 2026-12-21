import SwiftUI

public struct ScopeDraft: Codable, Equatable {
    public var other: Bool = false
    public var mode: String = "split"
    public var sort: String = "workshop"
    public var review: String = "local"
    public var only: String = "workshop"
    public var parts: Int = 2
    public var parallel: Int = 2
    public var calls: Int = 3
    public var repair: Bool = true
    public var extend: Bool = false

    public init(
        other: Bool = false,
        mode: String = "split",
        sort: String = "workshop",
        review: String = "local",
        only: String = "workshop",
        parts: Int = 2,
        parallel: Int = 2,
        calls: Int = 3,
        repair: Bool = true,
        extend: Bool = false
    ) {
        self.other = other
        self.mode = mode
        self.sort = sort
        self.review = review
        self.only = only
        self.parts = parts
        self.parallel = parallel
        self.calls = calls
        self.repair = repair
        self.extend = extend
    }
}

private enum ScopePaperTheme {
    static func rgb(_ r: Int, _ g: Int, _ b: Int, _ a: Double = 1.0) -> Color {
        Color(.sRGB, red: Double(r) / 255.0, green: Double(g) / 255.0, blue: Double(b) / 255.0, opacity: a)
    }

    // Light warm paper & orange-brown palette
    static let canvas = rgb(0xF7, 0xF0, 0xE4)          // #F7F0E4 warm paper backdrop
    static let headerBg = rgb(0xFC, 0xF8, 0xF0)        // #FCF8F0 top/bottom bar paper
    static let cardBg = rgb(0xFF, 0xFD, 0xF8)          // #FFFDF8 crisp cream card
    static let wellBg = rgb(0xF3, 0xEB, 0xDD)          // #F3EBDD recessed paper well
    static let subtleWell = rgb(0xFA, 0xF4, 0xE8)      // #FAF4E8 soft inner tile

    static let border = rgb(0xD4, 0xC1, 0xA6)          // #D4C1A6 warm card border
    static let line = rgb(0xE5, 0xD9, 0xC6)            // #E5D9C6 hairline divider

    static let ink = rgb(0x2F, 0x25, 0x1D)             // #2F251D deep espresso ink
    static let inkSub = rgb(0x69, 0x5B, 0x4C)          // #695B4C warm umber subtext
    static let inkMuted = rgb(0x8A, 0x7A, 0x68)        // #8A7A68 muted brown caption

    static let accent = rgb(0xB3, 0x53, 0x22)          // #B35322 warm orange-brown
    static let accentDeep = rgb(0x8C, 0x3D, 0x16)      // #8C3D16 burnt terracotta
    static let accentSoft = rgb(0xFB, 0xEA, 0xD7)      // #FBEAD7 soft apricot wash
    static let accentRim = rgb(0xD7, 0x96, 0x6B)       // #D7966B selected rim

    static let noticeBg = rgb(0xFD, 0xF1, 0xDA)        // #FDF1DA amber upgrade note
    static let noticeBorder = rgb(0xDE, 0xBC, 0x84)    // #DEBC84 amber border
    static let noticeInk = rgb(0x7B, 0x46, 0x16)       // #7B4616 amber brown ink

    static let sageSoft = rgb(0xE5, 0xF0, 0xE6)        // #E5F0E6 calm green tag
    static let sageInk = rgb(0x27, 0x5C, 0x46)         // #275C46 calm green ink
}

private struct ScopeConfirmButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .foregroundStyle(Color.white)
            .padding(.horizontal, 15)
            .padding(.vertical, 8)
            .background(
                Capsule(style: .continuous)
                    .fill(configuration.isPressed ? ScopePaperTheme.accentDeep : ScopePaperTheme.accent)
                    .overlay(
                        Capsule(style: .continuous)
                            .strokeBorder(ScopePaperTheme.accentDeep.opacity(0.35), lineWidth: 1)
                    )
            )
            .opacity(isEnabled ? (configuration.isPressed ? 0.88 : 1.0) : 0.5)
    }
}

public struct ScopePicker: View {
    @Binding public var draft: ScopeDraft
    public let worker: String
    public let modeLabel: String
    public let upgrading: Bool
    public let onConfirm: () -> Void

    public init(
        draft: Binding<ScopeDraft>,
        worker: String,
        modeLabel: String = "模拟固定套餐 · 不计费",
        upgrading: Bool,
        onConfirm: @escaping () -> Void
    ) {
        self._draft = draft
        self.worker = worker
        self.modeLabel = modeLabel
        self.upgrading = upgrading
        self.onConfirm = onConfirm
    }

    private var workerName: String {
        let trimmed = worker.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "待定执行成员" : trimmed
    }

    private var workerShortName: String {
        let head = workerName.components(separatedBy: " · ").first?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return head.isEmpty ? workerName : head
    }

    private var effectiveMode: String {
        switch draft.mode {
        case "split", "fill", "only":
            return draft.mode
        default:
            return "split"
        }
    }

    private var effectiveSort: String {
        draft.sort == "local" ? "local" : "workshop"
    }

    private var effectiveReview: String {
        draft.review == "workshop" ? "workshop" : "local"
    }

    private var effectiveOnly: String {
        draft.only == "local" ? "local" : "workshop"
    }

    private var safeParts: Int {
        min(max(draft.parts, 1), 6)
    }

    private var safeParallel: Int {
        min(max(draft.parallel, 1), safeParts, 3)
    }

    private var safeCalls: Int {
        min(max(draft.calls, safeParts), 12)
    }

    private var isLocalOnlyMode: Bool {
        draft.other && effectiveMode == "only" && effectiveOnly == "local"
    }

    public var body: some View {
        VStack(spacing: 0) {
            headerSection

            Divider().overlay(ScopePaperTheme.border.opacity(0.75))

            ScrollView(.vertical, showsIndicators: true) {
                VStack(alignment: .leading, spacing: 8) {
                    if upgrading {
                        upgradeNoticeBanner
                    }
                    receiverAndBoundaryCard
                    twoToolsOptionCard
                    Text("本次仅验证编号文字整理。每件最多 1 单，不补做、不续时。未连接真实旧工具，状态不明时不自动补派。")
                        .font(.system(size: 12)).foregroundStyle(ScopePaperTheme.inkSub)
                        .fixedSize(horizontal: false, vertical: true).padding(12)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
            }

            Divider().overlay(ScopePaperTheme.border.opacity(0.75))

            footerConfirmBar
        }
        .frame(minWidth: 480, idealWidth: 560, maxWidth: 600, minHeight: 440, idealHeight: 600, maxHeight: 640)
        .background(ScopePaperTheme.canvas)
        .foregroundStyle(ScopePaperTheme.ink)
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(ScopePaperTheme.border, lineWidth: 1)
        )
        .onAppear {
            normalizeDraftIfNeeded()
        }
        .onChange(of: draft.parts) { _, _ in
            normalizeCountsIfNeeded()
        }
        .onChange(of: draft.parallel) { _, _ in
            normalizeCountsIfNeeded()
        }
        .onChange(of: draft.calls) { _, _ in
            normalizeCountsIfNeeded()
        }
    }

    // MARK: - Top Header & Upgrade Banner

    private var headerSection: some View {
        HStack(alignment: .center, spacing: 10) {
            VStack(alignment: .leading, spacing: 2.5) {
                HStack(spacing: 6) {
                    Text(upgrading ? "升级核对 · 原授权保留" : "首次配置 · 协作范围")
                        .font(.system(size: 10.5, weight: .bold))
                        .foregroundStyle(upgrading ? ScopePaperTheme.noticeInk : ScopePaperTheme.accentDeep)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 2)
                        .background(
                            Capsule(style: .continuous)
                                .fill(upgrading ? ScopePaperTheme.noticeBg : ScopePaperTheme.accentSoft)
                        )

                    Text(modeLabel)
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(ScopePaperTheme.sageInk)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 2)
                        .background(
                            Capsule(style: .continuous)
                                .fill(ScopePaperTheme.sageSoft)
                        )
                }

                Text(upgrading ? "核对并更新工坊协作与派单范围" : "确认协作范围")
                    .font(.system(size: 15.5, weight: .heavy))
                    .foregroundStyle(ScopePaperTheme.ink)
            }

            Spacer(minLength: 8)

            VStack(alignment: .trailing, spacing: 1.5) {
                Text("各聊天独立")
                    .font(.system(size: 11, weight: .bold))
                    .foregroundStyle(ScopePaperTheme.accentDeep)
                Text("自动拆派受限额约束")
                    .font(.system(size: 10))
                    .foregroundStyle(ScopePaperTheme.inkMuted)
            }
        }
        .padding(.horizontal, 15)
        .padding(.vertical, 9)
        .background(ScopePaperTheme.headerBg)
    }

    private var upgradeNoticeBanner: some View {
        HStack(alignment: .top, spacing: 7) {
            Image(systemName: "checkmark.shield.fill")
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(ScopePaperTheme.noticeInk)
                .padding(.top, 1)

            Text("升级说明：原授权保留。未点下方确认前已获准的原范围继续有效，升级不会自动扩大接收者、发送次数或工具权限。")
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(ScopePaperTheme.noticeInk)
                .fixedSize(horizontal: false, vertical: true)

            Spacer(minLength: 0)
        }
        .padding(.horizontal, 11)
        .padding(.vertical, 7.5)
        .background(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .fill(ScopePaperTheme.noticeBg)
                .overlay(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .strokeBorder(ScopePaperTheme.noticeBorder, lineWidth: 1)
                )
        )
    }

    // MARK: - Card 1: Receiver & Content/Cost Boundaries

    private var receiverAndBoundaryCard: some View {
        paperCard {
            VStack(alignment: .leading, spacing: 6.5) {
                HStack(spacing: 7) {
                    Image(systemName: "person.crop.circle.badge.checkmark")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(ScopePaperTheme.accent)

                    Text("接收者")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(ScopePaperTheme.inkSub)

                    Text(workerName)
                        .font(.system(size: 12.5, weight: .bold))
                        .foregroundStyle(ScopePaperTheme.accentDeep)
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .padding(.horizontal, 9)
                        .padding(.vertical, 2.5)
                        .background(
                            Capsule(style: .continuous)
                                .fill(ScopePaperTheme.accentSoft)
                                .overlay(
                                    Capsule(style: .continuous)
                                        .strokeBorder(ScopePaperTheme.accentRim.opacity(0.75), lineWidth: 1)
                                )
                        )

                    Spacer(minLength: 4)

                    Text("只派给该成员")
                        .font(.system(size: 10.5))
                        .foregroundStyle(ScopePaperTheme.inkMuted)
                }

                HStack(alignment: .top, spacing: 7) {
                    boundaryMiniTile(
                        icon: "number.square.fill",
                        title: "仅限各聊天获准分享的编号文字",
                        detail: "只交出获准的文字和执行要求。整段对话和文件都留在本地。"
                    )

                    boundaryMiniTile(
                        icon: "creditcard.trianglebadge.exclamationmark",
                        title: modeLabel,
                        detail: "仅在本机验证，真实服务和费用尚未核实。"
                    )
                }
            }
        }
    }

    private func boundaryMiniTile(icon: String, title: String, detail: String) -> some View {
        VStack(alignment: .leading, spacing: 2.5) {
            HStack(spacing: 4.5) {
                Image(systemName: icon)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(ScopePaperTheme.accent)
                Text(title)
                    .font(.system(size: 11.5, weight: .bold))
                    .foregroundStyle(ScopePaperTheme.ink)
                    .lineLimit(1)
            }
            Text(detail)
                .font(.system(size: 10.5))
                .foregroundStyle(ScopePaperTheme.inkSub)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(.horizontal, 8.5)
        .padding(.vertical, 6.5)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(ScopePaperTheme.subtleWell)
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .strokeBorder(ScopePaperTheme.line, lineWidth: 1)
                )
        )
    }

    // MARK: - Card 2: Two-Tool Options

    private var twoToolsOptionCard: some View {
        paperCard {
            VStack(alignment: .leading, spacing: 7.5) {
                HStack(spacing: 8) {
                    paperCheckboxButton(
                        isOn: draft.other,
                        title: "我已在用别的派活工具"
                    ) {
                        draft.other.toggle()
                        normalizeModeStringsIfNeeded()
                    }

                    Spacer(minLength: 6)

                    Text(draft.other ? currentModeShortBadge : "可选")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(draft.other ? ScopePaperTheme.accentDeep : ScopePaperTheme.inkMuted)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 2)
                        .background(
                            Capsule(style: .continuous)
                                .fill(draft.other ? ScopePaperTheme.accentSoft : ScopePaperTheme.wellBg)
                        )
                }

                if !draft.other {
                    Text("未用其他工具时默认工坊安排，当前聊天获准任务直接按下方限额自动拆派。")
                        .font(.system(size: 11))
                        .foregroundStyle(ScopePaperTheme.inkSub)
                        .padding(.leading, 22)
                        .fixedSize(horizontal: false, vertical: true)
                } else {
                    // Tiled 3 mode cards side-by-side on the same screen
                    HStack(alignment: .top, spacing: 6) {
                        modeTileButton(
                            key: "split",
                            title: "两边分着做",
                            caption: "按工作类型分摊"
                        )
                        modeTileButton(
                            key: "fill",
                            title: "原工具没接的，工坊来补",
                            caption: "原工具优先，空缺补位"
                        )
                        modeTileButton(
                            key: "only",
                            title: "只让一个工具安排",
                            caption: "归单方统一调度"
                        )
                    }

                    // Expand ONLY the selected mode's settings
                    selectedModeDetailBox

                    // Real-time preview for 整理留言 / 核稿 / 改句自己做
                    liveRoutingPreviewBox

                    // Mandatory safety notes on unknown external state & not closing original tool
                    VStack(alignment: .leading, spacing: 2.5) {
                        HStack(alignment: .top, spacing: 5) {
                            Image(systemName: "exclamationmark.triangle.fill")
                                .font(.system(size: 10))
                                .foregroundStyle(ScopePaperTheme.accent)
                                .padding(.top, 1.5)
                            Text("外部状态不明不补发：无法确认原工具是否已接或仍在执行时，工坊暂停不补发，避免重复执行。")
                                .font(.system(size: 10.5))
                                .foregroundStyle(ScopePaperTheme.inkSub)
                                .fixedSize(horizontal: false, vertical: true)
                        }

                        HStack(alignment: .top, spacing: 5) {
                            Image(systemName: "hand.raised.fill")
                                .font(.system(size: 10))
                                .foregroundStyle(ScopePaperTheme.accent)
                                .padding(.top, 1.5)
                            Text("不替用户关闭原工具：工坊不会修改或停用原工具；若只让一方安排，请自行在另一方调整。")
                                .font(.system(size: 10.5))
                                .foregroundStyle(ScopePaperTheme.inkSub)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            }
        }
    }

    private var currentModeShortBadge: String {
        switch effectiveMode {
        case "split": return "两边分着做"
        case "fill": return "没接的工坊补"
        case "only": return effectiveOnly == "workshop" ? "只让工坊安排" : "只让原工具安排"
        default: return "两边分着做"
        }
    }

    private func modeTileButton(key: String, title: String, caption: String) -> some View {
        let selected = effectiveMode == key
        return Button {
            draft.mode = key
            normalizeModeStringsIfNeeded()
        } label: {
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .center, spacing: 4) {
                    Image(systemName: selected ? "largecircle.fill.circle" : "circle")
                        .font(.system(size: 11, weight: .bold))
                        .foregroundStyle(selected ? ScopePaperTheme.accent : ScopePaperTheme.inkMuted)

                    Text(title)
                        .font(.system(size: 11.5, weight: .bold))
                        .foregroundStyle(selected ? ScopePaperTheme.accentDeep : ScopePaperTheme.ink)
                        .lineLimit(1)
                        .minimumScaleFactor(0.9)
                }

                Text(caption)
                    .font(.system(size: 10))
                    .foregroundStyle(ScopePaperTheme.inkSub)
                    .padding(.leading, 15)
                    .lineLimit(1)
            }
            .padding(.horizontal, 7.5)
            .padding(.vertical, 7)
            .frame(maxWidth: .infinity, minHeight: 48, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 8.5, style: .continuous)
                    .fill(selected ? ScopePaperTheme.accentSoft : ScopePaperTheme.subtleWell)
                    .overlay(
                        RoundedRectangle(cornerRadius: 8.5, style: .continuous)
                            .strokeBorder(selected ? ScopePaperTheme.accent : ScopePaperTheme.border.opacity(0.85), lineWidth: selected ? 1.4 : 1)
                    )
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(title)，\(caption)")
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    @ViewBuilder
    private var selectedModeDetailBox: some View {
        VStack(alignment: .leading, spacing: 6) {
            if effectiveMode == "split" {
                Text("两边分着做 · 选择各事项归谁处理")
                    .font(.system(size: 11, weight: .bold))
                    .foregroundStyle(ScopePaperTheme.accentDeep)

                toolChoiceRow(
                    label: "整理留言",
                    selection: effectiveSort,
                    localTitle: "原工具",
                    workshopTitle: "河狸工坊"
                ) { chosen in
                    draft.sort = chosen
                }

                toolChoiceRow(
                    label: "核稿",
                    selection: effectiveReview,
                    localTitle: "原工具",
                    workshopTitle: "河狸工坊"
                ) { chosen in
                    draft.review = chosen
                }
            } else if effectiveMode == "fill" {
                Text("两类工作都先查原工具。只有确认没派出去，工坊才接手。没有回音时先等，不会重复发。")
                    .font(.system(size: 12, weight: .medium))
                    .fixedSize(horizontal: false, vertical: true)
                    .foregroundStyle(ScopePaperTheme.accentDeep)
            } else {
                Text("只让一个工具安排 · 选择统一调度方")
                    .font(.system(size: 11, weight: .bold))
                    .foregroundStyle(ScopePaperTheme.accentDeep)

                toolChoiceRow(
                    label: "统一安排方",
                    selection: effectiveOnly,
                    localTitle: "只用原工具",
                    workshopTitle: "只用河狸工坊",
                    workshopFirst: true
                ) { chosen in
                    draft.only = chosen
                }
            }
        }
        .padding(8.5)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 8.5, style: .continuous)
                .fill(ScopePaperTheme.subtleWell)
                .overlay(
                    RoundedRectangle(cornerRadius: 8.5, style: .continuous)
                        .strokeBorder(ScopePaperTheme.line, lineWidth: 1)
                )
        )
    }

    private func toolChoiceRow(
        label: String,
        selection: String,
        localTitle: String,
        workshopTitle: String,
        workshopFirst: Bool = false,
        onSelect: @escaping (String) -> Void
    ) -> some View {
        let pairs: [(key: String, title: String)] = workshopFirst
            ? [("workshop", workshopTitle), ("local", localTitle)]
            : [("local", localTitle), ("workshop", workshopTitle)]

        return HStack(spacing: 8) {
            Text(label)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(ScopePaperTheme.ink)
                .frame(width: 72, alignment: .leading)

            HStack(spacing: 4) {
                ForEach(pairs, id: \.key) { item in
                    let active = selection == item.key
                    Button {
                        onSelect(item.key)
                    } label: {
                        HStack(spacing: 4) {
                            if active {
                                Image(systemName: "checkmark")
                                    .font(.system(size: 9, weight: .bold))
                            }
                            Text(item.title)
                                .font(.system(size: 11, weight: active ? .bold : .medium))
                        }
                        .foregroundStyle(active ? Color.white : ScopePaperTheme.inkSub)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3.5)
                        .frame(maxWidth: .infinity)
                        .background(
                            RoundedRectangle(cornerRadius: 5.5, style: .continuous)
                                .fill(active ? ScopePaperTheme.accent : ScopePaperTheme.cardBg)
                        )
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(2)
            .background(
                RoundedRectangle(cornerRadius: 7.5, style: .continuous)
                    .fill(ScopePaperTheme.wellBg)
                    .overlay(
                        RoundedRectangle(cornerRadius: 7.5, style: .continuous)
                            .strokeBorder(ScopePaperTheme.border.opacity(0.75), lineWidth: 1)
                    )
            )
        }
    }

    private var liveRoutingPreviewBox: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 4.5) {
                Image(systemName: "eye.fill")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(ScopePaperTheme.accent)
                Text("实时预览（按上方选项即时更新）")
                    .font(.system(size: 10.5, weight: .bold))
                    .foregroundStyle(ScopePaperTheme.inkSub)
            }

            HStack(alignment: .top, spacing: 6) {
                previewItemPill(
                    task: "整理留言",
                    route: sortPreviewText,
                    isWorkshop: sortUsesWorkshop
                )
                previewItemPill(
                    task: "核稿",
                    route: reviewPreviewText,
                    isWorkshop: reviewUsesWorkshop
                )
                previewItemPill(
                    task: "改句",
                    route: "自己做（不外派）",
                    isWorkshop: false
                )
            }
        }
        .padding(8)
        .background(
            RoundedRectangle(cornerRadius: 8.5, style: .continuous)
                .fill(ScopePaperTheme.cardBg)
                .overlay(
                    RoundedRectangle(cornerRadius: 8.5, style: .continuous)
                        .strokeBorder(ScopePaperTheme.accentRim.opacity(0.65), lineWidth: 1)
                )
        )
    }

    private var sortUsesWorkshop: Bool {
        switch effectiveMode {
        case "fill": return true
        case "split": return effectiveSort == "workshop"
        case "only": return effectiveOnly == "workshop"
        default: return true
        }
    }

    private var reviewUsesWorkshop: Bool {
        switch effectiveMode {
        case "fill": return true
        case "split": return effectiveReview == "workshop"
        case "only": return effectiveOnly == "workshop"
        default: return false
        }
    }

    private var sortPreviewText: String {
        switch effectiveMode {
        case "split":
            return effectiveSort == "workshop" ? "工坊 → \(workerShortName)" : "交原工具处理"
        case "fill":
            return "确认未派才补"
        case "only":
            return effectiveOnly == "workshop" ? "工坊 → \(workerShortName)" : "原工具（工坊不派）"
        default:
            return "工坊 → \(workerShortName)"
        }
    }

    private var reviewPreviewText: String {
        switch effectiveMode {
        case "split":
            return effectiveReview == "workshop" ? "工坊安排核稿" : "交原工具核稿"
        case "fill":
            return "确认未派才补"
        case "only":
            return effectiveOnly == "workshop" ? "工坊安排核稿" : "原工具（工坊不派）"
        default:
            return "交原工具核稿"
        }
    }

    private func previewItemPill(task: String, route: String, isWorkshop: Bool) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(task)
                .font(.system(size: 10.5, weight: .bold))
                .foregroundStyle(ScopePaperTheme.inkSub)
            Text(route)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(isWorkshop ? ScopePaperTheme.accentDeep : ScopePaperTheme.ink)
                .lineLimit(1)
                .truncationMode(.tail)
        }
        .padding(.horizontal, 7.5)
        .padding(.vertical, 5)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 6.5, style: .continuous)
                .fill(isWorkshop ? ScopePaperTheme.accentSoft.opacity(0.65) : ScopePaperTheme.wellBg.opacity(0.75))
        )
    }

    // MARK: - Card 3: Auto Split-Dispatch Quotas & Same-Worker Repair Once

    private var dispatchQuotaCard: some View {
        paperCard {
            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 6) {
                    Image(systemName: "square.split.2x1.fill")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(ScopePaperTheme.accent)

                    Text("自动拆派与单件上限")
                        .font(.system(size: 12.5, weight: .bold))
                        .foregroundStyle(ScopePaperTheme.ink)

                    Spacer(minLength: 4)

                    Text("仅开启自动拆派 · 未开启其他自动化")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(ScopePaperTheme.accentDeep)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 2)
                        .background(
                            Capsule(style: .continuous)
                                .fill(ScopePaperTheme.accentSoft)
                        )
                }

                if isLocalOnlyMode {
                    Text("当前已选「只用原工具」安排，工坊不主动发新单；以下限额在切回工坊负责或补位时生效。")
                        .font(.system(size: 10.5))
                        .foregroundStyle(ScopePaperTheme.noticeInk)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 5)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(
                            RoundedRectangle(cornerRadius: 6.5, style: .continuous)
                                .fill(ScopePaperTheme.noticeBg)
                        )
                }

                HStack(spacing: 7) {
                    quotaStepperTile(
                        title: "每件最多拆分",
                        valueText: "\(safeParts) 份",
                        rangeText: "1–6 份",
                        canDecrement: safeParts > 1,
                        canIncrement: safeParts < 6,
                        onDecrement: { setParts(safeParts - 1) },
                        onIncrement: { setParts(safeParts + 1) }
                    )

                    quotaStepperTile(
                        title: "同时并发",
                        valueText: "\(safeParallel) 路",
                        rangeText: "最多 \(min(safeParts,3)) 路",
                        canDecrement: safeParallel > 1,
                        canIncrement: safeParallel < min(safeParts, 3),
                        onDecrement: { setParallel(safeParallel - 1) },
                        onIncrement: { setParallel(safeParallel + 1) }
                    )

                    quotaStepperTile(
                        title: "总发送上限",
                        valueText: "\(safeCalls) 次",
                        rangeText: "\(safeParts)–12 次，含补做",
                        canDecrement: safeCalls > safeParts,
                        canIncrement: safeCalls < 12,
                        onDecrement: { setCalls(safeCalls - 1) },
                        onIncrement: { setCalls(safeCalls + 1) }
                    )
                }

                VStack(alignment: .leading, spacing: 2) {
                    paperCheckboxButton(
                        isOn: draft.repair,
                        title: "含原人补一次（计入总发送上限）"
                    ) {
                        draft.repair.toggle()
                    }

                    Text(repairExplanationText)
                        .font(.system(size: 10.5))
                        .foregroundStyle(ScopePaperTheme.inkSub)
                        .padding(.leading, 22)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }

    private var repairExplanationText: String {
        if draft.repair {
            if safeCalls == safeParts {
                return "有缺口时允许原接收者补做 1 次（计入 \(safeCalls) 次总发送；当前总发送等于份数，拆满时无额外补做余量）。"
            }
            return "初稿有缺口时允许退回原接收者补做 1 次，占用上方 \(safeCalls) 次总发送上限；外部状态不明时不补发。"
        }
        return "不启用原人补做；每次交回均直接回到原聊天，由你在原聊天决定下一步。"
    }

    private func quotaStepperTile(
        title: String,
        valueText: String,
        rangeText: String,
        canDecrement: Bool,
        canIncrement: Bool,
        onDecrement: @escaping () -> Void,
        onIncrement: @escaping () -> Void
    ) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.system(size: 11, weight: .bold))
                .foregroundStyle(ScopePaperTheme.ink)
                .lineLimit(1)

            HStack(spacing: 0) {
                stepperActionCell(symbol: "minus", enabled: canDecrement, action: onDecrement)

                Text(valueText)
                    .font(.system(size: 13, weight: .heavy))
                    .monospacedDigit()
                    .foregroundStyle(ScopePaperTheme.accentDeep)
                    .frame(maxWidth: .infinity)

                stepperActionCell(symbol: "plus", enabled: canIncrement, action: onIncrement)
            }
            .frame(height: 25)
            .background(
                RoundedRectangle(cornerRadius: 6.5, style: .continuous)
                    .fill(ScopePaperTheme.cardBg)
                    .overlay(
                        RoundedRectangle(cornerRadius: 6.5, style: .continuous)
                            .strokeBorder(ScopePaperTheme.border, lineWidth: 1)
                    )
            )

            Text(rangeText)
                .font(.system(size: 10))
                .foregroundStyle(ScopePaperTheme.inkMuted)
                .lineLimit(1)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6.5)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(ScopePaperTheme.subtleWell)
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .strokeBorder(ScopePaperTheme.line, lineWidth: 1)
                )
        )
        .accessibilityElement(children: .contain)
        .accessibilityLabel("\(title)，当前 \(valueText)，\(rangeText)")
    }

    private func stepperActionCell(symbol: String, enabled: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol)
                .font(.system(size: 10, weight: .bold))
                .foregroundStyle(enabled ? ScopePaperTheme.ink : ScopePaperTheme.inkMuted.opacity(0.4))
                .frame(width: 24, height: 25)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(!enabled)
    }

    // MARK: - Card 4: Separate Extension Opt-In

    private var extensionOptInCard: some View {
        paperCard {
            VStack(alignment: .leading, spacing: 2.5) {
                HStack(spacing: 8) {
                    paperCheckboxButton(
                        isOn: draft.extend,
                        title: "允许长任务按进展自动续时"
                    ) {
                        draft.extend.toggle()
                    }

                    Spacer(minLength: 6)

                    Text("续时另选")
                        .font(.system(size: 10.5, weight: .bold))
                        .foregroundStyle(draft.extend ? ScopePaperTheme.accentDeep : ScopePaperTheme.inkMuted)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 2)
                        .background(
                            Capsule(style: .continuous)
                                .fill(draft.extend ? ScopePaperTheme.accentSoft : ScopePaperTheme.wellBg)
                        )
                }

                Text("默认关闭（常规 30 分钟 / 复杂 60 分钟）。仅固定套餐可另选：到期前 5 分钟确有新完成步骤才续 15 分钟（最多 2 次），只等原进程不另发请求。")
                    .font(.system(size: 10.5))
                    .foregroundStyle(ScopePaperTheme.inkSub)
                    .padding(.leading, 22)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    // MARK: - Card 5: Stop Location, Return to Original Chat & Automation Scope

    private var runtimeBoundaryCard: some View {
        VStack(alignment: .leading, spacing: 4) {
            boundaryBulletRow(
                icon: "arrow.uturn.backward.circle.fill",
                lead: "需要回原聊天继续",
                body: "无法自动唤回时，悬浮条按批提醒。请回到发起任务的聊天核对。"
            )
            boundaryBulletRow(
                icon: "pause.circle.fill",
                lead: "停用位置",
                body: "点右上角「停用」撤销演示授权。只停当前任务，点「叫停这件事」。"
            )
            boundaryBulletRow(
                icon: "lock.shield.fill",
                lead: "未开启其他自动化",
                body: "除上方自动拆派（及所选原人补一次、续时）外，自动换收费渠道、跨模型自动换人、自动验收与发布均未开启。"
            )
        }
        .padding(.horizontal, 11)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 9.5, style: .continuous)
                .fill(ScopePaperTheme.wellBg.opacity(0.75))
                .overlay(
                    RoundedRectangle(cornerRadius: 9.5, style: .continuous)
                        .strokeBorder(ScopePaperTheme.border.opacity(0.8), lineWidth: 1)
                )
        )
    }

    private func boundaryBulletRow(icon: String, lead: String, body: String) -> some View {
        HStack(alignment: .top, spacing: 6) {
            Image(systemName: icon)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(ScopePaperTheme.accent)
                .padding(.top, 1)

            (
                Text("\(lead)：")
                    .font(.system(size: 11, weight: .bold))
                    .foregroundStyle(ScopePaperTheme.ink)
                +
                Text(body)
                    .font(.system(size: 11))
                    .foregroundStyle(ScopePaperTheme.inkSub)
            )
            .fixedSize(horizontal: false, vertical: true)
        }
    }

    // MARK: - Bottom Primary Confirm Bar

    private var footerConfirmBar: some View {
        HStack(alignment: .center, spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 5) {
                    Text("接收者：\(workerName)")
                        .font(.system(size: 11.5, weight: .bold))
                        .foregroundStyle(ScopePaperTheme.ink)
                        .lineLimit(1)
                        .truncationMode(.middle)

                    if upgrading {
                        Text("· 原授权保留至确认")
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundStyle(ScopePaperTheme.noticeInk)
                            .lineLimit(1)
                    }
                }

                Text(footerSummarySecondLine)
                    .font(.system(size: 10.5))
                    .foregroundStyle(ScopePaperTheme.inkSub)
                    .lineLimit(1)
            }

            Spacer(minLength: 6)

            Button(action: handleConfirm) {
                HStack(spacing: 5.5) {
                    Image(systemName: "checkmark.circle.fill")
                        .font(.system(size: 12, weight: .bold))
                    Text(upgrading ? "确认更新范围" : "确认启用范围")
                        .font(.system(size: 12.5, weight: .bold))
                }
            }
            .buttonStyle(ScopeConfirmButtonStyle())
        }
        .padding(.horizontal, 15)
        .padding(.vertical, 9)
        .background(ScopePaperTheme.headerBg)
    }

    private var footerSummarySecondLine: String {
        let toolPart = draft.other ? currentModeShortBadge : "工坊安排"
        let repairPart = draft.repair ? "含补1次" : "不补做"
        let extendPart = draft.extend ? "已选续时" : "未开续时"
        return "\(toolPart) · 最多 \(safeParts) 份 / \(safeParallel) 并发 / 总发 \(safeCalls) 次（\(repairPart)） · \(extendPart)"
    }

    // MARK: - Reusable Paper Subcomponents & Normalization

    private func paperCard<Content: View>(@ViewBuilder content: () -> Content) -> some View {
        content()
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 10.5, style: .continuous)
                    .fill(ScopePaperTheme.cardBg)
                    .overlay(
                        RoundedRectangle(cornerRadius: 10.5, style: .continuous)
                            .strokeBorder(ScopePaperTheme.border, lineWidth: 1)
                    )
                    .shadow(color: ScopePaperTheme.ink.opacity(0.025), radius: 2.5, x: 0, y: 1)
            )
    }

    private func paperCheckboxButton(isOn: Bool, title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 6.5) {
                ZStack {
                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                        .fill(isOn ? ScopePaperTheme.accent : ScopePaperTheme.cardBg)
                        .frame(width: 15.5, height: 15.5)
                        .overlay(
                            RoundedRectangle(cornerRadius: 4, style: .continuous)
                                .strokeBorder(isOn ? ScopePaperTheme.accentDeep : ScopePaperTheme.border, lineWidth: 1.3)
                        )
                    if isOn {
                        Image(systemName: "checkmark")
                            .font(.system(size: 9.5, weight: .bold))
                            .foregroundStyle(Color.white)
                    }
                }

                Text(title)
                    .font(.system(size: 12, weight: .bold))
                    .foregroundStyle(ScopePaperTheme.ink)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
        .accessibilityValue(isOn ? "已勾选" : "未勾选")
    }

    private func setParts(_ value: Int) {
        let clampedParts = min(max(value, 1), 6)
        draft.parts = clampedParts
        draft.parallel = min(max(draft.parallel, 1), clampedParts)
        draft.calls = min(max(draft.calls, clampedParts), 12)
    }

    private func setParallel(_ value: Int) {
        let p = safeParts
        draft.parts = p
        draft.parallel = min(max(value, 1), p, 3)
        draft.calls = min(max(draft.calls, p), 12)
    }

    private func setCalls(_ value: Int) {
        let p = safeParts
        draft.parts = p
        draft.parallel = min(max(draft.parallel, 1), p, 3)
        draft.calls = min(max(value, p), 12)
    }

    private func normalizeCountsIfNeeded() {
        let p = safeParts
        let par = min(max(draft.parallel, 1), p, 3)
        let c = min(max(draft.calls, p), 12)
        if draft.parts != p { draft.parts = p }
        if draft.parallel != par { draft.parallel = par }
        if draft.calls != c { draft.calls = c }
    }

    private func normalizeModeStringsIfNeeded() {
        if draft.mode != effectiveMode { draft.mode = effectiveMode }
        if draft.sort != effectiveSort { draft.sort = effectiveSort }
        if draft.review != effectiveReview { draft.review = effectiveReview }
        if draft.only != effectiveOnly { draft.only = effectiveOnly }
    }

    private func normalizeDraftIfNeeded() {
        normalizeCountsIfNeeded()
        normalizeModeStringsIfNeeded()
    }

    private func handleConfirm() {
        normalizeDraftIfNeeded()
        onConfirm()
    }
}
